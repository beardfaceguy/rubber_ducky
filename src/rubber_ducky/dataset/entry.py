"""One finished review as one JSON object."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from typing import Any

from rubber_ducky_protocol.lifecycle import ReviewState, ReviewStatus
from rubber_ducky_protocol.models import (
    ClosureResponse,
    EscalationSummary,
    HumanDecision,
    RebuttalBase,
    ReviewResponse,
)

from rubber_ducky.core.persistence import StoredEvent, StoredReview
from rubber_ducky.dataset.config import Payload, PrivacyConfig
from rubber_ducky.dataset.scrub import scrub

SCHEMA_VERSION = 1
FINISHED = frozenset(
    {
        ReviewStatus.APPROVED,
        ReviewStatus.WITHDRAWN,
        ReviewStatus.ESCALATED,
        ReviewStatus.RESOLVED,
    }
)
_EVENT_TYPES = (
    (ReviewResponse, "review_response"),
    (RebuttalBase, "rebuttal"),
    (ClosureResponse, "closure_response"),
    (EscalationSummary, "escalation_summary"),
    (HumanDecision, "human_decision"),
)
_REBUTTAL_FIELDS = frozenset(RebuttalBase.model_fields)


def build_entry(
    domain: str,
    thread_id: str,
    history: StoredReview,
    state: ReviewState,
    privacy: PrivacyConfig,
) -> dict[str, Any]:
    """Return the review's entry, without what ``privacy`` keeps out."""

    if state.status not in FINISHED:
        raise ValueError(f"review is not finished: {state.status.value}")
    request = history.request
    content = {
        "request": {
            "task_id": request.task_id,
            "title": request.title,
            "proposed_solution": request.proposed_solution,
            "known_concerns": list(request.known_concerns),
            "questions": list(request.questions),
            "payload": request.payload_text(),
        },
        "conversation": [_conversation_item(stored) for stored in history.events],
        # Scrubbed like the rest, because it repeats the human's decision.
        "labels": _labels(state),
    }
    if privacy.payload is Payload.HASH:
        for item in (content["request"], *content["conversation"]):
            if item.get("payload") is not None:
                item["payload"] = _hashed(item["payload"])
    replaced = 0
    if privacy.scrub:
        content, replaced = scrub(content)
    return {
        "schema_version": SCHEMA_VERSION,
        "id": _entry_id(domain, thread_id, history),
        "domain": domain,
        "reviewer": _reviewer(history),
        "protocol_version": request.protocol_version,
        **content,
        "timing": _timing(history),
        "privacy": {
            "scrubbed": privacy.scrub,
            "replacements": replaced,
            "payload": privacy.payload.value,
        },
        "provenance": {
            "rubber_ducky_version": version("rubber-ducky"),
            "exported_at": datetime.now(UTC).isoformat(),
        },
    }


def _conversation_item(stored: StoredEvent) -> dict[str, Any]:
    event = stored.event
    event_type = next(name for cls, name in _EVENT_TYPES if isinstance(event, cls))
    if isinstance(event, RebuttalBase):
        # Each mode names its revision differently; here it is always "payload".
        fields = event.model_dump(mode="json", include=set(_REBUTTAL_FIELDS))
        fields["payload"] = None if event.is_unchanged() else event.revised_text()
    else:
        fields = event.model_dump(mode="json")
    return {
        "type": event_type,
        "created_at": _iso(stored.created_at),
        **fields,
        "metadata": stored.metadata,
    }


def _hashed(payload: str) -> str:
    data = payload.encode("utf-8")
    return f"sha256:{sha256(data).hexdigest()} ({len(data)} bytes)"


def _entry_id(domain: str, thread_id: str, history: StoredReview) -> str:
    """Identify a review by what never changes about it, wherever it is stored.

    The first event is included because older journals have no start time, and
    test runs review the same request under the same name many times.
    """

    first = history.events[0].event.model_dump_json() if history.events else ""
    parts = [
        domain,
        thread_id,
        history.request.model_dump_json(),
        _iso(history.created_at),
        first,
    ]
    return sha256(json.dumps(parts).encode()).hexdigest()[:32]


def _reviewer(history: StoredReview) -> dict[str, str | None]:
    """Name the model behind the latest generated message, if there is one."""

    metadata = next(
        (
            stored.metadata
            for stored in reversed(history.events)
            if "model" in stored.metadata
        ),
        {},
    )
    return {"provider": metadata.get("provider"), "model": metadata.get("model")}


def _labels(state: ReviewState) -> dict[str, Any]:
    blocking = sum(len(response.blocking_concerns) for response in state.responses)
    decision = state.human_decision
    resolved_by = {
        ReviewStatus.ESCALATED: None,
        ReviewStatus.RESOLVED: "human",
    }.get(state.status, "agents")
    return {
        "rounds": len(state.responses),
        "issues_found": blocking + len(state.suggestions),
        "blocking_count": blocking,
        "closure_check": state.closure_response is not None,
        "escalated": state.escalation_summary is not None,
        "final_status": state.status.value,
        "resolved_by": resolved_by,
        "human_decision": decision and decision.model_dump(mode="json"),
    }


def _timing(history: StoredReview) -> dict[str, Any]:
    started = history.created_at
    ended = history.events[-1].created_at if history.events else None
    return {
        "started_at": _iso(started),
        "total_seconds": (ended - started).total_seconds()
        if started and ended
        else None,
    }


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()
