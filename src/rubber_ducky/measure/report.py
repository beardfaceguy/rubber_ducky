"""The everyday report: how concerns ended, and tokens, from review journals.

Journals are opened read-only and read as plain JSON, so one written by any
version can be read and none is changed. ``SqliteReviewStore`` would write to
the file when it opens it.
"""

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rubber_ducky.core.usage import ReviewUsage
from rubber_ducky.measure.tokens import add_usages, summarize_tokens

_OUTCOMES = (
    "accepted",
    "dropped_after_dispute",
    "dropped_after_explanation",
    "unresolved",
    "unanswered",
)
_DROPPED = {
    "DISPUTE": "dropped_after_dispute",
    "CLARIFY": "dropped_after_explanation",
}

# Provider and model; both are None for a response written by hand.
_Reviewer = tuple[str | None, str | None]


class JournalNotFound(ValueError):
    """Raised when a workspace has no review journal."""


@dataclass
class _Group:
    reviews: int = 0
    failed_generations: int = 0
    outcomes: Counter[str] = field(default_factory=Counter)
    usages: list[ReviewUsage] = field(default_factory=list)


@dataclass
class _Thread:
    """What one review adds to each reviewer's group."""

    usages: dict[_Reviewer, list[ReviewUsage]] = field(
        default_factory=lambda: defaultdict(list)
    )
    failures: Counter[_Reviewer] = field(default_factory=Counter)
    raised_by: dict[str, _Reviewer] = field(default_factory=dict)
    last_answer: dict[str, str] = field(default_factory=dict)
    resolved: set[str] = field(default_factory=set)

    def outcome(self, concern_id: str) -> str:
        answer = self.last_answer.get(concern_id)
        if answer is None:
            return "unanswered"
        if answer == "ACCEPT":
            return "accepted"
        return _DROPPED[answer] if concern_id in self.resolved else "unresolved"


def build_report(workspaces: Sequence[Path]) -> dict[str, Any]:
    """Summarize the review journals of the workspaces, without changing them."""

    # A dict keeps the order and drops a workspace that was given twice.
    folders = list(dict.fromkeys(workspace.resolve() for workspace in workspaces))
    groups: dict[tuple[str, _Reviewer], _Group] = defaultdict(_Group)
    skipped = 0
    for folder in folders:
        skipped += _read_journal(folder, groups)
    return {
        "workspaces": [str(folder) for folder in folders],
        "skipped_adr_reviews": skipped,
        "groups": [
            _group_result(mode, reviewer, group)
            for (mode, reviewer), group in sorted(
                groups.items(),
                key=lambda item: (item[0][0], *(name or "" for name in item[0][1])),
            )
        ],
    }


def _group_result(mode: str, reviewer: _Reviewer, group: _Group) -> dict[str, Any]:
    provider, model = reviewer
    raised = group.outcomes.total()
    possible = sum(group.outcomes[name] for name in _DROPPED.values())
    return {
        "mode": mode,
        "provider": provider,
        "model": model,
        "reviews": group.reviews,
        "failed_generations": group.failed_generations,
        "concerns": {
            "raised": raised,
            **{name: group.outcomes[name] for name in _OUTCOMES},
            "possible_false_alarms": possible,
            "possible_false_alarm_share": possible / raised if raised else None,
        },
        "tokens": None if provider is None else summarize_tokens(group.usages),
    }


def _read_journal(folder: Path, groups: dict[tuple[str, _Reviewer], _Group]) -> int:
    """Add one journal's reviews to the groups; return how many ADRs it holds."""

    path = folder / "rubber_ducky" / "reviews.sqlite"
    if not path.is_file():
        raise JournalNotFound(f"no review journal at {path}")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as journal:
        # One transaction, so every table is read as of the same moment.
        journal.execute("BEGIN")
        modes = {
            thread_id: review_mode(json.loads(request))
            for thread_id, request in journal.execute(
                "SELECT thread_id, request_json FROM reviews"
            )
        }
        threads: dict[str, _Thread] = defaultdict(_Thread)
        _read_events(journal, threads)
        _read_failures(journal, threads)

    for thread_id, thread in threads.items():
        mode = modes[thread_id]
        if mode == "adr":
            continue
        for reviewer, usages in thread.usages.items():
            group = groups[mode, reviewer]
            group.reviews += 1
            group.failed_generations += thread.failures[reviewer]
            group.usages.append(add_usages(usages))
        for concern_id, reviewer in thread.raised_by.items():
            groups[mode, reviewer].outcomes[thread.outcome(concern_id)] += 1
    return list(modes.values()).count("adr")


def review_mode(request: dict[str, Any]) -> str:
    if "relevant_diff" in request:
        return "code"
    return "plan" if "plan" in request else "adr"


def _read_events(journal: sqlite3.Connection, threads: dict[str, _Thread]) -> None:
    # The first journals have no metadata column.
    columns = {row[1] for row in journal.execute("PRAGMA table_info(review_events)")}
    metadata_column = "metadata_json" if "metadata_json" in columns else "'{}'"
    events = journal.execute(
        f"""
        SELECT thread_id, event_type, payload_json, {metadata_column}
        FROM review_events
        ORDER BY thread_id, sequence
        """
    )
    for thread_id, event_type, payload_json, metadata_json in events:
        thread = threads[thread_id]
        payload = json.loads(payload_json)
        if event_type in ("review_response", "closure_response"):
            metadata = json.loads(metadata_json)
            reviewer = (metadata.get("provider"), metadata.get("model"))
            thread.usages[reviewer].append(ReviewUsage.from_metadata(metadata))
        if event_type == "closure_response":
            thread.resolved.update(
                finding["concern_id"]
                for finding in payload["findings"]
                if finding["resolved"]
            )
        elif event_type == "review_response":
            for concern in payload["blocking_concerns"]:
                thread.raised_by[concern["id"]] = reviewer
            thread.resolved.update(payload["resolved_concern_ids"])
        elif event_type == "rebuttal":
            for answer in payload["blocking_responses"]:
                thread.last_answer[answer["concern_id"]] = answer["disposition"]


def _read_failures(journal: sqlite3.Connection, threads: dict[str, _Thread]) -> None:
    exists = journal.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'failed_generations'"
    ).fetchone()
    if exists is None:
        return
    for thread_id, provider, model, usage_json in journal.execute(
        "SELECT thread_id, provider, model, usage_json FROM failed_generations"
    ):
        thread = threads[thread_id]
        reviewer = (provider, model)
        thread.usages[reviewer].append(ReviewUsage.model_validate_json(usage_json))
        thread.failures[reviewer] += 1
