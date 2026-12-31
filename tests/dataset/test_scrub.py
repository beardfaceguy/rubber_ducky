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
    + ["-----BEGIN PRIVATE KEY----- ", "/home/", "bearer ", "password='"],
)
def test_long_repetitive_text_is_scrubbed_quickly(piece: str) -> None:
    started = time.process_time()
    scrub(piece * (100_000 // len(piece)))
    assert time.process_time() - started < 2
