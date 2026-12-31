"""The everyday report, read from real journals."""

import sqlite3
from hashlib import sha256

import pytest

from rubber_ducky.adr.models import AdrEvidenceReference, AdrReviewRequest
from rubber_ducky.code.models import Rebuttal
from rubber_ducky.core.persistence import SqliteReviewStore
from rubber_ducky.core.usage import ReviewUsage
from rubber_ducky.measure.report import JournalNotFound, build_report
from rubber_ducky.measure.tokens import summarize_tokens
from rubber_ducky.plan.models import PlanDocument, PlanReviewRequest, PlanStep
from rubber_ducky.plan.service import PlanReviewService
from rubber_ducky_protocol.models import ClosureResponse
from tests.adr.support import adr_markdown
from tests.measure.journal_support import (
    journal_with_every_outcome,
    journal_with_one_approved_review,
    journal_with_unanswered_concern,
    metadata,
    rebuttal,
    response,
    start,
)


def test_each_concern_is_counted_once_by_how_it_ended(tmp_path) -> None:
    journal_with_every_outcome(tmp_path)
    journal_with_unanswered_concern(tmp_path)

    (group,) = build_report([tmp_path])["groups"]

    assert group["reviews"] == 2
    assert group["concerns"] == {
        "raised": 6,
        "accepted": 2,
        "dropped_after_dispute": 1,
        "dropped_after_explanation": 1,
        "unresolved": 1,
        "unanswered": 1,
        "possible_false_alarms": 2,
        "possible_false_alarm_share": pytest.approx(2 / 6),
    }


def test_unknown_counts_are_left_out_and_counted() -> None:
    summary = summarize_tokens(
        [ReviewUsage(output_tokens=10), ReviewUsage(output_tokens=30), ReviewUsage()]
    )

    assert summary["output_tokens"] == {
        "median": 20,
        "total": 40,
        "known": 2,
        "unknown": 1,
    }
    assert summary["input_tokens"] == {
        "median": None,
        "total": None,
        "known": 0,
        "unknown": 3,
    }
    assert set(summary) == {
        "model_calls",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
    }


def fail(service, thread="thread", model="model-a", **counts) -> None:
    service.store.record_failed_generation(
        thread,
        "failed",
        provider="local",
        model=model,
        error_type="ValidationError",
        usage=ReviewUsage(model_calls=2, **counts),
    )


def test_a_failed_attempt_adds_to_its_reviews_tokens(tmp_path) -> None:
    journal_with_one_approved_review(tmp_path)
    fail(start(tmp_path), output_tokens=5)

    (group,) = build_report([tmp_path])["groups"]

    assert (group["reviews"], group["failed_generations"]) == (1, 1)
    assert group["tokens"]["output_tokens"]["median"] == 12
    assert group["tokens"]["model_calls"]["total"] == 3


def test_a_part_with_an_unknown_count_makes_the_sum_unknown(tmp_path) -> None:
    journal_with_one_approved_review(tmp_path)
    fail(start(tmp_path))

    (group,) = build_report([tmp_path])["groups"]

    assert group["tokens"]["output_tokens"] == {
        "median": None,
        "total": None,
        "known": 0,
        "unknown": 1,
    }


def test_a_model_that_only_failed_still_has_a_review(tmp_path) -> None:
    fail(start(tmp_path), output_tokens=5)

    (group,) = build_report([tmp_path])["groups"]

    assert (group["reviews"], group["failed_generations"]) == (1, 1)
    assert group["concerns"]["raised"] == 0
    assert group["concerns"]["possible_false_alarm_share"] is None


def test_two_models_in_one_review_are_reported_apart(tmp_path) -> None:
    service = start(tmp_path)
    service.submit(
        "thread", "review-1", response(raises=("B1",)), metadata=metadata("model-a")
    )
    service.submit("thread", "rebuttal-1", rebuttal(B1="DISPUTE"))
    service.submit(
        "thread",
        "review-2",
        response(2, resolves=("B1",)),
        metadata=metadata("model-b"),
    )

    first, second = build_report([tmp_path])["groups"]

    assert (first["model"], first["reviews"]) == ("model-a", 1)
    assert first["concerns"]["dropped_after_dispute"] == 1
    assert (second["model"], second["reviews"]) == ("model-b", 1)
    assert second["concerns"]["raised"] == 0


def test_code_plan_and_handwritten_reviews_are_reported_apart(tmp_path) -> None:
    journal_with_one_approved_review(tmp_path)
    start(tmp_path, "by-hand").submit("by-hand", "review-1", response())
    plans = PlanReviewService(tmp_path)
    plans.start(
        "plan",
        "plan",
        PlanReviewRequest(
            task_id="PLAN",
            title="Plan",
            proposed_solution="Do it.",
            plan=PlanDocument(
                objective="Do it.",
                steps=(PlanStep(id="P1", description="Do it."),),
                acceptance_criteria=("Done.",),
            ),
        ),
    )
    plans.submit("plan", "review-1", response(), metadata=metadata())

    groups = build_report([tmp_path])["groups"]

    assert [(group["mode"], group["provider"]) for group in groups] == [
        ("code", None),
        ("code", "local"),
        ("plan", "local"),
    ]
    assert groups[0]["model"] is None
    assert groups[0]["tokens"] is None


def test_adr_reviews_are_skipped_and_counted(tmp_path) -> None:
    database = journal_with_one_approved_review(tmp_path)
    markdown = adr_markdown()
    SqliteReviewStore(database, request_model=AdrReviewRequest).create_review(
        "adr",
        AdrReviewRequest(
            task_id="ADR-1",
            title="Decide",
            proposed_solution="Decide.",
            adr_markdown=markdown,
            adr_sha256=sha256(markdown.encode()).hexdigest(),
            repository_revision="abc123",
            evidence=AdrEvidenceReference(
                schema_version="1.0",
                relative_path="ADR-1-adr/artifacts/round-1-request-evidence.json",
                sha256="0" * 64,
            ),
        ),
        "adr",
    )

    report = build_report([tmp_path])

    assert report["skipped_adr_reviews"] == 1
    assert [group["mode"] for group in report["groups"]] == ["code"]


def test_a_journal_from_before_token_counts_is_read(tmp_path) -> None:
    database = journal_with_one_approved_review(tmp_path)
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE failed_generations")
        connection.execute("ALTER TABLE review_events DROP COLUMN metadata_json")

    (group,) = build_report([tmp_path])["groups"]

    assert (group["provider"], group["reviews"]) == (None, 1)


def test_the_same_workspace_twice_counts_once(tmp_path) -> None:
    journal_with_one_approved_review(tmp_path)

    report = build_report([tmp_path, tmp_path / "."])

    assert report["workspaces"] == [str(tmp_path)]
    assert report["groups"][0]["reviews"] == 1


def test_two_workspaces_are_added_up(tmp_path) -> None:
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        journal_with_one_approved_review(tmp_path / name)

    report = build_report([tmp_path / "one", tmp_path / "two"])

    assert report["groups"][0]["reviews"] == 2


def test_a_wrong_path_is_named_and_nothing_is_created(tmp_path) -> None:
    missing = tmp_path / "typo"

    with pytest.raises(JournalNotFound, match="typo"):
        build_report([missing])

    assert not missing.exists()


def test_the_report_works_while_a_review_is_being_written(tmp_path) -> None:
    database = journal_with_one_approved_review(tmp_path)
    writer = sqlite3.connect(database)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("DELETE FROM review_events")
    before = database.read_bytes()

    assert build_report([tmp_path])["groups"][0]["reviews"] == 1

    assert database.read_bytes() == before
    writer.close()


def test_the_closure_check_counts_toward_outcomes_and_tokens(tmp_path) -> None:
    service = start(tmp_path)
    counts = metadata(input_tokens=100, output_tokens=10)
    events = (
        response(raises=("B1", "B2")),
        rebuttal(B1="ACCEPT", B2="DISPUTE"),
        response(2, verdict="REVISE"),
        rebuttal(2, B1="ACCEPT", B2="DISPUTE"),
        response(3, verdict="REVISE"),
        rebuttal(3, "CLOSURE-CHECK", B1="ACCEPT", B2="DISPUTE"),
        ClosureResponse(
            findings=(
                {"concern_id": "B1", "reason": "Fixed.", "resolved": True},
                {"concern_id": "B2", "reason": "You are right.", "resolved": True},
            ),
            verdict="APPROVE",
        ),
    )
    for number, event in enumerate(events):
        service.submit(
            "thread",
            f"event-{number}",
            event,
            metadata=None if isinstance(event, Rebuttal) else counts,
        )

    (group,) = build_report([tmp_path])["groups"]

    assert group["concerns"]["accepted"] == 1
    assert group["concerns"]["dropped_after_dispute"] == 1
    assert group["concerns"]["unresolved"] == 0
    assert group["tokens"]["input_tokens"]["total"] == 400


def test_a_closure_check_that_escalates_leaves_its_open_concern(tmp_path) -> None:
    service = start(tmp_path)
    events = (
        response(raises=("B1", "B2")),
        rebuttal(B1="ACCEPT", B2="ACCEPT"),
        response(2, verdict="REVISE"),
        rebuttal(2, B1="ACCEPT", B2="ACCEPT"),
        response(3, verdict="REVISE"),
        rebuttal(3, "CLOSURE-CHECK", B1="ACCEPT", B2="DISPUTE"),
        ClosureResponse(
            findings=(
                {"concern_id": "B1", "reason": "Fixed.", "resolved": True},
                {"concern_id": "B2", "reason": "Still wrong.", "resolved": False},
            ),
            verdict="ESCALATE",
        ),
    )
    for number, event in enumerate(events):
        service.submit("thread", f"event-{number}", event)

    (group,) = build_report([tmp_path])["groups"]

    assert group["concerns"]["accepted"] == 1
    assert group["concerns"]["unresolved"] == 1
