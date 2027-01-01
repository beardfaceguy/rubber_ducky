import time

import pytest

from rubber_ducky.dataset.scrub import scrub


def fake(*parts: str) -> str:
    """Join a made-up secret, so that secret scanners don't report this file."""

    return "".join(parts)


MIXED = "a1B2" * 9
BEGIN = fake("-----BEGIN RSA ", "PRIVATE KEY-----")
END = fake("-----END RSA ", "PRIVATE KEY-----")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"a\n{BEGIN}\nabc\n{END}\nb", "a\n[private key]\nb"),
        (rf"a\n{BEGIN}\nabc\n{END}\nb", r"a\n[private key]\nb"),
        ("postgres://bob:hunter2@db/x", "postgres://[credentials]@db/x"),
        ("postgres://bob:p@ss@db/x", "postgres://[credentials]@db/x"),
        (fake("key sk-", "ant-api03-", MIXED), "key [secret]"),
        (fake(r"x\nsk-", MIXED), r"x\n[secret]"),
        (fake("gh", "p_", MIXED), "[secret]"),
        (fake("AKIA", "ABCDEFGH12345678"), "[secret]"),
        ('+api_key = "abcdef123456"', '+api_key = "[secret]"'),
        ('{"db_password": "hunter2222"}', '{"db_password": "[secret]"}'),
        (r"password = \"hunter2222\"", r"password = \"[secret]\""),
        ("+DB_PASSWORD=hunter2222", "+DB_PASSWORD=[secret]"),
        ("  api_key: hunter2222", "  api_key: [secret]"),
        ("It has `TOKEN=hunter2222`.", "It has `TOKEN=[secret]`."),
        ("clientSecret: 'hunter2222'", "clientSecret: '[secret]'"),
        ("deploy --token=hunter2222", "deploy --token=[secret]"),
        ("send hV7kQz2mXw9RtLp4Bs8c here", "send [secret] here"),
        (r"x\nhV7kQz2mXw9RtLp4Bs8c", r"x\n[secret]"),
        ("ask pat@example.com", "ask [email]"),
        ("+pat@example.com", "+[email]"),
        (r"x\npat@example.com", r"x\n[email]"),
        ("/home/pat/lab/x.py", "/home/[user]/lab/x.py"),
        ("in /Users/pat", "in /Users/[user]"),
        (r"C:\Users\pat\x", r"C:\Users\[user]\x"),
    ],
)
def test_secrets_and_personal_details_are_replaced(text: str, expected: str) -> None:
    assert scrub(text) == (expected, 1)
    assert scrub(expected) == (expected, 0)


@pytest.mark.parametrize(
    "text",
    [
        "+token = read_token(path)",
        "+token = sha256(data1)",
        "+    api_key: str | None = None",
        "+max_tokens = 4096",
        '+api_key_env = "LLM_PROVIDER_KEY"',
        "    token=self.config.token2,",
        "connect(password=password1)",
        "API_KEY=${LLM_PROVIDER_KEY}",
        "token_url: https://auth1.example/token",
        "private_key_path = ~/.ssh/id_ed25519",
        "commit 4c1c6cb7d68255714f6235a0aee3b93c5b69cf65",
        "test_V2_handles_Base64_and_SHA256_names",
        "src/Components/Button2/IconV3Small.tsx",
        "@pytest.mark.parametrize",
        "git@github.com:org/repo",
        "https://registry:4873/@types/node",
        "/home/",
    ],
)
def test_ordinary_code_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


@pytest.mark.parametrize("length", [600, 20_000])
def test_a_long_secret_goes_whole(length: int) -> None:
    secret = (MIXED * (length // 36 + 1))[:length]

    for form in ("{}", "AWS_SESSION_TOKEN={}", 'token = "{}"', "https://a:{}@host/x"):
        assert MIXED[:4] not in scrub(form.format(secret))[0]


def test_nested_values_are_scrubbed_and_counted() -> None:
    assert scrub({"a": ["/home/pat/x", 1], "b": {"c": "pat@example.com"}}) == (
        {"a": ["/home/[user]/x", 1], "b": {"c": "[email]"}},
        2,
    )


@pytest.mark.parametrize(
    "piece",
    [
        *(BEGIN, f"{BEGIN}\n", "://", "://a:b", "://a:b@", "a@", "a.", "a", "aB3", "="),
        *(
            "token",
            "token=",
            "token: a1",
            "password-",
            "sk-a",
            "eyJaaaaaaaa.",
            "/home/",
        ),
        *(" ", "\n", "-", "\\", r"\n", "a@b.", "+a", "token='", "a1.", "_"),
    ],
)
def test_long_repetitive_text_is_scrubbed_quickly(piece: str) -> None:
    for end in ("", "(", '"', "@"):
        text = piece * (100_000 // len(piece)) + end
        start = time.process_time()
        scrub(text)
        assert time.process_time() - start < 1
