"""Take secrets and personal details out of an entry's text.

This looks for known shapes, so it cannot find everything. A name, or a secret
that looks like ordinary text, stays in.
"""

import re
from collections.abc import Callable
from typing import Any

_Replacement = str | Callable[[re.Match[str]], str]

# Where a word starts; in escaped text the "n" of "\\n" is not part of the word.
_START = r"(?:(?<=\\[nrt])|(?<![\\A-Za-z0-9_]))"
# Lengths are limited so that long repetitive text can't make a search slow.
_SECRET_NAME = (
    r"(?:[A-Za-z0-9_-]{0,60}?[_-])?(?:api[_-]?key|secret|password|passwd|token"
    r"|credential|private[_-]?key|access[_-]?key|provider[_-]?key)"
    r"(?:[_-][A-Za-z0-9_-]{0,60})?"
)
_PATTERNS: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
            r"(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
        "[private key]",
    ),
    # user:password@host in a URL.
    (
        re.compile(r"(?<=://)[^\s/:@\"'<>]{1,100}:[^\s/@\"'<>]{1,200}(?=@)"),
        "[credentials]",
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [secret]"),
    # Prefixes that providers give their keys.
    (
        re.compile(
            _START + r"(?:(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}"
            r"|gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
            r"|glpat-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,}"
            r"|xox[a-z]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{30,}"
            r"|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
            r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)"
        ),
        "[secret]",
    ),
    # password = "...", "api_key": "...": quoted, so that code such as
    # `token = read_token()` stays readable. An all-capitals value such as
    # "LLM_PROVIDER_KEY" is the name of a variable.
    (
        re.compile(
            rf"(?i)({_START}{_SECRET_NAME}(?:\\?[\"'])?\s*(?:=|:|=>)\s*)(\\?[\"'])(?!\[)"
            r"(?!(?-i:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\\?[\"'])[^\"'\n]{6,}\2"
        ),
        r"\1\2[secret]\2",
    ),
    # NAME_TOKEN=value on a line of its own, as in .env files.
    (
        re.compile(
            r"(?m)^([+\- ]?(?:export )?[A-Z0-9_]{0,60}(?:KEY|SECRET|PASSWORD|TOKEN)"
            r"[A-Z0-9_]{0,60}=)(?![\"'\[$])\S{6,}$"
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            _START
            + r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,}\b"
        ),
        "[email]",
    ),
    # The account name in a home folder.
    (
        re.compile(r"((?:/home|/Users)/|[A-Za-z]:\\Users\\)(?!\[)[^\s/\\\"'`:,;)<>]+"),
        r"\1[user]",
    ),
)


def scrub(value: Any) -> tuple[Any, int]:
    """Return ``value`` with its text scrubbed, and how much was replaced."""

    if isinstance(value, str):
        total = 0
        for pattern, replacement in _PATTERNS:
            value, count = pattern.subn(replacement, value)
            total += count
        return value, total
    if isinstance(value, dict):
        items = {key: scrub(item) for key, item in value.items()}
        return (
            {key: item for key, (item, _) in items.items()},
            sum(count for _, count in items.values()),
        )
    if isinstance(value, list):
        scrubbed = [scrub(item) for item in value]
        return [item for item, _ in scrubbed], sum(count for _, count in scrubbed)
    return value, 0
