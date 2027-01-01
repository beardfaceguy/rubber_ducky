"""MCP transport facade for the durable plan review application service.

The tool functions are registered onto a server via ``register_tools`` so the
same set can be mounted on a standalone plan server or the unified
``rubber_ducky`` server.
"""

from collections.abc import Callable
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field, JsonValue

from rubber_ducky_protocol.lifecycle import ReviewState, expected_event_type
from rubber_ducky_protocol.models import (
    ClosureResponse,
    EscalationSummary,
    HumanDecision,
    ReviewResponse,
)
from rubber_ducky.mcp_instructions import server_instructions
from rubber_ducky.core.reviewer_config import load_reviewer_config
from rubber_ducky.dataset.capture import capture_finished
from rubber_ducky.core.usage import ReviewUsage, UsageRecorder
from rubber_ducky.plan.models import PlanRebuttal, PlanReviewRequest, PlanReviewState
from rubber_ducky.plan.service import PlanReviewService


class ReviewToolResult(BaseModel):
    """Structured MCP result shared by all plan review tools."""

    thread_id: str
    state: PlanReviewState
    expected_event: str | None
    usage: ReviewUsage | None = Field(
        default=None,
        description=(
            "Tokens used to generate the review; null for tools that call no "
            "model. A null count is unknown."
        ),
    )


def _service(workspace: str) -> PlanReviewService:
    return PlanReviewService(Path(workspace).expanduser().resolve())


def _result(
    thread_id: str,
    state: ReviewState,
    usage: ReviewUsage | None,
) -> ReviewToolResult:
    return ReviewToolResult(
        thread_id=thread_id,
        state=state,
        expected_event=expected_event_type(state.status),
        usage=usage,
    )


def _generate_review(
    workspace: str,
    thread_id: str,
    event_id: str,
    provider: str | None,
    model: str | None,
    api_key_env: str | None,
    options: dict[str, JsonValue] | None,
    usage_recorder: UsageRecorder,
) -> ReviewState:
    workspace_path = Path(workspace).expanduser().resolve()
    config = load_reviewer_config(
        provider=provider,
        model=model,
        api_key_env=api_key_env,
        options=options,
    )
    return PlanReviewService(workspace_path).generate_review(
        thread_id,
        event_id,
        config,
        usage_recorder=usage_recorder,
    )


def _execute(
    workspace: str,
    thread_id: str,
    operation: Callable[[], ReviewState],
    usage_recorder: UsageRecorder | None = None,
    collect: bool = True,
) -> ReviewToolResult:
    try:
        state = operation()
        if collect:
            capture_finished(lambda: _service(workspace), thread_id, state)
        return _result(
            thread_id,
            state,
            usage_recorder.usage if usage_recorder is not None else None,
        )
    except Exception as error:
        raise ToolError(f"{type(error).__name__}: {error}") from error


_IDEMPOTENT_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_IDEMPOTENT_MODEL_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


def start_review(
    workspace: str,
    thread_id: str,
    slug: str,
    request: PlanReviewRequest,
) -> ReviewToolResult:
    return _execute(
        workspace,
        thread_id,
        lambda: _service(workspace).start(thread_id, slug, request),
    )


def review_status(workspace: str, thread_id: str) -> ReviewToolResult:
    return _execute(
        workspace,
        thread_id,
        lambda: _service(workspace).status(thread_id),
        collect=False,
    )


def submit_review_response(
    workspace: str,
    thread_id: str,
    event_id: str,
    response: ReviewResponse,
) -> ReviewToolResult:
    return _execute(
        workspace,
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, response),
    )


def generate_review_response(
    workspace: str,
    thread_id: str,
    event_id: str,
    provider: str | None = None,
    model: str | None = None,
    api_key_env: str | None = None,
    options: dict[str, JsonValue] | None = None,
) -> ReviewToolResult:
    usage_recorder = UsageRecorder()
    return _execute(
        workspace,
        thread_id,
        lambda: _generate_review(
            workspace,
            thread_id,
            event_id,
            provider,
            model,
            api_key_env,
            options,
            usage_recorder,
        ),
        usage_recorder,
    )


def submit_rebuttal(
    workspace: str,
    thread_id: str,
    event_id: str,
    rebuttal: PlanRebuttal,
) -> ReviewToolResult:
    return _execute(
        workspace,
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, rebuttal),
    )


def submit_closure_response(
    workspace: str,
    thread_id: str,
    event_id: str,
    response: ClosureResponse,
) -> ReviewToolResult:
    return _execute(
        workspace,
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
        workspace,
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, summary),
    )


def record_human_decision(
    workspace: str,
    thread_id: str,
    event_id: str,
    decision: HumanDecision,
) -> ReviewToolResult:
    return _execute(
        workspace,
        thread_id,
        lambda: _service(workspace).submit(thread_id, event_id, decision),
    )


def register_tools(target: MCPServer) -> None:
    """Register the eight plan review tools onto ``target``."""

    target.tool(
        name="rubber_ducky_plan_start",
        description=(
            "Worker: start a plan review by submitting the review request with the "
            "actual plan document, never a summary. Then get the round-1 review "
            "with rubber_ducky_plan_generate. Repeating the call for the same "
            "thread returns the existing review."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(start_review)
    target.tool(
        name="rubber_ducky_plan_status",
        description=(
            "Load a plan review's current state and expected_event (the next step). "
            "May repair a lagging checkpoint, so it needs write access to the "
            "workspace."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(review_status)
    target.tool(
        name="rubber_ducky_plan_respond",
        description=(
            "Record, verbatim, a reviewer response written by a separate, "
            "independent reviewer (another agent or a person who did not make the "
            "change). Never write a reviewer response yourself for your own change: "
            "to get an independent review, call rubber_ducky_plan_generate instead."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_review_response)
    target.tool(
        name="rubber_ducky_plan_generate",
        description=(
            "Get an independent review: the configured reviewer model writes the "
            "next reviewer response, or the closure response after a CLOSURE-CHECK, "
            "which is validated and recorded. This is the normal way for the worker "
            "to get each round's review. provider/model "
            "default to rubber ducky's config."
        ),
        annotations=_IDEMPOTENT_MODEL_WRITE,
        structured_output=True,
    )(generate_review_response)
    target.tool(
        name="rubber_ducky_plan_rebut",
        description=(
            "Worker: when expected_event is rebuttal, answer the response. Give "
            "ACCEPT, DISPUTE or CLARIFY with "
            "a reason for every blocking concern by ID, include revised_plan as the "
            "full revised plan (null when nothing changed), and request RE-REVIEW "
            "(rounds 1-2), CLOSURE-CHECK (round 3, when you fixed a concern), "
            "FINAL-POSITION (round 3, when you fixed none) or WITHDRAWN."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_rebuttal)
    target.tool(
        name="rubber_ducky_plan_respond_closure",
        description=(
            "Record, verbatim, a separate, independent reviewer's closure response: "
            "whether the fixes sent with CLOSURE-CHECK resolve each concern still "
            "open after round 3. Never write it yourself for your own change: call rubber_ducky_plan_generate instead."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(submit_closure_response)
    target.tool(
        name="rubber_ducky_plan_resume",
        description=(
            "Worker: record the escalation summary when round 3 or its closure "
            "check ends without APPROVE, or the reviewer returns ESCALATE. Call it "
            "when expected_event is escalation_summary. If it is rebuttal after "
            "round 3, you can first record your answer, and request CLOSURE-CHECK if "
            "you fixed a concern. The review ends as escalated; then stop and hand the decision to the human operator."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(resume_escalation)
    target.tool(
        name="rubber_ducky_plan_resolve",
        description=(
            "Record what the human operator decided about an escalated review, in "
            "their words, and whom they sided with. Only after they have told you "
            "their decision. Never decide yourself."
        ),
        annotations=_IDEMPOTENT_WRITE,
        structured_output=True,
    )(record_human_decision)


server = MCPServer(
    name="rubber-ducky-plan",
    instructions=server_instructions(["plan"]),
    description="Durable, protocol-validated agent-to-agent plan review",
)
register_tools(server)


def run() -> None:
    server.run(transport="stdio")
