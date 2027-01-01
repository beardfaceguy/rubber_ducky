"""Durable application service coordinating journal, audit, and workflow."""

import json
import re
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import Any, ClassVar

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel

from rubber_ducky.core.adapters import RejectedGeneration, ReviewerAdapter
from rubber_ducky.core.audit import (
    ArtifactConflict,
    AuditIdentityConflict,
    AuditLog,
    check_identifiers,
    loggable_event_id,
)
from rubber_ducky_protocol.lifecycle import ReviewEvent, ReviewState, replay_review
from rubber_ducky_protocol.models import HumanDecision, RebuttalBase, ReviewRequestBase
from rubber_ducky.core.persistence import (
    PersistenceConflict,
    SqliteReviewStore,
    StoredReview,
    sqlite_review_checkpointer,
)
from rubber_ducky.core.reviewer_config import ReviewerModelConfig, ReviewerModelFactory
from rubber_ducky.core.usage import ReviewUsage, UsageRecorder
from rubber_ducky.core.workflow import build_review_graph, record_human_decision


_GRAPH_ATTEMPTS = 5


@dataclass(frozen=True)
class ReviewService:
    """Coordinate durable review side effects in recoverable order.

    ``request_model`` and ``rebuttal_model`` bind the domain the service
    persists; subclasses override them to serve a different review domain.
    """

    workspace_root: Path

    request_model: ClassVar[type[ReviewRequestBase]] = ReviewRequestBase
    rebuttal_model: ClassVar[type[RebuttalBase]] = RebuttalBase
    state_model: ClassVar[type[ReviewState]] = ReviewState
    checkpoint_types: ClassVar[tuple[type, ...]] = ()

    def __post_init__(self) -> None:
        (self.workspace_root / "rubber_ducky").mkdir(parents=True, exist_ok=True)

    @property
    def database_path(self) -> Path:
        return self.workspace_root / "rubber_ducky" / "reviews.sqlite"

    @cached_property
    def store(self) -> SqliteReviewStore:
        return SqliteReviewStore(
            self.database_path,
            request_model=self.request_model,
            rebuttal_model=self.rebuttal_model,
            state_model=self.state_model,
        )

    def start(
        self,
        thread_id: str,
        slug: str,
        request: ReviewRequestBase,
    ) -> ReviewState:
        """Start or recover a review and its human-readable audit."""

        check_identifiers(thread_id)
        try:
            audit: AuditLog | None = AuditLog.open(
                self.workspace_root,
                request.task_id,
                slug,
                thread_id=thread_id,
            )
        except FileNotFoundError:
            audit = None
        except AuditIdentityConflict as error:
            raise PersistenceConflict(str(error)) from error

        self.store.create_review(
            thread_id,
            request,
            audit_slug=slug,
        )
        if audit is None:
            self._open_or_create_audit(request.task_id, slug, thread_id)
        self._write_missing_audit(thread_id)
        return self.status(thread_id)

    def status(self, thread_id: str) -> ReviewState:
        """Return canonical state, and repair a lagging checkpoint or audit log."""

        state = self._update_graph(thread_id)
        try:
            self._write_missing_audit(thread_id)
        except (OSError, ValueError, sqlite3.Error):
            # The review can be read and continued without its log.
            pass
        return state

    def _write_missing_audit(self, thread_id: str) -> None:
        """Add every journaled message to the log that it doesn't have yet.

        A process can end between the journal and the log.
        """

        def missing() -> list[tuple[str, str, ReviewRequestBase | ReviewEvent, dict]]:
            history = self.store.load_history(thread_id)
            done = self.store.audited_event_ids(thread_id)
            messages = [("request", "request", history.request, {})]
            for stored in history.events:
                # "request" marks the request itself. This marker can't be the ID
                # of another event, because of the space.
                marker = stored.event_id
                if marker == "request":
                    marker = "request event"
                messages.append(
                    (marker, stored.event_id, stored.event, dict(stored.metadata))
                )
            return [message for message in messages if message[0] not in done]

        if not missing():
            return
        history = self.store.load_history(thread_id)
        try:
            audit = self._open_audit(thread_id, history)
        except FileNotFoundError:
            if self.store.is_event_audited(thread_id, "request"):
                raise  # It was removed, and a new one would lack earlier messages.
            assert history.audit_slug is not None
            audit = self._open_or_create_audit(
                history.request.task_id, history.audit_slug, thread_id
            )
        with audit.locked():
            for marker, event_id, message, metadata in missing():
                try:
                    self._append_audit(
                        audit, loggable_event_id(event_id), message, metadata
                    )
                except ArtifactConflict as error:
                    raise PersistenceConflict(str(error)) from error
                self.store.mark_event_audited(thread_id, marker)

    def _open_or_create_audit(
        self,
        task_id: str,
        slug: str,
        thread_id: str,
    ) -> AuditLog:
        last_incomplete: FileNotFoundError | None = None
        for attempt in range(50):
            try:
                return AuditLog.open(
                    self.workspace_root,
                    task_id,
                    slug,
                    thread_id=thread_id,
                )
            except FileNotFoundError as error:
                last_incomplete = error
                try:
                    return AuditLog.create(
                        self.workspace_root,
                        task_id,
                        slug,
                        thread_id=thread_id,
                    )
                except FileExistsError:
                    if attempt == 49:
                        break
                    time.sleep(0.001)
            except AuditIdentityConflict as error:
                raise PersistenceConflict(str(error)) from error
        assert last_incomplete is not None
        raise last_incomplete

    def _append_audit(
        self,
        audit: AuditLog,
        event_id: str,
        message: ReviewRequestBase | ReviewEvent,
        metadata: Mapping[str, str],
    ) -> None:
        audit.append(
            message,
            event_id=event_id,
            audit_metadata={
                f"reviewer.{key}": value for key, value in metadata.items()
            },
        )

    def _update_graph(self, thread_id: str) -> ReviewState:
        """Bring the checkpoint up to the journal, and return the journal's state."""

        for attempt in range(1, _GRAPH_ATTEMPTS + 1):
            history = self.store.load_history(thread_id)
            canonical = replay_review(
                history.request,
                tuple(stored.event for stored in history.events),
                state_cls=self.state_model,
            )
            try:
                self._reconcile_graph(thread_id, history, canonical)
                break
            except PersistenceConflict:
                # Another process may have changed the journal or the checkpoint
                # meanwhile. Or one ended before the graph waited for the next
                # event: then it only starts to wait now, and needs a second try.
                if attempt == _GRAPH_ATTEMPTS:
                    raise
                time.sleep(0.02 * attempt)
        return canonical

    def submit(
        self,
        thread_id: str,
        event_id: str,
        event: ReviewEvent,
        *,
        metadata: Mapping[str, str] | None = None,
    ) -> ReviewState:
        """Journal, audit, then apply an event.

        Journal and graph state are idempotent. Markdown audit projection is
        at-least-once: a crash after append but before its SQLite marker may
        produce a visible duplicate entry on retry rather than lose evidence.
        """

        check_identifiers(thread_id, event_id)
        result = self.store.append_event_once(
            thread_id,
            event_id,
            event,
            metadata=metadata,
        )
        self._write_missing_audit(thread_id)
        self._update_graph(thread_id)
        return result.state

    def generate_review(
        self,
        thread_id: str,
        event_id: str,
        config: ReviewerModelConfig,
        *,
        factory: ReviewerModelFactory | None = None,
        environment: Mapping[str, str] | None = None,
        usage_recorder: UsageRecorder | None = None,
    ) -> ReviewState:
        """Generate, validate, persist, and audit the reviewer's next message.

        That is a numbered response or, when the worker asked for one, the
        closure response.

        Retrying a persisted event skips model invocation. Concurrent first
        attempts can both invoke the provider; event idempotency still permits
        only one result to become canonical.

        ``usage_recorder`` receives the token usage, also when this raises. A
        persisted event reports the usage stored with it.
        """

        check_identifiers(thread_id, event_id)
        recorder = usage_recorder or UsageRecorder()

        config_metadata = config.audit_metadata()
        history = self.store.load_history(thread_id)
        for stored in history.events:
            if stored.event_id == event_id:
                stored_config = {
                    key: stored.metadata.get(key) for key in config_metadata
                }
                if stored_config != config_metadata:
                    raise PersistenceConflict(
                        f"event ID {event_id!r} was reused with different "
                        "reviewer configuration"
                    )
                recorder.restore(ReviewUsage.from_metadata(stored.metadata))
                return self.submit(
                    thread_id,
                    event_id,
                    stored.event,
                    metadata=stored.metadata,
                )

        state = self.status(thread_id)
        metadata: dict[str, str] | None = None
        try:
            model = (factory or ReviewerModelFactory()).create(
                config,
                environment=environment,
            )
            generated = ReviewerAdapter(
                model,
                on_rejected=lambda rejected: self._store_rejected_generation(
                    thread_id,
                    history,
                    event_id,
                    min(len(state.responses) + 1, 3),
                    rejected,
                    config_metadata,
                ),
                usage_recorder=recorder,
            ).review_with_diagnostics(state)
            usage = recorder.usage
            assert usage is not None  # A review was generated, so a model was called.
            metadata = {
                **config_metadata,
                **usage.to_metadata(),
                "validation_attempts": str(generated.attempts),
            }
            if generated.validation_errors:
                metadata["validation_errors"] = "\n\n".join(generated.validation_errors)[
                    :2000
                ]
            if generated.withdrawn_concerns:
                # JSON keeps the text on one line, as the audit log's marker needs.
                metadata["withdrawn_concerns"] = json.dumps(
                    [asdict(concern) for concern in generated.withdrawn_concerns],
                    ensure_ascii=False,
                )
            return self.submit(
                thread_id,
                event_id,
                generated.response,
                metadata=metadata,
            )
        except BaseException as error:  # Ctrl+C must not lose the tokens either.
            self._record_failure(
                thread_id, event_id, config, recorder.usage, metadata, error
            )
            raise

    def _record_failure(
        self,
        thread_id: str,
        event_id: str,
        config: ReviewerModelConfig,
        usage: ReviewUsage | None,
        metadata: Mapping[str, str] | None,
        error: BaseException,
    ) -> None:
        """Keep a failed generation's tokens, unless its event already has them."""

        if usage is None:
            return
        try:
            if metadata is not None and any(
                stored.event_id == event_id and stored.metadata == metadata
                for stored in self.store.load_history(thread_id).events
            ):
                return
            self.store.record_failed_generation(
                thread_id,
                event_id,
                provider=config.provider,
                model=config.model,
                error_type=type(error).__name__,
                usage=usage,
            )
        except sqlite3.Error as storage_error:
            error.add_note(f"its token counts could not be stored: {storage_error}")

    def _store_rejected_generation(
        self,
        thread_id: str,
        history: StoredReview,
        event_id: str,
        round_number: int,
        rejected: RejectedGeneration,
        config_metadata: Mapping[str, str],
    ) -> None:
        """Keep the reviewer's last rejected output inspectable.

        The output is stored exactly as the model returned it, as a private
        audit artifact. It never enters the journal or canonical state. The
        content digest is part of the name, so retries of the same event ID
        add new evidence instead of conflicting with earlier rejections.
        """

        payload = {
            "event_id": event_id,
            "thread_id": thread_id,
            "round": round_number,
            "attempts": rejected.attempts,
            "validation_errors": list(rejected.validation_errors),
            "reviewer": dict(config_metadata),
            "rejected_response": _jsonable(rejected.response),
        }
        content = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        safe_event_id = re.sub(r"[^A-Za-z0-9._-]", "_", event_id)[:120]
        name = (
            f"rejected-review-{safe_event_id}-{sha256(content).hexdigest()[:12]}.json"
        )
        self._open_audit(thread_id, history).store_artifact(name, content)

    def _open_audit(self, thread_id: str, history: StoredReview) -> AuditLog:
        if history.audit_slug is None:
            raise PersistenceConflict("review has no persisted audit slug")
        try:
            return AuditLog.open(
                self.workspace_root,
                history.request.task_id,
                history.audit_slug,
                thread_id=thread_id,
            )
        except AuditIdentityConflict as error:
            raise PersistenceConflict(str(error)) from error

    def _reconcile_graph(
        self,
        thread_id: str,
        history: StoredReview,
        canonical: ReviewState,
    ) -> None:
        config = {"configurable": {"thread_id": thread_id}}
        events = tuple(stored.event for stored in history.events)
        with sqlite_review_checkpointer(
            self.database_path,
            self.checkpoint_types,
        ) as checkpointer:
            graph = build_review_graph(
                checkpointer,
                state_cls=self.state_model,
                additional_types=self.checkpoint_types,
            )
            snapshot = graph.get_state(config)
            checkpoint_review = snapshot.values.get("review")
            if checkpoint_review is None:
                graph.invoke({"request": history.request}, config)
                checkpoint_review = _checkpoint_review(graph, config)

            applied_events = (
                len(checkpoint_review.responses)
                + len(checkpoint_review.rebuttals)
                + (checkpoint_review.closure_response is not None)
                + (checkpoint_review.escalation_summary is not None)
                + (checkpoint_review.human_decision is not None)
            )
            if applied_events > len(events):
                raise PersistenceConflict("checkpoint is ahead of canonical journal")
            expected_checkpoint = replay_review(
                history.request,
                events[:applied_events],
                state_cls=self.state_model,
            )
            if checkpoint_review != expected_checkpoint:
                raise PersistenceConflict("checkpoint diverges from canonical journal")

            for event in events[applied_events:]:
                if isinstance(event, HumanDecision):
                    record_human_decision(graph, config, event)
                    continue
                graph.invoke(Command(resume=event), config)

            final_review = _checkpoint_review(graph, config)
            if final_review != canonical:
                raise PersistenceConflict(
                    "checkpoint did not converge to canonical journal"
                )


def _checkpoint_review(graph: CompiledStateGraph, config: RunnableConfig) -> ReviewState:
    review = graph.get_state(config).values.get("review")
    if review is None:
        raise PersistenceConflict("another process is still creating the checkpoint")
    return review


def _jsonable(value: object) -> Any:
    """Return a JSON-compatible view of raw model output without repairing it."""

    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError):
        return repr(value)
