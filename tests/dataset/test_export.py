import json
import shutil
import sqlite3
from hashlib import sha256
from pathlib import Path

import pytest

from rubber_ducky.dataset.cli import main
from tests.dataset.support import DECISION, approved, approved_plan, escalated, start


def run(capsys, *arguments: object) -> tuple[int, dict]:
    code = main([str(argument) for argument in arguments])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def test_finished_reviews_of_several_projects_are_exported(tmp_path, capsys) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    approved(first)
    start(first, "unfinished")
    approved_plan(first)
    escalated(second).submit("thread", "decision", DECISION)
    output = tmp_path / "out.jsonl"

    code, result = run(
        capsys,
        "export",
        *("--workspace", first, "--workspace", second, "--output", output),
    )

    assert code == 0
    exported = [json.loads(line) for line in output.read_text().splitlines()]
    assert sorted(
        (entry["domain"], entry["labels"]["final_status"]) for entry in exported
    ) == [("code", "approved"), ("code", "resolved"), ("plan", "approved")]
    assert "abcdef123456" not in output.read_text()
    assert output.stat().st_mode & 0o077 == 0
    assert result["entries"] == 3
    assert result["left_out"] == {
        "unfinished": 1,
        "adr": 0,
        "without_issues": 0,
        "unreadable": [],
    }


def test_export_leaves_an_old_journal_as_it_is(tmp_path: Path, capsys) -> None:
    database = approved(tmp_path).database_path
    with sqlite3.connect(database) as connection:
        connection.execute("ALTER TABLE review_events DROP COLUMN created_at")
        connection.execute("ALTER TABLE reviews DROP COLUMN created_at")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    before = sha256(database.read_bytes()).hexdigest()
    output = tmp_path / "out.jsonl"

    code, _ = run(capsys, "export", "--workspace", tmp_path, "--output", output)

    assert code == 0
    assert sha256(database.read_bytes()).hexdigest() == before
    # An upgrade could still wait in the write-ahead log beside the file.
    with sqlite3.connect(database) as connection:
        for table in ("reviews", "review_events"):
            columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
            assert "created_at" not in {column[1] for column in columns}
    connection.close()
    assert json.loads(output.read_text())["timing"] == {
        "started_at": None,
        "total_seconds": None,
    }


def test_an_unreadable_review_is_reported_and_the_rest_exported(
    tmp_path: Path, capsys
) -> None:
    database = approved(tmp_path, "good").database_path
    approved(tmp_path, "bad")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE review_events SET payload_json = '{}' WHERE thread_id = 'bad'"
        )
    output = tmp_path / "out.jsonl"

    _, result = run(capsys, "export", "--workspace", tmp_path, "--output", output)

    assert result["entries"] == 1
    (unreadable,) = result["left_out"]["unreadable"]
    assert unreadable["thread_id"] == "bad"


def test_export_options(tmp_path: Path, capsys) -> None:
    approved(tmp_path, "clean")
    escalated(tmp_path, "issue")
    output = tmp_path / "out.jsonl"
    options = ("--issues-only", "--no-scrub", "--payload", "hash")

    _, result = run(
        capsys, "export", "--workspace", tmp_path, "--output", output, *options
    )

    assert result["left_out"]["without_issues"] == 1
    entry = json.loads(output.read_text())
    assert "pat@example.com" in entry["request"]["proposed_solution"]
    assert entry["request"]["payload"].startswith("sha256:")


def test_export_does_not_overwrite_a_file(tmp_path: Path, capsys) -> None:
    approved(tmp_path)
    output = tmp_path / "out.jsonl"
    output.write_text("mine")

    code, result = run(capsys, "export", "--workspace", tmp_path, "--output", output)

    assert code == 2
    assert "exists" in result["error"]
    assert output.read_text() == "mine"


def test_a_folder_without_reviews_is_an_error(tmp_path: Path, capsys) -> None:
    output = tmp_path / "out.jsonl"

    code, result = run(capsys, "export", "--workspace", tmp_path, "--output", output)

    assert code == 2
    assert "no review journal" in result["error"]
    assert not output.exists()


def test_stats_measure_the_size_of_the_entries(tmp_path: Path, capsys) -> None:
    path = tmp_path / "corpus.jsonl"
    path.write_text("".join("x" * (size - 1) + "\n" for size in (10, 20, 30, 40)))

    code, result = run(capsys, "stats", path)

    assert code == 0
    assert result["entries"] == 4
    assert result["bytes"]["total"] == 100
    assert result["bytes"]["mean"] == 25
    assert result["bytes"]["median"] == 25
    assert result["bytes"]["largest"] == 40
    assert 0 < result["bytes"]["gzip_total"]


@pytest.mark.parametrize("newest_first", [True, False])
def test_the_newest_copy_of_a_review_is_exported(
    tmp_path, capsys, newest_first
) -> None:
    new, old = tmp_path / "new", tmp_path / "old"
    service = escalated(new)
    shutil.copytree(new, old)
    service.submit("thread", "decision", DECISION)
    output = tmp_path / "out.jsonl"
    folders = [new, old] if newest_first else [old, new]

    arguments = [part for folder in folders for part in ("--workspace", folder)]
    run(capsys, "export", *arguments, "--output", output)

    (line,) = output.read_text().splitlines()
    assert json.loads(line)["labels"]["final_status"] == "resolved"


def test_a_failed_export_leaves_no_partial_file(tmp_path, capsys, monkeypatch) -> None:
    approved(tmp_path)
    output = tmp_path / "out.jsonl"

    def full(_descriptor):
        raise OSError("disk full")

    monkeypatch.setattr("rubber_ducky.dataset.export.os.fsync", full)
    code, result = run(capsys, "export", "--workspace", tmp_path, "--output", output)

    assert (code, result["error"]) == (2, "disk full")
    assert not output.exists()


def test_a_home_folder_that_does_not_exist_is_reported(capsys, monkeypatch) -> None:
    monkeypatch.setenv("RUBBER_DUCKY_DATASET_PATH", "~no-such-account/x.jsonl")

    code, result = run(capsys, "settings")

    assert code == 2
    assert result["ok"] is False
    assert "corpus_path" in result["error"]
