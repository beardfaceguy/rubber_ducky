import asyncio
import tomllib
from pathlib import Path

import pytest

from rubber_ducky.adr.mcp_server import server as adr_server
from rubber_ducky.code.mcp_server import server as code_server
from rubber_ducky.mcp_instructions import server_instructions
from rubber_ducky.mcp_server import server as unified_server
from rubber_ducky.plan.mcp_server import server as plan_server


def _descriptions(server) -> dict[str, str]:
    return {tool.name: tool.description for tool in asyncio.run(server.list_tools())}


def test_unified_server_explains_the_review_loop() -> None:
    instructions = unified_server.instructions

    assert instructions == server_instructions(["code", "plan", "adr"])
    for phrase in (
        "WORKER",
        "REVIEWER",
        "*_start",
        "*_generate",
        "*_respond",
        "*_rebut",
        "*_resume",
        "ACCEPT",
        "DISPUTE",
        "CLARIFY",
        "RE-REVIEW",
        "FINAL-POSITION",
        "CLOSURE-CHECK",
        "*_respond_closure",
        "WITHDRAWN",
        "three rounds",
        "expected_event",
        "no generate tool",
    ):
        assert phrase in instructions, phrase


@pytest.mark.parametrize(
    ("server", "mode"),
    [(code_server, "code"), (plan_server, "plan"), (adr_server, "adr")],
)
def test_single_mode_servers_explain_their_own_mode(server, mode: str) -> None:
    assert server.instructions == server_instructions([mode])
    assert f"rubber_ducky_{mode}_*" in server.instructions


def test_adr_only_instructions_do_not_offer_generate() -> None:
    assert "*_generate" not in server_instructions(["adr"])


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        server_instructions(["poetry"])


@pytest.mark.parametrize("mode", ["code", "plan"])
def test_respond_points_authors_to_generate(mode: str) -> None:
    descriptions = _descriptions(unified_server)
    respond = descriptions[f"rubber_ducky_{mode}_respond"]

    assert "independent reviewer" in respond
    assert "Never write a reviewer response yourself" in respond
    assert f"rubber_ducky_{mode}_generate" in respond
    assert "independent review" in descriptions[f"rubber_ducky_{mode}_generate"]


def test_adr_respond_explains_missing_generate() -> None:
    respond = _descriptions(unified_server)["rubber_ducky_adr_respond"]

    assert "no ADR generate tool" in respond
    assert "Never write a reviewer response yourself" in respond


@pytest.mark.parametrize("mode", ["code", "plan", "adr"])
def test_workers_are_told_to_check_a_claim_before_accepting_it(mode: str) -> None:
    assert "check the code that produces" in server_instructions([mode])


@pytest.mark.parametrize("mode", ["code", "plan", "adr"])
def test_instructions_cover_an_escalation_in_round_three(mode: str) -> None:
    instructions = server_instructions([mode])

    assert "ESCALATE: in rounds 1-2 go to step 5; in round 3 see step 4" in instructions
    assert "call *_resume without it" in instructions


def test_the_readme_counts_the_tools_and_commands() -> None:
    root = Path(__file__).parents[1]
    readme = (root / "README.md").read_text()
    scripts = tomllib.loads((root / "pyproject.toml").read_text())["project"]["scripts"]

    assert f"all {len(_descriptions(unified_server))}\n" in readme
    assert len(scripts) == 9 and "installs nine executables" in readme
    for name in scripts:
        assert f"`{name}`" in readme, name
