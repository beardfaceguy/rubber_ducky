"""The results folder of one test run: settings, reviews, judgements, rulings."""

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from rubber_ducky.core.usage import ReviewUsage
from rubber_ducky.measure.tokens import add_usages
from rubber_ducky_protocol.models import ReviewResponse

_SETTINGS_FILE = "run.json"
_IGNORE_FILE = ".gitignore"
_NO_KNOWN_BUG = "the case has no known bug"


class ResultsError(ValueError):
    """Raised when a results folder can't be used as asked."""


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunCase(_Settings):
    """What the numbers need from a case, without its diff."""

    id: str
    group: str
    bugs: dict[str, str]


class ModelChoice(_Settings):
    provider: str
    model: str
    options: dict[str, JsonValue]


class RunSettings(_Settings):
    rubber_ducky_version: str
    case_set_name: str
    case_set_version: int
    case_set_digest: str
    repeat: int
    reviewer: ModelChoice
    matcher: ModelChoice
    matcher_prompt_sha256: str
    cases: tuple[RunCase, ...]


@dataclass(frozen=True)
class ReviewRecord:
    """One finished review, or a failed one with its error."""

    case_id: str
    repeat: int
    error_type: str | None
    error: str | None
    usage: ReviewUsage


@dataclass(frozen=True)
class Judgement:
    """What one concern describes, by the matcher and perhaps by a person."""

    id: int
    case_id: str
    repeat: int
    concern_id: str
    kind: Literal["blocking", "suggestion"]
    text: str
    outcome: Literal["unjudged", "bug", "none"]
    bug_id: str | None
    reason: str | None
    usage: ReviewUsage | None
    ruling: Literal["bug", "real", "false_alarm"] | None
    ruling_bug_id: str | None


_SCHEMA = """
    CREATE TABLE IF NOT EXISTS reviews (
        case_id TEXT NOT NULL,
        repeat INTEGER NOT NULL,
        error_type TEXT,
        error TEXT,
        usage_json TEXT NOT NULL,
        PRIMARY KEY (case_id, repeat)
    );

    CREATE TABLE IF NOT EXISTS judgements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        case_id TEXT NOT NULL,
        repeat INTEGER NOT NULL,
        concern_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        outcome TEXT NOT NULL,
        bug_id TEXT,
        reason TEXT,
        usage_json TEXT,
        ruling TEXT,
        ruling_bug_id TEXT,
        UNIQUE (case_id, repeat, concern_id),
        FOREIGN KEY (case_id, repeat) REFERENCES reviews(case_id, repeat)
            ON DELETE CASCADE
    );
"""


class ResultsStore:
    """Reads and writes one results folder.

    Use ``create_or_continue`` or ``open``, which check the folder first.
    """

    def __init__(self, folder: Path, settings: RunSettings) -> None:
        self.folder = folder
        self.settings = settings
        self._cases = {case.id: case for case in settings.cases}
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    @classmethod
    def create_or_continue(cls, folder: Path, settings: RunSettings) -> "ResultsStore":
        """Start a run in an empty folder, or continue one with these settings."""

        if (folder / _SETTINGS_FILE).exists():
            store = cls.open(folder)
            different = [
                name
                for name in RunSettings.model_fields
                if getattr(store.settings, name) != getattr(settings, name)
            ]
            if different:
                raise ResultsError(
                    f"{folder} holds a run with different settings: "
                    f"{', '.join(different)}"
                )
            return store
        # An interrupted start may have left the ignore file.
        if folder.exists() and {path.name for path in folder.iterdir()} - {
            _IGNORE_FILE
        }:
            raise ResultsError(f"{folder} is not empty and holds no run")
        folder.mkdir(parents=True, exist_ok=True)
        # Results hold the reviewed code, which may be private.
        (folder / _IGNORE_FILE).write_text("*\n", encoding="utf-8")
        (folder / _SETTINGS_FILE).write_text(
            settings.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        return cls(folder, settings)

    @classmethod
    def open(cls, folder: Path) -> "ResultsStore":
        path = folder / _SETTINGS_FILE
        if not path.is_file():
            raise ResultsError(f"no test run in {folder}")
        try:
            settings = RunSettings.model_validate_json(path.read_bytes())
        except ValidationError as error:
            raise ResultsError(f"{path} can't be read: {error}") from error
        return cls(folder, settings)

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Keep other runs out of this folder, until done or the process ends."""

        lock = sqlite3.connect(
            self.folder / "run.lock", timeout=0, isolation_level=None
        )
        try:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                raise ResultsError(
                    f"a test run is already running in {self.folder}"
                ) from error
            yield
        finally:
            lock.close()

    def save_review(self, record: ReviewRecord, response: ReviewResponse | None) -> None:
        """Keep a review and one judgement for each of its concerns."""

        concerns = (
            [] if response is None else [*response.blocking_concerns, *response.suggestions]
        )
        # Without a known bug there is nothing to match.
        outcome, reason = (
            ("unjudged", None)
            if self._cases[record.case_id].bugs
            else ("none", _NO_KNOWN_BUG)
        )
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO reviews VALUES (?, ?, ?, ?, ?)",
                (
                    record.case_id,
                    record.repeat,
                    record.error_type,
                    record.error,
                    record.usage.model_dump_json(),
                ),
            )
            connection.executemany(
                """
                INSERT INTO judgements(
                    case_id, repeat, concern_id, kind, text, outcome, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        record.case_id,
                        record.repeat,
                        concern.id,
                        concern.kind.value,
                        concern.text,
                        outcome,
                        reason,
                    )
                    for concern in concerns
                ],
            )

    def discard_reviews(self, keys: Iterable[tuple[str, int]]) -> None:
        """Forget reviews, so that continuing the run does them again."""

        with self._connect() as connection:
            connection.executemany(
                "DELETE FROM reviews WHERE case_id = ? AND repeat = ?", list(keys)
            )

    def save_match(
        self,
        judgement_id: int,
        outcome: str,
        bug_id: str | None,
        reason: str,
        usage: ReviewUsage | None,
    ) -> None:
        """Keep the matcher's answer; its tokens add to those of earlier tries."""

        earlier = self._judgement(judgement_id).usage
        parts = [part for part in (earlier, usage) if part is not None]
        total = add_usages(parts) if parts else None
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE judgements
                SET outcome = ?, bug_id = ?, reason = ?, usage_json = ?
                WHERE id = ?
                """,
                (
                    outcome,
                    bug_id,
                    reason,
                    None if total is None else total.model_dump_json(),
                    judgement_id,
                ),
            )

    def rule(
        self, judgement_id: int, ruling: str, bug_id: str | None = None
    ) -> Judgement:
        """Overrule the matcher, whose own answer is kept."""

        judgement = self._judgement(judgement_id)
        if ruling == "bug" and bug_id not in self._cases[judgement.case_id].bugs:
            raise ResultsError(
                f"case {judgement.case_id!r} has no known bug {bug_id!r}"
            )
        with self._connect() as connection:
            connection.execute(
                "UPDATE judgements SET ruling = ?, ruling_bug_id = ? WHERE id = ?",
                (ruling, bug_id if ruling == "bug" else None, judgement_id),
            )
        return self._judgement(judgement_id)

    def reviews(self) -> list[ReviewRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT case_id, repeat, error_type, error, usage_json
                FROM reviews
                ORDER BY repeat, case_id
                """
            ).fetchall()
        return [
            ReviewRecord(*row[:4], ReviewUsage.model_validate_json(row[4]))
            for row in rows
        ]

    def judgements(self) -> list[Judgement]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM judgements ORDER BY id").fetchall()
        return [
            Judgement(
                *row[:9],
                None if row[9] is None else ReviewUsage.model_validate_json(row[9]),
                *row[10:],
            )
            for row in rows
        ]

    def _judgement(self, judgement_id: int) -> Judgement:
        for judgement in self.judgements():
            if judgement.id == judgement_id:
                return judgement
        raise ResultsError(f"no judgement {judgement_id} in {self.folder}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.folder / "results.sqlite")
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()
