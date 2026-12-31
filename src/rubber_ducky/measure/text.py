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


def _token_lines(tokens: dict[str, dict[str, Any]]) -> list[str]:
    lines = [_line("tokens per review", "median", "total", "unknown")]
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
    return f"  {label:<32}" + "".join(f"{value!s:>14}" for value in values)


def _number(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.0f}"


def _share(value: float | None) -> str:
    return "" if value is None else f" ({value:.0%})"
