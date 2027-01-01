"""Collect the finished reviews of existing journals into one file."""

import gzip
import json
import os
import sqlite3
import statistics
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from rubber_ducky_protocol.lifecycle import replay_review

from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.persistence import SqliteReviewStore
from rubber_ducky.core.service import ReviewService
from rubber_ducky.dataset.config import PrivacyConfig
from rubber_ducky.dataset.corpus import encode
from rubber_ducky.dataset.entry import FINISHED, build_entry
from rubber_ducky.measure.report import JournalNotFound, review_mode
from rubber_ducky.plan.service import PlanReviewService

_SERVICES: dict[str, type[ReviewService]] = {
    "code": CodeReviewService,
    "plan": PlanReviewService,
}


def export_reviews(
    workspaces: Sequence[Path],
    output: Path,
    privacy: PrivacyConfig,
    *,
    issues_only: bool = False,
) -> dict[str, Any]:
    """Write the finished code and plan reviews to a new file."""

    folders = list(dict.fromkeys(workspace.resolve() for workspace in workspaces))
    left_out: dict[str, Any] = {
        "unfinished": 0,
        "adr": 0,
        "without_issues": 0,
        "unreadable": [],
    }
    # How many messages each entry has, and its line. A copy of a journal can hold
    # the same review at an earlier point.
    found: dict[str, tuple[int, bytes]] = {}
    for folder in folders:
        for entry in _entries(folder, privacy, left_out):
            if issues_only and not entry["labels"]["issues_found"]:
                left_out["without_issues"] += 1
            else:
                length = len(entry["conversation"])
                if length > found.get(entry["id"], (-1, b""))[0]:
                    found[entry["id"]] = (length, encode(entry))
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.writelines(line for _, line in found.values())
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        output.unlink()
        raise
    return {"output": str(output), "left_out": left_out, **corpus_stats(output)}


def _entries(
    folder: Path, privacy: PrivacyConfig, left_out: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    path = folder / "rubber_ducky" / "reviews.sqlite"
    if not path.is_file():
        raise JournalNotFound(f"no review journal at {path}")
    with tempfile.TemporaryDirectory() as temporary:
        # Opening a journal may upgrade it, so that is done to a copy.
        copy = Path(temporary) / "reviews.sqlite"
        with (
            closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as journal,
            closing(sqlite3.connect(copy)) as target,
        ):
            journal.backup(target)
            reviews = target.execute(
                "SELECT thread_id, request_json FROM reviews ORDER BY rowid"
            ).fetchall()
        stores = {
            mode: SqliteReviewStore(
                copy,
                request_model=service.request_model,
                rebuttal_model=service.rebuttal_model,
                state_model=service.state_model,
            )
            for mode, service in _SERVICES.items()
        }
        for thread_id, request in reviews:
            try:
                mode = review_mode(json.loads(request))
                if mode not in stores:
                    left_out["adr"] += 1
                    continue
                history = stores[mode].load_history(thread_id)
                state = replay_review(
                    history.request,
                    tuple(stored.event for stored in history.events),
                    state_cls=_SERVICES[mode].state_model,
                )
                if state.status not in FINISHED:
                    left_out["unfinished"] += 1
                    continue
                entry = build_entry(mode, thread_id, history, state, privacy)
            except ValueError as error:
                left_out["unreadable"].append(
                    {
                        "workspace": str(folder),
                        "thread_id": thread_id,
                        "error": str(error).splitlines()[0],
                    }
                )
                continue
            yield entry


def corpus_stats(path: Path) -> dict[str, Any]:
    """Measure the entries of a corpus, one per line."""

    content = path.read_bytes()
    sizes = [len(line) for line in content.splitlines(keepends=True)]
    if not sizes:
        return {"entries": 0, "bytes": None}
    return {
        "entries": len(sizes),
        "bytes": {
            "total": len(content),
            "gzip_total": len(gzip.compress(content)),
            "mean": round(statistics.mean(sizes)),
            "median": round(statistics.median(sizes)),
            "p90": sorted(sizes)[-(-len(sizes) * 9 // 10) - 1],
            "largest": max(sizes),
        },
    }
