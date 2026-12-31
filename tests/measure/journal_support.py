"""Real review journals with known outcomes."""

from pathlib import Path

from rubber_ducky.code.models import UNCHANGED_DIFF, Rebuttal, ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky_protocol.models import ReviewResponse

METADATA = {"provider": "local", "model": "model-a", "model_calls": "1"}


def metadata(model="model-a", **counts) -> dict[str, str]:
    values = {key: str(value) for key, value in counts.items()}
    return {**METADATA, "model": model, **values}


def start(workspace: Path, thread="thread") -> CodeReviewService:
    service = CodeReviewService(workspace)
    service.start(
        thread,
        thread,
        ReviewRequest(
            task_id="REPORT",
            title="Change",
            proposed_solution="Do it.",
            relevant_diff="+change",
        ),
    )
    return service


def response(round_number=1, raises=(), resolves=(), verdict=None) -> ReviewResponse:
    verdict = verdict or ("REVISE" if raises else "APPROVE")
    return ReviewResponse(
        round=round_number,
        position="AGREE" if verdict == "APPROVE" else "PARTIAL",
        blocking_concerns=[
            {"id": item, "kind": "blocking", "text": f"Problem {item}."}
            for item in raises
        ],
        resolved_concern_ids=resolves,
        verdict=verdict,
    )


def rebuttal(round_number=1, requesting="RE-REVIEW", **answers) -> Rebuttal:
    return Rebuttal(
        round=round_number,
        position="PARTIAL",
        blocking_responses=[
            {"concern_id": concern, "disposition": answer, "reason": "Because."}
            for concern, answer in answers.items()
        ],
        revised_diff="+revised" if "ACCEPT" in answers.values() else UNCHANGED_DIFF,
        requesting=requesting,
    )


def journal_with_every_outcome(workspace: Path) -> None:
    """B1, B4 accepted; B2 dropped after DISPUTE; B3 after CLARIFY; B5 open."""

    service = start(workspace, "every-outcome")
    counts = metadata(input_tokens=100, output_tokens=10)
    service.submit(
        "every-outcome",
        "review-1",
        response(raises=("B1", "B2", "B3", "B4", "B5")),
        metadata=counts,
    )
    service.submit(
        "every-outcome",
        "rebuttal-1",
        rebuttal(B1="ACCEPT", B2="DISPUTE", B3="CLARIFY", B4="DISPUTE", B5="DISPUTE"),
    )
    service.submit(
        "every-outcome",
        "review-2",
        response(2, resolves=("B1", "B2", "B3"), verdict="REVISE"),
        metadata=counts,
    )
    service.submit(
        "every-outcome", "rebuttal-2", rebuttal(2, B4="ACCEPT", B5="DISPUTE")
    )


def journal_with_unanswered_concern(workspace: Path) -> None:
    service = start(workspace, "unanswered")
    service.submit(
        "unanswered", "review-1", response(raises=("B1",)), metadata=metadata()
    )


def journal_with_one_approved_review(workspace: Path) -> Path:
    service = start(workspace)
    service.submit(
        "thread", "review-1", response(), metadata=metadata(output_tokens=7)
    )
    return service.database_path
