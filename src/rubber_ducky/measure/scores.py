"""Turn a results folder into numbers, and compare several runs.

A bug counts as caught only through a blocking concern. A person's ruling always
wins over the matcher.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from itertools import combinations
from random import Random
from typing import Any

from rubber_ducky.measure.store import Judgement, ResultsStore, ReviewRecord
from rubber_ducky.measure.tokens import summarize_tokens

_RESAMPLES = 10_000
_FAIRNESS_NOTE = (
    "The 'caught' cases were found by the reviewer in use at the time, mostly Claude "
    "Opus 4.6, which gives that model an advantage there."
)
_BUG_GROUPS = ("escaped", "caught")
_SAME_IN_EVERY_RUN = (
    "case_set_digest",
    "repeat",
    "matcher",
    "matcher_prompt_sha256",
)

# A numerator and a denominator from one case.
Pair = tuple[float, float]
Range = tuple[float, float]


class NotComparable(ValueError):
    """Raised when runs were made under different conditions."""


def resampled_range(*groups: Sequence[Pair]) -> Range | None:
    """Return the 95% range of the ratio of sums, by resampling whole cases.

    Repeats of one case are not independent, so cases are drawn and not reviews.
    Each group is resampled by itself. There is no range when the draws can't
    differ: "0 to 0" would look certain.
    """

    known = [[pair for pair in group if pair[1]] for group in groups]
    known = [group for group in known if group]
    if not known:
        return None
    random = Random(0)
    ratios = []
    for _ in range(_RESAMPLES):
        drawn = [
            pair for group in known for pair in random.choices(group, k=len(group))
        ]
        ratios.append(sum(top for top, _ in drawn) / sum(under for _, under in drawn))
    ratios.sort()
    low = ratios[round(0.025 * (_RESAMPLES - 1))]
    high = ratios[round(0.975 * (_RESAMPLES - 1))]
    return None if low == high else (low, high)


def score(store: ResultsStore) -> dict[str, Any]:
    """Work out every number of one run."""

    settings = store.settings
    reviews = store.reviews()
    judgements = store.judgements()
    by_review: dict[tuple[str, int], list[Judgement]] = defaultdict(list)
    for judgement in judgements:
        by_review[judgement.case_id, judgement.repeat].append(judgement)
    by_case: dict[str, list[ReviewRecord]] = defaultdict(list)
    for record in reviews:
        by_case[record.case_id].append(record)

    caught: dict[str, list[Pair]] = {group: [] for group in _BUG_GROUPS}
    mentioned: Counter[str] = Counter()
    extra: Counter[str] = Counter()
    alarms: list[Pair] = []
    alarmed_reviews: list[Pair] = []
    confirmed = 0
    for case in settings.cases:
        records = by_case[case.id]
        if case.group == "clean":
            finished = [record for record in records if record.error_type is None]
            per_review = [
                [
                    item
                    for item in by_review[case.id, record.repeat]
                    if item.kind == "blocking" and item.ruling != "real"
                ]
                for record in finished
            ]
            alarms.append((sum(map(len, per_review)), len(finished)))
            alarmed_reviews.append((sum(map(bool, per_review)), len(finished)))
            confirmed += sum(
                item.ruling == "false_alarm" for items in per_review for item in items
            )
            continue
        count = 0
        for record in records:
            items = by_review[case.id, record.repeat]
            blocking = [item for item in items if item.kind == "blocking"]
            found = _bugs(blocking)
            count += len(found)
            mentioned[case.group] += len(_bugs(items) - found)
            extra.update(
                item.ruling or "unchecked"
                for item in blocking
                if _outcome(item) == "none"
            )
        caught[case.group].append((count, len(case.bugs) * len(records)))

    bugs_caught = {group: _share(caught[group]) for group in _BUG_GROUPS}
    bugs_caught["all"] = _share(*caught.values())
    planned = len(settings.cases) * settings.repeat
    failed = sum(record.error_type is not None for record in reviews)
    result = {
        "settings": settings.model_dump(mode="json", exclude={"cases"}),
        "complete": len(reviews) == planned,
        "reviews": {
            "planned": planned,
            "finished": len(reviews) - failed,
            "failed": failed,
        },
        "bugs_caught": bugs_caught,
        "mentioned_only": {
            **{group: mentioned[group] for group in _BUG_GROUPS},
            "all": mentioned.total(),
        },
        "false_alarms": {
            "count": _ratio(alarms)[0],
            "confirmed": confirmed,
            "per_review": _ratio(alarms)[2],
            "per_review_range": resampled_range(alarms),
            "reviews_with_any_share": _ratio(alarmed_reviews)[2],
            "reviews_with_any_range": resampled_range(alarmed_reviews),
        },
        "extra_concerns": {
            name: extra[name] for name in ("unchecked", "real", "false_alarm")
        },
        "unjudged": sum(_outcome(item) == "unjudged" for item in judgements),
        "tokens": {
            "reviews": summarize_tokens(record.usage for record in reviews),
            "matcher": summarize_tokens(
                item.usage for item in judgements if item.usage is not None
            ),
        },
    }
    return {**result, "notes": _notes(result)}


def _outcome(judgement: Judgement) -> str:
    if judgement.ruling is None:
        return judgement.outcome
    # A concern ruled real is right, but about a bug the case doesn't list.
    return "bug" if judgement.ruling == "bug" else "none"


def _bugs(judgements: Sequence[Judgement]) -> set[str | None]:
    return {
        item.bug_id if item.ruling is None else item.ruling_bug_id
        for item in judgements
        if _outcome(item) == "bug"
    }


def _ratio(pairs: Sequence[Pair]) -> tuple[float, float, float | None]:
    top = sum(pair[0] for pair in pairs)
    under = sum(pair[1] for pair in pairs)
    return top, under, top / under if under else None


def _share(*groups: Sequence[Pair]) -> dict[str, Any]:
    count, of, share = _ratio([pair for group in groups for pair in group])
    return {
        "count": count,
        "of": of,
        "share": share,
        "range": resampled_range(*groups),
    }


def _notes(result: dict[str, Any]) -> list[str]:
    notes = [_FAIRNESS_NOTE]
    reviews = result["reviews"]
    if not result["complete"]:
        saved = reviews["finished"] + reviews["failed"]
        notes.append(
            f"This run is incomplete: {saved} of {reviews['planned']} reviews are done."
        )
    unjudged = result["unjudged"]
    if unjudged:
        concerns = "1 concern is" if unjudged == 1 else f"{unjudged} concerns are"
        notes.append(f"{concerns} not judged yet and counted in no other number.")
    alarms = result["false_alarms"]
    ranges = {
        "bugs caught in 'escaped'": result["bugs_caught"]["escaped"]["range"],
        "bugs caught in 'caught'": result["bugs_caught"]["caught"]["range"],
        "bugs caught in both groups": result["bugs_caught"]["all"]["range"],
        "false alarms per review": alarms["per_review_range"],
        "reviews with a false alarm": alarms["reviews_with_any_range"],
    }
    missing = [name for name, value in ranges.items() if value is None]
    if missing:
        notes.append(
            "No range can be given, because there are too few cases or they all "
            f"agree, for: {', '.join(missing)}. That doesn't make the number certain."
        )
    return notes


def compare(scores: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compare every pair of runs, numbered from 1 in the order given."""

    first_settings = scores[0]["settings"]
    different = [
        name
        for name in _SAME_IN_EVERY_RUN
        if any(item["settings"][name] != first_settings[name] for item in scores)
    ]
    if different:
        raise NotComparable(f"the runs differ in: {', '.join(different)}")
    incomplete = [
        str(number) for number, item in enumerate(scores, 1) if not item["complete"]
    ]
    if incomplete:
        raise NotComparable(f"incomplete runs: number {', '.join(incomplete)}")
    return {
        "comparisons": [
            {
                "first": first,
                "second": second,
                **{
                    name: _difference(value(one), value(other))
                    for name, value in _COMPARED.items()
                },
            }
            for (first, one), (second, other) in combinations(enumerate(scores, 1), 2)
        ]
    }


_COMPARED = {
    "bugs_caught": lambda item: (
        item["bugs_caught"]["all"]["share"],
        item["bugs_caught"]["all"]["range"],
    ),
    "false_alarms_per_review": lambda item: (
        item["false_alarms"]["per_review"],
        item["false_alarms"]["per_review_range"],
    ),
    "reviews_with_any_false_alarm": lambda item: (
        item["false_alarms"]["reviews_with_any_share"],
        item["false_alarms"]["reviews_with_any_range"],
    ),
}


def _difference(
    first: tuple[float | None, Range | None], second: tuple[float | None, Range | None]
) -> dict[str, Any]:
    ranges = [first[1], second[1]]
    return {
        "values": [first[0], second[0]],
        "ranges": ranges,
        "may_be_chance": None in ranges
        or (ranges[0][0] <= ranges[1][1] and ranges[1][0] <= ranges[0][1]),
    }
