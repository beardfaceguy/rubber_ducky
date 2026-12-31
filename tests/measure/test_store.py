"""The results folder."""

import pytest

from rubber_ducky.core.usage import ReviewUsage
from rubber_ducky.measure.store import (
    ModelChoice,
    ResultsError,
    ResultsStore,
    ReviewRecord,
)
from tests.measure.store_support import (
    USAGE,
    answer,
    new_store,
    save,
    save_failure,
)


def test_a_review_is_kept_with_a_judgement_for_each_concern(tmp_path) -> None:
    record = ReviewRecord("one", 1, None, None, USAGE)

    new_store(tmp_path / "run").save_review(record, answer(2, 1))

    store = ResultsStore.open(tmp_path / "run")
    assert store.reviews() == [record]
    assert [
        (item.concern_id, item.kind, item.text, item.outcome)
        for item in store.judgements()
    ] == [
        ("B1", "blocking", "Blocking 1.", "unjudged"),
        ("B2", "blocking", "Blocking 2.", "unjudged"),
        ("S1", "suggestion", "Suggestion 1.", "unjudged"),
    ]


def test_a_concern_about_a_clean_change_needs_no_matching(tmp_path) -> None:
    store = new_store(tmp_path / "run")

    store.save_review(ReviewRecord("two", 1, None, None, USAGE), answer(1))

    (judgement,) = store.judgements()
    assert (judgement.outcome, judgement.bug_id) == ("none", None)
    assert judgement.reason == "the case has no known bug"


def test_a_failed_review_is_kept_with_its_error(tmp_path) -> None:
    store = new_store(tmp_path / "run")

    save_failure(store, "one")

    assert store.reviews() == [
        ReviewRecord("one", 1, "ValidationError", "bad answer", USAGE)
    ]
    assert store.judgements() == []


def test_a_review_that_cannot_be_saved_whole_is_not_saved(tmp_path) -> None:
    store = new_store(tmp_path / "run")
    save(store, "one", ["bug"])

    with pytest.raises(Exception, match="UNIQUE"):
        save(store, "one", ["bug", None])

    assert len(store.reviews()) == len(store.judgements()) == 1


def test_the_same_settings_continue_a_run(tmp_path) -> None:
    save(new_store(tmp_path / "run"), "one", ["bug"])

    assert len(new_store(tmp_path / "run").reviews()) == 1


def test_different_settings_are_named(tmp_path) -> None:
    new_store(tmp_path / "run")
    other = ModelChoice(provider="local", model="other", options={})

    with pytest.raises(ResultsError, match="reviewer") as error:
        new_store(tmp_path / "run", reviewer=other)

    assert "matcher" not in str(error.value)


def test_a_folder_with_other_files_is_refused_and_left_alone(tmp_path) -> None:
    (tmp_path / "notes.txt").write_text("mine")

    with pytest.raises(ResultsError, match="not empty"):
        new_store(tmp_path)

    assert [path.name for path in tmp_path.iterdir()] == ["notes.txt"]


def test_results_are_kept_out_of_git(tmp_path) -> None:
    new_store(tmp_path / "run")

    assert (tmp_path / "run" / ".gitignore").read_text() == "*\n"


def test_opening_a_folder_without_results_is_refused(tmp_path) -> None:
    with pytest.raises(ResultsError, match="typo"):
        ResultsStore.open(tmp_path / "typo")

    assert not (tmp_path / "typo").exists()


def test_only_one_run_at_a_time(tmp_path) -> None:
    first = new_store(tmp_path / "run")
    second = ResultsStore.open(tmp_path / "run")

    with first.exclusive():
        with pytest.raises(ResultsError, match="already running"), second.exclusive():
            pass
    with second.exclusive():
        pass


def test_a_ruling_is_kept_beside_the_matchers_answer(tmp_path) -> None:
    store = new_store(tmp_path / "run")
    (judgement_id,) = save(store, "one", [None])

    store.rule(judgement_id, "false_alarm")
    ruled = store.rule(judgement_id, "bug", "bug")

    assert ruled == store.judgements()[0]
    assert (ruled.ruling, ruled.ruling_bug_id) == ("bug", "bug")
    assert (ruled.outcome, ruled.bug_id, ruled.reason) == ("none", None, "Because.")

    assert store.rule(judgement_id, "real").ruling_bug_id is None


def test_a_ruling_must_name_a_bug_of_the_case(tmp_path) -> None:
    store = new_store(tmp_path / "run")
    (judgement_id,) = save(store, "one", [None])

    with pytest.raises(ResultsError, match="other-bug"):
        store.rule(judgement_id, "bug", "other-bug")
    with pytest.raises(ResultsError, match="99"):
        store.rule(99, "real")

    assert store.judgements()[0].ruling is None


def test_matching_again_adds_to_the_tokens_already_used(tmp_path) -> None:
    store = new_store(tmp_path / "run")
    (judgement_id,) = save(store, "one", ["unjudged"])

    store.save_match(judgement_id, "unjudged", None, "TimeoutError", ReviewUsage())
    assert store.judgements()[0].usage.input_tokens is None
    store.save_match(judgement_id, "bug", "bug", "Same.", USAGE)
    (judgement,) = store.judgements()

    assert judgement.outcome == "bug"
    # The first attempt's tokens are unknown, so the sum is too.
    assert judgement.usage.input_tokens is None


def test_discarded_reviews_are_gone_with_their_judgements(tmp_path) -> None:
    store = new_store(tmp_path / "run")
    save(store, "one", ["bug"])
    save(store, "two", [None])

    store.discard_reviews([("one", 1)])

    assert [item.case_id for item in store.reviews()] == ["two"]
    assert [item.case_id for item in store.judgements()] == ["two"]
