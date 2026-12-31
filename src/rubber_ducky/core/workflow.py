"""LangGraph orchestration around the deterministic review reducer."""

from collections.abc import Callable, Iterable
from typing import Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from rubber_ducky.core.checkpointing import in_memory_review_checkpointer
from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewState,
    ReviewStatus,
    apply_event,
    expected_event_type,
    start_review,
)
from rubber_ducky_protocol.models import HumanDecision, ReviewRequestBase


class ReviewWorkflowState(TypedDict, total=False):
    """Checkpointed graph state for one review conversation."""

    request: ReviewRequestBase
    review: ReviewState


# The graph ends at ESCALATED. A human's decision, which may come much later or
# never, is added to the finished graph by ``record_human_decision``.
_TERMINAL_STATUSES = {
    ReviewStatus.APPROVED,
    ReviewStatus.WITHDRAWN,
    ReviewStatus.ESCALATED,
    ReviewStatus.RESOLVED,
}


def _make_initialize(
    state_cls: type[ReviewState],
) -> "Callable[[ReviewWorkflowState], ReviewWorkflowState]":
    def _initialize(state: ReviewWorkflowState) -> ReviewWorkflowState:
        return {"review": start_review(state["request"], state_cls=state_cls)}

    return _initialize


def _wait_for_event(state: ReviewWorkflowState) -> ReviewWorkflowState:
    review = state["review"]
    expected_round = (
        len(review.responses) + 1
        if review.status is ReviewStatus.AWAITING_REVIEW_RESPONSE
        else len(review.responses)
    )
    event_type = expected_event_type(review.status)
    if event_type is None:
        raise ValueError(
            f"terminal review cannot wait for event: {review.status.value}"
        )
    payload: dict[str, str | int] = {
        "status": review.status.value,
        "event_type": event_type,
    }
    if review.status not in {
        ReviewStatus.AWAITING_CLOSURE_RESPONSE,
        ReviewStatus.AWAITING_ESCALATION_SUMMARY,
    }:
        payload["round"] = expected_round
    validation_error: str | None = None
    while True:
        event = interrupt(
            payload
            if validation_error is None
            else {
                **payload,
                "error": validation_error,
            }
        )
        try:
            return {"review": apply_event(review, event)}
        except InvalidTransition as error:
            validation_error = str(error)


def _route_after_event(state: ReviewWorkflowState) -> Literal["wait", "end"]:
    return "end" if state["review"].status in _TERMINAL_STATUSES else "wait"


def record_human_decision(
    graph: CompiledStateGraph,
    config: RunnableConfig,
    decision: HumanDecision,
) -> None:
    """Add the human's decision to a graph that ended with an escalation."""

    review = graph.get_state(config).values["review"]
    if review.human_decision == decision:
        return  # Another process that sent the same decision was faster.
    graph.update_state(
        config,
        {"review": apply_event(review, decision)},
        as_node="wait_for_event",
    )


def build_review_graph(
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    state_cls: type[ReviewState] = ReviewState,
    additional_types: Iterable[type] = (),
) -> CompiledStateGraph:
    """Compile the review workflow with an in-memory saver by default.

    ``state_cls`` binds the domain's ``ReviewState`` subclass, and
    ``additional_types`` extends the default in-memory checkpoint allowlist
    with that domain's concrete payload types.
    """

    workflow = StateGraph(ReviewWorkflowState)
    workflow.add_node("initialize", _make_initialize(state_cls))
    workflow.add_node("wait_for_event", _wait_for_event)
    workflow.add_edge(START, "initialize")
    workflow.add_edge("initialize", "wait_for_event")
    workflow.add_conditional_edges(
        "wait_for_event",
        _route_after_event,
        {
            "wait": "wait_for_event",
            "end": END,
        },
    )
    if checkpointer is None:
        checkpointer = in_memory_review_checkpointer(additional_types)
    return workflow.compile(
        checkpointer=checkpointer,
        name="rubber-ducky-code",
    )
