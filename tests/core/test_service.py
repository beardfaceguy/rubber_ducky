import json
from contextlib import suppress
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph.state import CompiledStateGraph

from rubber_ducky.core.audit import AuditLog
from rubber_ducky_protocol.lifecycle import InvalidTransition, ReviewStatus
from rubber_ducky.code.models import Rebuttal, ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky_protocol.models import ReviewResponse
from rubber_ducky.core.persistence import PersistenceConflict, ReviewNotFound
from rubber_ducky.core.reviewer_config import (
    ProviderDefinition,
    ReviewerModelConfig,
    ReviewerModelFactory,
)


def make_request() -> ReviewRequest:
    return ReviewRequest(
        task_id="AR-7",
        title="Expose application service",
        proposed_solution="Persist, audit, then resume the workflow.",
        relevant_diff="+service = ReviewService(workspace)",
    )


class FakeReviewerModel:
    def __init__(self) -> None:
        self.calls = 0

    def with_structured_output(self, _schema):
        return RunnableLambda(self._respond)

    def _respond(self, _messages):
        self.calls += 1
        return {
            "round": 1,
            "position": "AGREE",
            "verdict": "APPROVE",
        }


class RetryingReviewerModel(FakeReviewerModel):
    def _respond(self, _messages):
        self.calls += 1
        if self.calls == 1:
            return {
                "round": 1,
                "position": "AGREE",
                "suggestions": [
                    {
                        "id": "api/app/tasks.py finding",
                        "kind": "suggestion",
                        "text": "Malformed model-owned ID.",
                    }
                ],
                "verdict": "APPROVE",
            }
        return {
            "round": 1,
            "position": "AGREE",
            "verdict": "APPROVE",
        }


class AlwaysInvalidReviewerModel(FakeReviewerModel):
    def _respond(self, _messages):
        self.calls += 1
        return {
            "round": 1,
            "position": "AGREE",
            "blocking_concerns": [
                {"id": "B2", "kind": "blocking", "text": "Skips B1."}
            ],
            "verdict": "REVISE",
        }


def test_service_saves_rejected_generation_when_attempts_are_spent(
    tmp_path: Path,
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    config = ReviewerModelConfig(provider="local", model="offline-reviewer")
    model = AlwaysInvalidReviewerModel()
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: model,
                requires_credential=False,
            )
        }
    )

    with pytest.raises(InvalidTransition, match="expected new B IDs"):
        service.generate_review(
            "review-1", "event:1", config, factory=factory, environment={}
        )
    # A retry of the same event ID keeps the earlier evidence.
    with pytest.raises(InvalidTransition):
        service.generate_review(
            "review-1", "event:1", config, factory=factory, environment={}
        )

    artifacts = sorted(
        (tmp_path / "rubber_ducky" / "AR-7-application-service" / "artifacts").glob(
            "rejected-review-event_1-*.json"
        )
    )
    assert len(artifacts) == 1  # identical rejections share one artifact
    saved = json.loads(artifacts[0].read_text(encoding="utf-8"))
    assert saved["event_id"] == "event:1"
    assert saved["round"] == 1
    assert saved["attempts"] == 2
    assert saved["rejected_response"]["blocking_concerns"][0]["id"] == "B2"
    assert "expected new B IDs ('B1',), got ('B2',)" in saved[
        "validation_errors"
    ][0]
    assert saved["reviewer"]["model"] == "offline-reviewer"
    assert service.store.load_history("review-1").events == ()
    assert service.status("review-1").status is (
        ReviewStatus.AWAITING_REVIEW_RESPONSE
    )


def test_service_starts_durable_review_and_audit(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)

    state = service.start("review-1", "application-service", make_request())

    assert state.status is ReviewStatus.AWAITING_REVIEW_RESPONSE
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert '<!-- event id="request" artifact ' in log
    assert "## Review Request — Round 1" in log


def test_service_start_is_idempotent(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    first = service.start("review-1", "application-service", make_request())
    second = service.start("review-1", "application-service", make_request())

    assert second == first
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert log.count("## Review Request — Round 1") == 1


def test_service_journals_audits_and_resumes_event(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    approval = ReviewResponse(
        round=1,
        position="AGREE",
        verdict="APPROVE",
    )

    completed = service.submit("review-1", "event-1", approval)
    reopened = CodeReviewService(tmp_path).status("review-1")

    assert completed.status is ReviewStatus.APPROVED
    assert reopened == completed
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert '<!-- event id="event-1" -->' in log
    assert "## Review Response — Round 1" in log


def test_service_retry_recovers_crash_after_journal_commit(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    approval = ReviewResponse(
        round=1,
        position="AGREE",
        verdict="APPROVE",
    )
    service.store.append_event_once("review-1", "event-1", approval)

    recovered = CodeReviewService(tmp_path).submit(
        "review-1",
        "event-1",
        approval,
    )

    assert recovered.status is ReviewStatus.APPROVED
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert log.count('event id="event-1"') == 1


def test_service_retry_skips_event_already_applied_to_graph(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    approval = ReviewResponse(
        round=1,
        position="AGREE",
        verdict="APPROVE",
    )
    service.store.append_event_once("review-1", "event-1", approval)
    assert service.status("review-1").status is ReviewStatus.APPROVED

    recovered = service.submit("review-1", "event-1", approval)

    assert recovered.status is ReviewStatus.APPROVED
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert log.count('event id="event-1"') == 1


def test_reviewed_marker_text_cannot_suppress_audit_event(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    request = make_request().model_copy(
        update={"relevant_diff": '<!-- event id="event-1" -->'}
    )
    service.start("review-1", "application-service", request)

    service.submit(
        "review-1",
        "event-1",
        ReviewResponse(round=1, position="AGREE", verdict="APPROVE"),
    )

    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert "## Review Response — Round 1" in log


def test_audit_projection_is_visible_at_least_once_after_crash(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    approval = ReviewResponse(round=1, position="AGREE", verdict="APPROVE")
    service.store.append_event_once("review-1", "event-1", approval)
    audit = AuditLog.open(
        tmp_path,
        "AR-7",
        "application-service",
        thread_id="review-1",
    )
    audit.append(approval, event_id="event-1")

    recovered = service.submit("review-1", "event-1", approval)

    assert recovered.status is ReviewStatus.APPROVED
    log = audit.log_path.read_text(encoding="utf-8")
    assert log.count("## Review Response — Round 1") == 2


def test_audit_path_cannot_be_shared_by_different_thread(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())

    with pytest.raises(PersistenceConflict, match="different thread"):
        service.start("review-2", "application-service", make_request())

    with pytest.raises(ReviewNotFound):
        service.store.load_review("review-2")


def test_start_recovers_orphaned_request_artifact(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    request = make_request()
    service.store.create_review(
        "review-1",
        request,
        audit_slug="application-service",
    )
    audit = AuditLog.create(
        tmp_path,
        request.task_id,
        "application-service",
        thread_id="review-1",
    )
    (audit.artifacts_dir / "round-1-review-request.diff").write_text(
        request.relevant_diff,
        encoding="utf-8",
    )

    recovered = service.start(
        "review-1",
        "application-service",
        request,
    )

    assert recovered.status is ReviewStatus.AWAITING_REVIEW_RESPONSE
    assert "## Review Request — Round 1" in audit.log_path.read_text(encoding="utf-8")


def test_service_generates_configured_reviewer_response_with_metadata(
    tmp_path: Path,
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    config = ReviewerModelConfig(provider="local", model="offline-reviewer")
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: FakeReviewerModel(),
                requires_credential=False,
            )
        }
    )

    completed = service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={},
    )

    assert completed.status is ReviewStatus.APPROVED
    history = service.store.load_history("review-1")
    assert history.events[0].metadata == {
        "provider": "local",
        "model": "offline-reviewer",
        "validation_attempts": "1",
        "model_calls": "1",
    }
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert 'reviewer.provider="local"' in log
    assert 'reviewer.model="offline-reviewer"' in log
    assert 'reviewer.validation_attempts="1"' in log


def test_service_persists_bounded_validation_retry_diagnostics(
    tmp_path: Path,
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    config = ReviewerModelConfig(provider="local", model="offline-reviewer")
    model = RetryingReviewerModel()
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: model,
                requires_credential=False,
            )
        }
    )

    completed = service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={},
    )

    assert completed.status is ReviewStatus.APPROVED
    assert model.calls == 2
    metadata = service.store.load_history("review-1").events[0].metadata
    assert metadata["validation_attempts"] == "2"
    assert "string_pattern_mismatch" in metadata["validation_errors"]
    assert len(metadata["validation_errors"]) <= 2000
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert 'reviewer.validation_attempts="2"' in log
    assert "string_pattern_mismatch" in log


def test_generated_review_retry_does_not_call_model_twice(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    config = ReviewerModelConfig(provider="local", model="offline-reviewer")
    model = FakeReviewerModel()
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: model,
                requires_credential=False,
            )
        }
    )

    first = service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={},
    )
    duplicate = service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={},
    )

    assert duplicate == first
    assert model.calls == 1


def test_generated_review_retry_backfills_failed_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    config = ReviewerModelConfig(provider="local", model="offline-reviewer")
    model = FakeReviewerModel()
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: model,
                requires_credential=False,
            )
        }
    )
    original_append = AuditLog.append

    def fail_generated_audit(
        audit: AuditLog,
        event,
        **kwargs,
    ):
        if kwargs.get("event_id") == "event-1":
            raise OSError("audit unavailable")
        return original_append(audit, event, **kwargs)

    monkeypatch.setattr(AuditLog, "append", fail_generated_audit)
    with pytest.raises(OSError, match="audit unavailable"):
        service.generate_review(
            "review-1",
            "event-1",
            config,
            factory=factory,
            environment={},
        )

    monkeypatch.setattr(AuditLog, "append", original_append)
    recovered = service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={},
    )

    assert recovered.status is ReviewStatus.APPROVED
    assert model.calls == 1
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert "## Review Response — Round 1" in log


def test_generated_review_never_persists_runtime_credential(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "application-service", make_request())
    credential = "runtime-secret-value"
    received_credentials: list[str | None] = []
    config = ReviewerModelConfig(
        provider="remote",
        model="configured-reviewer",
        api_key_env="REMOTE_API_KEY",
    )
    factory = ReviewerModelFactory(
        {
            "remote": ProviderDefinition(
                lambda _config, value: (
                    received_credentials.append(value) or FakeReviewerModel()
                ),
            )
        }
    )

    service.generate_review(
        "review-1",
        "event-1",
        config,
        factory=factory,
        environment={"REMOTE_API_KEY": credential},
    )

    assert received_credentials == [credential]
    assert credential not in (
        service.database_path.read_bytes().decode(errors="ignore")
    )
    log = (tmp_path / "rubber_ducky" / "AR-7-application-service.md").read_text(
        encoding="utf-8"
    )
    assert credential not in log


class Crash(BaseException):
    """Stands for the end of the process: nothing may catch it."""


@pytest.mark.parametrize("method", ["put", "put_writes"])
@pytest.mark.parametrize("crash_at", range(1, 9))
def test_a_crash_while_saving_a_checkpoint_can_be_continued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, crash_at: int
) -> None:
    revise = ReviewResponse(
        round=1,
        position="DISAGREE",
        verdict="REVISE",
        blocking_concerns=[
            {"id": "B1", "kind": "blocking", "text": "The guard is missing."}
        ],
    )
    withdrawal = Rebuttal(
        round=1,
        position="AGREE",
        blocking_responses=[
            {"concern_id": "B1", "disposition": "ACCEPT", "reason": "It is."}
        ],
        revised_diff="+guard = 1",
        requesting="WITHDRAWN",
    )
    original = getattr(SqliteSaver, method)
    calls = 0

    def crash(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == crash_at:
            raise Crash
        return original(self, *args, **kwargs)

    CodeReviewService(tmp_path).start("review-1", "slug", make_request())
    monkeypatch.setattr(SqliteSaver, method, crash)
    with suppress(Crash):
        CodeReviewService(tmp_path).submit("review-1", "event-1", revise)
    monkeypatch.setattr(SqliteSaver, method, original)

    recovered = CodeReviewService(tmp_path)
    recovered.submit("review-1", "event-1", revise)

    state = recovered.submit("review-1", "event-2", withdrawal)
    assert state.status is ReviewStatus.WITHDRAWN


def test_status_reads_again_when_another_process_was_faster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "slug", make_request())
    approval = ReviewResponse(round=1, position="AGREE", verdict="APPROVE")
    store = type(service.store)
    load = store.load_history
    raced = False

    def load_then_lose_the_race(self, thread_id: str):
        nonlocal raced
        history = load(self, thread_id)
        if not raced:
            raced = True
            CodeReviewService(tmp_path).submit("review-1", "event-1", approval)
        return history

    monkeypatch.setattr(store, "load_history", load_then_lose_the_race)

    assert service.status("review-1").status is ReviewStatus.APPROVED


def test_a_checkpoint_that_another_process_is_creating_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = CompiledStateGraph.get_state
    calls = 0

    def not_there_yet(self, config, **kwargs):
        nonlocal calls
        calls += 1
        snapshot = original(self, config, **kwargs)
        return snapshot._replace(values={}) if calls <= 2 else snapshot

    monkeypatch.setattr(CompiledStateGraph, "get_state", not_there_yet)

    state = CodeReviewService(tmp_path).start("review-1", "slug", make_request())

    assert state.status is ReviewStatus.AWAITING_REVIEW_RESPONSE


@pytest.mark.parametrize("bad", ["review 1", "-1", "a\nb", "é", ""])
def test_an_id_that_the_audit_log_refuses_is_not_stored(tmp_path: Path, bad: str) -> None:
    service = CodeReviewService(tmp_path)
    approval = ReviewResponse(round=1, position="AGREE", verdict="APPROVE")

    with pytest.raises(ValueError, match="thread ID"):
        service.start(bad, "slug", make_request())
    with pytest.raises(ReviewNotFound):
        service.status(bad or "none")

    service.start("review-1", "slug", make_request())
    with pytest.raises(ValueError, match="event ID"):
        service.submit("review-1", bad, approval)
    assert service.status("review-1").status is ReviewStatus.AWAITING_REVIEW_RESPONSE


def test_a_wrong_event_id_is_refused_before_the_model_is_called(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("review-1", "slug", make_request())

    class NoModel:
        def create(self, *_args, **_kwargs):
            raise AssertionError("the model was prepared")

    with pytest.raises(ValueError, match="event ID"):
        service.generate_review(
            "review-1",
            "review 1",
            ReviewerModelConfig(provider="local", model="reviewer-1"),
            factory=NoModel(),
        )
