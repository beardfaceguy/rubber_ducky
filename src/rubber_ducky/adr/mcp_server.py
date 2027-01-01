"""MCP transport facade for durable ADR reviews."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, BeforeValidator

from rubber_ducky.adr.models import (
    AdrRebuttal,
    AdrRebuttalInput,
    AdrReviewRequest,
    AdrReviewState,
    AdrStartInput,
)
from rubber_ducky.adr.service import AdrReviewService
from rubber_ducky_protocol.lifecycle import ReviewState, expected_event_type
from rubber_ducky_protocol.models import ClosureResponse, EscalationSummary, ReviewResponse
from rubber_ducky.mcp_instructions import server_instructions


class ReviewToolResult(BaseModel):
    """Structured result shared by all ADR review tools."""

    thread_id: str
    state: AdrReviewState
    expected_event: str | None


def _service(workspace: str) -> AdrReviewService:
    return AdrReviewService(Path(workspace).expanduser().resolve())


def _result(thread_id: str, state: ReviewState) -> ReviewToolResult:
    return ReviewToolResult(
        thread_id=thread_id,
        state=state,
        expected_event=expected_event_type(state.status),
    )


def _execute(
    thread_id: str,
    operation: Callable[[], ReviewState],
) -> ReviewToolResult:
    try:
        return _result(thread_id, operation())
    except Exception as error:
        raise ToolError(f"{type(error).__name__}: {error}") from error


# The MCP library parses a JSON string before validation unless the parameter is
# exactly ``str``, which would lose the bytes the evidence hash was taken from.
_OptionalText = Annotated[
    str, BeforeValidator(lambda value: "" if value is None else value)
]

_IDEMPOTENT_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def start_review(
    workspace: str,
    thread_id: str,
    slug: str,
    request: AdrReviewRequest,
    evidence_json: str,
) -> ReviewToolResult:
    return _execute(
        thread_id,
        lambda: _service(workspace).start_with_evidence(
            thread_id,
            slug,
            AdrStartInput(request=request, evidence_json=evidence_json),
        ),
    )


def review_status(workspace: str, thread_id: str) -> ReviewToolResult:
    return _execute(thread_id, lambda: _service(workspace).status(thread_id))


def submit_review_response(
    workspace: str,
    thread_id: str,
    event_id: str,
    response: ReviewResponse,
) -> ReviewToolResult:
    return _execute(
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, response),
    )


def submit_rebuttal(
    workspace: str,
    thread_id: str,
    event_id: str,
    rebuttal: AdrRebuttal,
    evidence_json: _OptionalText = "",
) -> ReviewToolResult:
    return _execute(
        thread_id,
        lambda: _service(workspace).submit_adr_rebuttal(
            thread_id,
            event_id,
            AdrRebuttalInput(
                rebuttal=rebuttal,
                evidence_json=evidence_json or None,
            ),
        ),
    )


def submit_closure_response(
    workspace: str,
    thread_id: str,
    event_id: str,
    response: ClosureResponse,
) -> ReviewToolResult:
    return _execute(
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, response),
    )


def resume_escalation(
    workspace: str,
    thread_id: str,
    event_id: str,
    summary: EscalationSummary,
) -> ReviewToolResult:
    return _execute(
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, summary),
    )


def register_tools(target: MCPServer) -> None:
    """Register the six ADR review tools onto ``target``."""

    target.tool(
        name="rubber_ducky_adr_start",
        description=(
            "Worker: start an ADR review with the exact Proposed ADR Markdown and "
            "its evidence file. Then run a separate, read-only reviewer and record "
            "its response with rubber_ducky_adr_respond."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(start_review)
    target.tool(
        name="rubber_ducky_adr_status",
        description=(
            "Load an ADR review's current state and expected_event (the next step). "
            "May repair its checkpoint, so it needs write access to the workspace."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(review_status)
    target.tool(
        name="rubber_ducky_adr_respond",
        description=(
            "Record, verbatim, the response of a separate, read-only reviewer that "
            "independently checked the ADR and its evidence. There is intentionally "
            "no ADR generate tool: run that reviewer (for example a separate agent) "
            "and record its response here. Never write a reviewer response yourself "
            "for your own ADR."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_review_response)
    target.tool(
        name="rubber_ducky_adr_rebut",
        description=(
            "Author: when expected_event is rebuttal, answer the response with "
            "ACCEPT, DISPUTE or CLARIFY for "
            "every blocking concern by ID. An ACCEPT carries the full revised "
            "Proposed ADR and a new evidence file; a dispute or clarification "
            "leaves both unchanged. Request RE-REVIEW (rounds 1-2), CLOSURE-CHECK "
            "(round 3, when you fixed a concern), FINAL-POSITION (round 3, when you "
            "fixed none) or WITHDRAWN."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_rebuttal)
    target.tool(
        name="rubber_ducky_adr_respond_closure",
        description=(
            "Record, verbatim, a separate, independent reviewer's closure response: "
            "whether the fixes sent with CLOSURE-CHECK resolve each concern still "
            "open after round 3. Never write it yourself for your own ADR."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_closure_response)
    target.tool(
        name="rubber_ducky_adr_resume",
        description=(
            "Author: record the escalation summary when round 3 or its closure "
            "check ends without APPROVE, or the reviewer returns ESCALATE. Call it "
            "when expected_event is escalation_summary. If it is rebuttal after "
            "round 3, you can first record your answer, and request CLOSURE-CHECK if "
            "you fixed a concern. The review ends as escalated; then stop and hand the decision to the human operator."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(resume_escalation)


server = MCPServer(
    name="rubber-ducky-adr",
    instructions=server_instructions(["adr"]),
    description="Durable, evidence-bound agent-to-agent ADR review",
)
register_tools(server)


def run() -> None:
    server.run(transport="stdio")
