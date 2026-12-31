"""Results folders filled by hand."""

from pathlib import Path

from rubber_ducky.core.usage import ReviewUsage
from rubber_ducky.measure.store import (
    ModelChoice,
    ResultsStore,
    ReviewRecord,
    RunCase,
    RunSettings,
)
from rubber_ducky_protocol.models import ReviewResponse

USAGE = ReviewUsage(
    model_calls=1,
    input_tokens=100,
    output_tokens=10,
    cache_read_tokens=0,
    cache_write_tokens=0,
)


def run_case(case_id: str, group: str, *bug_ids: str) -> RunCase:
    return RunCase(id=case_id, group=group, bugs={item: f"Is {item}." for item in bug_ids})


def settings(*cases: RunCase, **changes) -> RunSettings:
    return RunSettings(
        **{
            "rubber_ducky_version": "0.6.0",
            "case_set_name": "example",
            "case_set_version": 1,
            "case_set_digest": "digest",
            "repeat": 1,
            "reviewer": ModelChoice(provider="local", model="reviewer", options={}),
            "matcher": ModelChoice(provider="local", model="matcher", options={}),
            "matcher_prompt_sha256": "prompt",
            "cases": cases
            or (run_case("one", "escaped", "bug"), run_case("two", "clean")),
            **changes,
        }
    )


def new_store(folder: Path, *cases: RunCase, **changes) -> ResultsStore:
    return ResultsStore.create_or_continue(folder, settings(*cases, **changes))


def answer(blocking: int = 0, suggestions: int = 0) -> ReviewResponse:
    return ReviewResponse(
        round=1,
        position="PARTIAL" if blocking else "AGREE",
        blocking_concerns=[
            {"id": f"B{number}", "kind": "blocking", "text": f"Blocking {number}."}
            for number in range(1, blocking + 1)
        ],
        suggestions=[
            {"id": f"S{number}", "kind": "suggestion", "text": f"Suggestion {number}."}
            for number in range(1, suggestions + 1)
        ],
        verdict="REVISE" if blocking else "APPROVE",
    )


def save(
    store: ResultsStore,
    case_id: str,
    blocking=(),
    suggestions=(),
    *,
    repeat: int = 1,
    usage: ReviewUsage = USAGE,
) -> list[int]:
    """Save a finished review; give the bug ID, None or "unjudged" per concern.

    Returns the judgement IDs, blocking concerns first.
    """

    store.save_review(
        ReviewRecord(case_id, repeat, None, None, usage),
        answer(len(blocking), len(suggestions)),
    )
    ids = [
        item.id
        for item in store.judgements()
        if (item.case_id, item.repeat) == (case_id, repeat)
    ]
    for judgement_id, bug_id in zip(ids, [*blocking, *suggestions], strict=True):
        if bug_id != "unjudged":
            outcome = "none" if bug_id is None else "bug"
            store.save_match(judgement_id, outcome, bug_id, "Because.", USAGE)
    return ids


def save_failure(
    store: ResultsStore, case_id: str, *, repeat: int = 1, usage: ReviewUsage = USAGE
) -> None:
    store.save_review(
        ReviewRecord(case_id, repeat, "ValidationError", "bad answer", usage), None
    )
