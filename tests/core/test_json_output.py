"""Claude models that reject a forced tool call answer in JSON output instead."""

import json

import pytest
from rubber_ducky_protocol.lifecycle import ReviewStatus

from rubber_ducky.code.models import Rebuttal, ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.json_output import UnusableReviewerAnswer
from rubber_ducky.core.reviewer_config import ReviewerModelConfig
from rubber_ducky.core.usage import UsageRecorder
from tests.provider_server import (
    INVALID,
    anthropic_json_reply,
    anthropic_reply,
    provider_server,
)

REFUSAL = {
    "round": 1,
    "position": "PARTIAL",
    "blocking_concerns": [{"id": "B1", "kind": "blocking", "text": "Broken."}],
    "verdict": "REVISE",
}


@pytest.fixture
def service(tmp_path) -> CodeReviewService:
    service = CodeReviewService(tmp_path)
    service.start(
        "thread",
        "json",
        ReviewRequest(
            task_id="JSON",
            title="Ask for JSON",
            proposed_solution="Don't force a tool call.",
            relevant_diff="+json",
        ),
    )
    return service


def review(
    service,
    *replies,
    model="claude-opus-5.6",
    recorder=None,
    event_id="generated",
    **options,
):
    """Run one review; return (state, the requests the provider received)."""

    with provider_server(*replies) as server:
        state = service.generate_review(
            "thread",
            event_id,
            ReviewerModelConfig(
                provider="anthropic",
                model=model,
                options={"base_url": server.base_url, "max_retries": 0, **options},
            ),
            environment={"LLM_PROVIDER_KEY": "offline"},
            usage_recorder=recorder,
        )
    assert len(server.requests) == len(replies)
    return state, server.requests


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-5.6",
        "claude-opus-5-6",
        "claude-opus-5.5-fast",
        "claude-sonnet-5.6",
        "claude-sonnet-5-5",
        "claude-fable-5.1",
        "claude-fable-5-2",
        "claude-mythos-5-2",
    ],
)
def test_models_without_forced_tool_calls_are_asked_for_json(service, model) -> None:
    recorder = UsageRecorder()

    state, (request,) = review(
        service, anthropic_json_reply(), model=model, recorder=recorder
    )

    assert state.status is ReviewStatus.APPROVED
    assert request["model"] == model
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert "tool_choice" not in request and "tools" not in request
    assert (recorder.usage.model_calls, recorder.usage.output_tokens) == (1, 5)


@pytest.mark.parametrize(
    "model", ["claude-opus-4.6", "claude-opus-4-6", "claude-opus-5", "offline-model"]
)
def test_other_models_still_get_a_forced_tool_call(service, model) -> None:
    _state, (request,) = review(service, anthropic_reply(None), model=model)

    assert request["tool_choice"]["type"] == "tool"
    assert "output_config" not in request


@pytest.mark.parametrize("model", ["claude-opus-4.6", "claude-opus-5.6"])
def test_verdict_comes_last_in_every_round(service, model) -> None:
    # Only required properties are sure to be written in the schema's order.
    def requested_schema(event_id, answer):
        if model == "claude-opus-4.6":
            reply = anthropic_reply(None, answer)
        else:
            reply = anthropic_json_reply(json.dumps(answer))
        _state, (request,) = review(service, reply, model=model, event_id=event_id)
        if model == "claude-opus-4.6":
            return request["tools"][0]["input_schema"]
        return request["output_config"]["format"]["schema"]

    round_one = requested_schema("r1", REFUSAL)
    service.submit(
        "thread",
        "b1",
        Rebuttal.model_validate(
            {
                "round": 1,
                "position": "AGREE",
                "blocking_responses": [
                    {"concern_id": "B1", "disposition": "ACCEPT", "reason": "Fixed."}
                ],
                "revised_diff": "+fixed",
                "requesting": "RE-REVIEW",
            }
        ),
    )
    round_two = requested_schema(
        "r2",
        {
            "round": 2,
            "position": "AGREE",
            "resolved_concern_ids": ["B1"],
            "verdict": "APPROVE",
        },
    )

    assert service.status("thread").status is ReviewStatus.APPROVED
    assert "resolved_concern_ids" in round_two["properties"]
    for schema in (round_one, round_two):
        assert schema["required"] == list(schema["properties"])
        assert schema["required"][-1] == "verdict"


@pytest.mark.parametrize(
    ("options", "limit"), [({}, 16_000), ({"max_tokens": 30_000}, 30_000)]
)
def test_output_limit_leaves_room_for_thinking(service, options, limit) -> None:
    # A timeout is needed for the Anthropic SDK to accept a very high limit.
    _state, (request,) = review(
        service, anthropic_json_reply(), timeout=60, **options
    )

    assert request["max_tokens"] == limit


@pytest.mark.parametrize("bad", [json.dumps(INVALID), "Looks good to me.", ""])
def test_invalid_answer_gets_the_corrective_retry(service, bad) -> None:
    state, requests = review(
        service, anthropic_json_reply(bad), anthropic_json_reply()
    )

    assert state.status is ReviewStatus.APPROVED
    assert "failed validation" in json.dumps(requests[1]["messages"])


@pytest.mark.parametrize(
    ("stop_reason", "message"),
    [("max_tokens", r"raise reviewer\.options\.max_tokens"), ("refusal", "declined")],
)
def test_unfinished_answer_is_explained_and_not_used(
    service, stop_reason, message
) -> None:
    # The text is a complete approval, but the provider says it isn't usable.
    with pytest.raises(UnusableReviewerAnswer, match=message):
        review(service, anthropic_json_reply(stop_reason=stop_reason))

    assert service.status("thread").responses == ()
