"""Real code changes with known bugs, read from a folder and checked."""

import json
import re
import tomllib
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from rubber_ducky.code.models import ReviewRequest

MAX_DIFF_CHARACTERS = 80_000
MIN_CLEAN_DAYS = 14

_CASE_SET_FILE = "case-set.toml"
_CASE_FILE = "case.toml"
_REQUEST_FILE = "request.json"
_ID = r"[a-z0-9]+(-[a-z0-9]+)*"
_MAX_CASE_ID_CHARACTERS = 60
# The same rule as the audit log's, which would only refuse it during a paid run.
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Group = Literal["escaped", "caught", "clean"]
GROUPS: tuple[Group, ...] = get_args(Group)


class InvalidCaseSet(ValueError):
    """Raised with every problem found in a case set."""


class _CaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class KnownBug(_CaseModel):
    id: Annotated[str, Field(pattern=f"^{_ID}$")]
    description: Text
    file: Text
    function: Text
    proof: Text


class Case(_CaseModel):
    """One change; ``request`` is all that the reviewer gets to see."""

    id: str
    group: Group
    source: Text
    bugs: tuple[KnownBug, ...] = ()
    merged_on: date | None = None
    checked_by: Text | None = None
    checked_on: date | None = None
    request: ReviewRequest

    @model_validator(mode="after")
    def follows_the_rules(self) -> "Case":
        problems = [*self._bug_problems(), *self._date_problems()]
        if not re.fullmatch(_ID, self.id) or len(self.id) > _MAX_CASE_ID_CHARACTERS:
            problems.append(
                "the folder name must be lowercase words joined by hyphens, at most "
                f"{_MAX_CASE_ID_CHARACTERS} characters"
            )
        if len(self.request.relevant_diff) > MAX_DIFF_CHARACTERS:
            problems.append(f"the diff is over {MAX_DIFF_CHARACTERS:,} characters")
        if not _TASK_ID.fullmatch(self.request.task_id):
            problems.append(
                "the task ID must be 1-64 letters, digits, dots, hyphens or underscores"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _bug_problems(self) -> list[str]:
        if self.group == "clean":
            return ["a clean case can't have a known bug"] if self.bugs else []
        if not self.bugs:
            return [f"a case in group {self.group!r} needs a known bug"]
        ids = [bug.id for bug in self.bugs]
        repeated = sorted({bug_id for bug_id in ids if ids.count(bug_id) > 1})
        return [f"bug IDs are used twice: {', '.join(repeated)}"] if repeated else []

    def _date_problems(self) -> list[str]:
        problems = []
        if (self.checked_by is None) != (self.checked_on is None):
            problems.append("checked_by and checked_on must be given together")
        if self.group != "clean":
            return problems
        if self.merged_on is None:
            problems.append("a clean case needs merged_on")
        elif (
            self.checked_on is not None
            and (self.checked_on - self.merged_on).days < MIN_CLEAN_DAYS
        ):
            problems.append(
                f"a clean case must be merged at least {MIN_CLEAN_DAYS} days "
                "before it is checked"
            )
        return problems


class CaseSet(_CaseModel):
    name: Text
    version: Annotated[int, Field(ge=1)]
    digest: str
    cases: tuple[Case, ...]


def load_cases(folder: Path) -> CaseSet:
    """Read and check a case set; one error lists everything that is wrong."""

    case_set_file = folder / _CASE_SET_FILE
    if not case_set_file.is_file():
        raise InvalidCaseSet(f"not a case set, {case_set_file} is missing")
    case_folders = sorted(path.parent for path in folder.glob(f"*/{_CASE_FILE}"))
    problems = [
        f"{path.parent.name}: {_CASE_FILE} is missing"
        for path in sorted(folder.glob(f"*/{_REQUEST_FILE}"))
        if path.parent not in case_folders
    ]
    cases: list[Case] = []
    for case_folder in case_folders:
        try:
            cases.append(_load_case(case_folder))
        except (OSError, ValueError) as error:
            problems.append(f"{case_folder.name}: {_explain(error)}")
    if not case_folders:
        problems.append(f"no cases in {folder}")
    if problems:
        raise InvalidCaseSet("\n".join(problems))

    files = [case_set_file]
    for case_folder in case_folders:
        files += [case_folder / _CASE_FILE, case_folder / _REQUEST_FILE]
    try:
        return CaseSet(
            **{
                **_read_toml(case_set_file),
                "digest": _digest(folder, files),
                "cases": tuple(cases),
            }
        )
    except (OSError, ValueError) as error:
        raise InvalidCaseSet(f"{_CASE_SET_FILE}: {_explain(error)}") from error


def check_cases(folder: Path) -> dict[str, Any]:
    """Describe a valid case set, and what a person still has to look at."""

    case_set = load_cases(folder)
    groups = [case.group for case in case_set.cases]
    return {
        "name": case_set.name,
        "version": case_set.version,
        "digest": case_set.digest,
        "groups": {group: groups.count(group) for group in GROUPS},
        "unchecked_cases": unchecked_cases(case_set),
        # Such a request could give the bug away.
        "cases_with_known_concerns": [
            case.id for case in case_set.cases if case.request.known_concerns
        ],
    }


def unchecked_cases(case_set: CaseSet) -> list[str]:
    return [case.id for case in case_set.cases if case.checked_by is None]


def _load_case(folder: Path) -> Case:
    request = json.loads((folder / _REQUEST_FILE).read_text(encoding="utf-8"))
    return Case.model_validate(
        {**_read_toml(folder / _CASE_FILE), "id": folder.name, "request": request}
    )


def _read_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _digest(folder: Path, files: list[Path]) -> str:
    digest = sha256()
    for path in sorted(files):
        content = path.read_bytes()
        name = path.relative_to(folder).as_posix()
        digest.update(f"{name}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()


def _explain(error: Exception) -> str:
    """Describe an error without repeating the case's content."""

    if not isinstance(error, ValidationError):
        return str(error)
    return "; ".join(
        ".".join(str(part) for part in item["loc"]) + f": {item['msg']}"
        if item["loc"]
        else item["msg"].removeprefix("Value error, ")
        for item in error.errors(include_url=False, include_input=False)
    )
