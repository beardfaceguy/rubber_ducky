"""Review known cases with one model, and match its concerns to their bugs."""

import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from importlib.metadata import version
from pathlib import Path

from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.adapters import StructuredOutputModel
from rubber_ducky.core.json_output import UnusableReviewerAnswer
from rubber_ducky.core.persistence import PersistenceConflict
from rubber_ducky.core.reviewer_config import ReviewerModelConfig, ReviewerModelFactory
from rubber_ducky.core.usage import UsageRecorder
from rubber_ducky.measure.cases import Case, CaseSet, InvalidCaseSet, unchecked_cases
from rubber_ducky.measure.matcher import MATCHER_PROMPT_SHA256, match_concern
from rubber_ducky.measure.store import (
    Judgement,
    ModelChoice,
    ResultsStore,
    ReviewRecord,
    RunCase,
    RunSettings,
)
from rubber_ducky_protocol.lifecycle import InvalidTransition

# Rough figures from a few real reviews; only the estimate uses them.
_CHARACTERS_PER_TOKEN = 3.5
_REVIEW_PROMPT_TOKENS = 1_400
_REVIEW_OUTPUT_TOKENS = 1_500
_MATCHES_PER_REVIEW = 3
_MATCH_PROMPT_TOKENS = 500
_MATCH_OUTPUT_TOKENS = 150

_EVENT_ID = "review-1"
_MAX_OUTAGES_IN_A_ROW = 3
# The model answered, but not usefully. Any other failure is an outage.
_BAD_ANSWERS = (
    ValidationError,
    InvalidTransition,
    UnusableReviewerAnswer,
    OutputParserException,
)
# HTTP statuses for a request that is wrong in itself, such as one that is too long.
_REJECTED_REQUEST = (400, 413, 422)


class RunStopped(RuntimeError):
    """Raised when a provider seems to be down or to refuse every request."""


def estimate(
    case_set: CaseSet,
    repeat: int,
    done: Collection[tuple[str, int]] = (),
    unmatched: Iterable[str] = (),
) -> dict[str, int]:
    """Guess the tokens of what is left to do.

    ``unmatched`` has the case ID of each concern of a finished review that the
    matcher still has to look at.
    """

    totals = dict.fromkeys(
        (
            "reviews",
            "review_input_tokens",
            "review_output_tokens",
            "matcher_input_tokens",
            "matcher_output_tokens",
        ),
        0,
    )
    waiting = Counter(unmatched)
    for case in case_set.cases:
        reviews = sum((case.id, number) not in done for number in _repeats(repeat))
        request = json.dumps(case.request.model_dump(mode="json"), ensure_ascii=False)
        totals["reviews"] += reviews
        totals["review_input_tokens"] += reviews * (
            _tokens(request) + _REVIEW_PROMPT_TOKENS
        )
        totals["review_output_tokens"] += reviews * _REVIEW_OUTPUT_TOKENS
        if case.bugs:
            matches = reviews * _MATCHES_PER_REVIEW + waiting[case.id]
            totals["matcher_input_tokens"] += matches * (
                _tokens(case.request.relevant_diff) + _MATCH_PROMPT_TOKENS
            )
            totals["matcher_output_tokens"] += matches * _MATCH_OUTPUT_TOKENS
    return totals


def _tokens(text: str) -> int:
    return round(len(text) / _CHARACTERS_PER_TOKEN)


def _repeats(repeat: int) -> range:
    return range(1, repeat + 1)


def open_run(
    case_set: CaseSet,
    folder: Path,
    reviewer: ReviewerModelConfig,
    matcher: ReviewerModelConfig,
    repeat: int,
) -> ResultsStore:
    """Create the results folder, or open it if it holds this same run."""

    unchecked = unchecked_cases(case_set)
    if unchecked:
        raise InvalidCaseSet(
            f"nobody has checked these cases yet: {', '.join(unchecked)}"
        )
    return ResultsStore.create_or_continue(
        folder,
        RunSettings(
            rubber_ducky_version=version("rubber-ducky"),
            case_set_name=case_set.name,
            case_set_version=case_set.version,
            case_set_digest=case_set.digest,
            repeat=repeat,
            reviewer=_choice(reviewer),
            matcher=_choice(matcher),
            matcher_prompt_sha256=MATCHER_PROMPT_SHA256,
            cases=tuple(
                RunCase(
                    id=case.id,
                    group=case.group,
                    bugs={bug.id: bug.description for bug in case.bugs},
                )
                for case in case_set.cases
            ),
        ),
    )


def _choice(config: ReviewerModelConfig) -> ModelChoice:
    return ModelChoice(
        provider=config.provider, model=config.model, options=config.options
    )


def _print_progress(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def run_cases(
    case_set: CaseSet,
    store: ResultsStore,
    reviewer: ReviewerModelConfig,
    matcher: ReviewerModelConfig,
    *,
    factory: ReviewerModelFactory | None = None,
    progress: Callable[[str], None] = _print_progress,
) -> None:
    """Do every review and match that the results folder doesn't hold yet."""

    factory = factory or ReviewerModelFactory()
    with store.exclusive():
        # Both now, so that a missing key is found before anything is paid for.
        factory.create(reviewer)
        run = _Run(case_set, store, reviewer, factory.create(matcher), factory)
        run.match_concerns(unmatched(store))
        done = {(record.case_id, record.repeat) for record in store.reviews()}
        planned = [
            (case, number)
            for number in _repeats(store.settings.repeat)
            for case in case_set.cases
        ]
        for position, (case, number) in enumerate(planned, 1):
            if (case.id, number) in done:
                continue
            result = run.review(case, number)
            progress(f"{position}/{len(planned)} {_thread_id(case, number)}: {result}")
            # Not the older ones again: each try costs a call or two.
            run.match_concerns(
                item
                for item in unmatched(store)
                if (item.case_id, item.repeat) == (case.id, number)
            )
        run.finish()


def unmatched(store: ResultsStore) -> list[Judgement]:
    """Return the concerns that neither the matcher nor a person has judged."""

    return [
        item
        for item in store.judgements()
        if item.outcome == "unjudged" and item.ruling is None
    ]


def _thread_id(case: Case, number: int) -> str:
    return f"{case.id}-r{number}"


class _Run:
    def __init__(
        self,
        case_set: CaseSet,
        store: ResultsStore,
        reviewer: ReviewerModelConfig,
        matcher_model: StructuredOutputModel,
        factory: ReviewerModelFactory,
    ) -> None:
        self._cases = {case.id: case for case in case_set.cases}
        self._store = store
        self._reviewer = reviewer
        self._matcher_model = matcher_model
        self._factory = factory
        # A workspace of its own keeps real review journals out of it.
        self._service = CodeReviewService(store.folder / "workspace")
        self._matcher_outages = 0
        # Failures that may only mean that the provider is down. They become
        # results once the reviewer answers again; until then nothing is saved,
        # so continuing after a stop of any kind tries them again.
        self._pending: list[tuple[ReviewRecord, Exception]] = []

    def review(self, case: Case, number: int) -> str:
        """Do one review, keep its result, and describe it in a few words."""

        thread_id = _thread_id(case, number)
        recorder = UsageRecorder()
        self._service.start(thread_id, thread_id, case.request)
        try:
            state = self._service.generate_review(
                thread_id,
                _EVENT_ID,
                self._reviewer,
                factory=self._factory,
                usage_recorder=recorder,
            )
        except (sqlite3.Error, PersistenceConflict):
            raise
        except Exception as error:
            usage = recorder.usage
            # Without a call, or with the answer stored, the review didn't fail.
            if usage is None or self._service.store.has_event_id(thread_id, _EVENT_ID):
                raise
            record = ReviewRecord(
                case.id, number, type(error).__name__, str(error), usage
            )
            if isinstance(error, _BAD_ANSWERS):
                self._save_pending()
                self._store.save_review(record, None)
            else:
                self._pending.append((record, error))
                if len(self._pending) == _MAX_OUTAGES_IN_A_ROW:
                    raise _stopped(len(self._pending), error) from error
            return f"failed, {type(error).__name__}"

        usage = recorder.usage
        assert usage is not None  # A review was generated, or restored with its usage.
        (response,) = state.responses
        self._save_pending()
        self._store.save_review(
            ReviewRecord(case.id, number, None, None, usage), response
        )
        return (
            f"{len(response.blocking_concerns)} blocking, "
            f"{len(response.suggestions)} suggestions"
        )

    def finish(self) -> None:
        """Settle the failures that no later answer has explained."""

        if not self._pending:
            return
        # Requests the provider refuses while it answers others would fail again.
        answered = any(record.error_type is None for record in self._store.reviews())
        if answered and all(
            getattr(error, "status_code", None) in _REJECTED_REQUEST
            for _, error in self._pending
        ):
            self._save_pending()
            return
        error = self._pending[-1][1]
        raise _stopped(len(self._pending), error) from error

    def _save_pending(self) -> None:
        for record, _error in self._pending:
            self._store.save_review(record, None)
        self._pending = []

    def match_concerns(self, judgements: Iterable[Judgement]) -> None:
        for judgement in judgements:
            self._match(judgement)

    def _match(self, judgement: Judgement) -> None:
        recorder = UsageRecorder()
        try:
            match = match_concern(
                self._matcher_model,
                self._cases[judgement.case_id],
                judgement.text,
                recorder,
            )
        except Exception as error:
            if recorder.usage is None:
                raise
            self._store.save_match(
                judgement.id,
                "unjudged",
                None,
                f"{type(error).__name__}: {error}",
                recorder.usage,
            )
            if isinstance(error, _BAD_ANSWERS):
                self._matcher_outages = 0
                return
            self._matcher_outages += 1
            if self._matcher_outages == _MAX_OUTAGES_IN_A_ROW:
                raise _stopped(self._matcher_outages, error) from error
            return
        self._store.save_match(
            judgement.id,
            "none" if match.bug_id is None else "bug",
            match.bug_id,
            match.reason,
            recorder.usage,
        )
        self._matcher_outages = 0


def _stopped(failures: int, error: Exception) -> RunStopped:
    count = "1 failure" if failures == 1 else f"{failures} failures in a row"
    return RunStopped(
        f"stopped after {count} that may not be about the model's answers; run the "
        f"same command to continue. Last error: {type(error).__name__}: {error}"
    )
