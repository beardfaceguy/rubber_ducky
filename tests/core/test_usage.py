"""Token usage, from the provider's reply to the command's JSON output."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from langchain_core.runnables import RunnableLambda

from rubber_ducky.code.cli import main as code_main
from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.reviewer_config import (
    ProviderDefinition,
    ReviewerModelConfig,
    ReviewerModelFactory,
)
from rubber_ducky.core.usage import ReviewUsage, UsageRecorder
from rubber_ducky.plan.cli import main as plan_main
from rubber_ducky.plan.models import PlanDocument, PlanReviewRequest, PlanStep
from rubber_ducky.plan.service import PlanReviewService
from rubber_ducky_protocol.models import ReviewResponse
from tests.provider_server import (
    APPROVAL,
    INVALID,
    anthropic_reply,
    chat_completions_reply,
    error_reply,
    openai_responses_reply,
    provider_server,
)

FULL_USAGE = {
    "input_tokens": 10,
    "output_tokens": 5,
    "cache_read_input_tokens": 100,
    "cache_creation_input_tokens": 7,
}


def call_usage(input_tokens, output_tokens, cache_read, cache_write):
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
    }


FULL_CALL = call_usage(10, 5, 100, 7)
UNKNOWN_CALL = call_usage(None, None, None, None)


def usage(model_calls, *totals, calls=None):
    """Expected usage; the list of a single call follows from the totals."""

    counts = call_usage(*totals)
    if model_calls == 1:
        calls = [counts]
    return {"model_calls": model_calls, **counts, "calls": calls}


@pytest.fixture(autouse=True)
def provider_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER_KEY", "offline")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def service(tmp_path: Path) -> CodeReviewService:
    service = CodeReviewService(tmp_path)
    service.start(
        "thread",
        "usage",
        ReviewRequest(
            task_id="USAGE",
            title="Report usage",
            proposed_solution="Read the provider's counts.",
            relevant_diff="+usage",
        ),
    )
    return service


def review_arguments(workspace, base_url, provider="anthropic", options=()):
    arguments = [
        "--workspace", str(workspace), "review", "thread", "review-1",
        "--provider", provider, "--model", "offline-model",
        "--option", f'base_url="{base_url}"', "--option", "max_retries=0",
    ]
    for option in options:
        arguments += ["--option", option]
    return arguments


def run_review(service, capsys, *replies, main=code_main, **kwargs):
    """Run ``review`` against the replies; return (exit code, output JSON)."""

    with provider_server(*replies) as server:
        code = main(
            review_arguments(service.workspace_root, server.base_url, **kwargs)
        )
    assert len(server.requests) == len(replies)
    captured = capsys.readouterr()
    return code, json.loads(captured.err if code else captured.out)


def local_review(service, model, recorder):
    return service.generate_review(
        "thread",
        "review-1",
        ReviewerModelConfig(provider="local", model="offline-model"),
        factory=ReviewerModelFactory(
            {
                "local": ProviderDefinition(
                    lambda _config, _credential: model, requires_credential=False
                )
            }
        ),
        environment={},
        usage_recorder=recorder,
    )


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        pytest.param(FULL_USAGE, usage(1, 10, 5, 100, 7), id="all-counts"),
        pytest.param(
            {"input_tokens": 10, "output_tokens": 5},
            usage(1, 10, 5, None, None),
            id="no-cache-fields",
        ),
        pytest.param(None, usage(1, None, None, None, None), id="no-usage"),
    ],
)
def test_review_reports_anthropic_usage(service, capsys, reported, expected) -> None:
    code, output = run_review(service, capsys, anthropic_reply(reported))

    assert code == 0
    assert output["usage"] == expected
    assert "usage" not in output["state"]["responses"][0]


@pytest.mark.parametrize(
    ("provider", "options", "reply", "expected"),
    [
        pytest.param(
            provider,
            (),
            chat_completions_reply(reported),
            expected,
            id=f"{provider}-{name}",
        )
        for provider in ("openai", "openrouter")
        for name, reported, expected in (
            (
                "all-counts",
                {
                    "prompt_tokens": 117,
                    "completion_tokens": 5,
                    "total_tokens": 122,
                    "prompt_tokens_details": {
                        "cached_tokens": 100,
                        "cache_write_tokens": 7,
                    },
                },
                usage(1, 10, 5, 100, 7),
            ),
            (
                "no-cache-write",
                {
                    "prompt_tokens": 110,
                    "completion_tokens": 5,
                    "total_tokens": 115,
                    "prompt_tokens_details": {"cached_tokens": 100},
                },
                usage(1, 10, 5, 100, None),
            ),
            (
                # The total may contain cached tokens, so the rest is unknown.
                "no-cache-details",
                {"prompt_tokens": 110, "completion_tokens": 5, "total_tokens": 115},
                usage(1, None, 5, None, None),
            ),
            ("no-usage", None, usage(1, None, None, None, None)),
        )
    ]
    + [
        pytest.param(
            "openai",
            ("use_responses_api=true",),
            openai_responses_reply(
                {
                    "input_tokens": 117,
                    "input_tokens_details": {
                        "cached_tokens": 100,
                        "cache_write_tokens": 7,
                    },
                    "output_tokens": 5,
                    "output_tokens_details": {"reasoning_tokens": 0},
                    "total_tokens": 122,
                }
            ),
            usage(1, 10, 5, 100, 7),
            id="openai-responses-api",
        ),
    ],
)
def test_review_removes_cached_tokens_from_inclusive_input_counts(
    service, capsys, provider, options, reply, expected
) -> None:
    code, output = run_review(
        service, capsys, reply, provider=provider, options=options
    )

    assert code == 0, output
    assert output["usage"] == expected


@pytest.mark.parametrize("tier", ["priority", "flex"])
def test_openai_service_tier_keeps_cache_counts(service, capsys, tier) -> None:
    # langchain-openai renames the cache fields for these tiers.
    base = chat_completions_reply(
        {
            "prompt_tokens": 117,
            "completion_tokens": 5,
            "total_tokens": 122,
            "prompt_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 7},
        }
    )

    def reply(request):
        status, payload = base(request)
        return status, {**payload, "service_tier": tier}

    _code, output = run_review(service, capsys, reply, provider="openai")

    assert output["usage"] == usage(1, 10, 5, 100, 7)


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        pytest.param(
            FULL_USAGE,
            usage(2, 20, 10, 200, 14, calls=[FULL_CALL, FULL_CALL]),
            id="both-known",
        ),
        pytest.param(
            {"input_tokens": 1, "output_tokens": 2, "cache_read_input_tokens": 3},
            usage(
                2, 11, 7, 103, None, calls=[FULL_CALL, call_usage(1, 2, 3, None)]
            ),
            id="one-count-unknown",
        ),
    ],
)
def test_review_adds_up_the_corrective_retry(
    service, capsys, second, expected
) -> None:
    code, output = run_review(
        service,
        capsys,
        anthropic_reply(FULL_USAGE, INVALID),
        anthropic_reply(second),
    )

    assert code == 0
    assert output["usage"] == expected


def test_failed_review_reports_usage_of_every_call(service, capsys) -> None:
    code, error = run_review(
        service,
        capsys,
        anthropic_reply(FULL_USAGE, INVALID),
        anthropic_reply(FULL_USAGE, INVALID),
    )

    assert code == 2
    assert error["ok"] is False
    assert error["usage"] == usage(
        2, 20, 10, 200, 14, calls=[FULL_CALL, FULL_CALL]
    )


def test_call_without_a_reply_has_unknown_counts(service, capsys) -> None:
    code, error = run_review(
        service, capsys, anthropic_reply(FULL_USAGE, INVALID), error_reply
    )

    assert code == 5
    assert error["usage"] == usage(
        2, None, None, None, None, calls=[FULL_CALL, UNKNOWN_CALL]
    )


def test_configuration_error_before_any_call_has_no_usage(
    service, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("LLM_PROVIDER_KEY")

    code, error = run_review(service, capsys)

    assert code == 2
    assert error["error_type"] == "ReviewerConfigurationError"
    assert "usage" not in error


def test_commands_without_a_model_call_have_no_usage(tmp_path, capsys) -> None:
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "task_id": "USAGE",
                "title": "Start",
                "proposed_solution": "Call no model.",
                "relevant_diff": "+start",
            }
        )
    )
    workspace = ["--workspace", str(tmp_path)]

    code_main([*workspace, "start", "thread", "usage", "--input", str(request)])
    assert "usage" not in json.loads(capsys.readouterr().out)
    code_main([*workspace, "status", "thread"])
    assert "usage" not in json.loads(capsys.readouterr().out)


@pytest.fixture
def plan_service(tmp_path: Path) -> PlanReviewService:
    service = PlanReviewService(tmp_path)
    service.start(
        "thread",
        "usage",
        PlanReviewRequest(
            task_id="USAGE-PLAN",
            title="Report usage",
            proposed_solution="Read the provider's counts.",
            plan=PlanDocument(
                objective="Report usage.",
                steps=(PlanStep(id="P1", description="Read counts."),),
                acceptance_criteria=("Counts are reported.",),
            ),
        ),
    )
    return service


def test_repeated_plan_review_returns_stored_usage(plan_service, capsys) -> None:
    reported = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0}

    _code, first = run_review(
        plan_service, capsys, anthropic_reply(reported), main=plan_main
    )
    # No replies: a second model call would fail.
    code, repeated = run_review(plan_service, capsys, main=plan_main)

    assert code == 0
    assert first["usage"] == usage(1, 10, 5, 0, None)
    assert repeated == first


def test_repeated_review_returns_the_stored_counts_of_each_call(
    plan_service, capsys
) -> None:
    second = {"input_tokens": 1, "output_tokens": 2}

    _code, first = run_review(
        plan_service,
        capsys,
        anthropic_reply(FULL_USAGE, INVALID),
        anthropic_reply(second),
        main=plan_main,
    )
    code, repeated = run_review(plan_service, capsys, main=plan_main)

    assert code == 0
    assert first["usage"] == usage(
        2, 11, 7, None, None, calls=[FULL_CALL, call_usage(1, 2, None, None)]
    )
    assert repeated == first


def test_totals_stored_without_their_calls_report_unknown_calls(service) -> None:
    # Versions before 0.4.0 stored only the totals.
    service.submit(
        "thread",
        "review-1",
        ReviewResponse.model_validate(APPROVAL),
        metadata={
            "provider": "local",
            "model": "offline-model",
            "validation_attempts": "2",
            "model_calls": "2",
            "output_tokens": "10",
        },
    )
    recorder = UsageRecorder()

    local_review(service, None, recorder)

    assert recorder.usage.model_dump(mode="json") == usage(2, None, 10, None, None)


def test_review_stored_without_usage_still_loads(service) -> None:
    service.submit(
        "thread",
        "review-1",
        ReviewResponse.model_validate(APPROVAL),
        metadata={
            "provider": "local",
            "model": "offline-model",
            "validation_attempts": "1",
        },
    )
    recorder = UsageRecorder()

    state = local_review(service, None, recorder)

    assert state == service.status("thread")
    assert recorder.usage == ReviewUsage()
    assert recorder.usage.model_dump(mode="json") == usage(None, None, None, None, None)


def test_model_without_callbacks_has_unknown_counts(service) -> None:
    class ParsedAnswerModel:
        def with_structured_output(self, _schema):
            return RunnableLambda(lambda _messages: APPROVAL)

    recorder = UsageRecorder()

    local_review(service, ParsedAnswerModel(), recorder)

    assert recorder.usage.model_dump(mode="json") == usage(1, None, None, None, None)


def test_concurrent_reviews_with_different_counts_do_not_conflict(service) -> None:
    replies = [
        anthropic_reply({**FULL_USAGE, "output_tokens": count}) for count in (5, 6)
    ]
    with provider_server(*replies) as server:
        # Neither reply is sent until both commands have called the model.
        server.before_reply = Barrier(2, timeout=10).wait
        config = ReviewerModelConfig(
            provider="anthropic",
            model="offline-model",
            options={"base_url": server.base_url, "max_retries": 0},
        )

        def generate(_index):
            recorder = UsageRecorder()
            CodeReviewService(service.workspace_root).generate_review(
                "thread",
                "review-1",
                config,
                environment={"LLM_PROVIDER_KEY": "offline"},
                usage_recorder=recorder,
            )
            return recorder.usage.output_tokens

        with ThreadPoolExecutor(max_workers=2) as executor:
            counts = sorted(executor.map(generate, range(2)))

    # Each caller learns what its own call used; the journal keeps one event.
    assert counts == [5, 6]
    assert len(service.store.load_history("thread").events) == 1


def test_audit_log_records_the_stored_usage(service, capsys) -> None:
    run_review(service, capsys, anthropic_reply(FULL_USAGE))

    log = (service.workspace_root / "rubber_ducky" / "USAGE-usage.md").read_text()
    (marker,) = [line for line in log.splitlines() if 'id="review-1"' in line]
    assert marker.startswith('<!-- event id="review-1" ')
    assert marker.endswith(" -->")
    assert 'reviewer.cache_read_tokens="100"' in marker
    assert 'reviewer.input_tokens="10"' in marker


def test_audit_backfill_uses_the_journal_counts(service) -> None:
    response = ReviewResponse.model_validate(APPROVAL)
    # The first writer stopped after the journal and before the audit log.
    service.store.append_event_once(
        "thread", "review-1", response, metadata={"output_tokens": "5"}
    )

    service.submit("thread", "review-1", response, metadata={"output_tokens": "6"})

    log = (service.workspace_root / "rubber_ducky" / "USAGE-usage.md").read_text()
    assert 'reviewer.output_tokens="5"' in log
    assert 'reviewer.output_tokens="6"' not in log


def test_unknown_counts_are_left_out_of_stored_metadata(service, capsys) -> None:
    run_review(service, capsys, anthropic_reply(None))

    with sqlite3.connect(service.database_path) as connection:
        (stored,) = connection.execute(
            "SELECT metadata_json FROM review_events"
        ).fetchone()
    assert json.loads(stored) == {
        "provider": "anthropic",
        "model": "offline-model",
        "validation_attempts": "1",
        "model_calls": "1",
    }
