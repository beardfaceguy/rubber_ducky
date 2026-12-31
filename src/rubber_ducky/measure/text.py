"""Results as text for people; the JSON output holds everything."""

from typing import Any

_OUTCOME_LABELS = (
    ("accepted", "accepted"),
    ("dropped_after_dispute", "dropped after a dispute"),
    ("dropped_after_explanation", "dropped after an explanation"),
    ("unresolved", "unresolved"),
    ("unanswered", "unanswered"),
)
_TOKEN_LABELS = (
    ("model_calls", "model calls"),
    ("input_tokens", "uncached input"),
    ("cache_read_tokens", "cache reads"),
    ("cache_write_tokens", "cache writes"),
    ("output_tokens", "output"),
)


def report_text(report: dict[str, Any]) -> str:
    blocks = [_group_text(group) for group in report["groups"]]
    if not blocks:
        blocks = ["No code or plan reviews with a response yet."]
    if report["skipped_adr_reviews"]:
        blocks.append(f"ADR reviews left out: {report['skipped_adr_reviews']}")
    return "\n\n".join(blocks) + "\n"


def _group_text(group: dict[str, Any]) -> str:
    concerns = group["concerns"]
    lines = [
        f"{group['mode']} reviews by {_reviewer(group)}",
        _line("reviews", group["reviews"]),
        _line("failed attempts", group["failed_generations"]),
        _line("blocking concerns", concerns["raised"]),
        *(_line(f"  {label}", concerns[key]) for key, label in _OUTCOME_LABELS),
        _line(
            "possible false alarms",
            f"{concerns['possible_false_alarms']}"
            f"{_share(concerns['possible_false_alarm_share'])}",
        ),
    ]
    if group["tokens"] is None:
        lines.append("  tokens: none, these responses were written by hand")
    else:
        lines += _token_lines(group["tokens"])
    return "\n".join(lines)


def _reviewer(group: dict[str, Any]) -> str:
    if group["provider"] is None:
        return "hand"
    return f"{group['provider']} {group['model']}"


def _token_lines(
    tokens: dict[str, dict[str, Any]], heading: str = "tokens per review"
) -> list[str]:
    lines = [_line(heading, "median", "total", "unknown")]
    for key, label in _TOKEN_LABELS:
        counts = tokens[key]
        lines.append(
            _line(
                f"  {label}",
                _number(counts["median"]),
                _number(counts["total"]),
                f"{counts['unknown']:,}",
            )
        )
    return lines


def _line(label: str, *values: object) -> str:
    line = f"  {label:<32}" + "".join(f"{value!s:>14}" for value in values)
    return line.rstrip()


def _number(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.0f}"


def _share(value: float | None) -> str:
    return "" if value is None else f" ({value:.0%})"


_COMPARISON_LABELS = (
    ("bugs_caught", "bugs caught", "{:.0%}"),
    ("false_alarms_per_review", "false alarms per review", "{:.2f}"),
    ("reviews_with_any_false_alarm", "reviews with a false alarm", "{:.0%}"),
)


def results_text(results: dict[str, Any]) -> str:
    blocks = [
        _run_text(number, run) for number, run in enumerate(results["runs"], 1)
    ]
    blocks += [_comparison_text(item) for item in results.get("comparisons", [])]
    return "\n\n".join(blocks) + "\n"


def _run_text(number: int, run: dict[str, Any]) -> str:
    settings = run["settings"]
    reviews = run["reviews"]
    caught = run["bugs_caught"]
    mentioned = run["mentioned_only"]
    alarms = run["false_alarms"]
    extra = run["extra_concerns"]
    fairness, *notes = run["notes"]
    lines = [
        f"Run {number}: {_model(settings['reviewer'])}, "
        f"matched by {_model(settings['matcher'])}",
        f"  case set {settings['case_set_name']} version "
        f"{settings['case_set_version']}, reviews per case: {settings['repeat']}",
        _line(
            "reviews finished",
            f"{reviews['finished']} of {reviews['planned']}",
        ),
        _line("reviews failed", reviews["failed"]),
        _line("bugs caught"),
        _caught_line("'escaped' cases", caught["escaped"]),
        _caught_line("'caught' cases", caught["caught"]),
        _caught_line("both groups", caught["all"]),
        f"    Note: {fairness}",
        _line("bugs only mentioned", mentioned["all"]),
        _line(
            "false alarms on clean cases",
            alarms["count"],
            f"  {alarms['confirmed']} confirmed by a person",
        ),
        _line(
            "  per review",
            _format("{:.2f}", alarms["per_review"]),
            _range("{:.2f}", alarms["per_review_range"]),
        ),
        _line(
            "  reviews with any",
            _format("{:.0%}", alarms["reviews_with_any_share"]),
            _range("{:.0%}", alarms["reviews_with_any_range"]),
        ),
        _line("extra concerns on bug cases"),
        _line("  not checked by a person", extra["unchecked"]),
        _line("  real", extra["real"]),
        _line("  false alarms", extra["false_alarm"]),
        _line("concerns not judged yet", run["unjudged"]),
        *_token_lines(run["tokens"]["reviews"]),
        "  matcher, not part of the review's tokens:",
        *_token_lines(run["tokens"]["matcher"], "tokens per concern"),
        *(f"  Note: {note}" for note in notes),
    ]
    return "\n".join(lines)


def _model(choice: dict[str, Any]) -> str:
    return f"{choice['provider']} {choice['model']}"


def _caught_line(label: str, caught: dict[str, Any]) -> str:
    return _line(
        f"  {label}",
        f"{caught['count']} of {caught['of']}",
        _share(caught["share"]),
        _range("{:.0%}", caught["range"]),
    )


def _comparison_text(comparison: dict[str, Any]) -> str:
    first, second = comparison["first"], comparison["second"]
    lines = [f"Run {first} compared with run {second}"]
    for key, label, style in _COMPARISON_LABELS:
        item = comparison[key]
        verdict = "may be chance" if item["may_be_chance"] else "ranges don't overlap"
        lines.append(
            _line(label, *(_format(style, value) for value in item["values"]))
            + f"  {verdict}"
        )
    return "\n".join(lines)


def _format(style: str, value: float | None) -> str:
    return "none" if value is None else style.format(value)


def _range(style: str, value: tuple[float, float] | None) -> str:
    if value is None:
        return "  no range"
    low, high = (style.format(end) for end in value)
    return f"  95% range {low} to {high}"
