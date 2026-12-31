"""An installed version must say which one it is, and always be the same code."""

import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from rubber_ducky.adr.cli import main as adr_main
from rubber_ducky.code.cli import main as code_main
from rubber_ducky.mcp_server import run as mcp_run
from rubber_ducky.measure.cli import main as measure_main
from rubber_ducky.plan.cli import main as plan_main

ROOT = Path(__file__).parents[1]
PROTOCOL = "packages/rubber-ducky-protocol"


def project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]


@pytest.mark.parametrize(
    ("command", "main"),
    [
        ("rubber-ducky-code", code_main),
        ("rubber-ducky-plan", plan_main),
        ("rubber-ducky-adr", adr_main),
        ("rubber-ducky-measure", measure_main),
        ("rubber-ducky-mcp", mcp_run),
    ],
)
def test_command_prints_its_version(command, main, capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["--version"])

    assert stopped.value.code == 0
    assert capsys.readouterr().out == f"{command} {project()['version']}\n"


def test_protocol_dependency_is_fixed_to_the_code_in_this_checkout() -> None:
    # With a branch here, reinstalling an old version would bring in new rules.
    (dependency,) = [
        entry
        for entry in project()["dependencies"]
        if entry.startswith("rubber-ducky-protocol")
    ]
    pinned = re.search(r"\.git@([0-9a-f]{40})#subdirectory=(\S+)$", dependency)
    assert pinned, f"not fixed to a full commit: {dependency}"
    assert pinned[2] == PROTOCOL
    if not (ROOT / ".git").exists():
        pytest.skip("comparing with the pinned commit needs a git checkout")

    difference = subprocess.run(
        ["git", "diff", "--stat", pinned[1], "--", PROTOCOL],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert difference.returncode == 0, difference.stderr
    assert not difference.stdout, (
        "the protocol package changed after the commit pyproject.toml installs; "
        f"point the dependency at the commit with the change:\n{difference.stdout}"
    )
