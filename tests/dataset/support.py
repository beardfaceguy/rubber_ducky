"""Finished and unfinished reviews for the dataset tests."""

from pathlib import Path

from rubber_ducky_protocol.models import (
    EscalationSummary,
    HumanDecision,
    ReviewResponse,
)

from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.plan.models import PlanReviewRequest
from rubber_ducky.plan.service import PlanReviewService

REQUEST = {
    "task_id": "DATA",
    "title": "Collect",
    "proposed_solution": "Mail pat@example.com about it.",
}
DIFF = '+api_key = "abcdef123456"\n+x = 1'
PLAN = {
    "objective": "Collect.",
    "steps": [{"id": "P1", "description": "Do it."}],
    "acceptance_criteria": ["Done."],
}
DECISION = HumanDecision(outcome="sided_with_reviewer", decision="Fix it.")
METADATA = {"provider": "local", "model": "reviewer-1", "output_tokens": "7"}


def start(workspace: Path, thread: str = "thread") -> CodeReviewService:
    service = CodeReviewService(workspace)
    service.start(thread, thread, ReviewRequest(**REQUEST, relevant_diff=DIFF))
    return service


def approval(suggestion: bool = False) -> ReviewResponse:
    concerns = [{"id": "S1", "kind": "suggestion", "text": "Rename x."}]
    return ReviewResponse(
        round=1,
        position="AGREE",
        suggestions=concerns if suggestion else [],
        verdict="APPROVE",
    )


def approved(workspace: Path, thread: str = "thread", suggestion: bool = False):
    service = start(workspace, thread)
    service.submit(thread, "review-1", approval(suggestion), metadata=METADATA)
    return service


def approved_plan(workspace: Path, thread: str = "plan"):
    service = PlanReviewService(workspace)
    service.start(thread, thread, PlanReviewRequest(**REQUEST, plan=PLAN))
    service.submit(thread, "review-1", approval())
    return service


def escalated(workspace: Path, thread: str = "thread"):
    service = start(workspace, thread)
    concern = {"id": "B1", "kind": "blocking", "text": "A key in the diff."}
    service.submit(
        thread,
        "review-1",
        ReviewResponse(
            round=1,
            position="DISAGREE",
            blocking_concerns=[concern],
            verdict="ESCALATE",
        ),
        metadata=METADATA,
    )
    service.submit(
        thread,
        "summary",
        EscalationSummary(
            unresolved_blocking_concerns=[{"concern_id": "B1", "status": "Open."}],
            worker_position="Fine.",
            reviewer_position="Not fine.",
            decision_needed="Is it?",
        ),
    )
    return service
