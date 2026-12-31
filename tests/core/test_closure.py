"""The closure check: one look at the fixes made after the last review round."""

from itertools import product

import pytest
from pydantic import ValidationError

from rubber_ducky.code.models import CodeReviewState, Rebuttal, ReviewRequest
from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewState,
    ReviewStatus,
    apply_event,
    expected_event_type,
    replay_review,
    start_review,
)
from rubber_ducky_protocol.models import (
    UNCHANGED,
    ClosureResponse,
    Concern,
    EscalationSummary,
    ReviewResponse,
)

REQUEST = ReviewRequest(
    task_id="AR-3",
    title="Close a review",
    proposed_solution="Fix the last concerns.",
    relevant_diff="+first = True",
)


def review(round_number: int, *new_ids: str, verdict: str = "REVISE", **fields):
    return ReviewResponse(
        round=round_number,
        position="PARTIAL",
        blocking_concerns=tuple(
            Concern(id=new_id, kind="blocking", text=f"{new_id} is broken.")
            for new_id in new_ids
        ),
        verdict=verdict,
        **fields,
    )


def rebuttal(round_number: int, requesting: str, **dispositions: str) -> Rebuttal:
    return Rebuttal(
        round=round_number,
        position="PARTIAL",
        blocking_responses=tuple(
            {"concern_id": concern_id, "disposition": disposition, "reason": "Because."}
            for concern_id, disposition in dispositions.items()
        ),
        revised_diff=(
            "+fixed = True" if "ACCEPT" in dispositions.values() else UNCHANGED
        ),
        requesting=requesting,
    )


def closure(verdict: str, **resolved: bool) -> ClosureResponse:
    return ClosureResponse(
        findings=tuple(
            {"concern_id": concern_id, "reason": "Checked the diff.", "resolved": value}
            for concern_id, value in resolved.items()
        ),
        verdict=verdict,
    )


def summary(*open_ids: str) -> EscalationSummary:
    return EscalationSummary(
        unresolved_blocking_concerns=tuple(
            {"concern_id": open_id, "status": "Still open."} for open_id in open_ids
        ),
        worker_position="It is fixed.",
        reviewer_position="It is not.",
        decision_needed="Is it fixed?",
    )


ROUND_THREE = (
    review(1, "B1"),
    rebuttal(1, "RE-REVIEW", B1="ACCEPT"),
    review(2, "B2"),
    rebuttal(2, "RE-REVIEW", B1="ACCEPT", B2="ACCEPT"),
    review(3),
)


def replay(*events) -> ReviewState:
    return replay_review(REQUEST, (*ROUND_THREE, *events), state_cls=CodeReviewState)


def awaiting_closure() -> ReviewState:
    return replay(rebuttal(3, "CLOSURE-CHECK", B1="ACCEPT", B2="DISPUTE"))


@pytest.mark.parametrize("verdict", ["REVISE", "ESCALATE"])
def test_fixes_after_round_three_can_be_checked_and_approved(verdict: str) -> None:
    state = replay_review(
        REQUEST,
        (*ROUND_THREE[:-1], review(3, verdict=verdict)),
        state_cls=CodeReviewState,
    )
    state = apply_event(state, rebuttal(3, "CLOSURE-CHECK", B1="ACCEPT", B2="ACCEPT"))

    assert state.status is ReviewStatus.AWAITING_CLOSURE_RESPONSE
    assert expected_event_type(state.status) == "closure_response"

    response = closure("APPROVE", B1=True, B2=True)
    state = apply_event(state, response)

    assert state.status is ReviewStatus.APPROVED
    assert state.open_blocking_concerns == ()
    assert state.closure_response == response
    assert len(state.responses) == 3


def test_what_the_check_does_not_resolve_is_escalated() -> None:
    state = apply_event(awaiting_closure(), closure("ESCALATE", B1=True, B2=False))

    assert state.status is ReviewStatus.AWAITING_ESCALATION_SUMMARY
    assert [concern.id for concern in state.open_blocking_concerns] == ["B2"]
    assert apply_event(state, summary("B2")).status is ReviewStatus.ESCALATED


def test_only_one_check_is_allowed() -> None:
    response = closure("ESCALATE", B1=True, B2=False)
    state = apply_event(awaiting_closure(), response)

    with pytest.raises(InvalidTransition):
        apply_event(state, response)


def test_the_worker_can_escalate_when_no_check_arrives() -> None:
    state = apply_event(awaiting_closure(), summary("B1", "B2"))

    assert state.status is ReviewStatus.ESCALATED


@pytest.mark.parametrize(
    "response",
    [
        closure("APPROVE", B1=True),
        closure("ESCALATE", B1=False),
        closure("ESCALATE", B1=True, B2=False, B3=False),
    ],
    ids=["one missing, approved", "one missing, escalated", "a new concern"],
)
def test_the_check_answers_exactly_the_open_concerns(response) -> None:
    with pytest.raises(InvalidTransition, match="every open blocking concern"):
        apply_event(awaiting_closure(), response)


@pytest.mark.parametrize(
    ("verdict", "resolved"),
    [("APPROVE", {"B1": False}), ("ESCALATE", {"B1": True})],
)
def test_the_verdict_must_match_the_findings(verdict: str, resolved: dict) -> None:
    with pytest.raises(ValidationError):
        closure(verdict, **resolved)


@pytest.mark.parametrize(
    "fields",
    [
        {"findings": (), "verdict": "APPROVE"},
        {
            "findings": (
                {"concern_id": "B2", "reason": "Yes.", "resolved": True},
                {"concern_id": "B1", "reason": "Yes.", "resolved": True},
            ),
            "verdict": "APPROVE",
        },
        {
            "findings": ({"concern_id": "B1", "reason": "Yes.", "resolved": True},) * 2,
            "verdict": "APPROVE",
        },
        {
            "findings": ({"concern_id": "B1", "reason": " ", "resolved": True},),
            "verdict": "APPROVE",
        },
        {
            "findings": ({"concern_id": "B1", "reason": "No.", "resolved": False},),
            "verdict": "REVISE",
        },
    ],
    ids=["empty", "out of order", "repeated", "no reason", "REVISE"],
)
def test_malformed_checks_are_refused(fields: dict) -> None:
    with pytest.raises(ValidationError):
        ClosureResponse(**fields)


def test_a_check_needs_something_that_was_fixed() -> None:
    with pytest.raises(ValidationError, match="ACCEPT"):
        rebuttal(3, "CLOSURE-CHECK", B1="DISPUTE", B2="CLARIFY")


@pytest.mark.parametrize("round_number", [1, 2])
def test_a_check_is_only_for_round_three(round_number: int) -> None:
    with pytest.raises(ValidationError, match="round three"):
        rebuttal(round_number, "CLOSURE-CHECK", B1="ACCEPT")


def test_a_check_cannot_come_before_the_worker_asks() -> None:
    response = closure("APPROVE", B1=True, B2=True)
    final_position = rebuttal(3, "FINAL-POSITION", B1="ACCEPT", B2="ACCEPT")

    for state in (start_review(REQUEST), replay(), replay(final_position)):
        with pytest.raises(InvalidTransition, match="closure"):
            apply_event(state, response)


def test_a_final_position_still_leads_to_the_summary() -> None:
    # Journals and checkpoints written before the check existed depend on this.
    state = replay(rebuttal(3, "FINAL-POSITION", B1="ACCEPT", B2="ACCEPT"))

    assert state.status is ReviewStatus.AWAITING_ESCALATION_SUMMARY


@pytest.mark.parametrize("verdict", ["REVISE", "ESCALATE"])
@pytest.mark.parametrize(
    "dispositions", list(product(["ACCEPT", "DISPUTE", "CLARIFY"], repeat=2))
)
def test_every_round_three_path_can_end(verdict: str, dispositions: tuple) -> None:
    state = replay_review(
        REQUEST,
        (*ROUND_THREE[:-1], review(3, verdict=verdict)),
        state_cls=CodeReviewState,
    )
    answers = dict(zip(("B1", "B2"), dispositions, strict=True))
    terminal = {ReviewStatus.APPROVED, ReviewStatus.ESCALATED, ReviewStatus.WITHDRAWN}
    everything = summary("B1", "B2")

    ends = [
        apply_event(state, everything),
        apply_event(state, rebuttal(3, "WITHDRAWN", **answers)),
        apply_event(
            apply_event(state, rebuttal(3, "FINAL-POSITION", **answers)), everything
        ),
    ]
    if "ACCEPT" in dispositions:
        asked = apply_event(state, rebuttal(3, "CLOSURE-CHECK", **answers))
        ends.append(apply_event(asked, everything))
        for resolved in product([True, False], repeat=2):
            open_ids = [
                concern_id
                for concern_id, value in zip(("B1", "B2"), resolved, strict=True)
                if not value
            ]
            checked = apply_event(
                asked,
                closure(
                    "ESCALATE" if open_ids else "APPROVE",
                    B1=resolved[0],
                    B2=resolved[1],
                ),
            )
            ends.append(
                apply_event(checked, summary(*open_ids)) if open_ids else checked
            )

    assert {end.status for end in ends} <= terminal
