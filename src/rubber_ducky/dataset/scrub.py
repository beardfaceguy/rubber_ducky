"""Take common secrets and personal details out of an entry's text.

This is best effort: it looks for a few well-known shapes. Read the entries before
you share them.
"""

import re
from typing import Any

# No two repetitions that follow each other can match the same text, so that a
# search stays fast on any text.
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
    r"(?:(?!-----)[\s\S])*+-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
)
# user:password@host
_URL_PASSWORD = re.compile(r"(?<=://)[^\s/:@\"'<>`]*+:[^\s/\"'<>`]+(?=@)")
# How well-known providers start their keys.
_KNOWN_KEY = re.compile(
    r"(?:(?<=\\[nrt])|(?<![\\A-Za-z0-9_]))"
    r"(?:(?:sk|pk|rk)[-_](?=[\w-]{0,200}[0-9])[\w-]{16,}+"
    r"|gh[opusr]_[A-Za-z0-9]{20,}+|github_pat_\w{20,}+|glpat-[\w-]{16,}+"
    r"|(?:hf|npm)_[A-Za-z0-9]{20,}+|xox[a-z]-[A-Za-z0-9-]{10,}+"
    r"|AIza[\w-]{30,}+|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|eyJ[\w-]{8,}+\.[\w-]{8,}+\.[\w-]*+)",
    re.ASCII,
)
# password = "...", "api_key": "...", DB_PASSWORD=..., with a letter and a digit in
# the value. Not a name like `config.token2`, a call, a URL or a file path.
_NAMED_SECRET = re.compile(
    r"((?:password|passwd|passphrase|secret|token|credential"
    r"|(?:api|access|private)[_-]?key)[\w-]{0,40}"
    r"\\?[\"']?\]?[ \t]{0,3}[:=][ \t]{0,3}(?:\\?[\"'`])?)"
    r"(?![~/.]|[a-z][a-z0-9+.-]{0,20}://|[a-z_.]{1,60}\d{0,2}[a-z_.]{0,60}(?![\w.-])"
    r"|[\w.]{1,80}[(\[])"
    r"(?=[^\s\"'`\\,;()\[\]{}<>]{0,200}[a-z])(?=[^\s\"'`\\,;()\[\]{}<>]{0,200}[0-9])"
    r"[^\s\"'`\\,;()\[\]{}<>]{8,}+",
    re.IGNORECASE | re.ASCII,
)
_LONG_WORD = re.compile(r"(?<!\\)[A-Za-z0-9][A-Za-z0-9+/_-]{15,}+={0,2}")
_EMAIL = re.compile(
    r"(?:(?<=\\[nrt])|(?<![\\\w.%+-])|(?<=(?<![\w.%-])\+))"
    # git@host is how git names every SSH address.
    r"(?!git@)[A-Za-z0-9][\w.%+-]{0,63}@"
    r"(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}\b",
    re.ASCII,
)
_HOME_FOLDER = re.compile(
    r"((?:/home|/Users)/|[A-Za-z]:\\{1,4}Users\\{1,4})(?!\[)[^\s/\\\"'`:,;)<>]{1,100}+"
)


def _looks_random(word: str) -> bool:
    """Whether kinds of characters change as often as in a generated key.

    Commit IDs and digests have no capitals, and stay.
    """

    kinds = [
        "digit" if c.isdigit() else "upper" if c.isupper() else "lower" * c.islower()
        for c in word
        if c.isalnum()
    ]
    changes = sum(a != b for a, b in zip(kinds, kinds[1:], strict=False))
    return (
        {"upper", "lower"} <= set(kinds)
        and kinds.count("digit") >= 2
        and changes >= 0.4 * len(kinds)
    )


def _scrub_text(text: str) -> tuple[str, int]:
    total = 0
    for pattern, replacement in (
        (_PRIVATE_KEY, "[private key]"),
        (_URL_PASSWORD, "[credentials]"),
        (_KNOWN_KEY, "[secret]"),
        (_NAMED_SECRET, r"\1[secret]"),
        (_EMAIL, "[email]"),
        (_HOME_FOLDER, r"\1[user]"),
    ):
        text, count = pattern.subn(replacement, text)
        total += count

    def random_word(match: re.Match[str]) -> str:
        nonlocal total
        if not _looks_random(match[0]):
            return match[0]
        total += 1
        return "[secret]"

    return _LONG_WORD.sub(random_word, text), total


def scrub(value: Any) -> tuple[Any, int]:
    """Return ``value`` with its text scrubbed, and how much was replaced."""

    if isinstance(value, str):
        return _scrub_text(value)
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
