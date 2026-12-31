import asyncio
from hashlib import sha256
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from rubber_ducky.adr.mcp_server import server
from tests.adr.support import adr_markdown, evidence_json as make_evidence_json


def call_tool(name: str, arguments: dict):
    return asyncio.run(server.call_tool(name, arguments))


def start_adr(workspace: Path, evidence_json: str, markdown: str):
    return call_tool(
        "rubber_ducky_adr_start",
        {
            "workspace": str(workspace),
            "thread_id": "adr-1",
            "slug": "mcp",
            "request": {
                "task_id": "ADR-108",
                "title": "Add ADR mode",
                "proposed_solution": "Reuse protocol v1.3.",
                "adr_markdown": markdown,
                "adr_sha256": sha256(markdown.encode()).hexdigest(),
                "repository_revision": "abc123",
                "evidence": {
                    "schema_version": "1.0",
                    "relative_path": (
                        "ADR-108-mcp/artifacts/"
                        "round-1-request-evidence.json"
                    ),
                    "sha256": sha256(evidence_json.encode()).hexdigest(),
                },
            },
            "evidence_json": evidence_json,
        },
    )


def test_adr_mcp_exposes_six_tools_without_generate(tmp_path: Path) -> None:
    markdown = adr_markdown()
    evidence_json = make_evidence_json(markdown)
    tools = asyncio.run(server.list_tools())

    assert {tool.name for tool in tools} == {
        "rubber_ducky_adr_start",
        "rubber_ducky_adr_status",
        "rubber_ducky_adr_respond",
        "rubber_ducky_adr_rebut",
        "rubber_ducky_adr_respond_closure",
        "rubber_ducky_adr_resume",
    }
    rebut_tool = next(
        tool for tool in tools if tool.name == "rubber_ducky_adr_rebut"
    )
    assert {"rebuttal", "evidence_json"} <= set(
        rebut_tool.input_schema["properties"]
    )
    started = start_adr(tmp_path, evidence_json, markdown)

    assert started.is_error is False
    assert started.structured_content["state"]["status"] == (
        "awaiting_review_response"
    )
    start_tool = next(
        tool for tool in tools if tool.name == "rubber_ducky_adr_start"
    )
    assert list(
        Draft202012Validator(start_tool.output_schema).iter_errors(
            started.structured_content
        )
    ) == []


@pytest.mark.parametrize("evidence", [{}, {"evidence_json": None}])
def test_a_dispute_needs_no_evidence(tmp_path: Path, evidence: dict) -> None:
    markdown = adr_markdown()
    start_adr(tmp_path, make_evidence_json(markdown), markdown)
    common = {"workspace": str(tmp_path), "thread_id": "adr-1"}
    concern = {"id": "B1", "kind": "blocking", "text": "Weak."}
    call_tool(
        "rubber_ducky_adr_respond",
        {
            **common,
            "event_id": "review-1",
            "response": {
                "round": 1,
                "position": "DISAGREE",
                "blocking_concerns": [concern],
                "verdict": "REVISE",
            },
        },
    )

    result = call_tool(
        "rubber_ducky_adr_rebut",
        {
            **common,
            **evidence,
            "event_id": "rebuttal-1",
            "rebuttal": {
                "round": 1,
                "position": "DISAGREE",
                "blocking_responses": [
                    {"concern_id": "B1", "disposition": "DISPUTE", "reason": "No."}
                ],
                "repository_revision": "abc123",
                "requesting": "RE-REVIEW",
            },
        },
    )

    assert result.structured_content["expected_event"] == "review_response"
