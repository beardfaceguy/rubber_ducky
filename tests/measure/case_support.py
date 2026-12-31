"""Invented case sets that are valid unless a test changes them."""

import json
from datetime import date
from pathlib import Path
from typing import Any

DEFAULT_REQUEST = {
    "task_id": "EXAMPLE-1",
    "title": "Return the first item",
    "proposed_solution": "Add a helper.",
    "relevant_diff": "+def first(items):\n+    return items[0]\n",
}


def bug(bug_id: str) -> dict[str, str]:
    return {
        "id": bug_id,
        "description": f"Known behaviour of {bug_id}.",
        "file": "src/example.py",
        "function": "first",
        "proof": f"proof-of-{bug_id}",
    }


def case(case_id: str, group: str, *bug_ids: str, **changes: Any) -> dict[str, Any]:
    """Describe a case; ``request`` updates the request, other names case.toml."""

    request = {
        **DEFAULT_REQUEST,
        "title": f"Change {case_id}",
        **changes.pop("request", {}),
    }
    settings = {
        "group": group,
        "source": f"source-of-{case_id}",
        "checked_by": "owner",
        "checked_on": date(2026, 12, 30),
        "bugs": [bug(bug_id) for bug_id in bug_ids],
    }
    if group == "clean":
        settings["merged_on"] = date(2026, 12, 1)
    return {"id": case_id, "request": request, "settings": {**settings, **changes}}


def write_case_set(folder: Path, *cases: dict[str, Any]) -> Path:
    folder = folder / "cases"
    folder.mkdir()
    (folder / "case-set.toml").write_text('name = "example"\nversion = 1\n')
    for item in cases:
        case_folder = folder / item["id"]
        case_folder.mkdir()
        (case_folder / "case.toml").write_text(_toml(item["settings"]))
        (case_folder / "request.json").write_text(json.dumps(item["request"]))
    return folder


def _toml(settings: dict[str, Any]) -> str:
    lines = [
        f"{key} = {_value(value)}"
        for key, value in settings.items()
        if key != "bugs" and value is not None
    ]
    for item in settings["bugs"]:
        lines.append("[[bugs]]")
        lines += [f"{key} = {_value(value)}" for key, value in item.items()]
    return "\n".join(lines) + "\n"


def _value(value: Any) -> str:
    return value.isoformat() if isinstance(value, date) else json.dumps(value)
