"""Turning a results folder into numbers."""

import pytest

from rubber_ducky.measure.scores import (
    NotComparable,
    compare,
    resampled_range,
    score,
)
from rubber_ducky.measure.store import ModelChoice
from tests.measure.store_support import new_store, run_case, save, save_failure

FAIRNESS = (
    "The 'caught' cases were found by the reviewer in use at the time, mostly Claude "
    "Opus 4.6, which gives that model an advantage there."
)


def test_every_number_of_a_whole_run(tmp_path) -> None:
    store = new_store(
        tmp_path / "run",
        run_case("a", "escaped", "a1", "a2"),
        run_case("b", "escaped", "b1"),
        run_case("c", "caught", "c1"),
        run_case("d", "clean"),
        run_case("e", "clean"),
        repeat=2,
    )
    save(store, "a", ["a1", None], ["a2"])  # caught a1, extra 1, mentioned a2
    save(store, "a", ["a1", "a2"], repeat=2)  # caught a1 and a2
    save(store, "b", [None])  # extra 1
    save_failure(store, "b", repeat=2)
    save(store, "c", ["c1", "c1"])  # caught c1 once
    save(store, "c", [], ["c1"], repeat=2)  # mentioned c1
    save(store, "d", ["unjudged", "unjudged"])  # 2 false alarms, not matched
    save(store, "d", repeat=2)
    save(store, "e")
    save(store, "e", repeat=2)

    result = score(store)

    assert result["settings"]["reviewer"]["model"] == "reviewer"
    assert result["complete"] is True
    assert result["reviews"] == {"planned": 10, "finished": 9, "failed": 1}
    assert result["bugs_caught"] == {
        # a: 3 of 2 bugs x 2; b: 0 of 1 x 2. Two cases drawn twice give
        # 6/8, 3/6 or 0/4.
        "escaped": {"count": 3, "of": 6, "share": 0.5, "range": (0, 0.75)},
        "caught": {"count": 1, "of": 2, "share": 0.5, "range": None},
        # The same draws with c's 1 of 2 added: 7/10, 4/8 or 1/6.
        "all": {
            "count": 4,
            "of": 8,
            "share": 0.5,
            "range": pytest.approx((1 / 6, 0.7)),
        },
    }
    assert result["mentioned_only"] == {"escaped": 1, "caught": 1, "all": 2}
    assert result["false_alarms"] == {
        "count": 2,
        "confirmed": 0,
        "per_review": 0.5,
        "per_review_range": (0, 1),
        "reviews_with_any_share": 0.25,
        "reviews_with_any_range": (0, 0.5),
    }
    assert result["extra_concerns"] == {"unchecked": 2, "real": 0, "false_alarm": 0}
    assert result["unjudged"] == 0
    assert result["tokens"]["reviews"]["input_tokens"] == {
        "median": 100,
        "total": 1000,
        "known": 10,
        "unknown": 0,
    }
    assert result["tokens"]["matcher"]["model_calls"]["total"] == 9
    assert result["notes"][0] == FAIRNESS
    assert len(result["notes"]) == 2
    assert "'caught'" in result["notes"][1]
    assert "range" in result["notes"][1]


@pytest.fixture
def store(tmp_path):
    """One case with two bugs and one clean case, each reviewed once."""

    return new_store(
        tmp_path / "run", run_case("one", "escaped", "x", "y"), run_case("two", "clean")
    )


def caught(store) -> int:
    return score(store)["bugs_caught"]["all"]["count"]


def test_two_concerns_about_one_bug_catch_it_once(store) -> None:
    save(store, "one", ["x", "x"])

    assert caught(store) == 1
    assert score(store)["extra_concerns"]["unchecked"] == 0


def test_a_suggestion_is_mentioned_but_not_caught(store) -> None:
    save(store, "one", ["x"], ["x", "y"])

    assert caught(store) == 1
    assert score(store)["mentioned_only"]["all"] == 1


def test_a_failed_review_misses_its_bugs_and_is_left_out_of_false_alarms(
    store,
) -> None:
    save_failure(store, "one")
    save_failure(store, "two")

    result = score(store)

    assert result["bugs_caught"]["all"]["count"] == 0
    assert result["bugs_caught"]["all"]["of"] == 2
    assert result["false_alarms"]["per_review"] is None
    assert result["false_alarms"]["reviews_with_any_share"] is None


def test_a_ruling_wins_over_the_matcher(store) -> None:
    first, second = save(store, "one", ["x", None])
    assert caught(store) == 1

    store.rule(first, "false_alarm")
    assert caught(store) == 0
    assert score(store)["extra_concerns"] == {
        "unchecked": 1,
        "real": 0,
        "false_alarm": 1,
    }

    store.rule(second, "bug", "y")
    assert caught(store) == 1
    assert score(store)["extra_concerns"]["unchecked"] == 0


def test_a_real_concern_on_a_clean_case_is_not_a_false_alarm(store) -> None:
    first, second, _third = save(store, "two", ["unjudged"] * 3)

    store.rule(first, "real")
    store.rule(second, "false_alarm")

    alarms = score(store)["false_alarms"]
    assert (alarms["count"], alarms["confirmed"]) == (2, 1)


def test_unjudged_concerns_change_no_number_but_their_own(store) -> None:
    (judgement_id,) = save(store, "one", ["unjudged"])

    result = score(store)
    assert result["unjudged"] == 1
    assert result["bugs_caught"]["all"]["count"] == 0
    assert result["extra_concerns"] == {"unchecked": 0, "real": 0, "false_alarm": 0}
    assert any("1 concern" in note for note in result["notes"])

    store.rule(judgement_id, "bug", "x")
    assert score(store)["unjudged"] == 0
    assert caught(store) == 1


def test_an_unfinished_run_says_so(store) -> None:
    save(store, "one", ["x"])

    result = score(store)

    assert result["complete"] is False
    assert any("1 of 2 reviews" in note for note in result["notes"])


def test_an_empty_run_has_no_shares(store) -> None:
    result = score(store)

    assert result["bugs_caught"]["all"]["share"] is None
    assert result["false_alarms"]["per_review"] is None


def test_no_range_when_every_case_agrees() -> None:
    assert resampled_range([(0, 3)] * 10) is None


def test_no_range_for_a_single_case() -> None:
    assert resampled_range([(1, 3)]) is None
    assert resampled_range([(1, 3), (0, 0)]) is None


def test_no_range_when_each_group_agrees_with_itself() -> None:
    # Resampling inside the groups can only give 1/2 again.
    assert resampled_range([(1, 1), (1, 1)], [(0, 1), (0, 1)]) is None


def test_repeats_do_not_narrow_the_range() -> None:
    once = resampled_range([(1, 1), (0, 1), (1, 1), (0, 1)])

    assert once == resampled_range([(3, 3), (0, 3), (3, 3), (0, 3)])
    assert once == (0, 1)


def clean_run(folder, alarms_per_case, model="reviewer", **changes):
    """A complete run of clean cases with this many blocking concerns each."""

    cases = [run_case(f"c{i}", "clean") for i in range(len(alarms_per_case))]
    reviewer = ModelChoice(provider="local", model=model, options={})
    store = new_store(folder, *cases, reviewer=reviewer, **changes)
    for item, alarms in zip(cases, alarms_per_case, strict=True):
        save(store, item.id, ["unjudged"] * alarms)
    return score(store)


def test_overlapping_ranges_may_be_chance(tmp_path) -> None:
    quiet = clean_run(tmp_path / "quiet", [0, 1, 0, 1])
    noisy = clean_run(tmp_path / "noisy", [5, 6, 5, 6], "noisy")
    similar = clean_run(tmp_path / "similar", [1, 1, 0, 1], "similar")

    first, second, _third = compare([quiet, noisy, similar])["comparisons"]

    assert (first["first"], first["second"]) == (1, 2)
    alarms = first["false_alarms_per_review"]
    assert alarms["values"] == [0.5, 5.5]
    assert alarms["ranges"] == [(0, 1), (5, 6)]
    assert alarms["may_be_chance"] is False
    # Every noisy review has an alarm, so that share has no range.
    assert first["reviews_with_any_false_alarm"]["may_be_chance"] is True
    assert (second["first"], second["second"]) == (1, 3)
    assert second["false_alarms_per_review"]["may_be_chance"] is True
    assert second["bugs_caught"]["may_be_chance"] is True


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        ({"case_set_digest": "other"}, "case_set_digest"),
        (
            {"matcher": ModelChoice(provider="local", model="other", options={})},
            "matcher",
        ),
        ({"matcher_prompt_sha256": "other"}, "matcher_prompt_sha256"),
    ],
)
def test_runs_with_different_conditions_are_not_compared(
    tmp_path, changes, name
) -> None:
    first = clean_run(tmp_path / "first", [0, 1])
    second = clean_run(tmp_path / "second", [0, 1], **changes)

    with pytest.raises(NotComparable, match=name):
        compare([first, second])


def test_an_incomplete_run_is_not_compared(tmp_path) -> None:
    whole = clean_run(tmp_path / "whole", [0, 1])
    # Two repeats planned, one done.
    partial = clean_run(tmp_path / "partial", [0, 1], repeat=2)

    with pytest.raises(NotComparable, match="repeat"):
        compare([whole, partial])
    with pytest.raises(NotComparable, match="incomplete"):
        compare([partial, partial])
