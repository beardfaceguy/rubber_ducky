"""Collect a review when it finishes, if the user turned that on."""

import logging
from collections.abc import Callable

from rubber_ducky_protocol.lifecycle import ReviewState, replay_review

from rubber_ducky.code.models import ReviewRequest
from rubber_ducky.core.service import ReviewService
from rubber_ducky.dataset import corpus
from rubber_ducky.dataset.config import Capture, load_dataset_config
from rubber_ducky.dataset.entry import FINISHED, build_entry
from rubber_ducky.plan.models import PlanReviewRequest

_log = logging.getLogger(__name__)
_DOMAINS = {ReviewRequest: "code", PlanReviewRequest: "plan"}


def capture_finished(
    open_service: Callable[[], ReviewService], thread_id: str, state: ReviewState
) -> None:
    """Add a finished code or plan review to the corpus.

    The commands and MCP tools call this, not the service, so that the test
    reviews of ``rubber-ducky-measure`` stay out. It never raises: the review
    is already stored, and ``export`` can collect it later.
    """

    if state.status not in FINISHED:
        return
    try:
        config = load_dataset_config()
        if config.capture is Capture.OFF:
            return
        service = open_service()
        domain = _DOMAINS[service.request_model]
        # A linked corpus stays linked, and shares the lock of its target.
        path = config.corpus_path.resolve()
        with corpus.locked(path):
            # Read under the lock, so that an older state can't replace a newer.
            history = service.store.load_history(thread_id)
            latest = replay_review(
                history.request,
                tuple(stored.event for stored in history.events),
                state_cls=service.state_model,
            )
            entry = build_entry(domain, thread_id, history, latest, config)
            if config.capture is Capture.ALL or entry["labels"]["issues_found"]:
                corpus.put(path, entry)
    except Exception as error:  # noqa: BLE001 - see the docstring.
        _log.warning("review %r was not added to the dataset: %s", thread_id, error)
