"""The rubber-ducky-measure command."""

import json

from rubber_ducky.measure.cli import main
from rubber_ducky.measure.report import build_report
from tests.measure.journal_support import journal_with_every_outcome


def run_json(capsys, *arguments) -> dict:
    code = main([str(argument) for argument in arguments])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def run_error(capsys, *arguments) -> tuple[int, dict]:
    code = main([str(argument) for argument in arguments])
    return code, json.loads(capsys.readouterr().err)


def test_report_prints_json(tmp_path, capsys) -> None:
    journal_with_every_outcome(tmp_path)

    output = run_json(capsys, "report", "--workspace", tmp_path)

    assert output == {"ok": True, **build_report([tmp_path])}


def test_report_text_says_possible_and_counts_what_is_unknown(
    tmp_path, capsys
) -> None:
    journal_with_every_outcome(tmp_path)  # Its events have no cache counts.

    assert main(["report", "--workspace", str(tmp_path), "--format", "text"]) == 0

    text = capsys.readouterr().out
    assert "possible false alarms" in text
    assert "unknown" in text


def test_a_missing_journal_is_an_input_error(tmp_path, capsys) -> None:
    code, error = run_error(capsys, "report", "--workspace", tmp_path / "typo")

    assert code == 2
    assert error["error_type"] == "JournalNotFound"


def test_a_wrong_argument_is_an_input_error(capsys) -> None:
    code, error = run_error(capsys, "report", "--format", "yaml")

    assert code == 2
    assert error["ok"] is False
