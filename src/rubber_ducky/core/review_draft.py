"""What the reviewer model fills in, and how it becomes a protocol response.

A model writes its fields in order and can't delete what it has written, so it
sometimes finds a concern wrong while writing it. ``withdrawn_concern_ids`` lets
it take that concern back before it reaches the verdict. The field exists only
here: the stored ``ReviewResponse`` never contains a withdrawn concern.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field

from rubber_ducky_protocol.lifecycle import (
    InvalidTransition,
    ReviewState,
    next_concern_number,
)
from rubber_ducky_protocol.models import (
    Concern,
    Position,
    PriorConcernResponse,
    PriorPointResponse,
    ProtocolModel,
    ReviewResponse,
    RoundNumber,
    Verdict,
)

_BlockingId = Annotated[str, Field(pattern=r"^B[1-9][0-9]*$")]
_WithdrawnIds = Annotated[
    tuple[_BlockingId, ...],
    Field(
        default_factory=tuple,
        description=(
            "IDs from this response's blocking_concerns that you take back: "
            "they turned out wrong, or don't block. They are removed before "
            "the verdict is checked."
        ),
    ),
]


def _require_every_property(schema: dict[str, Any]) -> None:
    """Ask the model for every field, so that it writes them in order.

    It writes required properties in the schema's order, but may put optional
    ones anywhere, even after the verdict. An answer that leaves out a field
    with a default is still accepted.
    """

    schema["required"] = list(schema["properties"])


class _ReviewDraftModel(ProtocolModel):
    model_config = ConfigDict(json_schema_extra=_require_every_property)


# The model sees each docstring as the description of its answer, and writes the
# fields in the order they are declared: withdrawals must come before the verdict.
class RoundOneReviewDraft(_ReviewDraftModel):
    """Reviewer output fields valid before any worker rebuttal exists."""

    round: Literal[1]
    position: Position
    blocking_concerns: tuple[Concern, ...] = Field(default_factory=tuple)
    suggestions: tuple[Concern, ...] = Field(default_factory=tuple)
    withdrawn_concern_ids: _WithdrawnIds
    verdict: Verdict


class FollowUpReviewDraft(_ReviewDraftModel):
    """Reviewer output fields for round 2 and later."""

    round: RoundNumber
    position: Position
    blocking_concerns: tuple[Concern, ...] = Field(default_factory=tuple)
    suggestions: tuple[Concern, ...] = Field(default_factory=tuple)
    withdrawn_concern_ids: _WithdrawnIds
    resolved_concern_ids: tuple[_BlockingId, ...] = Field(default_factory=tuple)
    prior_concern_responses: tuple[PriorConcernResponse, ...] = Field(
        default_factory=tuple
    )
    prior_point_responses: tuple[PriorPointResponse, ...] = Field(default_factory=tuple)
    verdict: Verdict


ReviewDraft = RoundOneReviewDraft | FollowUpReviewDraft


@dataclass(frozen=True)
class WithdrawnConcern:
    """A concern the reviewer took back, with the ID it first gave it."""

    attempt: int
    raised_as: str
    text: str


def withdrawn_concerns(
    draft: ReviewDraft,
    attempt: int,
) -> tuple[WithdrawnConcern, ...]:
    return tuple(
        WithdrawnConcern(attempt, concern.id, concern.text)
        for concern in draft.blocking_concerns
        if concern.id in draft.withdrawn_concern_ids
    )


def settle_draft(state: ReviewState, draft: ReviewDraft) -> ReviewResponse:
    """Return the protocol response, without the withdrawn concerns.

    The concerns that stay are renumbered, because IDs must be consecutive. The
    verdict is never changed: one that no longer fits is an error, so that an
    approval is always the reviewer's own.
    """

    fields = draft.model_dump(exclude={"withdrawn_concern_ids"})
    withdrawn_ids = set(draft.withdrawn_concern_ids)
    if not withdrawn_ids:
        return ReviewResponse.model_validate(fields)

    _check_withdrawal(state, draft, withdrawn_ids)
    kept = [c for c in draft.blocking_concerns if c.id not in withdrawn_ids]

    first = next_concern_number(state, "B")
    new_ids = {c.id: f"B{number}" for number, c in enumerate(kept, first)}
    replacements = {
        **{old: new for old, new in new_ids.items() if old != new},
        **{old: f"[withdrawn {old}]" for old in withdrawn_ids},
    }
    fields["blocking_concerns"] = [
        {**concern.model_dump(), "id": new_ids[concern.id]} for concern in kept
    ]
    _update_references(state, fields, replacements)
    return ReviewResponse.model_validate(fields)


def _check_withdrawal(
    state: ReviewState,
    draft: ReviewDraft,
    withdrawn_ids: set[str],
) -> None:
    raised_ids = tuple(concern.id for concern in draft.blocking_concerns)
    unknown_ids = tuple(sorted(withdrawn_ids - set(raised_ids)))
    if unknown_ids:
        raise InvalidTransition(
            "withdrawn_concern_ids may name only blocking concerns raised in this "
            f"response: {unknown_ids}"
        )
    # Checked here as well as in the lifecycle, which only sees the new numbers.
    first = next_concern_number(state, "B")
    expected_ids = tuple(f"B{first + index}" for index in range(len(raised_ids)))
    if raised_ids != expected_ids:
        raise InvalidTransition(
            f"expected new B IDs {expected_ids}, got {raised_ids}"
        )
    resolved_ids = set(getattr(draft, "resolved_concern_ids", ()))
    if resolved_ids & set(raised_ids):
        raise InvalidTransition(
            "resolved_concern_ids cannot name a concern raised in this response: "
            f"{tuple(sorted(resolved_ids & set(raised_ids)))}. Take one back with "
            "withdrawn_concern_ids alone"
        )
    still_open = (
        {concern.id for concern in state.open_blocking_concerns} - resolved_ids
    ) | (set(raised_ids) - withdrawn_ids)
    if draft.verdict is not Verdict.APPROVE and not still_open:
        raise InvalidTransition(
            f"{draft.verdict.value} needs a blocking concern that stays open, but "
            "every one was withdrawn or resolved. If a problem must still be fixed, "
            "raise it and leave its ID out of withdrawn_concern_ids. If none is "
            "left, the verdict is APPROVE"
        )


def _update_references(
    state: ReviewState,
    fields: dict[str, Any],
    replacements: Mapping[str, str],
) -> None:
    """Rewrite mentions of withdrawn and renumbered concerns in the kept text.

    A mention is ambiguous when the review so far also contains it, for example
    as a spreadsheet cell in the diff. Rewriting it could then change what the
    reviewer said, so the response is refused instead.
    """

    pattern = re.compile(rf"\b(?:{'|'.join(replacements)})\b")
    entries = [
        (entry, text_field)
        for name, text_field in (
            ("blocking_concerns", "text"),
            ("suggestions", "text"),
            ("prior_concern_responses", "response"),
            ("prior_point_responses", "response"),
        )
        for entry in fields.get(name, ())
    ]
    mentioned = {
        match for entry, key in entries for match in pattern.findall(entry[key])
    }
    if not mentioned:
        return
    ambiguous = mentioned.intersection(
        match
        for text in _strings(state.model_dump())
        for match in pattern.findall(text)
    )
    if ambiguous:
        raise InvalidTransition(
            "concerns are renumbered after a withdrawal, and it is unclear whether "
            f"{tuple(sorted(ambiguous))} means a concern or something in the "
            "reviewed text. Leave wrong concerns out instead of withdrawing them"
        )
    for entry, key in entries:
        entry[key] = pattern.sub(lambda match: replacements[match[0]], entry[key])


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)
