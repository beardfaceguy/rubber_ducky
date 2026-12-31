"""Take secrets and personal details out of an entry's text.

This looks for known shapes, so it cannot find everything. A name, or a secret
that looks like ordinary text, stays in.
"""

import re
from collections.abc import Callable
from typing import Any

_Replacement = str | Callable[[re.Match[str]], str]

# A secret can be long, so its length has no limit: a limit would leave the rest in.
# Every other repetition below is limited or possessive, and no two that follow each
# other can match the same text. Without that, a search can take minutes.

# Where a word starts; in escaped text the "n" of "\n" is not part of the word.
_START = r"(?:(?<=\\[nrt])|(?<![\\A-Za-z0-9_]))"
# Where a name like "config.db-password" starts: not again after each "." or "-",
# because searching from each of them is slow.
_NAME_START = rf"(?:(?<=\\[nrt][+-])|(?<![A-Za-z0-9_.-][.-]){_START})"
# The start of "--password", also on a removed diff line.
_FLAG = r"(?:(?<=\\[nrt])|(?<![\w.-])|(?<=(?<![\w.-])-))--"
# Like _START, but a "-" before it counts only as the mark of a removed diff line.
_KEY_START = r"(?:(?<=\\[nrt])|(?<=\n-)|(?<=\\n-)|(?<=^-)|(?<![\\A-Za-z0-9_-]))"

# Names that say where something is or how much of it there is hold no secret.
_NOT_A_SECRET = "".join(
    f"(?<!{ending})"
    for ending in (
        *("path", "file", "dir", "url", "uri", "endpoint", "method", "type"),
        *("limit", "count", "length", "size", "ratio", "rate", "budget"),
        *("name", "field", "label", "hint", "header", "prefix", "placeholder"),
    )
)
# "max_tokens: 4096" is an amount.
_NOT_AN_AMOUNT = (
    r"(?!s[\w-]{0,60}[\"'\\\]]{0,3}[ \t]{0,5}[=:]?[ \t]{0,5}[\"'\\]{0,2}"
    r"[\d_.]{1,20}(?:[\s\"'\\,;)}]|$))s?"
)
_KEY_KINDS = (
    r"(?:api|private|access|provider|secret|encryption|signing|master|ssh|hmac|jwt"
    r"|license|webhook|deploy|account|shared)"
)
# DB_PASS, smtppass
_PASS = "(?<!by)(?<!com)(?<!tres)(?<!sur)(?<!over)(?<!under)pass"
# clientSecret, DB_PASSWORD, x-api-key, API_KEY2, accessKeyId, _password
_SECRET_NAME = (
    r"_{0,3}(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,100}?)?"
    rf"(?:{_KEY_KINDS}[_-]?keys?|secrets?|passwords?|passwd|passphrases?"
    rf"|token{_NOT_AN_AMOUNT}|credentials?|{_PASS}(?![A-Za-z_-])|pwd(?![A-Za-z_-]))"
    r"\d{0,3}(?:[_-][A-Za-z0-9_-]{0,60}"
    r"|(?-i:(?<=[a-z0-9])[A-Z][A-Za-z0-9_-]{0,60}))?" + _NOT_A_SECRET
)
# Environment variables: DB_PASSWORD, PGPASSWORD, API_KEY2
_ENV_NAME = (
    r"[A-Z0-9_]{0,60}(?:SECRETS?|PASSWORDS?|PASSWD|PASSPHRASES?|CREDENTIALS?"
    rf"|TOKEN{_NOT_AN_AMOUNT.replace('s', 'S', 1).replace(')s?', ')S?')}"
    rf"|{_PASS.upper()}(?![A-Z_])|(?<=[A-Z0-9_])(?<!OLD)PWD(?![A-Z_])"
    rf"|{_KEY_KINDS.upper()}_?KEYS?)\d{{0,3}}(?:_[A-Z0-9_]{{0,60}})?"
) + _NOT_A_SECRET.upper()
# SSH_KEY and KEY, which are often not secret: PRIMARY_KEY, SORT_KEY
_ANY_KEY = r"(?-i:(?:[A-Z0-9_]{0,60}_)?KEY\d{0,3})"
# "LLM_PROVIDER_KEY" as a value is the name of a variable, not a secret.
_VARIABLE = r"(?-i:[A-Z][A-Z0-9]{0,60}(?:_[A-Z0-9]{1,60}){1,9})"
_TYPE = (
    r"(?:str|string|bytes|number|integer|boolean|SecretStr|required|optional|undefined)"
)
_VALUE = r"[^\s\"'\\,;&#()\[\]{}<>$`]"
# A message quotes code in `...`, (...) and <code>...</code>.
_VALUE_END = r"(?=[\s\"'\\,;&#`)\]}<>]|$)"
# In front of these, `password=password1` and `token: self.token2` are code.
_ARGUMENT = (
    r"(?:(?:[a-z_]{1,60}\d{0,3}[a-z_]{0,60}\.){0,9}"
    r"[a-z_]{1,60}\d{0,3}[a-z_]{0,60}(?=[,)\]}<>]))"
)


def _unquoted(least: int) -> str:
    """A value without quotes. From 500 characters on, it can't be code."""

    return rf"(?:{_VALUE}{{500}}{_VALUE}*+|{_VALUE}{{{least},499}}+{_VALUE_END})"


# Between a header and its value: `Cookie: `, `"Cookie": "`, `["Cookie"] = "`,
# `("Cookie", "`. The value's own quote is not included.
_TO_VALUE = r"(?:(?:\\?[\"'])?\]?\s{0,5}[:=]\s{0,5}|\\?[\"']\s{0,5},\s{0,5})"
# In a list of header names, such as "authorization", "x-amz-content-sha256".
_HEADER_NAME = r"(?-i:[a-z]{1,30}(?:-[a-z0-9]{1,30}){1,6}\\?[\"'])"
_COOKIE_VALUE = r"[^\s\"'\\,;(){}<>\[\]`]"
_QUOTED_COOKIE = r"\\?\"[^\"\\\n]*+\\?\""

_PATTERNS: tuple[tuple[re.Pattern[str], _Replacement], ...] = (
    # Lines of a private key whose first line is elsewhere.
    (
        re.compile(
            r"(?m)(?:^[+\- ]?[ \t]{0,40}(?=[^\n]{0,80}[0-9])(?=[^\n]{0,80}[A-Z])"
            r"(?=[^\n]{0,80}[a-z])[A-Za-z0-9+/]{60,80}={0,2}\r?(?:\n|$)){2,}+"
        ),
        "[secret]\n",
    ),
    # user:password@host in a URL, but not a port before a path with an "@".
    (
        re.compile(
            r"(?<=://)[^\s/:@\"'<>]*+:(?!\d{1,5}/)(?:(?!://)[^\s@\"'<>])++"
            # Up to the last "@" of the host part: a password can hold one too.
            r"(?:@[^\s/?#@\"'<>\\`]*+)*(?=@)"
        ),
        "[credentials]",
    ),
    (
        re.compile(
            r"(?i)(hooks\.slack\.com/services/|discord(?:app)?\.com/api/webhooks/)"
            r"[A-Za-z0-9/_-]{16,}+"
        ),
        r"\1[secret]",
    ),
    # Cookie: name=value; name="value"
    (
        re.compile(
            rf"(?i)\b((?:set-)?cookie{_TO_VALUE}(?:\\?[\"'])?)(?!{_TYPE}=)"
            # One of the values has to be long enough for a secret.
            rf"(?=(?:[^\n\"'\\(){{}}<>\[\]]|={_QUOTED_COOKIE}){{0,500}}"
            rf"=(?:\\?\")?{_COOKIE_VALUE}{{6}})"
            rf"[\w.-]{{1,60}}=(?:{_QUOTED_COOKIE}|{_COOKIE_VALUE}*+)"
            rf"(?:;\s?[\w.-]{{1,60}}+"
            rf"(?:=(?:{_QUOTED_COOKIE}|{_COOKIE_VALUE}*+))?)*+"
        ),
        r"\1[secret]",
    ),
    # Authorization: Bearer ... and "Authorization": "..."
    (
        re.compile(
            rf"(?i)\b(authorization{_TO_VALUE}(?:"
            r"(?:\\?[\"'])?(?:basic|bearer|token|apikey)\s{1,5}"
            r"|\\?[\"'](?=[A-Za-z0-9._~+/=-]{8,}+\\?[\"'])))"
            rf"(?!{_VARIABLE}{_VALUE_END}|{_HEADER_NAME})[A-Za-z0-9._~+/=-]{{8,}}+"
        ),
        r"\1[secret]",
    ),
    # The same with another scheme or without the header's name: it needs a digit.
    (
        re.compile(
            rf"(?i)\b(authorization{_TO_VALUE}(?:\\?[\"'])?(?:[a-z]{{1,20}}\s{{1,5}})?"
            r"|(?:bearer|basic)\s{1,5})"
            rf"(?!{_VARIABLE}{_VALUE_END}|{_HEADER_NAME})"
            r"(?=[A-Za-z0-9._~+/-]{0,200}[0-9=])[A-Za-z0-9._~+/=-]{8,}+"
        ),
        r"\1[secret]",
    ),
    # Prefixes that providers give their keys.
    (
        re.compile(
            _KEY_START
            + r"(?:(?:sk|pk|rk)[-_](?=[A-Za-z0-9_-]{0,200}[0-9])[A-Za-z0-9_-]{16,}+"
            r"|gh[opusr]_[A-Za-z0-9]{20,}+|github_pat_[A-Za-z0-9_]{20,}+"
            r"|glpat-[A-Za-z0-9_-]{16,}+|(?:hf|npm)_[A-Za-z0-9]{20,}+"
            r"|xox[a-z]-[A-Za-z0-9-]{10,}+|AIza[A-Za-z0-9_-]{30,}+"
            r"|(?:gsk_|xai-|whsec_|dop_v1_)[A-Za-z0-9+/=]{20,}+|xapp-[A-Za-z0-9-]{10,}+"
            r"|pypi-(?=[A-Za-z0-9_-]{0,200}[0-9])[A-Za-z0-9_-]{20,}+"
            r"|ya29\.[A-Za-z0-9_-]{20,}+|SG\.[A-Za-z0-9_-]{16,}+\.[A-Za-z0-9_-]{16,}+"
            r"|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
            r"|eyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]*+)"
        ),
        "[secret]",
    ),
    # --password hunter2222, --api-key=...
    (
        re.compile(
            rf"(?i)({_FLAG}{_SECRET_NAME}(?:=|[ \t]{{1,5}}))"
            rf"(?!{_VARIABLE}{_VALUE_END}|[\d_.]{{1,80}}{_VALUE_END}"
            r"|[a-z][a-z0-9+.-]{0,20}://)"
            r"(?=[^\s\"'`\\]{0,200}\d)[^\s\"'`\\$<\[{(-][^\s\"'`\\]{5,}+"
        ),
        r"\1[secret]",
    ),
    # curl -u user:password
    (
        re.compile(
            r"(\bcurl\b(?:[^\\\n]|\\\n|\\){0,300}?\s(?:-u|--user)[ =]{0,3}[\"']?"
            r"[^\s:\"'$]{1,60}:)"
            r"[^\s\"'`\\$\[][^\s\"'`\\]{3,}+"
        ),
        r"\1[secret]",
    ),
    # A YAML line, or an item of a list: the value can hold any punctuation, but
    # must not look like a number, a name, a place, a variable or a call.
    (
        re.compile(
            r"(?m)((?:^|\\n)[+\- ]?[ \t]{0,80}(?:-[ \t]{1,5})?"
            rf"(?:(?i:{_SECRET_NAME})|{_ENV_NAME})(?::[ \t]{{1,5}}|=))"
            rf"(?![$\[{{(<|>&]|[\d_.]{{1,80}}{_VALUE_END}|{_VARIABLE}{_VALUE_END}"
            r"|(?i:[a-z][a-z0-9+.-]{0,20}://)|~|\.{1,2}/"
            rf"|(?:/[\w.-]{{1,60}}){{2,9}}{_VALUE_END}"
            r"|[\w.?!]{0,80}[(\[]|[\w.?!]{1,80}(?:[,;]|\\n|\s|$))"
            r"(?=[^\s\"'`\\]{0,200}[\d$@%^*])"
            r"[^\s\"'`\\]{8,}+(?=[ \t]{0,5}(?:$|\r|\\n|\\r)|[ \t]{1,5}#)"
        ),
        r"\1[secret]",
    ),
    # A line of an .env file. Its value can hold any character.
    (
        re.compile(
            rf"(?m)(^[+\- ]?(?:export )?{_ENV_NAME}=)"
            rf"(?![\"'\[$]|(?:{_VARIABLE}|{_TYPE}){_VALUE_END})"
            r"(?:(?!\\[nrt])[^\s;]){6,}+(?=\s|\\[nrt]|;|$)"
        ),
        r"\1[secret]",
    ),
    # password = "...", "api_key": "...", os.environ["API_KEY"] = "...",
    # password: str = "...", setenv("API_KEY", "..."). Quoted, so that code such
    # as `token = read_token()` stays readable.
    (
        re.compile(
            rf"(?i)((?:{_NAME_START}{_SECRET_NAME}(?:\\?[\"'])?\]?"
            r"(?:\s{0,5}:\s{0,5}[a-z_][\w.|\[\] ]{0,40}(?==))?"
            r"\s{0,20}(?:=>|:=|=|:|\|\||\?\?)"
            # Not the docstring of a function that returns a token.
            r"(?!\s{0,20}\n\s{0,20}(?:\"\"\"|\'\'\'))\s{0,20}"
            rf"|{_FLAG}{_SECRET_NAME}(?:[ \t]{{0,5}}=[ \t]{{0,5}}|[ \t]{{1,5}})"
            rf"|(?:setenv|putenv|setdefault|setitem|header|getenv|get)\(\s{{0,20}}\\?[\"']"
            rf"{_SECRET_NAME}\\?[\"']\s{{0,5}},\s{{0,20}})[bfru]{{0,2}})"
            r"(\"\"\"|\'\'\'|\\?[\"']|`)"
            # Not a placeholder, "{variable}", "VARIABLE_NAME" or "' + value + '".
            rf"(?!\[|(?:\$?\{{[^{{}}\n]{{0,80}}\}}[:/_. -]?){{1,5}}\2"
            rf"|{_VARIABLE}\2|[\"']\s{{0,5}}\+"
            # Nor "$variable", a way to send cookies with a request, or a file.
            r"|\$[a-z_]\w{0,60}\2|(?:include|same-origin)\2|~/|(?:/[\w.-]{1,60}){2,9}\2"
            # In `...` it needs a digit, and no part that is filled in.
            r"|(?<=`)(?:[^`\d\n]{0,4000}`|[^`\n]{0,300}\$\{))"
            r"(?:(?!\2)(?:\\[^\n]|[^\\\n])){6,}+\2"
        ),
        r"\1\2[secret]\2",
    ),
    # ?api_key=... in a URL
    (
        re.compile(rf"(?i)([?&]{_SECRET_NAME}=)[^\s&\"'#\[{{$\\]{{6,}}+"),
        r"\1[secret]",
    ),
    # Server=...;Password=...; in a connection string
    (
        re.compile(
            r"(?i)([;\"'] ?(?:password|pwd|accountkey|sharedaccesskey)=)"
            r"(?![{\[<]|\$[\w{(]|[\w.]{1,80}\([^;]{0,200}\)(?:;|$))"
            r"[^;\s\"']{4,}+(?=[;\"'\s]|$)"
        ),
        r"\1[secret]",
    ),
    # DB_PASSWORD=... and DB_PASSWORD: ... elsewhere in a line, as in YAML and
    # shell commands, but not `SOME_TOKEN: some_name,` in a dict.
    (
        re.compile(
            rf"({_START}{_ENV_NAME}(?:=|:[ \t]{{1,5}}))"
            rf"(?!(?i:{_ARGUMENT}))"
            rf"(?!(?:{_VARIABLE}|{_TYPE}){_VALUE_END}|[\w.]{{1,80}}\s{{1,3}}=|=)"
            + _unquoted(6)
        ),
        r"\1[secret]",
    ),
    # password: ... and aws_secret_access_key = ... without quotes. The value
    # needs a digit, and must not look like a number, a name, a type or a place.
    (
        re.compile(
            rf"(?i)((?:{_NAME_START}{_SECRET_NAME}|{_START}{_ANY_KEY})[\"']?"
            r"\s{0,5}[:=][ \t]{0,5})"
            rf"(?![\d_.]{{1,80}}{_VALUE_END}|{_VARIABLE}{_VALUE_END}"
            r"|[a-z][a-z0-9+.-]{0,20}://|~|\.{1,2}/|=|[\w.]{1,80}\s{1,3}="
            rf"|{_ARGUMENT}"
            rf"|(?:/[\w.-]{{1,60}}){{2,9}}{_VALUE_END}"
            rf"|[a-z_]\w{{0,60}}(?:\.[a-z_]\w{{0,60}}){{1,9}}{_VALUE_END}"
            rf"|(?-i:[a-z]{{1,60}}(?:_[a-z0-9]{{1,60}}){{1,9}}){_VALUE_END})"
            r"(?=[^\s\"'\\,;&#()\[\]{}<>$`]{0,200}\d)" + _unquoted(8)
        ),
        r"\1[secret]",
    ),
    # git@host is how git names every SSH address.
    (
        re.compile(
            _START + r"(?!git@)[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@"
            r"(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}\b"
        ),
        "[email]",
    ),
    # A Windows account name can hold spaces.
    (
        re.compile(
            r"([A-Za-z]:\\{1,4}(?i:Users)\\{1,4})(?!\[)[^\\/\"'`:,;)<>\n]{1,60}(?=\\)"
        ),
        r"\1[user]",
    ),
    # The account name in a home folder, but not /home/index.html.
    (
        re.compile(
            r"((?:/home|/Users)/|[A-Za-z]:\\{1,4}(?i:Users)\\{1,4})"
            r"(?!\[|[\w-]{1,60}\.(?:html?|php|js|ts|[jt]sx|vue|css|py|md|json|txt|svg"
            r"|png|jpg)(?:[\"'\s),]|$))[^\s/\\\"'`:,;)<>]{1,100}+"
        ),
        r"\1[user]",
    ),
)

_PEM_NAME = r"[A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
_PEM_BEGIN = re.compile(rf"-----BEGIN {_PEM_NAME}")
_PEM_END = re.compile(rf"-----END {_PEM_NAME}")
_LINE_BREAK = re.compile(r"\r?\n|(?:\\{1,4}r)?\\{1,4}n")
_KEY_HEADER = re.compile(r"(?:Proc-Type|DEK-Info|Version|Comment|Hash):")
_KEY_CHECKSUM = re.compile(r"=[A-Za-z0-9+/]{4}")
_KEY_LINE = re.compile(r"[A-Za-z0-9+/=]+")
_AROUND_A_LINE = " \t\"',+->#*|/\\"
_LONG_KEY_LINE = 40


def _scrub_private_keys(text: str) -> tuple[str, int]:
    """Replace private keys, also ones that are cut off.

    The first line alone is no secret, and what follows it may be ordinary code.
    """

    parts: list[str] = []
    done = 0
    begins = list(_PEM_BEGIN.finditer(text))
    limits = [*(begin.start() for begin in begins), len(text)][1:]
    for begin, limit in zip(begins, limits, strict=True):
        end = _private_key_end(text, begin.end(), limit)
        if end is not None:
            parts += [text[done : begin.start()], "[private key]"]
            done = end
    return "".join([*parts, text[done:]]), len(parts) // 2


def _private_key_end(text: str, start: int, limit: int) -> int | None:
    """Return where the key ends whose first line ends at ``start``.

    ``limit`` is where the next key begins. No text is read twice for two keys.
    """

    end = None
    after_short_line = after_checksum = False
    position = start
    while True:
        line_break = _LINE_BREAK.search(text, position, limit)
        stop = limit if line_break is None else line_break.start()
        last = _PEM_END.search(text, position, stop)
        content = text[position : stop if last is None else last.start()]
        words = content.strip(_AROUND_A_LINE).split()
        is_key = all(_KEY_LINE.fullmatch(word) for word in words)
        if last is not None:
            # A check for both lines, with nothing between them, holds no key.
            found = end is not None or bool(words) or position != start
            return last.end() if is_key and found else end
        if after_short_line and words:
            # PGP writes a checksum below the last line.
            if after_checksum or not _KEY_CHECKSUM.fullmatch(" ".join(words)):
                return end
            after_checksum = True
        if is_key and any(len(word) >= _LONG_KEY_LINE for word in words):
            end = position + len(content.rstrip(" \t\"',"))
        elif words and not _KEY_HEADER.match(content.strip(_AROUND_A_LINE)):
            # A short line can only be the last one before the END line.
            if not is_key:
                return end
            after_short_line = True
        if line_break is None:
            return end
        position = line_break.end()


def scrub(value: Any) -> tuple[Any, int]:
    """Return ``value`` with its text scrubbed, and how much was replaced."""

    if isinstance(value, str):
        value, total = _scrub_private_keys(value)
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
