import time

import pytest

from rubber_ducky.dataset.scrub import scrub


def fake(*parts: str) -> str:
    """Join a made-up secret, so that secret scanners don't report this file."""

    return "".join(parts)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (fake("key sk-", "ant-api03-", "a1B2" * 6), "key [secret]"),
        (fake("gh", "p_", "a1B2" * 9), "[secret]"),
        (fake("AKIA", "ABCDEFGH12345678"), "[secret]"),
        (
            "Authorization: Bearer abcdefghijklmnop1234",
            "Authorization: Bearer [secret]",
        ),
        ('+api_key = "abcdef123456"', '+api_key = "[secret]"'),
        ('{"db_password": "hunter2222"}', '{"db_password": "[secret]"}'),
        ("+LLM_PROVIDER_KEY=abcdef123456", "+LLM_PROVIDER_KEY=[secret]"),
        ("postgres://bob:hunter2@db/x", "postgres://[credentials]@db/x"),
        ("ask pat@example.com", "ask [email]"),
        ("+pat@example.com", "+[email]"),
        # Escaped text, as in a diff of JSON or of a test.
        (r"x\npat@example.com", r"x\n[email]"),
        (fake(r"x\nsk-", "a1B2" * 6), r"x\n[secret]"),
        (r"x\npassword = \"hunter2222\"", r"x\npassword = \"[secret]\""),
        ("/home/pat/lab/x.py", "/home/[user]/lab/x.py"),
        ("in /Users/pat", "in /Users/[user]"),
        (
            fake("a\n-----BEGIN RSA ", "PRIVATE KEY-----\nabc\n-----END RSA ")
            + "PRIVATE KEY-----\nb",
            "a\n[private key]\nb",
        ),
    ],
)
def test_secrets_and_personal_details_are_replaced(text: str, expected: str) -> None:
    assert scrub(text) == (expected, 1)
    assert scrub(expected) == (expected, 0)


@pytest.mark.parametrize(
    "text",
    [
        "+token = read_token(path)",
        "+    api_key: str | None = None",
        "+max_tokens = 4096",
        '+api_key_env = os.environ["LLM_PROVIDER_KEY"]',
        "commit 4c1c6cb7d68255714f6235a0aee3b93c5b69cf65",
        "@pytest.mark.parametrize",
        "+@pytest.mark.parametrize",
        "/home/",
        '+api_key_env = "LLM_PROVIDER_KEY"',
        r'"\n@unittest.skip"',
    ],
)
def test_ordinary_code_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


def test_nested_values_are_scrubbed_and_counted() -> None:
    value = {"a": ["x@example.com", 1, None], "b": {"c": "/home/pat/x y@example.com"}}

    assert scrub(value) == (
        {"a": ["[email]", 1, None], "b": {"c": "/home/[user]/x [email]"}},
        3,
    )


@pytest.mark.parametrize(
    "piece",
    ["a_", "token_", "KEY", "a.", "a@a.", "://a", "://a:", "Ab1+/", "sk-", "eyJa."]
    + ["-eyJaaaaaaaa", "-sk-aaaa", "password: ", "a: b=", "cookie: a", "\\n", "+\n"]
    + ["-----BEGIN PRIVATE KEY-----\n+", "aB3d" * 16 + "\n", "aB3d" * 15 + "\n!"]
    + ["-----BEGIN PRIVATE KEY----- ", "/home/", "bearer ", "password='"],
)
def test_long_repetitive_text_is_scrubbed_quickly(piece: str) -> None:
    started = time.process_time()
    scrub(piece * (300_000 // len(piece)))
    assert time.process_time() - started < 2


MIXED = "aB3dE5fG7hJ9" * 3
BODY = "\n".join("aB3d" * 16 for _ in range(3))
BEGIN = fake("-----BEGIN RSA ", "PRIVATE KEY-----")
END = fake("-----END RSA ", "PRIVATE KEY-----")


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password: hunter2hunter2", "hunter2hunter2"),
        ("+  DB_PASSWORD: correcthorse", "correcthorse"),
        ("curl -H 'X-Api-Key: abcd1234efgh'", "abcd1234efgh"),
        ("Authorization: token abcd1234efgh", "abcd1234efgh"),
        ("Cookie: session=abcdefgh; a=b", "abcdefgh"),
        ("    API_KEY=abcdefgh", "abcdefgh"),
        ("+      - DB_PASSWORD=abcdefgh", "abcdefgh"),
        ("API_KEY=abcdefgh  # mine", "abcdefgh"),
        ("API_KEY=abcdefgh\r\nX=1", "abcdefgh"),
        ("PGPASSWORD=abcdefgh psql", "abcdefgh"),
        ("aws_secret_access_key = wJalrXUt/K7MDENG+bPx", "wJalrXUt"),
        (r"\nAPI_KEY=abcdefgh\nX=1", "abcdefgh"),
        (r"C:\\Users\\pat\\x", "pat"),
        ('clientSecret: "abcdefgh"', "abcdefgh"),
        ('dbPassword = "abcdefgh"', "abcdefgh"),
        ('password: str = "abcdefgh"', "abcdefgh"),
        ('password = f"abcdefgh"', "abcdefgh"),
        ('password = b"abcdefgh"', "abcdefgh"),
        ('password = """abcdefgh"""', "abcdefgh"),
        ('password = "abc\'defgh"', "defgh"),
        ('os.environ["API_KEY"] = "abcdefgh"', "abcdefgh"),
        ('monkeypatch.setenv("API_KEY", "abcdefgh")', "abcdefgh"),
        ("redis://:abcdefgh@host", "abcdefgh"),
        ("postgres://bob:abc/defgh@host/x", "defgh"),
        ("https://x.example/a?api_key=abcdefgh&b=1", "abcdefgh"),
        ("Server=db;Password=abcdefgh;Port=1", "abcdefgh"),
        (fake("https://hooks.slack", ".com/services/T01/B02/") + MIXED, MIXED),
        (fake("npm", "_") + MIXED, MIXED),
        ('passphrase = "abcdefgh"', "abcdefgh"),
        (f"{BEGIN}\n{BODY}\n{END}", "aB3d"),
        (f"+{BEGIN}\n+" + BODY.replace("\n", "\n+"), "aB3d"),
        (f"{BEGIN}\n{BODY}\n{END}".replace("\n", r"\n"), "aB3d"),
        ("+" + BODY.replace("\n", "\n+") + f"\n+{END}", "aB3d"),
        (f"{BEGIN}\n{BODY}\n{END}".replace("KEY-", "KEY BLOCK-"), "aB3d"),
    ],
)
def test_other_ways_to_write_a_secret(text: str, secret: str) -> None:
    scrubbed, count = scrub(text)

    assert secret not in scrubbed
    assert count == 1
    assert scrub(scrubbed) == (scrubbed, 0)


def test_code_after_a_mention_of_a_private_key_stays() -> None:
    text = f'+if "{BEGIN}" in text:\n+    reject()\n+def important():\n+    return 1'

    assert scrub(text) == (text, 0)


def test_code_after_a_cut_off_private_key_stays() -> None:
    scrubbed, _ = scrub(f"+{BEGIN}\n+{BODY.splitlines()[0]}\n+def important():")

    assert scrubbed == "+[private key]\n+def important():"


@pytest.mark.parametrize(
    "text",
    [
        "sk_buff_alloc_with_frags(x)",
        "pk_user_accounts_table_name",
        "Basic authentication-middleware",
        "+MONKEY=bananas",
        "    CONFIG_KEY_SEND: writes.extend,",
        "KEYBOARD_LAYOUT=german",
        "fetch('/home/index.html')",
        "git@github.com:org/repo",
        "https://registry:4873/@types/node",
        "+token: str",
        "+    password: SecretStr,",
        "api_key: Optional[str] = None",
        "+token = sha256(data1)",
        "+    token=self.token2.value,",
        "token_count = 123456789",
        "API_KEY=${LLM_PROVIDER_KEY}",
        "API_KEY: ${{ secrets.API_KEY }}",
        'password = f"{password}"',
        '{"password", "api_key", "secret"}',
        "password: string;",
        "the token is refreshed, and the password: required",
        "//" * 35 + "\n" + "//" * 35,
    ],
)
def test_other_ordinary_text_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)
