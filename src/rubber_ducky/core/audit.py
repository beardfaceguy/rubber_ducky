"""Append-only Markdown logs with local artifact tamper evidence.

Digests detect changes only while their trusted ``ArtifactEvidence`` is
available; the mutable Markdown log is not itself a cryptographic trust root.
"""

import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from html import escape
from pathlib import Path
from uuid import uuid4

from rubber_ducky.core import file_lock

from rubber_ducky_protocol.models import (
    ClosureResponse,
    Concern,
    DecisionOutcome,
    EscalationSummary,
    HumanDecision,
    RebuttalBase,
    ReviewRequestBase,
    ReviewResponse,
)

AuditEvent = (
    ReviewRequestBase
    | ReviewResponse
    | RebuttalBase
    | ClosureResponse
    | EscalationSummary
    | HumanDecision
)

_TASK_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_EVENT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}")
_METADATA_KEY_PATTERN = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
_ARTIFACT_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")
_LOG_HEADER = "# Agent Review Log\n**Protocol:** review-protocol.md v1.3\n"


def _validate_component(value: str, pattern: re.Pattern[str], name: str) -> str:
    if not pattern.fullmatch(value):
        raise ValueError(f"invalid {name}: {value!r}")
    return value


def check_identifiers(thread_id: str, event_id: str | None = None) -> None:
    """Refuse IDs that can't go into a log, before anything is stored."""

    _validate_component(thread_id, _EVENT_ID_PATTERN, "thread ID")
    if event_id is not None:
        _validate_component(event_id, _EVENT_ID_PATTERN, "event ID")


def loggable_event_id(event_id: str) -> str:
    """Return an ID that the log accepts, for one that only the journal does.

    Version 0.6.0 stored such IDs, and the log only needs to show them.
    """

    if _EVENT_ID_PATTERN.fullmatch(event_id):
        return event_id
    return "event-" + re.sub(r"[^A-Za-z0-9._:-]", "_", event_id)[:240]


class AuditIdentityConflict(ValueError):
    """Raised when a log path belongs to a different review thread."""


class ArtifactConflict(ValueError):
    """Raised when an existing artifact differs from the reviewed bytes."""


def _is_unfinished(existing: bytes, content: bytes) -> bool:
    """Whether an older version created the file, but ended before writing to it.

    Any other difference may be the content of another request: keep that.
    """

    return bool(content) and not existing


def _create_whole(path: Path, content: bytes) -> bool:
    """Create ``path`` with all of ``content``, and return whether it did.

    The process may end at any point, so the content is first written under
    another name. An empty file is what older versions left behind in that case,
    and is replaced. Of several callers, only one creates the file.
    """

    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(content)
        while True:
            try:
                os.link(temporary, path)
                return True
            except FileExistsError:
                pass
            except OSError:  # A file system without hard links.
                try:
                    path.open("xb").close()
                except FileExistsError:
                    pass
            try:
                replaced = _replace_unfinished(path, temporary, content)
            except FileNotFoundError:  # Another caller removed it meanwhile.
                continue
            if replaced is not None:
                return replaced
    finally:
        temporary.unlink(missing_ok=True)


def _replace_unfinished(path: Path, temporary: Path, content: bytes) -> bool | None:
    """Replace ``path`` if it is unfinished, and return whether it was.

    Return None if another caller replaced it while this one waited.
    """

    with path.open("rb") as existing:
        file_lock.acquire_if_possible(existing.fileno(), path)
        if not os.path.samestat(os.fstat(existing.fileno()), path.stat()):
            return None
        if not _is_unfinished(existing.read(), content):
            return False
        if file_lock.available():
            os.replace(temporary, path)
            return True
    os.replace(temporary, path)  # Windows replaces only files that are closed.
    return True


def _log_header(thread_id: str | None) -> str:
    if thread_id is None:
        return _LOG_HEADER
    safe_thread_id = _validate_component(
        thread_id,
        _EVENT_ID_PATTERN,
        "thread ID",
    )
    return f'{_LOG_HEADER}<!-- review thread_id="{safe_thread_id}" -->\n'


def _numbered(items: tuple[str, ...], empty: str) -> str:
    if not items:
        return empty
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, start=1))


def _render_request(request: ReviewRequestBase) -> str:
    return (
        "## Review Request — Round 1\n"
        f"**Task:** {request.task_id} — {request.title}\n"
        "**Protocol:** review-protocol.md v1.3 — respond using the Review Response format.\n"
        "\n"
        "### Proposed Solution\n"
        f"{request.proposed_solution}\n"
        "\n"
        f"### {request.payload_heading()}\n"
        f"{request.payload_text()}\n"
        "\n"
        "### Known Concerns\n"
        f"{_numbered(request.known_concerns, 'None.')}\n"
        "\n"
        "### Specific Questions for Reviewer\n"
        f"{_numbered(request.questions, 'General review requested.')}\n"
    )


def _render_concerns(concerns: tuple[Concern, ...]) -> str:
    if not concerns:
        return "None."
    return "\n".join(f"{concern.id}. {concern.text}" for concern in concerns)


def _render_response(response: ReviewResponse) -> str:
    prior_lines = [
        *(
            f"Re {prior.concern_id}: {prior.response}"
            for prior in response.prior_concern_responses
        ),
        *(
            f"Re {prior.point_id}: {prior.response}"
            for prior in response.prior_point_responses
        ),
        *(f"{concern_id}: resolved" for concern_id in response.resolved_concern_ids),
    ]
    prior_section = ""
    if response.round > 1:
        prior_text = "\n".join(prior_lines) if prior_lines else "None."
        prior_section = f"\n### Responses to Prior Points\n{prior_text}\n"
    return (
        f"## Review Response — Round {response.round}\n"
        f"**Position:** {response.position.value}\n"
        "\n"
        "### Blocking Concerns\n"
        f"{_render_concerns(response.blocking_concerns)}\n"
        "\n"
        "### Non-Blocking Suggestions\n"
        f"{_render_concerns(response.suggestions)}\n"
        f"{prior_section}"
        "\n"
        f"**Verdict:** {response.verdict.value}\n"
    )


def _render_rebuttal(rebuttal: RebuttalBase) -> str:
    blocking_responses = "\n".join(
        f"Re {response.concern_id}: {response.disposition.value} — {response.reason}"
        for response in rebuttal.blocking_responses
    )
    new_points = (
        "\n".join(f"{point.id}. {point.text}" for point in rebuttal.new_points)
        if rebuttal.new_points
        else "None."
    )
    return (
        f"## Rebuttal — Round {rebuttal.round}\n"
        f"**Position:** {rebuttal.position.value}\n"
        "\n"
        "### Responses to Blocking Concerns\n"
        f"{blocking_responses}\n"
        "\n"
        f"### {rebuttal.revised_heading()}\n"
        f"{rebuttal.revised_text()}\n"
        "\n"
        "### New Points\n"
        f"{new_points}\n"
        "\n"
        f"**Requesting:** {rebuttal.requesting.value}\n"
    )


def _render_closure(response: ClosureResponse) -> str:
    findings = "\n".join(
        f"{finding.concern_id}: {'resolved' if finding.resolved else 'still open'}"
        f" — {finding.reason}"
        for finding in response.findings
    )
    return (
        "## Closure Response\n"
        "### Findings on Open Concerns\n"
        f"{findings}\n"
        "\n"
        f"**Verdict:** {response.verdict.value}\n"
    )


def _render_escalation(summary: EscalationSummary) -> str:
    concerns = "; ".join(
        f"{concern.concern_id}: {concern.status}"
        for concern in summary.unresolved_blocking_concerns
    )
    return (
        "## Escalation Summary\n"
        f"**Unresolved blocking concerns:** {concerns}\n"
        f"**Worker's final position:** {summary.worker_position}\n"
        f"**Reviewer's final position:** {summary.reviewer_position}\n"
        f"**Decision needed from operator:** {summary.decision_needed}\n"
    )


def _render_human_decision(decision: HumanDecision) -> str:
    outcome = {
        DecisionOutcome.SIDED_WITH_REVIEWER: "sided with the reviewer",
        DecisionOutcome.SIDED_WITH_WORKER: "sided with the worker",
        DecisionOutcome.OTHER: "other",
    }[decision.outcome]
    return (
        "## Human Decision\n"
        f"**Outcome:** {outcome}\n"
        f"**Decision:** {decision.decision}\n"
    )


@dataclass(frozen=True)
class ArtifactEvidence:
    """Relative artifact location and digest recorded in the audit log."""

    relative_path: str
    sha256: str


@dataclass(frozen=True)
class AuditLog:
    """Paths and append operations for one review conversation."""

    workspace_root: Path
    thread_id: str | None
    task_id: str
    slug: str
    key: str
    log_path: Path
    artifacts_dir: Path

    @classmethod
    def create(
        cls,
        workspace_root: Path,
        task_id: str,
        slug: str,
        *,
        thread_id: str | None = None,
    ) -> "AuditLog":
        """Create a new review log and its private artifact directory.

        Distinct task/slug pairs that produce the same protocol filename
        intentionally collide rather than overwrite an existing review.
        """

        safe_task_id = _validate_component(task_id, _TASK_ID_PATTERN, "task ID")
        safe_slug = _validate_component(slug, _SLUG_PATTERN, "slug")
        if len(safe_slug) > 80:
            raise ValueError("slug must be at most 80 characters")

        key = f"{safe_task_id}-{safe_slug}"
        audit_root = workspace_root / "rubber_ducky"
        artifacts_dir = audit_root / key / "artifacts"
        log_path = audit_root / f"{key}.md"

        header = _log_header(thread_id).encode("utf-8")
        if log_path.exists() and not _is_unfinished(log_path.read_bytes(), header):
            raise FileExistsError(f"review audit {key!r} already exists")
        # The log comes last: once it exists, the review can be opened.
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        if not _create_whole(log_path, header):
            raise FileExistsError(f"review audit {key!r} already exists")
        return cls(
            workspace_root=workspace_root,
            thread_id=thread_id,
            task_id=safe_task_id,
            slug=safe_slug,
            key=key,
            log_path=log_path,
            artifacts_dir=artifacts_dir,
        )

    @classmethod
    def open(
        cls,
        workspace_root: Path,
        task_id: str,
        slug: str,
        *,
        thread_id: str | None = None,
    ) -> "AuditLog":
        """Open an existing review after validating its paths and header."""

        safe_task_id = _validate_component(task_id, _TASK_ID_PATTERN, "task ID")
        safe_slug = _validate_component(slug, _SLUG_PATTERN, "slug")
        if len(safe_slug) > 80:
            raise ValueError("slug must be at most 80 characters")

        key = f"{safe_task_id}-{safe_slug}"
        audit_root = workspace_root / "rubber_ducky"
        log_path = audit_root / f"{key}.md"
        artifacts_dir = audit_root / key / "artifacts"
        incomplete = FileNotFoundError(f"review audit {key!r} is incomplete")
        if not log_path.is_file() or log_path.is_symlink():
            raise incomplete
        # A crash may have cut a message short within a character.
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        header = _log_header(thread_id)
        if _is_unfinished(log_text.encode("utf-8"), header.encode("utf-8")):
            raise incomplete
        if not log_text.startswith(_LOG_HEADER):
            raise ValueError(f"review audit {key!r} has an invalid header")
        if thread_id is not None and not log_text.startswith(_log_header(thread_id)):
            raise AuditIdentityConflict(
                f"review audit {key!r} belongs to a different thread"
            )
        if log_text == header and not artifacts_dir.exists(follow_symlinks=False):
            # An older version ended between creating the log and this folder.
            artifacts_dir.mkdir(parents=True, exist_ok=True)
        if not artifacts_dir.is_dir() or artifacts_dir.is_symlink():
            raise incomplete
        return cls(
            workspace_root=workspace_root,
            thread_id=thread_id,
            task_id=safe_task_id,
            slug=safe_slug,
            key=key,
            log_path=log_path,
            artifacts_dir=artifacts_dir,
        )

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Keep other processes from adding the same message meanwhile."""

        with self.log_path.open("rb") as log_file:
            file_lock.acquire_if_possible(log_file.fileno(), self.log_path)
            yield

    def append(
        self,
        event: AuditEvent,
        *,
        event_id: str | None = None,
        audit_metadata: Mapping[str, str] | None = None,
    ) -> ArtifactEvidence | None:
        """Append one protocol message and return its artifact evidence."""

        if isinstance(event, RebuttalBase):
            artifact_name = (
                f"round-{event.round}-rebuttal.{event.revised_artifact_suffix()}"
            )
            artifact_text = event.revised_text()
            if event.is_unchanged():
                return self.append_prepared(
                    event,
                    event_id=event_id,
                    audit_metadata=audit_metadata,
                )
        elif isinstance(event, ReviewRequestBase):
            if event.task_id != self.task_id:
                raise ValueError(
                    f"request task {event.task_id!r} does not match audit task "
                    f"{self.task_id!r}"
                )
            artifact_name = f"round-1-review-request.{event.artifact_suffix()}"
            artifact_text = event.payload_text()
        else:
            return self.append_prepared(
                event,
                event_id=event_id,
                audit_metadata=audit_metadata,
            )

        artifact_bytes = artifact_text.encode("utf-8", errors="strict")
        evidence, artifact_created = self._store_artifact(artifact_name, artifact_bytes)
        try:
            return self.append_prepared(
                event,
                event_id=event_id,
                evidence=evidence,
                audit_metadata=audit_metadata,
            )
        except Exception:
            if artifact_created:
                (self.log_path.parent / evidence.relative_path).unlink(missing_ok=True)
            raise

    def store_artifact(self, name: str, content: bytes) -> ArtifactEvidence:
        """Store exact artifact bytes without appending an audit message."""

        evidence, _created = self._store_artifact(name, content)
        return evidence

    def _store_artifact(
        self,
        name: str,
        content: bytes,
    ) -> tuple[ArtifactEvidence, bool]:
        safe_name = _validate_component(name, _ARTIFACT_NAME_PATTERN, "artifact name")
        artifact_path = self.artifacts_dir / safe_name
        artifact_created = _create_whole(artifact_path, content)
        if not artifact_created and artifact_path.read_bytes() != content:
            raise ArtifactConflict(
                f"artifact {artifact_path.name!r} already exists with different bytes"
            )
        return (
            ArtifactEvidence(
                relative_path=artifact_path.relative_to(
                    self.log_path.parent
                ).as_posix(),
                sha256=sha256(content).hexdigest(),
            ),
            artifact_created,
        )

    def append_prepared(
        self,
        event: AuditEvent,
        *,
        event_id: str | None = None,
        evidence: ArtifactEvidence | None = None,
        audit_metadata: Mapping[str, str] | None = None,
    ) -> ArtifactEvidence | None:
        """Append a protocol message for an artifact stored by the caller."""

        safe_event_id = (
            _validate_component(event_id, _EVENT_ID_PATTERN, "event ID")
            if event_id is not None
            else None
        )
        if isinstance(event, ReviewRequestBase):
            if event.task_id != self.task_id:
                raise ValueError(
                    f"request task {event.task_id!r} does not match audit task "
                    f"{self.task_id!r}"
                )
            rendered_event = _render_request(event)
        elif isinstance(event, ReviewResponse):
            rendered_event = _render_response(event)
        elif isinstance(event, RebuttalBase):
            rendered_event = _render_rebuttal(event)
        elif isinstance(event, ClosureResponse):
            rendered_event = _render_closure(event)
        elif isinstance(event, EscalationSummary):
            rendered_event = _render_escalation(event)
        elif isinstance(event, HumanDecision):
            rendered_event = _render_human_decision(event)
        else:
            raise TypeError(f"unsupported audit event: {type(event).__name__}")
        metadata = self._metadata(safe_event_id, evidence, audit_metadata)
        self._append_text(f"\n{metadata}{rendered_event}")
        return evidence

    @staticmethod
    def _metadata(
        event_id: str | None,
        evidence: ArtifactEvidence | None = None,
        audit_metadata: Mapping[str, str] | None = None,
    ) -> str:
        attributes: list[str] = []
        if event_id is not None:
            attributes.append(f'event id="{event_id}"')
        if evidence is not None:
            attributes.extend(
                (
                    f'artifact path="{evidence.relative_path}"',
                    f'sha256="{evidence.sha256}"',
                )
            )
        for key, value in sorted((audit_metadata or {}).items()):
            safe_key = _validate_component(
                key,
                _METADATA_KEY_PATTERN,
                "audit metadata key",
            )
            safe_value = escape(value, quote=True).replace("--", "&#45;&#45;")
            attributes.append(f'{safe_key}="{safe_value}"')
        return f"<!-- {' '.join(attributes)} -->\n" if attributes else ""

    def _append_text(self, text: str) -> None:
        descriptor = os.open(self.log_path, os.O_WRONLY | os.O_APPEND)
        with os.fdopen(
            descriptor,
            "w",
            newline="",
            encoding="utf-8",
            errors="strict",
        ) as log_file:
            log_file.write(text)

    def verify_artifact(self, evidence: ArtifactEvidence) -> bool:
        """Return whether an artifact still matches its recorded digest."""

        artifact_path = (self.log_path.parent / evidence.relative_path).resolve()
        artifact_root = self.artifacts_dir.resolve()
        if not artifact_path.is_relative_to(artifact_root):
            raise ValueError("artifact path is outside this review")
        try:
            artifact_bytes = artifact_path.read_bytes()
        except FileNotFoundError:
            return False
        actual_digest = sha256(artifact_bytes).hexdigest()
        return compare_digest(actual_digest, evidence.sha256)
