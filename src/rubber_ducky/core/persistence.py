"""Durable SQLite event storage and LangGraph checkpointer factories."""

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from rubber_ducky.core.checkpointing import review_checkpoint_serializer
from rubber_ducky.core.usage import USAGE_METADATA_KEYS, ReviewUsage
from rubber_ducky_protocol.lifecycle import (
    ReviewEvent,
    ReviewState,
    apply_event,
    replay_review,
    start_review,
)
from rubber_ducky_protocol.models import (
    ClosureResponse,
    EscalationSummary,
    HumanDecision,
    RebuttalBase,
    ReviewRequestBase,
    ReviewResponse,
)

_ALLOWED_EVENT_METADATA = {
    "provider",
    "model",
    "validation_attempts",
    "validation_errors",
    "withdrawn_concerns",
} | USAGE_METADATA_KEYS


def _without_usage(metadata: Mapping[str, str]) -> dict[str, str]:
    return {
        key: value
        for key, value in metadata.items()
        if key not in USAGE_METADATA_KEYS
    }


class ReviewNotFound(KeyError):
    """Raised when a durable review identifier does not exist."""


class PersistenceConflict(ValueError):
    """Raised when an idempotency key is reused for different data."""


@dataclass(frozen=True)
class StoredEvent:
    event_id: str
    event: ReviewEvent
    metadata: dict[str, str]
    created_at: datetime | None  # None before 0.8.0


@dataclass(frozen=True)
class StoredReview:
    request: ReviewRequestBase
    audit_slug: str | None
    events: tuple[StoredEvent, ...]
    created_at: datetime | None  # None before 0.8.0


@dataclass(frozen=True)
class EventAppendResult:
    state: ReviewState
    appended: bool


@contextmanager
def sqlite_review_checkpointer(
    database_path: Path,
    additional_types: Iterable[type] = (),
) -> Iterator[SqliteSaver]:
    """Open a SQLite LangGraph saver using the shared strict serializer.

    ``additional_types`` extends the trusted deserialization allowlist with a
    domain's concrete payload and state types.
    """

    connection = sqlite3.connect(database_path, check_same_thread=False)
    try:
        _switch_to_wal(connection)
        yield SqliteSaver(
            connection,
            serde=review_checkpoint_serializer(additional_types),
        )
    finally:
        connection.close()


_WAL_SWITCH_TIMEOUT_SECONDS = 5.0


def _switch_to_wal(connection: sqlite3.Connection) -> None:
    """Put the database in WAL mode, waiting out concurrent writers.

    ``SqliteSaver.setup`` switches a database to WAL the first time a saver
    uses it. SQLite fails that switch at once with "database is locked",
    without consulting the busy timeout, while another connection holds a
    write lock, so the first checkpoint of a fresh review database could fail
    whenever a concurrent caller was writing review events. Switching here,
    retrying until the writer commits, leaves the saver's own switch a no-op.
    """

    deadline = time.monotonic() + _WAL_SWITCH_TIMEOUT_SECONDS
    delay = 0.001
    while True:
        try:
            connection.execute("PRAGMA journal_mode=WAL").fetchone()
            return
        except sqlite3.OperationalError as error:
            if (
                error.sqlite_errorcode != sqlite3.SQLITE_BUSY
                or time.monotonic() >= deadline
            ):
                raise
        time.sleep(delay)
        delay = min(delay * 2, 0.05)


_ADDED_COLUMNS = (
    ("review_events", "metadata_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("review_events", "created_at", "TEXT"),
    ("reviews", "created_at", "TEXT"),
)


def _missing_columns(connection: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return [
        (table, column, definition)
        for table, column, definition in _ADDED_COLUMNS
        if column
        not in {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    ]


def _add_missing_columns(connection: sqlite3.Connection) -> None:
    """Upgrade a journal written by an older version.

    Older versions can go on using it: they name the columns they write, and
    leave the times they don't know about empty.
    """

    if not _missing_columns(connection):
        return
    # Look again under the write lock: another process may be doing the same.
    connection.execute("BEGIN IMMEDIATE")
    for table, column, definition in _missing_columns(connection):
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


@dataclass(frozen=True)
class SqliteReviewStore:
    """Structured event source for canonical review-state replay.

    ``request_model`` and ``rebuttal_model`` bind the domain-specific request
    and rebuttal types used for (de)serialization; the reviewer's messages and
    the escalation summary are shared across all domains.
    """

    database_path: Path
    request_model: type[ReviewRequestBase] = ReviewRequestBase
    rebuttal_model: type[RebuttalBase] = RebuttalBase
    state_model: type[ReviewState] = ReviewState

    def _event_models(self) -> dict[str, type]:
        return {
            "review_response": ReviewResponse,
            "rebuttal": self.rebuttal_model,
            "closure_response": ClosureResponse,
            "escalation_summary": EscalationSummary,
            "human_decision": HumanDecision,
        }

    def __post_init__(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS reviews (
                    thread_id TEXT PRIMARY KEY,
                    request_json TEXT NOT NULL,
                    audit_slug TEXT,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS review_events (
                    thread_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    event_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT,
                    PRIMARY KEY (thread_id, sequence),
                    UNIQUE (thread_id, event_id),
                    FOREIGN KEY (thread_id) REFERENCES reviews(thread_id)
                );

                CREATE TABLE IF NOT EXISTS audited_events (
                    thread_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    PRIMARY KEY (thread_id, event_id),
                    FOREIGN KEY (thread_id) REFERENCES reviews(thread_id)
                );

                CREATE TABLE IF NOT EXISTS failed_generations (
                    id INTEGER PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    failed_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    error_type TEXT NOT NULL,
                    usage_json TEXT NOT NULL,
                    FOREIGN KEY (thread_id) REFERENCES reviews(thread_id)
                );
                """
            )
            _add_missing_columns(connection)

    def create_review(
        self,
        thread_id: str,
        request: ReviewRequestBase,
        audit_slug: str,
    ) -> ReviewState:
        """Persist a new review request and return its initial state."""

        self._validate_identifier(thread_id, "thread ID")
        with self._connect() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO reviews(
                        thread_id, request_json, audit_slug, created_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (thread_id, request.model_dump_json(), audit_slug, _now()),
                )
            except sqlite3.IntegrityError as error:
                existing = connection.execute(
                    """
                    SELECT request_json, audit_slug
                    FROM reviews
                    WHERE thread_id = ?
                    """,
                    (thread_id,),
                ).fetchone()
                if (
                    existing is not None
                    and self.request_model.model_validate_json(existing[0]) == request
                    and existing[1] == audit_slug
                ):
                    return self._load_review(connection, thread_id)
                raise PersistenceConflict(
                    f"review {thread_id!r} already exists"
                ) from error
        return start_review(request, state_cls=self.state_model)

    def load_review(self, thread_id: str) -> ReviewState:
        """Replay persisted events into canonical review state."""

        self._validate_identifier(thread_id, "thread ID")
        with self._connect() as connection:
            return self._load_review(connection, thread_id)

    def append_event(
        self,
        thread_id: str,
        event_id: str,
        event: ReviewEvent,
        metadata: Mapping[str, str] | None = None,
    ) -> ReviewState:
        """Validate and durably append one idempotent protocol event."""

        return self.append_event_once(
            thread_id,
            event_id,
            event,
            metadata=metadata,
        ).state

    def append_event_once(
        self,
        thread_id: str,
        event_id: str,
        event: ReviewEvent,
        metadata: Mapping[str, str] | None = None,
    ) -> EventAppendResult:
        """Append an event and report whether this call inserted it.

        Token counts don't make a repeated event different: two concurrent
        calls can produce the same review at different cost. The first
        writer's counts are kept.
        """

        self._validate_identifier(thread_id, "thread ID")
        self._validate_identifier(event_id, "event ID")
        event_type, payload_json = self._serialize_event(event)
        metadata_values = self._validate_metadata(dict(metadata or {}))
        metadata_json = json.dumps(metadata_values, sort_keys=True)

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            state = self._load_review(connection, thread_id)
            existing = connection.execute(
                """
                SELECT event_type, payload_json, metadata_json
                FROM review_events
                WHERE thread_id = ? AND event_id = ?
                """,
                (thread_id, event_id),
            ).fetchone()
            if existing is not None:
                if existing[:2] == (event_type, payload_json) and (
                    _without_usage(json.loads(existing[2]))
                    == _without_usage(metadata_values)
                ):
                    return EventAppendResult(state=state, appended=False)
                raise PersistenceConflict(
                    f"event ID {event_id!r} was reused with different data"
                )

            next_state = apply_event(state, event)
            sequence = connection.execute(
                """
                SELECT COALESCE(MAX(sequence), 0) + 1
                FROM review_events
                WHERE thread_id = ?
                """,
                (thread_id,),
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO review_events(
                    thread_id, sequence, event_id, event_type, payload_json
                    , metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    sequence,
                    event_id,
                    event_type,
                    payload_json,
                    metadata_json,
                    _now(),
                ),
            )
            return EventAppendResult(state=next_state, appended=True)

    def load_history(self, thread_id: str) -> StoredReview:
        """Load validated request metadata and ordered protocol events."""

        self._validate_identifier(thread_id, "thread ID")
        with self._connect() as connection:
            return self._load_history(connection, thread_id)

    def has_event_id(self, thread_id: str, event_id: str) -> bool:
        """Check the initial request and journal, independent of audit progress."""

        with self._connect() as connection:
            if event_id == "request":
                row = connection.execute(
                    "SELECT 1 FROM reviews WHERE thread_id = ?", (thread_id,)
                )
            else:
                row = connection.execute(
                    "SELECT 1 FROM review_events WHERE thread_id = ? AND event_id = ?",
                    (thread_id, event_id),
                )
            return row.fetchone() is not None

    def is_event_audited(self, thread_id: str, event_id: str) -> bool:
        """Return whether the audit projection committed an event."""

        self._validate_identifier(thread_id, "thread ID")
        self._validate_identifier(event_id, "event ID")
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM audited_events
                WHERE thread_id = ? AND event_id = ?
                """,
                (thread_id, event_id),
            ).fetchone()
        return row is not None

    def audited_event_ids(self, thread_id: str) -> frozenset[str]:
        """Return what the audit log already holds; "request" is the request."""

        self._validate_identifier(thread_id, "thread ID")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_id FROM audited_events WHERE thread_id = ?",
                (thread_id,),
            ).fetchall()
        return frozenset(row[0] for row in rows)

    def mark_event_audited(self, thread_id: str, event_id: str) -> None:
        """Idempotently record a completed audit-log projection."""

        self._validate_identifier(thread_id, "thread ID")
        self._validate_identifier(event_id, "event ID")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO audited_events(thread_id, event_id)
                VALUES (?, ?)
                """,
                (thread_id, event_id),
            )

    def record_failed_generation(
        self,
        thread_id: str,
        event_id: str,
        *,
        provider: str,
        model: str,
        error_type: str,
        usage: ReviewUsage,
    ) -> None:
        """Keep the token counts of a generation that produced no event.

        They have their own table because versions before 0.5.0 refuse a
        review whose events hold metadata they don't know.
        """

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO failed_generations(
                    thread_id, event_id, failed_at, provider, model,
                    error_type, usage_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    event_id,
                    datetime.now(UTC).isoformat(),
                    provider,
                    model,
                    error_type,
                    usage.model_dump_json(),
                ),
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path)
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _load_review(
        self,
        connection: sqlite3.Connection,
        thread_id: str,
    ) -> ReviewState:
        history = self._load_history(connection, thread_id)
        return replay_review(
            history.request,
            tuple(stored.event for stored in history.events),
            state_cls=self.state_model,
        )

    def _load_history(
        self,
        connection: sqlite3.Connection,
        thread_id: str,
    ) -> StoredReview:
        request_row = connection.execute(
            """
            SELECT request_json, audit_slug, created_at
            FROM reviews
            WHERE thread_id = ?
            """,
            (thread_id,),
        ).fetchone()
        if request_row is None:
            raise ReviewNotFound(thread_id)
        event_rows = connection.execute(
            """
            SELECT event_id, event_type, payload_json, metadata_json, created_at
            FROM review_events
            WHERE thread_id = ?
            ORDER BY sequence
            """,
            (thread_id,),
        ).fetchall()
        stored_events = tuple(
            StoredEvent(
                event_id=event_id,
                event=self._deserialize_event(event_type, payload_json),
                metadata=self._validate_metadata(json.loads(metadata_json)),
                created_at=_time(created_at),
            )
            for (
                event_id,
                event_type,
                payload_json,
                metadata_json,
                created_at,
            ) in event_rows
        )
        request = self.request_model.model_validate_json(request_row[0])
        return StoredReview(
            request=request,
            audit_slug=request_row[1],
            events=stored_events,
            created_at=_time(request_row[2]),
        )

    @staticmethod
    def _serialize_event(event: ReviewEvent) -> tuple[str, str]:
        if isinstance(event, ReviewResponse):
            event_type = "review_response"
        elif isinstance(event, RebuttalBase):
            event_type = "rebuttal"
        elif isinstance(event, ClosureResponse):
            event_type = "closure_response"
        elif isinstance(event, EscalationSummary):
            event_type = "escalation_summary"
        elif isinstance(event, HumanDecision):
            event_type = "human_decision"
        else:
            raise TypeError(f"unsupported event type: {type(event).__name__}")
        return event_type, event.model_dump_json()

    def _deserialize_event(self, event_type: str, payload_json: str) -> ReviewEvent:
        model = self._event_models().get(event_type)
        if model is None:
            raise ValueError(f"unknown persisted event type: {event_type!r}")
        return model.model_validate_json(payload_json)

    @staticmethod
    def _validate_metadata(value: object) -> dict[str, str]:
        if not isinstance(value, dict) or not all(
            isinstance(key, str) and isinstance(item, str)
            for key, item in value.items()
        ):
            raise ValueError("event metadata must be a string object")
        unknown_metadata = set(value) - _ALLOWED_EVENT_METADATA
        if unknown_metadata:
            raise ValueError(f"unsupported event metadata: {sorted(unknown_metadata)}")
        if any(not item for item in value.values()):
            raise ValueError("event metadata values cannot be empty")
        return value

    @staticmethod
    def _validate_identifier(value: str, name: str) -> None:
        if not value or len(value) > 255:
            raise ValueError(f"{name} must contain 1-255 characters")
