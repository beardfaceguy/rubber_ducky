"""Recording what the human operator decided about an escalated review."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from rubber_ducky.code.cli import main as code_main
from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.persistence import sqlite_review_checkpointer
from rubber_ducky.core.workflow import build_review_graph, record_human_decision
from rubber_ducky.mcp_server import server
from rubber_ducky.plan.cli import main as plan_main
from rubber_ducky.plan.models import PlanReviewRequest
from rubber_ducky.plan.service import PlanReviewService
from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewStatus,
    expected_event_type,
)
from rubber_ducky_protocol.models import (
    EscalationSummary,
    HumanDecision,
    ReviewResponse,
)

DECISION = {"outcome": "sided_with_worker", "decision": "The guard is not needed."}
REQUEST = {"task_id": "DECIDE", "title": "Guard", "proposed_solution": "Skip it."}
PLAN = {
    "objective": "Skip it.",
    "steps": [{"id": "P1", "description": "Do nothing."}],
    "acceptance_criteria": ["Nothing changed."],
}


def escalated(service, request):
    service.start("thread", "guard", request)
    response = ReviewResponse(
        round=1,
        position="DISAGREE",
        blocking_concerns=[{"id": "B1", "kind": "blocking", "text": "No guard."}],
        verdict="ESCALATE",
    )
    service.submit("thread", "review-1", response)
    summary = EscalationSummary(
        unresolved_blocking_concerns=[{"concern_id": "B1", "status": "Open."}],
        worker_position="Not needed.",
        reviewer_position="Needed.",
        decision_needed="Is it?",
    )
    service.submit("thread", "summary", summary)
    return service


def code_review(workspace: Path) -> CodeReviewService:
    request = ReviewRequest(**REQUEST, relevant_diff="+x")
    return escalated(CodeReviewService(workspace), request)


def plan_review(workspace: Path) -> PlanReviewService:
    request = PlanReviewRequest(**REQUEST, plan=PLAN)
    return escalated(PlanReviewService(workspace), request)


def test_a_decision_ends_an_escalated_review(tmp_path: Path) -> None:
    service = code_review(tmp_path)
    decision = HumanDecision(**DECISION)

    state = service.submit("thread", "decision", decision)

    assert state.status is ReviewStatus.RESOLVED
    assert state.human_decision == decision
    assert expected_event_type(state.status) is None
    assert service.submit("thread", "decision", decision) == state
    assert CodeReviewService(tmp_path).status("thread") == state
    log = (tmp_path / "rubber_ducky" / "DECIDE-guard.md").read_text()
    assert log.count("## Human Decision\n") == 1
    assert "**Outcome:** sided with the worker\n" in log
    assert "The guard is not needed." in log


def test_a_lost_checkpoint_is_rebuilt_after_a_decision(tmp_path: Path) -> None:
    service = code_review(tmp_path)
    state = service.submit("thread", "decision", HumanDecision(**DECISION))
    with sqlite_review_checkpointer(
        service.database_path, service.checkpoint_types
    ) as saver:
        saver.delete_thread("thread")

    assert service.status("thread") == state


def test_only_an_escalated_review_can_be_decided_and_only_once(tmp_path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("thread", "guard", ReviewRequest(**REQUEST, relevant_diff="+x"))
    decision = HumanDecision(**DECISION)
    with pytest.raises(InvalidTransition, match="awaiting_review_response"):
        service.submit("thread", "early", decision)

    decided = code_review(tmp_path / "other")
    decided.submit("thread", "decision", decision)
    with pytest.raises(InvalidTransition, match="resolved"):
        decided.submit("thread", "second", decision)


@pytest.mark.parametrize(
    "fields", [{**DECISION, "decision": " "}, {**DECISION, "outcome": "undecided"}]
)
def test_a_decision_needs_words_and_a_known_outcome(fields: dict) -> None:
    with pytest.raises(ValidationError):
        HumanDecision(**fields)


@pytest.mark.parametrize(
    ("make", "main"), [(code_review, code_main), (plan_review, plan_main)]
)
def test_the_command_line_records_a_decision(tmp_path, capsys, make, main) -> None:
    make(tmp_path)
    path = tmp_path / "decision.json"
    path.write_text(json.dumps(DECISION))

    arguments = ["resolve", "thread", "decision", "--input", str(path)]
    assert main(["--workspace", str(tmp_path), *arguments]) == 0
    assert json.loads(capsys.readouterr().out)["state"]["status"] == "resolved"


@pytest.mark.parametrize(
    ("make", "mode"), [(code_review, "code"), (plan_review, "plan")]
)
def test_mcp_records_a_decision(tmp_path: Path, make, mode: str) -> None:
    make(tmp_path)
    arguments = {
        "workspace": str(tmp_path),
        "thread_id": "thread",
        "event_id": "decision",
        "decision": DECISION,
    }

    result = asyncio.run(server.call_tool(f"rubber_ducky_{mode}_resolve", arguments))

    assert result.structured_content["state"]["status"] == "resolved"


def test_agents_are_told_not_to_decide_themselves() -> None:
    tools = {tool.name: tool.description for tool in asyncio.run(server.list_tools())}

    for mode in ("code", "plan"):
        assert "Never decide yourself" in tools[f"rubber_ducky_{mode}_resolve"]
    assert "rubber_ducky_adr_resolve" not in tools
    assert "*_resolve" in server.instructions


def test_every_event_and_the_start_get_a_time(tmp_path: Path) -> None:
    before = datetime.now(UTC)
    service = code_review(tmp_path)
    history = service.store.load_history("thread")

    times = [history.created_at, *(event.created_at for event in history.events)]
    assert times == sorted(times)
    assert before <= times[0] and times[-1] <= datetime.now(UTC)
    assert times[0].utcoffset() == timedelta(0)

    service.submit("thread", "summary", history.events[-1].event)
    assert service.store.load_history("thread") == history


def _remove_times(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute("ALTER TABLE review_events DROP COLUMN created_at")
        connection.execute("ALTER TABLE reviews DROP COLUMN created_at")


def test_reviews_from_before_times_are_read_and_continued(tmp_path: Path) -> None:
    database = code_review(tmp_path).database_path
    _remove_times(database)

    service = CodeReviewService(tmp_path)
    service.submit("thread", "decision", HumanDecision(**DECISION))
    history = service.store.load_history("thread")

    assert history.created_at is None
    assert [event.created_at is None for event in history.events] == [True, True, False]


def test_two_processes_can_upgrade_a_journal_at_once(tmp_path: Path) -> None:
    database = code_review(tmp_path).database_path
    for _ in range(10):
        _remove_times(database)
        with ThreadPoolExecutor(8) as pool:
            stores = pool.map(lambda _: CodeReviewService(tmp_path).store, range(8))
            assert len(list(stores)) == 8


def test_a_review_without_a_decision_does_not_name_one(tmp_path: Path) -> None:
    """Versions before 0.8.0 refuse a checkpoint with fields they don't know."""

    state = code_review(tmp_path).status("thread")

    assert "human_decision" not in state.model_dump()


def test_a_decision_another_process_just_applied_is_not_an_error(tmp_path) -> None:
    service = code_review(tmp_path)
    decision = HumanDecision(**DECISION)
    state = service.submit("thread", "decision", decision)
    config = {"configurable": {"thread_id": "thread"}}

    with sqlite_review_checkpointer(
        service.database_path, service.checkpoint_types
    ) as saver:
        graph = build_review_graph(
            saver,
            state_cls=service.state_model,
            additional_types=service.checkpoint_types,
        )
        record_human_decision(graph, config, decision)

        assert graph.get_state(config).values["review"] == state
