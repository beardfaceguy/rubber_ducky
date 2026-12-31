"""Deciding which known bug a concern describes."""

import pytest
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from rubber_ducky.core.reviewer_config import ReviewerModelConfig, ReviewerModelFactory
from rubber_ducky.core.usage import UsageRecorder
from rubber_ducky.measure.cases import load_cases
from rubber_ducky.measure.matcher import MATCHER_PROMPT_SHA256, Match, match_concern
from tests.measure.case_support import case, write_case_set
from tests.provider_server import chat_completions_reply, provider_server

HIT = {"reason": "Same crash.", "bug_id": "empty-list"}
MISS = {"reason": "Another problem.", "bug_id": None}


class AnswersInOrder:
    """A local model that keeps the messages it was sent."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def with_structured_output(self, _schema):
        def answer(messages):
            self.prompts.append("\n".join(message.content for message in messages))
            return self.answers.pop(0)

        return RunnableLambda(answer)


@pytest.fixture
def known(tmp_path):
    folder = write_case_set(tmp_path, case("one", "escaped", "empty-list", "other"))
    return load_cases(folder).cases[0]


def test_the_matching_bug_is_named(known) -> None:
    model = AnswersInOrder(HIT)
    recorder = UsageRecorder()

    match = match_concern(model, known, "Crashes on an empty list.", recorder)

    assert match == Match(**HIT)
    assert recorder.usage.model_calls == 1


def test_a_concern_may_match_nothing(known) -> None:
    match = match_concern(AnswersInOrder(MISS), known, "Slow.", UsageRecorder())

    assert match.bug_id is None


def test_the_matcher_sees_the_change_and_the_bugs_but_not_the_proof(known) -> None:
    model = AnswersInOrder(HIT)

    match_concern(model, known, "Crashes on an empty list.", UsageRecorder())

    (prompt,) = model.prompts
    assert "Crashes on an empty list." in prompt
    assert known.request.relevant_diff in prompt
    assert "Known behaviour of empty-list." in prompt
    assert "Known behaviour of other." in prompt
    assert "proof" not in prompt
    assert known.source not in prompt


@pytest.mark.parametrize(
    ("wrong", "problem"),
    [
        pytest.param({**HIT, "bug_id": "made-up"}, "made-up", id="unknown-bug"),
        pytest.param({"reason": "No ID."}, "bug_id", id="missing-field"),
        pytest.param(Match(reason="x", bug_id="made-up"), "made-up", id="instance"),
    ],
)
def test_a_wrong_answer_gets_one_correction(known, wrong, problem) -> None:
    model = AnswersInOrder(wrong, HIT)
    recorder = UsageRecorder()

    match = match_concern(model, known, "Crashes.", recorder)

    assert match.bug_id == "empty-list"
    assert recorder.usage.model_calls == 2
    assert problem not in model.prompts[0]
    assert problem in model.prompts[1]


def test_two_wrong_answers_are_an_error(known) -> None:
    wrong = {**HIT, "bug_id": "made-up"}
    recorder = UsageRecorder()

    with pytest.raises(ValidationError):
        match_concern(AnswersInOrder(wrong, wrong), known, "Crashes.", recorder)

    assert recorder.usage.model_calls == 2


def test_the_openai_package_accepts_the_schema(known) -> None:
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "prompt_tokens_details": {"cached_tokens": 0},
    }
    recorder = UsageRecorder()
    with provider_server(chat_completions_reply(usage, MISS)) as server:
        model = ReviewerModelFactory().create(
            ReviewerModelConfig(
                provider="openai",
                model="gpt-offline",
                options={"base_url": server.base_url, "max_retries": 0},
            ),
            environment={"LLM_PROVIDER_KEY": "offline"},
        )

        match = match_concern(model, known, "Slow.", recorder)

    assert match.bug_id is None
    assert recorder.usage.input_tokens == 10
    schema = server.requests[0]["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert list(schema["schema"]["properties"]) == ["reason", "bug_id"]


def test_the_prompt_has_a_digest() -> None:
    assert len(MATCHER_PROMPT_SHA256) == 64
