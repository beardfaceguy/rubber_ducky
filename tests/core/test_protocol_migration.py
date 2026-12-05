"""Resume an actual pre-extraction review, not a checkpoint from today's serializer."""

import json
import os
import shutil
import sqlite3
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from rubber_ducky.code.models import Rebuttal
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.persistence import sqlite_review_checkpointer


def test_resume_pre_extraction_thread(tmp_path: Path) -> None:
    old_python = os.environ.get("RUBBER_DUCKY_PRE_EXTRACTION_PYTHON")
    if not old_python:
        pytest.skip("set RUBBER_DUCKY_PRE_EXTRACTION_PYTHON to the 35ad18f installation")
    original = tmp_path / "original"
    # An editable checkout can point at a different tree than its venv path suggests.
    # Pin the old model source as well as checking the serialized bytes below.
    probe = subprocess.check_output(
        [old_python, "-I", "-c", "from rubber_ducky.core import models; print(models.__file__)"],
        cwd=tmp_path, text=True,
    )
    legacy_source = Path(probe.strip()).read_bytes()
    assert sha256(legacy_source).hexdigest() == "c480f6ad68cddc9c0352da20715a2665539f189957e62b85d55e0b3866dcfc57"

    def old_cli(*args: str, payload=None):
        program = "from rubber_ducky.code.cli import run; run()"
        completed = subprocess.run(
            [old_python, "-I", "-c", program, "--workspace", str(original), *args],
            cwd=tmp_path, check=True, capture_output=True, text=True,
            input=json.dumps(payload) if payload is not None else None,
        )
        return json.loads(completed.stdout)

    # Old CLI processes exit before copying SQLite and audit files. No live journal.
    for thread in ("target", "control"):
        old_cli("start", thread, thread, "--input", "-", payload={
            "task_id": "MIG-1", "title": "Synthetic migration", "proposed_solution": "Check replay.",
            "relevant_diff": "+fixture  \n",
        })
        old_cli("respond", thread, "response-1", "--input", "-", payload={
            "round": 1, "position": "DISAGREE", "verdict": "REVISE",
            "blocking_concerns": [{"id": "B1", "kind": "blocking", "text": "Needs a change."}],
        })
    before = old_cli("status", "target")
    assert before["thread_id"] == "target"
    assert before["state"]["status"] == "awaiting_rebuttal"
    assert [c["id"] for c in before["state"]["open_blocking_concerns"]] == ["B1"]
    copy = tmp_path / "working-copy"
    shutil.copytree(original, copy)
    service = CodeReviewService(copy)

    def rows(table, thread):
        with sqlite3.connect(service.database_path) as db:
            return db.execute(f"SELECT * FROM {table} WHERE thread_id = ? ORDER BY rowid", (thread,)).fetchall()

    def artifacts():
        return {p.relative_to(copy): sha256(p.read_bytes()).digest() for p in copy.rglob("*")
                if p.is_file() and not p.name.startswith("reviews.sqlite")}

    journal_tables = ("reviews", "review_events", "audited_events")
    control = {t: rows(t, "control") for t in (*journal_tables, "checkpoints", "writes")}
    journal = {t: rows(t, "target") for t in journal_tables}
    audit = artifacts()
    # At 35ad18f, msgpack records the defining module in its typed payload.
    # A checkpoint produced with the new class paths is not a migration fixture.
    assert any(b"rubber_ducky.core.models" in value for table in ("checkpoints", "writes")
               for row in rows(table, "target") for value in row if isinstance(value, bytes))
    assert service.store.load_review("target").model_dump(mode="json") == before["state"]
    with sqlite_review_checkpointer(service.database_path, service.checkpoint_types) as saver:
        saver.delete_thread("target")
    assert service.status("target").model_dump(mode="json") == before["state"]
    assert {t: rows(t, "target") for t in journal_tables} == journal
    assert artifacts() == audit

    event = Rebuttal.model_validate({
        "round": 1, "position": "AGREE", "requesting": "RE-REVIEW",
        "blocking_responses": [{"concern_id": "B1", "disposition": "ACCEPT", "reason": "Fixed."}],
        "revised_diff": "+corrected\n",
    })
    state = service.submit("target", "rebuttal-1", event)
    assert state.status.value == "awaiting_review_response"
    assert state.rebuttals == (event,)
    assert [e.event_id for e in service.store.load_history("target").events] == ["response-1", "rebuttal-1"]
    log = (copy / "rubber_ducky" / "MIG-1-target.md").read_text()
    assert log.count('<!-- event id="rebuttal-1"') == 1
    assert {t: rows(t, "control") for t in control} == control
    after = artifacts()
    assert all(after[p] == digest for p, digest in audit.items() if "control" in str(p))
