import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from rubber_ducky.code.cli import main as code_main
from rubber_ducky.code.models import Rebuttal
from rubber_ducky.dataset.capture import capture_finished
from rubber_ducky.dataset.corpus import locked
from rubber_ducky.mcp_server import server
from rubber_ducky_protocol.models import HumanDecision, ReviewResponse
from tests.dataset.support import (
    DECISION,
    approval,
    approved,
    approved_plan,
    escalated,
    start,
)


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "data" / "corpus.jsonl"
    monkeypatch.setenv("RUBBER_DUCKY_DATASET_CAPTURE", "all")
    monkeypatch.setenv("RUBBER_DUCKY_DATASET_PATH", str(path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return path


def entries(corpus: Path) -> list[dict]:
    if not corpus.exists():
        return []
    return [json.loads(line) for line in corpus.read_text().splitlines()]


def capture(service, thread: str = "thread") -> None:
    capture_finished(lambda: service, thread, service.status(thread))


def test_an_entry_holds_the_whole_review(tmp_path: Path, corpus: Path) -> None:
    capture(escalated(tmp_path))

    (entry,) = entries(corpus)
    assert entry["domain"] == "code"
    assert entry["reviewer"] == {"provider": "local", "model": "reviewer-1"}
    assert entry["request"]["payload"] == '+api_key = "[secret]"\n+x = 1'
    assert entry["request"]["proposed_solution"] == "Mail [email] about it."
    assert [item["type"] for item in entry["conversation"]] == [
        "review_response",
        "escalation_summary",
    ]
    first = entry["conversation"][0]
    assert first["blocking_concerns"][0]["text"] == "A key in the diff."
    assert first["metadata"]["output_tokens"] == "7"
    assert first["created_at"]
    assert entry["labels"] == {
        "rounds": 1,
        "issues_found": 1,
        "blocking_count": 1,
        "closure_check": False,
        "escalated": True,
        "final_status": "escalated",
        "resolved_by": None,
        "human_decision": None,
    }
    assert entry["timing"]["total_seconds"] >= 0
    assert entry["privacy"] == {
        "scrubbed": True,
        "replacements": 2,
        "payload": "full",
    }
    assert corpus.stat().st_mode & 0o077 == 0
    assert corpus.parent.stat().st_mode & 0o077 == 0


def test_a_decision_replaces_the_entry_of_the_escalation(tmp_path, corpus) -> None:
    capture(approved(tmp_path, "before"), "before")
    service = escalated(tmp_path)
    capture(service)
    capture(approved(tmp_path, "after"), "after")

    service.submit("thread", "decision", DECISION)
    capture(service)

    statuses = [entry["labels"]["final_status"] for entry in entries(corpus)]
    assert statuses == ["approved", "resolved", "approved"]
    labels = entries(corpus)[1]["labels"]
    assert labels["resolved_by"] == "human"
    assert labels["human_decision"]["outcome"] == "sided_with_reviewer"


def test_capturing_again_changes_nothing(tmp_path: Path, corpus: Path) -> None:
    service = approved(tmp_path)
    capture(service)
    before = corpus.read_bytes()

    capture(service)

    assert corpus.read_bytes() == before


def test_an_unfinished_review_is_not_collected(tmp_path: Path, corpus: Path) -> None:
    capture(start(tmp_path))

    assert not corpus.exists()


def test_issues_only_leaves_out_reviews_without_any(
    tmp_path: Path, corpus: Path, monkeypatch
) -> None:
    monkeypatch.setenv("RUBBER_DUCKY_DATASET_CAPTURE", "issues_only")
    capture(approved(tmp_path, "clean"), "clean")
    capture(approved(tmp_path, "suggestion", suggestion=True), "suggestion")

    assert [entry["labels"]["issues_found"] for entry in entries(corpus)] == [1]


def test_off_writes_nothing(tmp_path: Path, corpus: Path, monkeypatch) -> None:
    monkeypatch.setenv("RUBBER_DUCKY_DATASET_CAPTURE", "off")

    capture(approved(tmp_path))

    assert not corpus.parent.exists()


def test_scrubbing_can_be_turned_off_and_payloads_left_out(tmp_path, corpus) -> None:
    config = tmp_path / "config" / "rubber_ducky" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"dataset": {"scrub": False, "payload": "hash"}}))

    capture(approved(tmp_path))

    request = entries(corpus)[0]["request"]
    assert request["proposed_solution"] == "Mail pat@example.com about it."
    assert request["payload"].startswith("sha256:")


def test_projects_can_write_at_the_same_time(tmp_path: Path, corpus: Path) -> None:
    services = [approved(tmp_path / str(number)) for number in range(12)]
    # Same thread name and request everywhere; the start times tell them apart.
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(capture, services))

    assert len({entry["id"] for entry in entries(corpus)}) == 12


def test_a_line_cut_short_by_a_crash_does_not_spoil_the_next(tmp_path, corpus) -> None:
    corpus.parent.mkdir()
    corpus.write_text('{"id": "half')

    capture(approved(tmp_path))

    lines = corpus.read_text().splitlines()
    assert lines[0] == '{"id": "half'
    assert json.loads(lines[1])["domain"] == "code"


@pytest.mark.parametrize("problem", ["settings", "path"])
def test_a_failed_capture_does_not_fail_the_review(
    tmp_path: Path, corpus: Path, monkeypatch, caplog, problem: str
) -> None:
    if problem == "settings":
        monkeypatch.setenv("RUBBER_DUCKY_DATASET_CAPTURE", "sometimes")
    else:
        corpus.parent.write_text("a file where the folder should be")

    capture(approved(tmp_path))

    assert "not added to the dataset" in caplog.text


def test_the_command_line_collects_finished_reviews(tmp_path, corpus, capsys) -> None:
    start(tmp_path)
    path = tmp_path / "response.json"
    path.write_text(approval().model_dump_json())

    arguments = ["respond", "thread", "review-1", "--input", str(path)]
    assert code_main(["--workspace", str(tmp_path), *arguments]) == 0

    assert json.loads(capsys.readouterr().out)["state"]["status"] == "approved"
    assert len(entries(corpus)) == 1


def test_mcp_collects_finished_code_and_plan_reviews(tmp_path, corpus) -> None:
    start(tmp_path)
    approved_plan(tmp_path)
    for mode, thread in (("code", "thread"), ("plan", "plan")):
        arguments = {
            "workspace": str(tmp_path),
            "thread_id": thread,
            "event_id": "review-1",
            "response": approval().model_dump(mode="json"),
        }
        asyncio.run(server.call_tool(f"rubber_ducky_{mode}_respond", arguments))

    assert [entry["domain"] for entry in entries(corpus)] == ["code", "plan"]


def test_nothing_that_was_scrubbed_is_left_in_another_field(tmp_path, corpus) -> None:
    service = escalated(tmp_path)
    decision = HumanDecision(outcome="other", decision="Ask pat@example.com.")
    service.submit("thread", "decision", decision)

    capture(service)

    assert "pat@example.com" not in corpus.read_text()
    assert entries(corpus)[0]["labels"]["human_decision"]["decision"] == "Ask [email]."


def test_a_review_that_cannot_be_opened_again_is_still_a_success(
    tmp_path: Path, corpus: Path, caplog
) -> None:
    def broken():
        raise sqlite3.OperationalError("database is locked")

    service = approved(tmp_path)
    capture_finished(broken, "thread", service.status("thread"))

    assert "database is locked" in caplog.text


def test_a_linked_corpus_stays_linked(tmp_path: Path, corpus: Path) -> None:
    target = tmp_path / "elsewhere.jsonl"
    target.touch()
    corpus.parent.mkdir()
    corpus.symlink_to(target)

    capture(approved(tmp_path))

    assert corpus.is_symlink()
    assert len(entries(target)) == 1


def test_a_busy_corpus_does_not_hold_up_a_review(
    tmp_path: Path, corpus: Path, monkeypatch, caplog
) -> None:
    monkeypatch.setattr("rubber_ducky.core.file_lock.LOCK_TIMEOUT_SECONDS", 0.1)
    with locked(corpus):
        capture(approved(tmp_path))

    assert "in use" in caplog.text
    assert not corpus.exists()


def test_a_decision_made_while_waiting_for_the_corpus_is_kept(
    tmp_path: Path, corpus: Path, monkeypatch
) -> None:
    service = escalated(tmp_path)

    @contextmanager
    def locked_after_a_decision(path: Path):
        with locked(path):
            service.submit("thread", "decision", DECISION)
            yield

    monkeypatch.setattr(
        "rubber_ducky.dataset.capture.corpus.locked", locked_after_a_decision
    )
    capture(service)

    (entry,) = entries(corpus)
    assert entry["labels"]["final_status"] == "resolved"


def test_scrubbing_does_not_hold_the_lock(tmp_path, corpus, monkeypatch) -> None:
    service = escalated(tmp_path)

    def scrub_while_another_project_writes(value):
        with locked(corpus):
            return value, 0

    corpus.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "rubber_ducky.dataset.entry.scrub", scrub_while_another_project_writes
    )
    capture(service)

    assert len(entries(corpus)) == 1


def test_looking_at_a_finished_review_does_not_collect_it(tmp_path, corpus) -> None:
    escalated(tmp_path)

    approved_plan(tmp_path).submit("plan", "review-1", approval())

    assert code_main(["--workspace", str(tmp_path), "status", "thread"]) == 0
    for mode, thread in (("code", "thread"), ("plan", "plan")):
        arguments = {"workspace": str(tmp_path), "thread_id": thread}
        asyncio.run(server.call_tool(f"rubber_ducky_{mode}_status", arguments))

    assert entries(corpus) == []


OTHER_DATA = '{"schema_version": 1, "id": "sample-1", "labels": ["positive"]}\n'


@pytest.mark.parametrize(
    "content",
    ["my notes\n", '{\n  "reviewer": {}\n}\n', '{"reviewer": {}}', "\n\nx", OTHER_DATA],
)
def test_a_file_that_is_no_dataset_stays_as_it_is(
    tmp_path: Path, corpus: Path, caplog, content: str
) -> None:
    corpus.parent.mkdir()
    corpus.write_text(content)

    capture(approved(tmp_path))

    assert corpus.read_text() == content
    assert "is not a dataset" in caplog.text


def test_a_withdrawn_review_was_resolved_by_nobody(
    tmp_path: Path, corpus: Path
) -> None:
    service = start(tmp_path)
    concern = {"id": "B1", "kind": "blocking", "text": "A key in the diff."}
    service.submit(
        "thread",
        "review-1",
        ReviewResponse(
            round=1,
            position="DISAGREE",
            blocking_concerns=[concern],
            verdict="REVISE",
        ),
    )
    answer = {"concern_id": "B1", "disposition": "DISPUTE", "reason": "No."}
    service.submit(
        "thread",
        "withdraw",
        Rebuttal(
            round=1,
            position="DISAGREE",
            blocking_responses=[answer],
            revised_diff="UNCHANGED",
            requesting="WITHDRAWN",
        ),
    )

    capture(service)

    (entry,) = entries(corpus)
    assert entry["labels"]["final_status"] == "withdrawn"
    assert entry["labels"]["resolved_by"] is None
