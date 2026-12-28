"""A reviewer can take back a blocking concern raised in the same response."""

import json

import pytest

from rubber_ducky.code.models import Rebuttal, ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.adapters import RejectedGeneration, ReviewerAdapter
from rubber_ducky.core.review_draft import WithdrawnConcern
from rubber_ducky.core.reviewer_config import (
    ProviderDefinition,
    ReviewerModelConfig,
    ReviewerModelFactory,
)
from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewStatus,
    apply_review_response,
    replay_review,
    start_review,
)
from rubber_ducky_protocol.models import ReviewResponse
from tests.core.test_adapters import FakeStructuredModel
from tests.provider_server import anthropic_reply, provider_server


def request(diff: str = "+ready = True") -> ReviewRequest:
    return ReviewRequest(
        task_id="WITHDRAW",
        title="Take a concern back",
        proposed_solution="Name it in withdrawn_concern_ids.",
        relevant_diff=diff,
    )


def blocking(number: int, text: str) -> dict:
    return {"id": f"B{number}", "kind": "blocking", "text": text}


def suggestion(number: int, text: str) -> dict:
    return {"id": f"S{number}", "kind": "suggestion", "text": text}


def answer(verdict: str, *concerns: dict, withdrawn=(), **fields) -> dict:
    return {
        "round": 1,
        "position": "PARTIAL",
        "blocking_concerns": list(concerns),
        "withdrawn_concern_ids": list(withdrawn),
        "verdict": verdict,
        **fields,
    }


APPROVAL = answer("APPROVE")


def round_two_state(*dispositions: str):
    """Round 1 raised one concern per disposition; the worker answered each."""

    return replay_review(
        request(),
        (
            ReviewResponse.model_validate(
                {
                    "round": 1,
                    "position": "PARTIAL",
                    "blocking_concerns": [
                        blocking(number, f"Problem {number}.")
                        for number in range(1, len(dispositions) + 1)
                    ],
                    "verdict": "REVISE",
                }
            ),
            Rebuttal.model_validate(
                {
                    "round": 1,
                    "position": "PARTIAL",
                    "blocking_responses": [
                        {
                            "concern_id": f"B{number}",
                            "disposition": disposition,
                            "reason": "See the revision.",
                        }
                        for number, disposition in enumerate(dispositions, 1)
                    ],
                    "revised_diff": "+ready = False",
                    "requesting": "RE-REVIEW",
                }
            ),
        ),
    )


def generate(state, *answers: dict):
    model = FakeStructuredModel(list(answers))
    return ReviewerAdapter(model).review_with_diagnostics(state), model


def test_withdrawing_every_new_concern_allows_approval() -> None:
    state = start_review(request())

    generated, _model = generate(
        state,
        answer(
            "APPROVE",
            blocking(1, "On reflection this is not blocking."),
            blocking(2, "I withdraw B2 as well."),
            withdrawn=["B1", "B2"],
        ),
    )

    assert generated.attempts == 1
    assert generated.response.blocking_concerns == ()
    approved = apply_review_response(state, generated.response)
    assert approved.status is ReviewStatus.APPROVED
    assert approved.open_blocking_concerns == ()
    assert generated.withdrawn_concerns == (
        WithdrawnConcern(1, "B1", "On reflection this is not blocking."),
        WithdrawnConcern(1, "B2", "I withdraw B2 as well."),
    )


def test_withdrawals_in_a_refused_answer_are_kept() -> None:
    generated, _model = generate(
        start_review(request()),
        answer("REVISE", blocking(1, "Wrong at first."), withdrawn=["B1"]),
        answer("APPROVE", blocking(1, "Wrong again."), withdrawn=["B1"]),
    )

    assert generated.attempts == 2
    assert generated.withdrawn_concerns == (
        WithdrawnConcern(1, "B1", "Wrong at first."),
        WithdrawnConcern(2, "B1", "Wrong again."),
    )


def test_kept_concerns_are_renumbered_after_a_withdrawal() -> None:
    state = start_review(request())

    generated, _model = generate(
        state,
        answer(
            "REVISE",
            blocking(1, "Never mind."),
            blocking(2, "The guard is missing."),
            withdrawn=["B1"],
        ),
    )

    assert generated.attempts == 1
    (kept,) = apply_review_response(state, generated.response).open_blocking_concerns
    assert (kept.id, kept.text) == ("B1", "The guard is missing.")


def test_later_rounds_can_withdraw_new_concerns() -> None:
    state = round_two_state("ACCEPT")

    generated, _model = generate(
        state,
        answer(
            "REVISE",
            blocking(2, "Never mind."),
            blocking(3, "The retry is unbounded."),
            withdrawn=["B2"],
            round=2,
            resolved_concern_ids=["B1"],
        ),
    )

    assert generated.attempts == 1
    (kept,) = apply_review_response(state, generated.response).open_blocking_concerns
    assert (kept.id, kept.text) == ("B2", "The retry is unbounded.")


@pytest.mark.parametrize("verdict", ["REVISE", "ESCALATE"])
def test_refusal_with_every_concern_withdrawn_is_asked_again(verdict: str) -> None:
    generated, model = generate(
        start_review(request()),
        answer(verdict, blocking(1, "Never mind."), withdrawn=["B1"]),
        APPROVAL,
    )

    assert generated.attempts == 2
    assert generated.response.verdict == "APPROVE"
    correction = model.inputs[1][-1].content
    assert f"{verdict} needs a blocking concern that stays open" in correction
    assert "withdrawn_concern_ids" in correction


def test_refusal_is_never_turned_into_an_approval() -> None:
    refusal = answer("REVISE", blocking(1, "Never mind."), withdrawn=["B1"])

    with pytest.raises(InvalidTransition, match="stays open"):
        generate(start_review(request()), refusal, refusal)


def test_refusal_stands_while_an_earlier_concern_is_open() -> None:
    state = round_two_state("DISPUTE")

    generated, _model = generate(
        state,
        answer(
            "REVISE",
            blocking(2, "Never mind."),
            withdrawn=["B2"],
            round=2,
            prior_concern_responses=[
                {"concern_id": "B1", "response": "The guard is still missing."}
            ],
        ),
    )

    assert generated.attempts == 1
    (kept,) = apply_review_response(state, generated.response).open_blocking_concerns
    assert kept.id == "B1"


@pytest.mark.parametrize(
    ("state", "bad"),
    [
        pytest.param(
            start_review(request()),
            answer("REVISE", blocking(1, "Real."), withdrawn=["B2"]),
            id="never-raised",
        ),
        pytest.param(
            round_two_state("ACCEPT"),
            answer("APPROVE", withdrawn=["B1"], round=2),
            id="raised-in-an-earlier-round",
        ),
    ],
)
def test_only_concerns_from_this_response_can_be_withdrawn(state, bad) -> None:
    with pytest.raises(InvalidTransition, match="withdrawn_concern_ids may name only"):
        generate(state, bad, bad)


def test_withdrawal_does_not_hide_wrong_new_ids() -> None:
    # Renumbering must not repair a response that numbered its concerns wrongly.
    bad = answer(
        "REVISE", blocking(4, "Never mind."), blocking(7, "Real."), withdrawn=["B4"]
    )

    with pytest.raises(InvalidTransition, match=r"expected new B IDs \('B1', 'B2'\)"):
        generate(start_review(request()), bad, bad)


def test_new_concern_cannot_be_both_kept_and_resolved_by_renumbering() -> None:
    bad = answer(
        "REVISE",
        blocking(2, "Never mind."),
        blocking(3, "Real."),
        withdrawn=["B2"],
        round=2,
        resolved_concern_ids=["B1", "B2"],
    )

    with pytest.raises(InvalidTransition, match="cannot name a concern raised in"):
        generate(round_two_state("ACCEPT"), bad, bad)


def test_references_follow_renumbered_concerns() -> None:
    generated, _model = generate(
        round_two_state("DISPUTE"),
        answer(
            "REVISE",
            blocking(2, "Never mind."),
            blocking(3, "B3: worse than B1, unlike B2 or B30."),
            blocking(4, "Same cause as B3."),
            withdrawn=["B2"],
            round=2,
            suggestions=[suggestion(1, "Fix B4 first.")],
            prior_concern_responses=[{"concern_id": "B1", "response": "See B3."}],
        ),
    )

    response = generated.response
    assert generated.attempts == 1
    assert [c.text for c in response.blocking_concerns] == [
        "B2: worse than B1, unlike [withdrawn B2] or B30.",
        "Same cause as B2.",
    ]
    assert response.suggestions[0].text == "Fix B3 first."
    assert response.prior_concern_responses[0].response == "See B2."


def test_ambiguous_reference_is_asked_again() -> None:
    # "B2" is also a spreadsheet cell in the diff, so rewriting it isn't safe.
    generated, model = generate(
        start_review(request('+sheet["A1"]\n+B2 = total')),
        answer(
            "REVISE",
            blocking(1, "Never mind."),
            blocking(2, "The total in B2 is wrong."),
            withdrawn=["B1"],
        ),
        answer("REVISE", blocking(1, "The total in B2 is wrong.")),
    )

    assert generated.attempts == 2
    assert "('B2',)" in model.inputs[1][-1].content
    assert generated.response.blocking_concerns[0].text == "The total in B2 is wrong."


def test_rejected_answer_is_reported_with_its_withdrawals() -> None:
    refusal = answer("REVISE", blocking(1, "Never mind."), withdrawn=["B1"])
    rejected: list[RejectedGeneration] = []

    with pytest.raises(InvalidTransition):
        ReviewerAdapter(
            FakeStructuredModel(refusal),
            max_validation_attempts=1,
            on_rejected=rejected.append,
        ).review(start_review(request()))

    reported = rejected[0].response.model_dump(mode="json")
    assert reported["blocking_concerns"] == [blocking(1, "Never mind.")]
    assert reported["withdrawn_concern_ids"] == ["B1"]


@pytest.mark.parametrize("disposition", ["ACCEPT", "DISPUTE", "CLARIFY"])
def test_concern_kept_open_needs_a_reply(disposition: str) -> None:
    state = round_two_state("ACCEPT", disposition)
    silent = answer("REVISE", round=2, resolved_concern_ids=["B1"])
    explained = {
        **silent,
        "prior_concern_responses": [
            {"concern_id": "B2", "response": "The fix misses the retry path."}
        ],
    }

    generated, model = generate(state, silent, explained)

    assert generated.attempts == 2
    assert "missing ('B2',)" in generated.validation_errors[0]
    briefing = model.inputs[0][-1].content
    assert "each one you keep open needs a prior_concern_responses entry" in briefing


def test_prompt_says_what_blocks_and_how_to_withdraw() -> None:
    _generated, model = generate(start_review(request()), APPROVAL)

    rules = model.inputs[0][0].content
    assert "must be fixed before" in rules
    assert "is a suggestion, unless the review request says otherwise" in rules
    assert "Check a concern before you write it" in rules
    assert "withdrawn_concern_ids" in rules


def test_reviewer_writes_withdrawals_between_suggestions_and_verdict() -> None:
    _generated, round_one = generate(start_review(request()), APPROVAL)
    _generated, round_two = generate(
        round_two_state("ACCEPT"),
        answer("APPROVE", round=2, resolved_concern_ids=["B1"]),
    )

    for model in (round_one, round_two):
        fields = list(model.schemas[0].model_json_schema()["properties"])
        assert fields.index("suggestions") + 1 == fields.index("withdrawn_concern_ids")
        assert fields[-1] == "verdict"


def test_withdrawn_text_is_stored_with_the_event(tmp_path) -> None:
    withdrawn_text = 'Never mind --> "quoted"\nsecond line'
    service = CodeReviewService(tmp_path)
    service.start("thread", "log", request())
    config = ReviewerModelConfig(provider="local", model="offline")
    model = FakeStructuredModel(
        answer(
            "REVISE",
            blocking(1, withdrawn_text),
            blocking(2, "Real."),
            withdrawn=["B1"],
        )
    )
    factory = ReviewerModelFactory(
        {
            "local": ProviderDefinition(
                lambda _config, _credential: model, requires_credential=False
            )
        }
    )

    def review():
        return service.generate_review(
            "thread", "response-1", config, factory=factory, environment={}
        )

    state = review()

    (stored,) = service.store.load_history("thread").events
    assert json.loads(stored.metadata["withdrawn_concerns"]) == [
        {"attempt": 1, "raised_as": "B1", "text": withdrawn_text}
    ]
    log = (tmp_path / "rubber_ducky" / "WITHDRAW-log.md").read_text()
    (marker,) = [line for line in log.splitlines() if 'id="response-1"' in line]
    assert marker.startswith('<!-- event id="response-1" ')
    assert marker.endswith(" -->") and marker.count("-->") == 1
    assert "second line" in marker
    # The output that callers read has no trace of the withdrawn concern.
    output = state.model_dump(mode="json")
    assert output["responses"][-1]["blocking_concerns"] == [blocking(1, "Real.")]
    assert "withdrawn_concern_ids" not in output["responses"][-1]
    # Repeating the event ID uses the stored event; the model has no answers left.
    assert review() == state


def test_anthropic_receives_the_fields_in_order(tmp_path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("thread", "order", request())
    reply = anthropic_reply(
        None, answer("APPROVE", blocking(1, "Never mind."), withdrawn=["B1"])
    )
    with provider_server(reply) as server:
        state = service.generate_review(
            "thread",
            "response-1",
            ReviewerModelConfig(
                provider="anthropic",
                model="offline",
                options={"base_url": server.base_url, "max_retries": 0},
            ),
            environment={"LLM_PROVIDER_KEY": "offline"},
        )

    assert state.status is ReviewStatus.APPROVED
    fields = list(server.requests[0]["tools"][0]["input_schema"]["properties"])
    assert fields[-3:] == ["suggestions", "withdrawn_concern_ids", "verdict"]
