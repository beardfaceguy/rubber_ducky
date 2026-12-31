"""The tokens of a review that failed are kept."""

import json
import sqlite3

import pytest
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from rubber_ducky.core.audit import ArtifactConflict, AuditLog
from rubber_ducky.core.persistence import PersistenceConflict, SqliteReviewStore
from rubber_ducky.core.usage import UsageRecorder
from tests.core.usage_support import (  # noqa: F401 - fixtures are used by name.
    FULL_CALL,
    FULL_USAGE,
    local_review,
    provider_key,
    run_review,
    service,
    usage,
)
from tests.provider_server import APPROVAL, INVALID, anthropic_reply, error_reply


class RunnableModel:
    """Gives the same answer to every call, or raises it."""

    def __init__(self, answer) -> None:
        self.answer = answer

    def with_structured_output(self, _schema):
        def answer(_messages):
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer

        return RunnableLambda(answer)


def failures(service):
    with sqlite3.connect(service.database_path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT * FROM failed_generations").fetchall()
    return [{**dict(row), "usage": json.loads(row["usage_json"])} for row in rows]


def test_a_refused_answer_keeps_its_tokens(service, capsys) -> None:
    run_review(
        service,
        capsys,
        anthropic_reply(FULL_USAGE, INVALID),
        anthropic_reply(FULL_USAGE, INVALID),
    )

    (row,) = failures(service)
    assert (row["thread_id"], row["event_id"]) == ("thread", "review-1")
    assert (row["provider"], row["model"]) == ("anthropic", "offline-model")
    assert row["error_type"] == "ValidationError"
    assert row["failed_at"].endswith("+00:00")
    assert row["usage"] == usage(2, 20, 10, 200, 14, calls=[FULL_CALL, FULL_CALL])


def test_a_failed_request_is_kept_with_unknown_tokens(service, capsys) -> None:
    run_review(service, capsys, error_reply)

    (row,) = failures(service)
    assert row["usage"] == usage(1, None, None, None, None)


def test_nothing_is_kept_when_no_model_was_called(
    service, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("LLM_PROVIDER_KEY")

    run_review(service, capsys)

    assert failures(service) == []


def test_a_later_success_keeps_the_earlier_failure(service, capsys) -> None:
    run_review(service, capsys, error_reply)

    code, _ = run_review(service, capsys, anthropic_reply(FULL_USAGE))

    assert code == 0
    assert len(failures(service)) == 1


def test_an_interrupted_call_is_kept(service) -> None:
    with pytest.raises(KeyboardInterrupt):
        local_review(service, RunnableModel(KeyboardInterrupt()), UsageRecorder())

    (row,) = failures(service)
    assert row["error_type"] == "KeyboardInterrupt"


def test_an_error_after_the_review_was_stored_is_not_counted_twice(
    service, monkeypatch
) -> None:
    def conflict(*_args, **_kwargs):
        raise ArtifactConflict("changed")

    monkeypatch.setattr(AuditLog, "append", conflict)

    with pytest.raises(PersistenceConflict):
        local_review(service, RunnableModel(APPROVAL), UsageRecorder())

    # The stored event already holds these tokens.
    assert failures(service) == []


def test_a_failure_that_cannot_be_stored_does_not_hide_the_real_error(
    service, monkeypatch
) -> None:
    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(SqliteReviewStore, "record_failed_generation", full)

    with pytest.raises(ValidationError) as caught:
        local_review(service, RunnableModel(INVALID), UsageRecorder())

    assert any("disk is full" in note for note in caught.value.__notes__)
