"""The rubber-ducky-measure command."""

import json

import pytest

from rubber_ducky.measure.cli import main
from rubber_ducky.measure.report import build_report
from rubber_ducky.measure.scores import score
from rubber_ducky.measure.store import ModelChoice, ResultsStore
from tests.measure.case_support import case, write_case_set
from tests.measure.journal_support import journal_with_every_outcome
from tests.measure.run_support import (  # noqa: F401 - the fixture is used by name.
    models,
    review,
)
from tests.measure.store_support import new_store, run_case, save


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


@pytest.fixture
def results(tmp_path):
    """Judgements 1-3 on a bug case, 4 on a clean one; 3 is unjudged."""

    store = new_store(tmp_path / "run")
    save(store, "one", ["bug", None, "unjudged"])
    save(store, "two", ["unjudged"])
    return store.folder


def test_judgements_are_listed_with_the_known_bugs(results, capsys) -> None:
    listed = run_json(capsys, "judgements", "--results", results)["judgements"]

    assert [item["id"] for item in listed] == [1, 2, 3, 4]
    assert listed[0]["known_bugs"] == {"bug": "Is bug."}
    assert (listed[0]["outcome"], listed[0]["bug_id"]) == ("bug", "bug")
    assert listed[3]["known_bugs"] == {}


def test_unchecked_judgements_start_with_the_unjudged(tmp_path, capsys) -> None:
    store = new_store(tmp_path / "run")
    first, *_rest = save(store, "one", ["bug", None], [None, "unjudged"])
    store.rule(first, "bug", "bug")

    listed = run_json(capsys, "judgements", "--results", store.folder, "--unchecked")

    # 1 has a ruling, and 3 is a suggestion the matcher has judged.
    assert [item["id"] for item in listed["judgements"]] == [4, 2]


@pytest.mark.parametrize(
    ("option", "ruling", "bug_id"),
    [
        (["--bug", "bug"], "bug", "bug"),
        (["--real"], "real", None),
        (["--false-alarm"], "false_alarm", None),
    ],
)
def test_a_ruling_is_stored_and_shown(results, capsys, option, ruling, bug_id) -> None:
    output = run_json(capsys, "rule", "--results", results, 2, *option)

    assert output["judgement"]["id"] == 2
    assert output["judgement"]["ruling"] == ruling
    stored = ResultsStore.open(results).judgements()[1]
    assert (stored.ruling, stored.ruling_bug_id) == (ruling, bug_id)


@pytest.mark.parametrize("options", [[], ["--real", "--false-alarm"]])
def test_a_ruling_needs_exactly_one_answer(results, capsys, options) -> None:
    code, _error = run_error(capsys, "rule", "--results", results, 2, *options)

    assert code == 2
    assert ResultsStore.open(results).judgements()[1].ruling is None


def test_results_of_one_run(results, capsys) -> None:
    output = run_json(capsys, "results", "--results", results)

    expected = json.loads(json.dumps(score(ResultsStore.open(results))))
    assert output == {"ok": True, "runs": [expected]}


def two_runs(tmp_path, **changes) -> list:
    folders = []
    for name, blocking in (("first", ["bug"]), ("second", [None])):
        store = new_store(
            tmp_path / name,
            run_case("one", "escaped", "bug"),
            run_case("three", "caught", "bug"),
            run_case("two", "clean"),
            reviewer=ModelChoice(provider="local", model=name, options={}),
            **(changes if name == "second" else {}),
        )
        save(store, "one", blocking)
        save(store, "three", [None])
        save(store, "two", ["unjudged"])
        folders += ["--results", store.folder]
    return folders


def test_results_of_two_runs_are_compared(tmp_path, capsys) -> None:
    output = run_json(capsys, "results", *two_runs(tmp_path))

    assert len(output["runs"]) == 2
    (comparison,) = output["comparisons"]
    assert comparison["bugs_caught"]["values"] == [0.5, 0]


def test_runs_that_cannot_be_compared_are_an_input_error(tmp_path, capsys) -> None:
    folders = two_runs(tmp_path, case_set_digest="other")

    code, error = run_error(capsys, "results", *folders)

    assert code == 2
    assert error["error_type"] == "NotComparable"


def test_results_as_text(tmp_path, capsys) -> None:
    folders = [str(item) for item in two_runs(tmp_path)]

    assert main(["results", *folders, "--format", "text"]) == 0

    text = capsys.readouterr().out
    first_run = text[: text.index("Run 2")]
    escaped, caught, combined, note = (
        first_run.index(part)
        for part in ("'escaped'", "'caught'", "both groups", "gives that model an")
    )
    assert escaped < caught < combined < note
    # The note stands right under the combined number.
    assert first_run[combined:note].count("\n") <= 2
    assert "not checked by a person" in first_run
    assert "local first" in first_run
    assert "may be chance" in text


def test_from_cases_to_numbers(tmp_path, models, capsys) -> None:
    models.reviews = {
        "one": review("Crashes.", "Slow."),
        "two": review(suggestions=["Leaks."]),
        "three": review("Nitpick."),
    }
    models.matches = {"Crashes.": "empty-list", "Leaks.": "leak"}
    cases = write_case_set(
        tmp_path,
        case("one", "escaped", "empty-list", "wrong-order"),
        case("two", "caught", "leak"),
        case("three", "clean"),
    )
    folder = tmp_path / "run"
    code = main(
        [
            "run", "--cases", str(cases), "--results", str(folder), "--repeat", "2",
            "--provider", "local", "--model", "reviewer",
            "--matcher-provider", "local", "--matcher-model", "matcher", "--yes",
        ]
    )
    assert code == 0
    capsys.readouterr()

    listed = run_json(capsys, "judgements", "--results", folder, "--unchecked")
    slow = next(item for item in listed["judgements"] if item["text"] == "Slow.")
    run_json(capsys, "rule", "--results", folder, slow["id"], "--real")
    (result,) = run_json(capsys, "results", "--results", folder)["runs"]

    assert result["complete"] is True
    counts = {
        group: (value["count"], value["of"])
        for group, value in result["bugs_caught"].items()
    }
    assert counts == {"escaped": (2, 4), "caught": (0, 2), "all": (2, 6)}
    assert result["mentioned_only"] == {"escaped": 0, "caught": 2, "all": 2}
    assert (result["false_alarms"]["count"], result["false_alarms"]["per_review"]) == (
        2,
        1,
    )
    assert result["extra_concerns"] == {"unchecked": 1, "real": 1, "false_alarm": 0}
    assert result["tokens"]["reviews"]["model_calls"]["total"] == 6
    assert result["tokens"]["reviews"]["input_tokens"]["unknown"] == 6
    assert result["tokens"]["matcher"]["model_calls"]["total"] == 6
