"""Reading and checking a case set."""

import json
from datetime import date

import pytest

from rubber_ducky.measure.cases import InvalidCaseSet, load_cases
from rubber_ducky.measure.cli import main
from tests.measure.case_support import bug, case, write_case_set


def test_a_valid_case_set_is_read(tmp_path) -> None:
    folder = write_case_set(
        tmp_path,
        case("two", "clean"),
        case("three", "caught", "bug"),
        case("one", "escaped", "first-bug", "second-bug"),
    )

    case_set = load_cases(folder)

    assert (case_set.name, case_set.version) == ("example", 1)
    assert [item.id for item in case_set.cases] == ["one", "three", "two"]
    one = case_set.cases[0]
    assert [known.id for known in one.bugs] == ["first-bug", "second-bug"]
    assert one.request.title == "Change one"


@pytest.mark.parametrize(
    ("item", "problem"),
    [
        pytest.param(case("bad", "clean", "bug"), "bug", id="clean-with-bug"),
        pytest.param(case("bad", "escaped"), "bug", id="escaped-without-bug"),
        pytest.param(case("bad", "caught"), "bug", id="caught-without-bug"),
        pytest.param(
            case("bad", "escaped", "same", "same"), "same", id="repeated-bug-id"
        ),
        pytest.param(
            case("bad", "escaped", "bug", request={"relevant_diff": "+" * 80_001}),
            "80,000",
            id="diff-too-long",
        ),
        pytest.param(
            case("bad", "clean", merged_on=None), "merged_on", id="clean-without-date"
        ),
        pytest.param(
            case("bad", "clean", merged_on=date(2026, 12, 17)), "14 days", id="too-new"
        ),
        pytest.param(case("bad_Name", "escaped", "bug"), "name", id="bad-folder-name"),
        pytest.param(case("bad-" + "x" * 57, "escaped", "bug"), "name", id="long-name"),
        pytest.param(
            case("bad", "escaped", "bug", request={"task_id": "has space"}),
            "task ID",
            id="bad-task-id",
        ),
        pytest.param(
            case("bad", "escaped", "bug", checked_on=None), "together", id="half-checked"
        ),
        pytest.param(case("bad", "unknown", "bug"), "group", id="unknown-group"),
        pytest.param(case("bad", "escaped", "bug", note="x"), "note", id="extra-field"),
        pytest.param(case("bad", "escaped", "Bad Id"), "bugs", id="bad-bug-id"),
        pytest.param(
            case("bad", "escaped", bugs=[{**bug("bug"), "proof": " "}]),
            "proof",
            id="empty-proof",
        ),
        pytest.param(
            case("bad", "escaped", "bug", request={"round": 2}), "round", id="request"
        ),
    ],
)
def test_an_invalid_case_is_named(tmp_path, item, problem) -> None:
    folder = write_case_set(tmp_path, case("fine", "escaped", "bug"), item)

    with pytest.raises(InvalidCaseSet) as error:
        load_cases(folder)

    assert item["id"] in str(error.value)
    assert problem in str(error.value)
    assert "fine" not in str(error.value)


def test_the_limits_themselves_are_allowed(tmp_path) -> None:
    folder = write_case_set(
        tmp_path,
        case("x" * 60, "escaped", "bug", request={"relevant_diff": "+" * 80_000}),
        case("clean", "clean", merged_on=date(2026, 12, 16)),
    )

    assert len(load_cases(folder).cases) == 2


def test_every_problem_is_reported_at_once(tmp_path) -> None:
    folder = write_case_set(
        tmp_path, case("one", "escaped"), case("two", "clean", "bug")
    )

    with pytest.raises(InvalidCaseSet) as error:
        load_cases(folder)

    assert "one" in str(error.value)
    assert "two" in str(error.value)


def test_a_case_without_a_request_is_named(tmp_path) -> None:
    folder = write_case_set(tmp_path, case("one", "escaped", "bug"))
    (folder / "one" / "request.json").unlink()

    with pytest.raises(InvalidCaseSet, match=r"one: .*request\.json"):
        load_cases(folder)


def test_a_request_without_its_case_file_is_named(tmp_path) -> None:
    folder = write_case_set(
        tmp_path, case("one", "escaped", "bug"), case("two", "clean")
    )
    (folder / "two" / "case.toml").rename(folder / "two" / "case.tml")

    with pytest.raises(InvalidCaseSet, match=r"two: .*case\.toml"):
        load_cases(folder)


def test_a_file_that_cannot_be_parsed_is_named(tmp_path) -> None:
    folder = write_case_set(tmp_path, case("one", "escaped", "bug"))
    (folder / "one" / "case.toml").write_text("group = ")

    with pytest.raises(InvalidCaseSet, match="one"):
        load_cases(folder)


def test_an_empty_case_set_is_refused(tmp_path) -> None:
    with pytest.raises(InvalidCaseSet, match="no cases"):
        load_cases(write_case_set(tmp_path))


def test_a_folder_that_is_not_a_case_set_is_refused(tmp_path) -> None:
    with pytest.raises(InvalidCaseSet, match=r"case-set\.toml"):
        load_cases(tmp_path / "typo")


def test_the_digest_follows_the_content(tmp_path) -> None:
    folder = write_case_set(tmp_path, case("one", "escaped", "bug"))
    first = load_cases(folder).digest
    (folder / "notes.txt").write_text("ignored")
    assert load_cases(folder).digest == first

    request = folder / "one" / "request.json"
    request.write_text(request.read_text().replace("+", "+ ", 1))

    assert load_cases(folder).digest != first


def check_cases(folder, capsys) -> dict:
    assert main(["check-cases", "--cases", str(folder)]) == 0
    return json.loads(capsys.readouterr().out)


def test_check_cases_lists_the_cases_nobody_has_checked(tmp_path, capsys) -> None:
    folder = write_case_set(
        tmp_path, case("one", "escaped", "bug", checked_by=None, checked_on=None)
    )

    output = check_cases(folder, capsys)

    assert output["unchecked_cases"] == ["one"]
    assert output["cases_with_known_concerns"] == []
    assert output["groups"] == {"escaped": 1, "caught": 0, "clean": 0}
    assert output["digest"] == load_cases(folder).digest


def test_check_cases_lists_requests_that_may_give_the_bug_away(
    tmp_path, capsys
) -> None:
    folder = write_case_set(
        tmp_path,
        case("one", "escaped", "bug", request={"known_concerns": ["Empty lists?"]}),
    )

    assert check_cases(folder, capsys)["cases_with_known_concerns"] == ["one"]


def test_check_cases_refuses_an_invalid_set(tmp_path, capsys) -> None:
    folder = write_case_set(tmp_path, case("one", "escaped"))

    assert main(["check-cases", "--cases", str(folder)]) == 2
    assert json.loads(capsys.readouterr().err)["error_type"] == "InvalidCaseSet"
