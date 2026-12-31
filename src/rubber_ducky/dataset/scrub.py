"""Take secrets and personal details out of an entry's text.

This looks for known shapes, so it cannot find everything. A name, or a secret
that looks like ordinary text, stays in.
"""

import re
from collections.abc import Callable
from typing import Any

_Replacement = str | Callable[[re.Match[str]], str]

# Lengths are limited so that long repetitive text can't make a search slow.

# Where a word starts; in escaped text the "n" of "\n" is not part of the word.
_START = r"(?:(?<=\\[nrt])|(?<![\\A-Za-z0-9_]))"
_KEY_START = r"(?:(?<=\\[nrt])|(?<![\\A-Za-z0-9_-]))"

# clientSecret, DB_PASSWORD, x-api-key, token
_SECRET_NAME = (
    r"(?:[A-Za-z0-9_.-]{0,60}?(?:[_.-]|(?-i:(?<=[a-z0-9])(?=[A-Z]))))?"
    r"(?:api[_-]?key|secret|password|passwd|passphrase|token|credential"
    r"|private[_-]?key|access[_-]?key|provider[_-]?key)"
    r"(?:[_-][A-Za-z0-9_-]{0,60})?"
)
# Names of environment variables, such as DB_PASSWORD, PGPASSWORD or SSH_KEY.
_ENV_NAME = (
    r"(?:[A-Z0-9_]{0,60}(?:SECRET|PASSWORD|PASSWD|PASSPHRASE|TOKEN)"
    r"|(?:[A-Z0-9_]{0,60}_)?(?:API)?KEY)(?:_[A-Z0-9_]{0,60})?"
)
# "LLM_PROVIDER_KEY" as a value is the name of a variable, not a secret.
_VARIABLE = r"(?-i:[A-Z][A-Z0-9]{0,60}(?:_[A-Z0-9]{1,60}){1,9})"
_TYPE = r"(?:str|string|bytes|number|boolean|SecretStr|required|optional|undefined)"
_VALUE_END = r"(?=[\s\"'\\,;&#]|$)"

_PEM = r"PRIVATE KEY(?: BLOCK)?-----"
_PEM_BREAK = r"[ \t\"',]{0,20}(?:(?:\\r)?\\n|\r?\n| )[+\- ]{0,2}[ \t\"']{0,60}"
_PEM_HEADER = r"(?:Proc-Type|DEK-Info|Version|Comment|Hash):[^\n\\]{0,200}"
_PEM_LINE = r"[A-Za-z0-9+/=]"

_PATTERNS: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    # A private key, also one that is cut off. The header alone is no secret, and
    # what follows it may be code.
    (
        re.compile(
            rf"-----BEGIN [A-Z ]{{0,40}}{_PEM}"
            rf"(?:(?:{_PEM_BREAK}(?:{_PEM_HEADER})?){{0,6}}?{_PEM_BREAK}"
            rf"{_PEM_LINE}{{40,}}+(?![A-Za-z0-9_(.]))*+"
            rf"(?:(?:{_PEM_BREAK}{_PEM_LINE}{{1,100}})?"
            rf"{_PEM_BREAK}-----END [A-Z ]{{0,40}}{_PEM}"
            rf"|(?<!-----))"
        ),
        "[private key]",
    ),
    # Lines of a key whose first line is elsewhere.
    (
        re.compile(
            r"(?m)(?:^[+\- ]?[ \t]{0,40}(?=[^\n]{0,80}[0-9])(?=[^\n]{0,80}[A-Z])"
            r"(?=[^\n]{0,80}[a-z])[A-Za-z0-9+/]{60,80}={0,2}\r?(?:\n|$)){2,}"
        ),
        "[secret]\n",
    ),
    # user:password@host in a URL, but not a port before a path with an "@".
    (
        re.compile(r"(?<=://)[^\s/:@\"'<>]{0,100}:(?!\d{1,5}/)[^\s@\"'<>]{1,200}(?=@)"),
        "[credentials]",
    ),
    (
        re.compile(
            r"(?i)(hooks\.slack\.com/services/|discord(?:app)?\.com/api/webhooks/)"
            r"[A-Za-z0-9/_-]{16,}"
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r"(?i)\b((?:set-)?cookie[\"']?\s{0,5}:\s{0,5}[\"']?)[^\s=\[]{1,100}=[^\n\"'\\]+"
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r"(?i)\b(authorization[\"']?\s{0,5}[:=]\s{0,5}[\"']?(?:[a-z]{1,20}\s{1,5})?"
            r"|(?:bearer|basic)\s{1,5})"
            r"(?=[A-Za-z0-9._~+/-]{0,200}[0-9=])[A-Za-z0-9._~+/=-]{8,}"
        ),
        r"\1[secret]",
    ),
    # Prefixes that providers give their keys.
    (
        re.compile(
            _KEY_START
            + r"(?:(?:sk|pk|rk)[-_](?=[A-Za-z0-9_-]{0,200}[0-9])[A-Za-z0-9_-]{16,}"
            r"|gh[opusr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
            r"|glpat-[A-Za-z0-9_-]{16,}|(?:hf|npm)_[A-Za-z0-9]{20,}"
            r"|xox[a-z]-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{30,}"
            r"|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
            r"|eyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]*+)"
        ),
        "[secret]",
    ),
    # password = "...", "api_key": "...", os.environ["API_KEY"] = "...",
    # password: str = "...", setenv("API_KEY", "..."). Quoted, so that code such
    # as `token = read_token()` stays readable.
    (
        re.compile(
            rf"(?i)((?:{_START}{_SECRET_NAME}(?:\\?[\"'])?\]?"
            r"(?:\s{0,5}:\s{0,5}[a-z_][\w.|\[\] ]{0,40}(?==))?"
            r"\s{0,20}(?:=>|:=|=|:)\s{0,20}"
            rf"|(?:setenv|putenv|setdefault|setitem|header)\(\s{{0,20}}\\?[\"']"
            rf"{_SECRET_NAME}\\?[\"']\s{{0,5}},\s{{0,20}})[bfru]{{0,2}})"
            r"(\"\"\"|\'\'\'|\\?[\"'])"
            rf"(?!\[|\$?\{{[^{{}}\n]{{0,80}}\}}\2|{_VARIABLE}\2)"
            r"(?:(?!\2)[^\n]){6,}\2"
        ),
        r"\1\2[secret]\2",
    ),
    # ?api_key=... in a URL, and Password=...; in a connection string.
    (
        re.compile(rf"(?i)([?&]{_SECRET_NAME}=)[^\s&\"'#\[{{$\\]{{6,}}"),
        r"\1[secret]",
    ),
    (
        re.compile(
            r"(?i)\b((?:password|pwd|accountkey|sharedaccesskey)=)[^;\s\"'{$\[]{4,}(?=;)"
        ),
        r"\1[secret]",
    ),
    # DB_PASSWORD=... and DB_PASSWORD: ..., as in .env and YAML files, but not
    # `SOME_KEY: some_name,` in a dict.
    (
        re.compile(
            rf"({_START}{_ENV_NAME}(?:=|:[ \t]{{1,5}}(?![a-z_][\w.]{{0,80}},)))"
            rf"(?!{_VARIABLE}{_VALUE_END}|{_TYPE}{_VALUE_END})"
            rf"[^\s\"'\\,;&#()\[\]{{}}<>$=`]"
            rf"[^\s\"'\\,;&#()\[\]{{}}<>$`]{{5,}}{_VALUE_END}"
        ),
        r"\1[secret]",
    ),
    # password: ... and aws_secret_access_key = ... without quotes. The value
    # needs a digit, and must not look like a number, a name or an attribute.
    (
        re.compile(
            rf"(?i)({_START}{_SECRET_NAME}\s{{0,5}}[:=][ \t]{{0,5}})"
            rf"(?!\d{{1,40}}{_VALUE_END}|{_VARIABLE}{_VALUE_END}"
            rf"|[a-z_]\w{{0,60}}(?:\.[a-z_]\w{{0,60}}){{1,9}}{_VALUE_END}"
            rf"|(?-i:[a-z]{{1,60}}(?:_[a-z0-9]{{1,60}}){{1,9}}){_VALUE_END})"
            r"(?=[^\s\"'\\,;&#()\[\]{}<>$`]{0,200}\d)"
            rf"[^\s\"'\\,;&#()\[\]{{}}<>$`]{{8,}}{_VALUE_END}"
        ),
        r"\1[secret]",
    ),
    # git@host is how git names every SSH address.
    (
        re.compile(
            _START + r"(?!git@)[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@"
            r"(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,}\b"
        ),
        "[email]",
    ),
    # The account name in a home folder, but not /home/index.html.
    (
        re.compile(
            r"((?:/home|/Users)/|[A-Za-z]:\\{1,4}Users\\{1,4})"
            r"(?!\[|[\w-]{1,60}\.\w{1,5}(?:[\"'\s),]|$))[^\s/\\\"'`:,;)<>]+"
        ),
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
