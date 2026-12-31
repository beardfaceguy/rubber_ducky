"""Token counts summed up over many reviews, with unknown never read as 0."""

from collections.abc import Iterable
from statistics import median

from rubber_ducky.core.usage import ReviewUsage

COUNTS = (
    "model_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


def add_usages(usages: Iterable[ReviewUsage]) -> ReviewUsage:
    """Add up the parts of one review; a count unknown in any part is unknown."""

    parts = list(usages)
    totals = {}
    for name in COUNTS:
        counts = [getattr(part, name) for part in parts]
        totals[name] = None if None in counts else sum(counts)
    return ReviewUsage(**totals)


def summarize_tokens(
    usages: Iterable[ReviewUsage],
) -> dict[str, dict[str, float | int | None]]:
    """Return each count's median and total over the usages that know it."""

    reviews = list(usages)
    summary: dict[str, dict[str, float | int | None]] = {}
    for name in COUNTS:
        known = [
            count
            for review in reviews
            if (count := getattr(review, name)) is not None
        ]
        summary[name] = {
            "median": median(known) if known else None,
            "total": sum(known) if known else None,
            "known": len(known),
            "unknown": len(reviews) - len(known),
        }
    return summary
