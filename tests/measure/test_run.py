"""Running reviews of known cases."""

import json

import pytest

from rubber_ducky.core.reviewer_config import ReviewerModelConfig
from rubber_ducky.measure.cases import load_cases
from rubber_ducky.measure.cli import main
from rubber_ducky.measure.run import RunStopped, estimate, open_run, run_cases
from rubber_ducky.measure.store import ResultsError, ResultsStore
from tests.measure.case_support import case, write_case_set
from tests.measure.run_support import (  # noqa: F401 - the fixture is used by name.
    models,
    review,
)

REVIEWER = ReviewerModelConfig(provider="local", model="reviewer")
MATCHER = ReviewerModelConfig(provider="local", model="matcher")


@pytest.fixture
def cases(tmp_path, models):
    """Three cases; the reviewer finds one bug of the two."""

    models.reviews = {
        "one": review("Crashes.", "Slow.", suggestions=["Rename it."]),
        "two": review(),
        "three": review("Leaks."),
    }
    models.matches = {"Crashes.": "empty-list"}
    return write_case_set(
        tmp_path,
        case("one", "escaped", "empty-list"),
        case("two", "caught", "wrong-order"),
        case("three", "clean"),
    )


def run(cases, folder, repeat=2) -> ResultsStore:
    case_set = load_cases(cases)
    store = open_run(case_set, folder, REVIEWER, MATCHER, repeat)
    run_cases(case_set, store, REVIEWER, MATCHER, progress=lambda _line: None)
    return store


def arguments(cases, folder, *extra) -> list[str]:
    return [
        "run", "--cases", str(cases), "--results", str(folder),
        "--provider", "local", "--model", "reviewer",
        "--matcher-provider", "local", "--matcher-model", "matcher", *extra,
    ]


def test_without_yes_nothing_is_called_or_created(
    tmp_path, cases, models, capsys
) -> None:
    assert main(arguments(cases, tmp_path / "run")) == 0

    output = json.loads(capsys.readouterr().out)
    assert output["started"] is False
    assert output["estimate"] == estimate(load_cases(cases), 3)
    assert output["estimate"]["reviews"] == 9
    assert models.review_prompts == models.match_prompts == []
    assert not (tmp_path / "run").exists()


def test_with_yes_the_command_runs_every_review(
    tmp_path, cases, models, capsys
) -> None:
    code = main(arguments(cases, tmp_path / "run", "--repeat", "2", "--yes"))

    captured = capsys.readouterr()
    assert code == 0, captured.err
    output = json.loads(captured.out)
    assert output["started"] is True
    assert (output["finished"], output["failed"], output["unjudged"]) == (6, 0, 0)
    assert len(models.review_prompts) == 6
    assert len(captured.err.splitlines()) == 6


def test_cases_nobody_checked_are_refused(tmp_path, models, capsys) -> None:
    folder = write_case_set(
        tmp_path, case("one", "escaped", "bug", checked_by=None, checked_on=None)
    )

    assert main(arguments(folder, tmp_path / "run", "--yes")) == 2

    assert "one" in json.loads(capsys.readouterr().err)["error"]
    assert models.review_prompts == []
    assert not (tmp_path / "run").exists()

    # The estimate costs nothing, so it is still given.
    assert main(arguments(folder, tmp_path / "run")) == 0
    assert json.loads(capsys.readouterr().out)["unchecked_cases"] == ["one"]


@pytest.mark.parametrize("repeat", ["0", "-1", "x"])
def test_a_repeat_count_must_be_positive(tmp_path, cases, capsys, repeat) -> None:
    assert main(arguments(cases, tmp_path / "run", "--repeat", repeat)) == 2


def test_each_model_gets_its_own_options(tmp_path, cases, capsys) -> None:
    extra = ["--option", "max_tokens=1", "--matcher-option", "max_tokens=2", "--yes"]

    assert main(arguments(cases, tmp_path / "run", *extra)) == 0

    settings = ResultsStore.open(tmp_path / "run").settings
    assert settings.reviewer.options == {"max_tokens": 1}
    assert settings.matcher.options == {"max_tokens": 2}


def test_each_case_is_reviewed_the_given_number_of_times(
    tmp_path, cases, models
) -> None:
    store = run(cases, tmp_path / "run")

    # Every case once before any case twice.
    assert models.reviewed == ["one", "three", "two"] * 2
    assert len(store.reviews()) == 6
    first = [item for item in store.judgements() if item.repeat == 1]
    assert [(item.case_id, item.text, item.outcome, item.bug_id) for item in first] == [
        ("one", "Crashes.", "bug", "empty-list"),
        ("one", "Slow.", "none", None),
        ("one", "Rename it.", "none", None),
        ("three", "Leaks.", "none", None),
    ]
    assert first[0].reason == "Compared."
    assert first[0].usage.model_calls == 1


def test_the_review_gets_no_hint(tmp_path, cases, models) -> None:
    run(cases, tmp_path / "run")

    prompts = "\n".join(models.review_prompts)
    for hint in ("empty-list", "wrong-order", "proof", "source-of", "escaped", "clean"):
        assert hint not in prompts


def test_an_interrupted_run_continues_without_repeating(
    tmp_path, cases, models
) -> None:
    def interrupt(number):
        if number == 3:
            raise KeyboardInterrupt

    models.on_review = interrupt
    with pytest.raises(KeyboardInterrupt):
        run(cases, tmp_path / "run")

    store = run(cases, tmp_path / "run")

    assert len(store.reviews()) == 6
    assert len(models.review_prompts) == 7


def test_a_review_that_was_journalled_but_not_saved_is_not_paid_for_again(
    tmp_path, models, monkeypatch
) -> None:
    models.reviews = {"one": review()}
    folder = write_case_set(tmp_path, case("one", "escaped", "bug"))

    def stop(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(ResultsStore, "save_review", stop)
        with pytest.raises(KeyboardInterrupt):
            run(folder, tmp_path / "run", repeat=1)

    (record,) = run(folder, tmp_path / "run", repeat=1).reviews()

    assert len(models.review_prompts) == 1
    assert record.usage.model_calls == 1


def test_a_second_run_on_the_same_folder_is_refused(tmp_path, cases, models) -> None:
    store = open_run(load_cases(cases), tmp_path / "run", REVIEWER, MATCHER, 2)

    with store.exclusive(), pytest.raises(ResultsError, match="already running"):
        run(cases, tmp_path / "run")

    assert models.review_prompts == []


def test_an_unusable_answer_is_a_failed_review_and_the_run_goes_on(
    tmp_path, cases, models
) -> None:
    models.reviews["one"] = {**review(), "verdict": "NOT-A-VERDICT"}

    store = run(cases, tmp_path / "run")

    failed = [item for item in store.reviews() if item.error_type]
    assert [(item.case_id, item.repeat) for item in failed] == [("one", 1), ("one", 2)]
    assert failed[0].error_type == "ValidationError"
    assert failed[0].usage.model_calls == 2
    assert len(store.reviews()) == 6


def test_a_finished_run_repeats_no_failed_review(tmp_path, cases, models) -> None:
    models.reviews["one"] = {**review(), "verdict": "NOT-A-VERDICT"}
    run(cases, tmp_path / "run")
    calls = len(models.review_prompts)

    run(cases, tmp_path / "run")

    assert len(models.review_prompts) == calls


def test_three_provider_failures_stop_the_run_and_are_tried_again_later(
    tmp_path, cases, models
) -> None:
    working = models.reviews
    models.reviews = dict.fromkeys(working, ConnectionError("refused"))
    with pytest.raises(RunStopped, match="refused"):
        run(cases, tmp_path / "run")
    assert len(models.review_prompts) == 3
    assert ResultsStore.open(tmp_path / "run").reviews() == []

    models.reviews = working
    store = run(cases, tmp_path / "run")

    assert [item.error_type for item in store.reviews()] == [None] * 6


def test_an_answer_between_failures_keeps_the_run_going(
    tmp_path, cases, models
) -> None:
    # The order is one, three, two; "three" answers each time.
    models.reviews["one"] = ConnectionError("refused")
    models.reviews["two"] = ConnectionError("refused")

    store = run(cases, tmp_path / "run")

    assert len([item for item in store.reviews() if item.error_type]) == 4


def test_a_review_that_called_no_model_is_not_a_result(
    tmp_path, cases, monkeypatch
) -> None:
    from rubber_ducky.code.service import CodeReviewService

    def broken(*_args, **_kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(CodeReviewService, "generate_review", broken)

    with pytest.raises(RuntimeError, match="broken"):
        run(cases, tmp_path / "run")

    assert ResultsStore.open(tmp_path / "run").reviews() == []


def test_a_matcher_failure_leaves_the_concern_unjudged_until_the_next_run(
    tmp_path, cases, models
) -> None:
    models.matches["Slow."] = {"reason": "Bad ID.", "bug_id": "made-up"}
    store = run(cases, tmp_path / "run")
    unjudged = [item for item in store.judgements() if item.outcome == "unjudged"]
    assert [item.text for item in unjudged] == ["Slow.", "Slow."]
    assert "made-up" in unjudged[0].reason
    reviews = len(models.review_prompts)

    models.matches["Slow."] = None
    store = run(cases, tmp_path / "run")

    assert {item.outcome for item in store.judgements()} == {"bug", "none"}
    assert len(models.review_prompts) == reviews


def test_three_matcher_outages_stop_the_run_but_keep_the_reviews(
    tmp_path, cases, models
) -> None:
    down = ConnectionError("matcher down")
    models.matches = dict.fromkeys(("Crashes.", "Slow.", "Rename it."), down)

    with pytest.raises(RunStopped, match="matcher down"):
        run(cases, tmp_path / "run")

    store = ResultsStore.open(tmp_path / "run")
    assert [item.case_id for item in store.reviews()] == ["one"]
    assert {item.outcome for item in store.judgements()} == {"unjudged"}


def test_clean_cases_need_no_matcher(tmp_path, models) -> None:
    models.reviews = {"one": review("Leaks.")}
    folder = write_case_set(tmp_path, case("one", "clean"))

    run(folder, tmp_path / "run")

    assert models.match_prompts == []


def test_estimate_leaves_out_finished_reviews(tmp_path) -> None:
    folder = write_case_set(
        tmp_path,
        case("one", "escaped", "bug", request={"relevant_diff": "+" * 35_000}),
        case("two", "clean"),
    )
    case_set = load_cases(folder)

    whole = estimate(case_set, 2)
    rest = estimate(case_set, 2, {("one", 1), ("two", 1), ("two", 2)})

    assert whole["reviews"] == 4
    assert whole["review_output_tokens"] == 4 * 1_500
    assert whole["matcher_output_tokens"] == 2 * 3 * 150
    assert whole["matcher_input_tokens"] == 2 * 3 * (10_000 + 500)
    assert rest["reviews"] == 1
    assert 11_400 < rest["review_input_tokens"] < 11_600
    assert rest["matcher_input_tokens"] == 3 * 10_500


def test_the_estimate_of_a_started_run_covers_what_is_left(
    tmp_path, cases, capsys
) -> None:
    run(cases, tmp_path / "run", repeat=3)

    assert main(arguments(cases, tmp_path / "run")) == 0

    assert json.loads(capsys.readouterr().out)["estimate"]["reviews"] == 0


def test_an_interrupted_command_says_so(tmp_path, cases, models, capsys) -> None:
    def interrupt(_number):
        raise KeyboardInterrupt

    models.on_review = interrupt

    assert main(arguments(cases, tmp_path / "run", "--yes")) == 5

    error = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert error["error_type"] == "KeyboardInterrupt"


def test_the_estimate_refuses_the_results_of_another_run(
    tmp_path, cases, capsys
) -> None:
    run(cases, tmp_path / "run", repeat=1)

    # These reviews don't count toward a run with three repeats.
    assert main(arguments(cases, tmp_path / "run")) == 2

    assert "repeat" in json.loads(capsys.readouterr().err)["error"]
