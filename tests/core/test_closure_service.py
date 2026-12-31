"""The closure check through the service, the command line and MCP."""

import asyncio
import json
from hashlib import sha256
from pathlib import Path

import pytest
from langchain_core.runnables import RunnableLambda

from rubber_ducky.adr.cli import main as adr_main
from rubber_ducky.code.cli import main as code_main
from rubber_ducky.code.models import CodeReviewState, Rebuttal, ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.adapters import ReviewerAdapter
from rubber_ducky.core.persistence import sqlite_review_checkpointer
from rubber_ducky.core.reviewer_config import ReviewerModelConfig
from rubber_ducky.mcp_server import server
from rubber_ducky.plan.service import PlanReviewService
from rubber_ducky_protocol.lifecycle import InvalidTransition, ReviewStatus, start_review
from rubber_ducky_protocol.models import ClosureResponse, ReviewResponse
from tests.adr.support import adr_markdown, evidence_json

CONFIG = ReviewerModelConfig(provider="local", model="reviewer-1")
APPROVAL = {
    "findings": [{"concern_id": "B1", "reason": "The guard is there.", "resolved": True}],
    "verdict": "APPROVE",
}


class Reviewer:
    """Answers with the given objects, and stands in for its own factory."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.schemas: list[type] = []

    def create(self, _config, environment=None):
        return self

    def with_structured_output(self, schema: type):
        self.schemas.append(schema)
        return RunnableLambda(self._answer)

    def _answer(self, messages) -> object:
        self.prompts.append("\n".join(message.content for message in messages))
        return self.answers.pop(0)


def review(round_number: int) -> ReviewResponse:
    raised = [{"id": "B1", "kind": "blocking", "text": "No guard."}]
    return ReviewResponse(
        round=round_number,
        position="DISAGREE",
        blocking_concerns=raised if round_number == 1 else [],
        verdict="REVISE",
    )


def fix(round_number: int, requesting: str) -> Rebuttal:
    return Rebuttal(
        round=round_number,
        position="AGREE",
        blocking_responses=[
            {"concern_id": "B1", "disposition": "ACCEPT", "reason": "It was missing."}
        ],
        revised_diff=f"+guard = {round_number}",
        requesting=requesting,
    )


def awaiting_closure(workspace: Path) -> CodeReviewService:
    service = CodeReviewService(workspace)
    request = ReviewRequest(
        task_id="CLOSE", title="Guard", proposed_solution="Add it.", relevant_diff="+x"
    )
    service.start("thread", "guard", request)
    for number in (1, 2, 3):
        service.submit("thread", f"review-{number}", review(number))
        requesting = "CLOSURE-CHECK" if number == 3 else "RE-REVIEW"
        service.submit("thread", f"fix-{number}", fix(number, requesting))
    return service


def test_the_reviewer_model_checks_the_last_fixes(tmp_path: Path) -> None:
    service = awaiting_closure(tmp_path)
    reviewer = Reviewer(APPROVAL)

    state = service.generate_review("thread", "closure", CONFIG, factory=reviewer)

    assert state.status is ReviewStatus.APPROVED
    assert reviewer.schemas == [ClosureResponse]
    (prompt,) = reviewer.prompts
    assert "findings must answer exactly: B1." in prompt
    assert "You cannot raise new concerns here." in prompt
    assert "+guard = 3" in prompt
    assert "blocking_concerns and suggestions contain ONLY" not in prompt

    stored = service.store.load_history("thread").events[-1]
    assert stored.metadata["model"] == "reviewer-1"
    assert CodeReviewService(tmp_path).status("thread") == state
    log = (tmp_path / "rubber_ducky" / "CLOSE-guard.md").read_text()
    assert "## Closure Response\n" in log
    assert "B1: resolved — The guard is there." in log


def test_a_repeated_check_does_not_call_the_model_again(tmp_path: Path) -> None:
    service = awaiting_closure(tmp_path)
    first = service.generate_review(
        "thread", "closure", CONFIG, factory=Reviewer(APPROVAL)
    )

    assert first == service.generate_review(
        "thread", "closure", CONFIG, factory=Reviewer()
    )


def test_an_answer_that_misses_a_concern_is_asked_for_again(tmp_path: Path) -> None:
    service = awaiting_closure(tmp_path)
    wrong = {"findings": [{**APPROVAL["findings"][0], "concern_id": "B2"}]}
    reviewer = Reviewer({**wrong, "verdict": "APPROVE"}, APPROVAL)

    state = service.generate_review("thread", "closure", CONFIG, factory=reviewer)

    assert state.status is ReviewStatus.APPROVED
    assert "expected ('B1',), got ('B2',)" in reviewer.prompts[1]
    assert "New concern IDs" not in reviewer.prompts[1]


def test_a_refused_check_is_kept_and_leaves_the_review_waiting(tmp_path: Path) -> None:
    service = awaiting_closure(tmp_path)
    contradiction = {**APPROVAL, "verdict": "ESCALATE"}

    with pytest.raises(ValueError):
        service.generate_review(
            "thread",
            "closure",
            CONFIG,
            factory=Reviewer(contradiction, contradiction),
        )

    assert service.status("thread").status is ReviewStatus.AWAITING_CLOSURE_RESPONSE
    (kept,) = tmp_path.rglob("rejected-review-closure-*.json")
    assert json.loads(kept.read_text())["round"] == 3


def test_a_lost_checkpoint_is_rebuilt_after_a_check(tmp_path: Path) -> None:
    service = awaiting_closure(tmp_path)
    state = service.submit(
        "thread", "closure", ClosureResponse.model_validate(APPROVAL)
    )
    with sqlite_review_checkpointer(
        service.database_path, service.checkpoint_types
    ) as saver:
        saver.delete_thread("thread")

    assert service.status("thread") == state


def test_the_reviewer_is_not_asked_before_the_worker_requests_a_check(tmp_path) -> None:
    service = awaiting_closure(tmp_path)
    state = service.submit(
        "thread", "closure", ClosureResponse.model_validate(APPROVAL)
    )

    with pytest.raises(InvalidTransition, match="approved"):
        ReviewerAdapter(Reviewer(APPROVAL)).review(state)


def test_the_command_line_records_a_handwritten_check(tmp_path: Path, capsys) -> None:
    awaiting_closure(tmp_path)
    path = tmp_path / "closure.json"
    path.write_text(json.dumps(APPROVAL))
    command = ["--workspace", str(tmp_path)]

    assert code_main([*command, "status", "thread"]) == 0
    assert json.loads(capsys.readouterr().out)["expected_event"] == "closure_response"
    arguments = ["respond-closure", "thread", "closure", "--input", str(path)]
    assert code_main([*command, *arguments]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"]["status"] == "approved"
    assert result["expected_event"] is None


def call(name: str, **arguments):
    return asyncio.run(server.call_tool(name, arguments)).structured_content


def test_mcp_records_a_check_of_code(tmp_path: Path) -> None:
    awaiting_closure(tmp_path)

    result = call(
        "rubber_ducky_code_respond_closure",
        workspace=str(tmp_path),
        thread_id="thread",
        event_id="closure",
        response=APPROVAL,
    )

    assert result["state"]["status"] == "approved"


def test_mcp_records_a_check_of_a_plan(tmp_path: Path) -> None:
    plan = {
        "objective": "Guard it.",
        "steps": [{"id": "P1", "description": "Add the guard."}],
        "acceptance_criteria": ["It is guarded."],
    }
    common = {"workspace": str(tmp_path), "thread_id": "thread"}
    request = {
        "task_id": "CLOSE",
        "title": "Guard",
        "proposed_solution": "Add it.",
        "plan": plan,
    }
    call("rubber_ducky_plan_start", **common, slug="guard", request=request)
    for number in (1, 2, 3):
        call(
            "rubber_ducky_plan_respond",
            **common,
            event_id=f"review-{number}",
            response=review(number).model_dump(mode="json"),
        )
        answer = fix(number, "CLOSURE-CHECK" if number == 3 else "RE-REVIEW")
        call(
            "rubber_ducky_plan_rebut",
            **common,
            event_id=f"fix-{number}",
            rebuttal={
                **answer.model_dump(mode="json", exclude={"revised_diff"}),
                "revised_plan": plan,
            },
        )

    result = call(
        "rubber_ducky_plan_respond_closure",
        **common,
        event_id="closure",
        response=APPROVAL,
    )

    assert result["state"]["status"] == "approved"
    assert PlanReviewService(tmp_path).status("thread").closure_response is not None


def test_an_adr_check_is_recorded_from_a_separate_reviewer(tmp_path, capsys) -> None:
    markdown = adr_markdown()
    evidence = evidence_json(markdown)
    common = {"workspace": str(tmp_path), "thread_id": "thread"}

    def reference(name: str) -> dict:
        return {
            "schema_version": "1.0",
            "relative_path": f"CLOSE-guard/artifacts/{name}-evidence.json",
            "sha256": sha256(evidence.encode()).hexdigest(),
        }

    adr = {"adr_markdown": markdown, "adr_sha256": sha256(markdown.encode()).hexdigest()}
    request = {
        "task_id": "CLOSE",
        "title": "Guard",
        "proposed_solution": "Add it.",
        **adr,
        "repository_revision": "abc123",
        "evidence": reference("round-1-request"),
    }
    call(
        "rubber_ducky_adr_start",
        **common,
        slug="guard",
        request=request,
        evidence_json=evidence,
    )
    for number in (1, 2, 3):
        call(
            "rubber_ducky_adr_respond",
            **common,
            event_id=f"review-{number}",
            response=review(number).model_dump(mode="json"),
        )
        answer = fix(number, "CLOSURE-CHECK" if number == 3 else "RE-REVIEW")
        result = call(
            "rubber_ducky_adr_rebut",
            **common,
            event_id=f"fix-{number}",
            rebuttal={
                **answer.model_dump(mode="json", exclude={"revised_diff"}),
                **{f"revised_{key}": value for key, value in adr.items()},
                "repository_revision": "abc123",
                "revised_evidence": reference(f"round-{number}-fix-{number}"),
            },
            evidence_json=evidence,
        )
    assert result["expected_event"] == "closure_response"

    path = tmp_path / "closure.json"
    path.write_text(json.dumps(APPROVAL))
    arguments = ["respond-closure", "thread", "closure", "--input", str(path)]
    assert adr_main(["--workspace", str(tmp_path), *arguments]) == 0
    assert json.loads(capsys.readouterr().out)["state"]["status"] == "approved"

    # A repeat is safe, over MCP as well.
    again = call(
        "rubber_ducky_adr_respond_closure",
        **common,
        event_id="closure",
        response=APPROVAL,
    )
    assert again["state"]["status"] == "approved"


def test_a_checkpoint_only_names_a_closure_response_when_there_is_one() -> None:
    """Versions before 0.7.0 refuse a checkpoint with fields they don't know."""

    request = ReviewRequest(
        task_id="CLOSE", title="Guard", proposed_solution="Add it.", relevant_diff="+x"
    )
    state = start_review(request, state_cls=CodeReviewState)

    assert "closure_response" not in state.model_dump()
    assert "closure_response" not in state.model_dump(mode="json")
