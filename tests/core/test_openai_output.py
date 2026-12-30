"""OpenAI reviewers, on both endpoints, keep their counts when an answer is bad."""

import json

import pytest
from langchain_core.utils.function_calling import convert_to_openai_function
from openai.lib._pydantic import to_strict_json_schema

from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.json_output import JsonOutputModel, UnusableReviewerAnswer
from rubber_ducky.core.review_draft import FollowUpReviewDraft, RoundOneReviewDraft
from rubber_ducky.core.reviewer_config import ReviewerModelConfig
from rubber_ducky.core.usage import UsageRecorder
from rubber_ducky_protocol.lifecycle import ReviewStatus
from tests.provider_server import (
    APPROVAL,
    INVALID,
    chat_completions_reply,
    error_reply,
    provider_server,
)

ANSWER = json.dumps(APPROVAL)
COUNTS = {
    "input_tokens": 17,
    "output_tokens": 905,
    "cache_read_tokens": 100,
    "cache_write_tokens": None,
}


def chat_reply(text=ANSWER, stop="stop", refusal=None):
    """A chat completion from a model that reasoned for 900 tokens."""

    def reply(request):
        message = {"role": "assistant", "content": text, "refusal": refusal}
        return 200, {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": request["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": stop}],
            "usage": {
                "prompt_tokens": 117,
                "completion_tokens": 905,
                "total_tokens": 1022,
                "prompt_tokens_details": {"cached_tokens": 100},
                "completion_tokens_details": {"reasoning_tokens": 900},
            },
        }

    return reply


def responses_reply(text=ANSWER, stop=None, refusal=None):
    """The same answer from the Responses API; ``stop`` is why it is incomplete."""

    status = "incomplete" if stop else "completed"
    content = (
        {"type": "refusal", "refusal": refusal}
        if refusal
        else {"type": "output_text", "text": text, "annotations": []}
    )

    def reply(request):
        return 200, {
            "id": "resp_1",
            "object": "response",
            "created_at": 1,
            "model": request["model"],
            "status": status,
            "error": None,
            "incomplete_details": {"reason": stop} if stop else None,
            "output": [
                {"id": "rs_1", "type": "reasoning", "summary": []},
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "status": status,
                    "content": [content],
                },
            ],
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
            "usage": {
                "input_tokens": 117,
                "input_tokens_details": {"cached_tokens": 100},
                "output_tokens": 905,
                "output_tokens_details": {"reasoning_tokens": 900},
                "total_tokens": 1022,
            },
        }

    return reply


@pytest.fixture
def service(tmp_path) -> CodeReviewService:
    service = CodeReviewService(tmp_path)
    service.start(
        "thread",
        "openai",
        ReviewRequest(
            task_id="OPENAI",
            title="Use an OpenAI reviewer",
            proposed_solution="Read the raw answer.",
            relevant_diff="+openai",
        ),
    )
    return service


@pytest.fixture(params=["chat", "responses"])
def endpoint(request):
    """(function that builds a reply, options that select the endpoint)."""

    if request.param == "chat":
        return chat_reply, {}
    return responses_reply, {"use_responses_api": True}


def review(service, recorder, *replies, model="gpt-6.1-terra", **options):
    with provider_server(*replies) as server:
        try:
            state = service.generate_review(
                "thread",
                "review-1",
                ReviewerModelConfig(
                    provider="openai",
                    model=model,
                    options={"base_url": server.base_url, "max_retries": 0, **options},
                ),
                environment={"LLM_PROVIDER_KEY": "offline"},
                usage_recorder=recorder,
            )
        finally:
            assert len(server.requests) == len(replies)
    return state, server.requests


def calls(recorder):
    return [call.model_dump() for call in recorder.usage.calls]


def test_reasoning_model_review_is_recorded_with_its_counts(service, endpoint) -> None:
    reply, options = endpoint
    recorder = UsageRecorder()

    state, _requests = review(service, recorder, reply(), **options)

    assert state.status is ReviewStatus.APPROVED
    assert calls(recorder) == [COUNTS]


def without_titles(schema):
    """Leave out the titles, which LangChain drops and no model needs."""

    if isinstance(schema, dict):
        return {k: without_titles(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [without_titles(item) for item in schema]
    return schema


@pytest.mark.parametrize("draft", [RoundOneReviewDraft, FollowUpReviewDraft])
def test_strict_schema_has_the_rules_openai_adds(draft) -> None:
    # The OpenAI package makes a schema fit strict mode; ours isn't sent through it.
    captured = {}

    class Model:
        def with_structured_output(self, schema, **options):
            captured.update(options, schema=convert_to_openai_function(
                schema, strict=options["strict"]
            )["parameters"])

    JsonOutputModel(Model(), strict=True).with_structured_output(draft)

    expected = without_titles(to_strict_json_schema(draft))
    expected.pop("description")  # Sent next to the schema instead.
    assert without_titles(captured["schema"]) == expected


def test_review_asks_for_strict_json_with_the_verdict_last(service, endpoint) -> None:
    reply, options = endpoint

    _state, (request,) = review(service, UsageRecorder(), reply(), **options)

    sent = (
        request["text"]["format"]
        if options
        else request["response_format"]["json_schema"]
    )
    assert sent["strict"] is True
    assert sent["name"] == "RoundOneReviewDraft"
    assert list(sent["schema"]["properties"]) == sent["schema"]["required"]
    assert sent["schema"]["required"][-1] == "verdict"


@pytest.mark.parametrize("bad", [json.dumps(INVALID), "Looks good to me.", ""])
def test_invalid_answer_is_retried_and_its_counts_kept(service, endpoint, bad) -> None:
    reply, options = endpoint
    recorder = UsageRecorder()

    state, requests = review(service, recorder, reply(bad), reply(), **options)

    assert state.status is ReviewStatus.APPROVED
    assert "failed validation" in json.dumps(requests[1])
    assert calls(recorder) == [COUNTS, COUNTS]


@pytest.mark.parametrize(
    ("make_reply", "options", "message"),
    [
        pytest.param(
            chat_reply(stop="length"),
            {},
            r"raise reviewer\.options\.max_tokens",
            id="chat-cut-off",
        ),
        pytest.param(
            responses_reply(stop="max_output_tokens"),
            {"use_responses_api": True},
            r"raise reviewer\.options\.max_tokens",
            id="responses-cut-off",
        ),
        pytest.param(
            chat_reply(stop="content_filter"), {}, "content filter", id="chat-filtered"
        ),
        pytest.param(
            responses_reply(stop="content_filter"),
            {"use_responses_api": True},
            "content filter",
            id="responses-filtered",
        ),
        pytest.param(
            chat_reply(None, refusal="No."), {}, "declined", id="chat-refusal"
        ),
        pytest.param(
            responses_reply(refusal="No."),
            {"use_responses_api": True},
            "declined",
            id="responses-refusal",
        ),
    ],
)
def test_unusable_answer_is_explained_not_used_and_counted(
    service, make_reply, options, message
) -> None:
    # Where there is text, it is a complete approval that must still be ignored.
    recorder = UsageRecorder()

    with pytest.raises(UnusableReviewerAnswer, match=message):
        review(service, recorder, make_reply, **options)

    assert service.status("thread").responses == ()
    assert calls(recorder) == [COUNTS]


def test_rejected_request_has_unknown_counts(service) -> None:
    recorder = UsageRecorder()

    with pytest.raises(Exception, match="rejected"):
        review(service, recorder, error_reply)

    assert calls(recorder) == [dict.fromkeys(COUNTS)]


@pytest.mark.parametrize("limit", [None, 30_000])
def test_output_limit_is_sent_only_when_set(service, endpoint, limit) -> None:
    reply, options = endpoint
    if limit is not None:
        options = {**options, "max_tokens": limit}

    _state, (request,) = review(service, UsageRecorder(), reply(), **options)

    name = (
        "max_output_tokens"
        if "use_responses_api" in options
        else "max_completion_tokens"
    )
    assert request.get(name) == limit
    assert "max_tokens" not in request


@pytest.mark.filterwarnings("ignore:Cannot use method='json_schema'")
def test_models_without_json_output_still_get_a_tool_call(service) -> None:
    state, (request,) = review(
        service, UsageRecorder(), chat_completions_reply(None), model="gpt-4-turbo"
    )

    assert state.status is ReviewStatus.APPROVED
    assert request["tools"]
