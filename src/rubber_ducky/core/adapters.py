"""Provider-neutral LangChain adapters for review participants."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ValidationError

from rubber_ducky.core.review_draft import (
    FollowUpReviewDraft,
    ReviewDraft,
    RoundOneReviewDraft,
    WithdrawnConcern,
    settle_draft,
    withdrawn_concerns,
)
from rubber_ducky.core.usage import UsageRecorder
from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewState,
    ReviewStatus,
    apply_event,
    next_concern_number,
)
from rubber_ducky_protocol.models import (
    UNCHANGED,
    ClosureResponse,
    Disposition,
    EscalationSummary,
    RebuttalBase,
    ReviewResponse,
)


class StructuredOutputModel(Protocol):
    """Minimal LangChain model contract required by participant adapters."""

    def with_structured_output(
        self,
        schema: type[BaseModel],
        **kwargs: Any,
    ) -> Runnable[Any, Any]: ...


@dataclass(frozen=True)
class ReviewGeneration:
    """Validated reviewer message plus bounded retry diagnostics.

    ``withdrawn_concerns`` covers every attempt, including refused ones. It keeps
    the IDs the reviewer gave, which a concern in ``response`` may have taken over.
    """

    response: ReviewResponse | ClosureResponse
    attempts: int
    validation_errors: tuple[str, ...] = ()
    withdrawn_concerns: tuple[WithdrawnConcern, ...] = ()


@dataclass(frozen=True)
class RejectedGeneration:
    """The last reviewer output rejected after every attempt was spent.

    ``response`` is the model output exactly as returned (or as validated,
    when only the lifecycle rejected it); it is never repaired.
    """

    response: object
    attempts: int
    validation_errors: tuple[str, ...]


RejectionHandler = Callable[[RejectedGeneration], None]


# Structured-field rules enforced by ``core/lifecycle.py``. The protocol
# document is named in the system message but not sent, so the reviewer only
# learns these rules from here.
_REVIEWER_FIELD_RULES = (
    "What blocks:\n"
    "- A blocking concern is a problem that must be fixed before the work is "
    "accepted. Asking for a comment, other wording or a confirmation is a "
    "suggestion, unless the review request says otherwise.\n"
    "- Check a concern before you write it. If you find it wrong or not blocking "
    "while writing it, put its ID in withdrawn_concern_ids; saying so in its "
    "text does not take it back.\n\n"
    "Structured-field rules (the review is rejected if any is broken):\n"
    "- blocking_concerns and suggestions contain ONLY concerns you are raising "
    "for the first time in this response. Their IDs continue the "
    "conversation-wide B and S sequences: after B1-B3 have been raised, the "
    "next new blocking concern is B4. Never list an earlier concern ID in "
    "blocking_concerns or suggestions again.\n"
    "- withdrawn_concern_ids may contain only IDs from this response's "
    "blocking_concerns. Those concerns are removed, so choose the verdict as if "
    "you had never raised them.\n"
    "- Every open blocking concern is carried forward automatically. It stays "
    "open unless its ID is in resolved_concern_ids. To keep an existing "
    "concern open (for example one the worker disputed and you still hold), "
    "leave its ID out of both resolved_concern_ids and blocking_concerns.\n"
    "- resolved_concern_ids may contain only currently open blocking concern "
    "IDs.\n"
    "- In round 2 and later, prior_point_responses must answer every R point "
    "of the most recent rebuttal, once each, in order.\n"
    "- In round 2 and later, prior_concern_responses answers the worker's "
    "disposition reasons from the most recent rebuttal, by concern ID, once "
    "each, in increasing ID order. Every one of those concerns that you keep "
    "open MUST have an entry: why the worker's reason does not resolve it, or, "
    "if the worker ACCEPTed it, what the revision still gets wrong. You may "
    "also answer concerns you resolve. An entry never resolves a concern; only "
    "resolved_concern_ids does.\n"
    "- APPROVE requires that no blocking concern stays open. REVISE and "
    "ESCALATE require at least one blocking concern to stay open."
)


_CLOSURE_RULES = (
    "This is the closure check, not a review round. The rounds are over; the "
    "worker says it has fixed at least one concern that you left open, and its "
    "last rebuttal holds the revision.\n"
    "- Decide for each open concern whether the revision resolves it. Read the "
    "revision itself: the worker's ACCEPT is a claim, not evidence.\n"
    "- A fix that breaks something else which must be fixed does not resolve its "
    "concern. Say what it breaks in that concern's reason.\n"
    "- You cannot raise new concerns here.\n\n"
    "Structured-field rules (the answer is rejected if any is broken):\n"
    "- findings answers every open blocking concern once, in increasing ID "
    "order, and no other concern. reason says what you checked in the revision, "
    "or what is still wrong.\n"
    "- The verdict is APPROVE if every finding is resolved, and ESCALATE if any "
    "is not. Concerns that are not resolved go to the human operator."
)


def _require_answers_to_open_concerns(
    state: ReviewState,
    response: ReviewResponse,
) -> None:
    """Require a reply to every rebutted concern the reviewer keeps open.

    An accepted concern counts too: the worker claims to have fixed it, so it
    needs to hear what is still wrong. This is a generation-time rule only: the
    lifecycle keeps the field optional so journals written before the rule or
    the field existed still replay.
    """

    if response.round == 1 or not state.rebuttals:
        return
    resolved_ids = set(response.resolved_concern_ids)
    answered_ids = {reply.concern_id for reply in response.prior_concern_responses}
    unanswered_ids = tuple(
        disposition.concern_id
        for disposition in state.rebuttals[-1].blocking_responses
        if disposition.concern_id not in resolved_ids
        and disposition.concern_id not in answered_ids
    )
    if unanswered_ids:
        raise InvalidTransition(
            "prior_concern_responses must answer every earlier concern that stays "
            f"open: missing {unanswered_ids}"
        )


def validation_diagnostic(error: ValidationError) -> str:
    """Keep schema failure evidence without persisting model-provided values."""

    entries = []
    for item in error.errors(
        include_url=False,
        include_context=False,
        include_input=False,
    ):
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        entries.append(f"{location}: {item['type']}: {item['msg']}")
    return "; ".join(entries)[:2000]


_MAX_REVIEW_ROUNDS = 3


def _reviewer_turn_briefing(state: ReviewState) -> str:
    """State this turn's round and exact IDs, so the reviewer need not derive them.

    The canonical state dump holds all of this, but models misread it: they
    re-list open concerns or restart ID sequences. Stating the round, the
    open concerns and the next free IDs in plain words prevents that.
    """

    round_number = len(state.responses) + 1
    lines = [
        "Turn briefing:",
        (
            f"- This is review round {round_number} of {_MAX_REVIEW_ROUNDS}"
            + (
                ", the final round. Blocking concerns still open after it go to "
                "the human operator."
                if round_number == _MAX_REVIEW_ROUNDS
                else "."
            )
        ),
    ]
    open_ids = [concern.id for concern in state.open_blocking_concerns]
    lines.append(
        f"- Open blocking concerns: {', '.join(open_ids)}. They stay open unless "
        "listed in resolved_concern_ids; do not list them in blocking_concerns."
        if open_ids
        else "- There are no open blocking concerns."
    )
    lines.append(
        "- A new blocking concern you raise in this response is "
        f"B{next_concern_number(state, 'B')}, and a new suggestion is "
        f"S{next_concern_number(state, 'S')}. Number any further ones upward "
        "from there."
    )
    if state.rebuttals:
        latest = state.rebuttals[-1]
        point_ids = [point.id for point in latest.new_points]
        lines.append(
            f"- prior_point_responses must answer exactly: {', '.join(point_ids)}."
            if point_ids
            else "- The latest rebuttal raised no R points; leave "
            "prior_point_responses empty."
        )
        lines.append(
            "- The worker answered every open concern; each one you keep open "
            "needs a prior_concern_responses entry saying what is still wrong."
        )
        contested_ids = [
            reply.concern_id
            for reply in latest.blocking_responses
            if reply.disposition is not Disposition.ACCEPT
        ]
        if contested_ids:
            lines.append(
                f"- The worker disputed or clarified: {', '.join(contested_ids)}."
            )
    return "\n".join(lines) + "\n\n"


def _closure_briefing(state: ReviewState) -> str:
    open_ids = ", ".join(concern.id for concern in state.open_blocking_concerns)
    return f"Turn briefing:\n- findings must answer exactly: {open_ids}.\n\n"


def _participant_messages(
    role: str,
    state: ReviewState,
    evidence_instruction: str = "",
    role_rules: str = "",
    turn_briefing: str = "",
) -> list[BaseMessage]:
    return [
        SystemMessage(
            content=(
                f"You are the {role} in review-protocol.md v1.3. "
                "Return only the requested structured protocol message. "
                "You have no tools and must not perform external writes."
                + (f"\n\n{role_rules}" if role_rules else "")
            )
        ),
        HumanMessage(
            content=(
                f"{turn_briefing}"
                "Produce the next protocol event for this canonical review state:\n"
                f"{state.model_dump_json(indent=2)}"
                f"{evidence_instruction}"
            )
        ),
    ]


@dataclass(frozen=True)
class ReviewerAdapter:
    """Generate validated reviewer responses without binding tools.

    A candidate must pass both the response schema and the lifecycle
    transition (``apply_event``) for the current state. Either failure is fed
    back to the model on the next attempt, within ``max_validation_attempts``.
    When every attempt fails, ``on_rejected`` receives the last rejected
    output before the final error is raised.
    """

    model: StructuredOutputModel
    max_validation_attempts: int = 2
    on_rejected: RejectionHandler | None = None
    usage_recorder: UsageRecorder = field(default_factory=UsageRecorder)

    def review(self, state: ReviewState) -> ReviewResponse | ClosureResponse:
        return self.review_with_diagnostics(state).response

    def review_with_diagnostics(self, state: ReviewState) -> ReviewGeneration:
        """Generate the next numbered response, or the closure response."""

        closing = state.status is ReviewStatus.AWAITING_CLOSURE_RESPONSE
        if not closing and state.status is not ReviewStatus.AWAITING_REVIEW_RESPONSE:
            raise InvalidTransition(
                f"reviewer cannot act while status is {state.status.value}"
            )
        if self.max_validation_attempts < 1:
            raise ValueError("max_validation_attempts must be positive")
        response_schema: type[ReviewDraft | ClosureResponse]
        if closing:
            response_schema = ClosureResponse
        elif state.responses:
            response_schema = FollowUpReviewDraft
        else:
            response_schema = RoundOneReviewDraft
        diagnostics: list[str] = []
        withdrawn: list[WithdrawnConcern] = []
        for attempt in range(1, self.max_validation_attempts + 1):
            correction = ""
            if diagnostics:
                correction = (
                    "\n\nThe previous structured response failed validation. "
                    "Regenerate the entire response and correct every error. "
                    + (
                        ""
                        if closing
                        else "New concern IDs continue the conversation-wide B and S "
                        "sequences; "
                    )
                    + "follow the structured-field rules exactly. "
                    f"Validation error:\n{diagnostics[-1]}"
                )
            runnable = self.model.with_structured_output(response_schema)
            messages = _participant_messages(
                "reviewer",
                state,
                correction,
                role_rules=_CLOSURE_RULES if closing else _REVIEWER_FIELD_RULES,
                turn_briefing=(
                    _closure_briefing(state)
                    if closing
                    else _reviewer_turn_briefing(state)
                ),
            )
            raw_response: object = None
            try:
                with self.usage_recorder.model_call() as config:
                    raw_response = runnable.invoke(messages, config=config)
                draft = response_schema.model_validate(raw_response)
                if isinstance(draft, ClosureResponse):
                    response: ReviewResponse | ClosureResponse = draft
                else:
                    # Before the checks, so a refused answer's withdrawals are kept.
                    withdrawn.extend(withdrawn_concerns(draft, attempt))
                    response = settle_draft(state, draft)
                # Pure dry run: the returned state is discarded.
                apply_event(state, response)
                if isinstance(response, ReviewResponse):
                    _require_answers_to_open_concerns(state, response)
            except ValidationError as error:
                diagnostics.append(validation_diagnostic(error))
                if attempt == self.max_validation_attempts:
                    self._report_rejection(raw_response, attempt, diagnostics)
                    raise
                continue
            except InvalidTransition as error:
                diagnostics.append(f"lifecycle: {type(error).__name__}: {error}"[:2000])
                if attempt == self.max_validation_attempts:
                    self._report_rejection(draft, attempt, diagnostics)
                    raise
                continue
            return ReviewGeneration(
                response=response,
                attempts=attempt,
                validation_errors=tuple(diagnostics),
                withdrawn_concerns=tuple(withdrawn),
            )
        raise AssertionError("validation-attempt loop did not return or raise")

    def _report_rejection(
        self,
        response: object,
        attempts: int,
        diagnostics: list[str],
    ) -> None:
        if self.on_rejected is None:
            return
        self.on_rejected(
            RejectedGeneration(
                response=response,
                attempts=attempts,
                validation_errors=tuple(diagnostics),
            )
        )


@dataclass(frozen=True)
class WorkerAdapter:
    """Generate validated rebuttals or escalation summaries without tools.

    ``rebuttal_schema`` binds the domain's concrete rebuttal type, and
    ``unchanged_marker`` is the sentinel used when no revision is supplied.
    """

    model: StructuredOutputModel
    rebuttal_schema: type[RebuttalBase]
    unchanged_marker: str = UNCHANGED

    def respond(
        self,
        state: ReviewState,
        *,
        revised_diff: str | None = None,
    ) -> RebuttalBase | EscalationSummary:
        if state.status in {
            ReviewStatus.AWAITING_REBUTTAL,
            ReviewStatus.AWAITING_FINAL_POSITION,
        }:
            schema: type[RebuttalBase | EscalationSummary] = self.rebuttal_schema
        elif state.status is ReviewStatus.AWAITING_ESCALATION_SUMMARY:
            if revised_diff is not None:
                raise InvalidTransition(
                    "escalation summary does not accept a revised diff"
                )
            schema = EscalationSummary
        else:
            raise InvalidTransition(
                f"worker cannot act while status is {state.status.value}"
            )

        evidence_instruction = ""
        if schema is self.rebuttal_schema:
            evidence_instruction = (
                "\n\nNo revised diff was supplied by the caller. Do not ACCEPT concerns "
                f"or invent code; use exactly {self.unchanged_marker!r}."
                if revised_diff is None
                else (
                    "\n\nUse this caller-supplied revised diff exactly; do not alter or "
                    f"invent code:\n{revised_diff}"
                )
            )
        runnable = self.model.with_structured_output(schema)
        raw_response = runnable.invoke(
            _participant_messages("worker", state, evidence_instruction)
        )
        event = schema.model_validate(raw_response)
        if isinstance(event, RebuttalBase):
            if revised_diff is None:
                if event.accepts_any_concern():
                    raise InvalidTransition(
                        "ACCEPT requires a caller-supplied revised diff"
                    )
                if not event.is_unchanged():
                    raise InvalidTransition("worker adapter cannot invent revised code")
            elif event.revised_text() != revised_diff:
                raise InvalidTransition(
                    "model output does not match caller-supplied revised diff"
                )
        apply_event(state, event)
        return event
