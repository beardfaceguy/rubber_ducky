import itertools
import random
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
    + ["-----BEGIN PRIVATE KEY----- ", "/home/", "bearer ", "password='"]
    + ["-secret", "TOKEN-", "my-token-", ".password", "_secret-", "cookie: a="]
    + ["curl \\\n", ";password=", "--token '", "authorization: basic "]
    + [
        "--token-",
        "--a.",
        "---password",
        "password=",
        "://a:b",
        "TOKEN=a1$",
        "x://",
        "'a:b",
    ]
    + ["---password", "tokenA", "c:\\users\\a ", 'cookie: a="b";'],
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


@pytest.mark.parametrize("space", [1, 16, 60, 5000])
@pytest.mark.parametrize("separator", [" ", "\n", "\n+", r"\n", "\t"])
def test_space_after_a_private_key_header_is_harmless(space: int, separator: str):
    text = f'M = ("{BEGIN}",{separator}{" " * space}"other",\n{" " * space}"x")'
    started = time.process_time()

    assert scrub(text) == (text, 0)
    assert time.process_time() - started < 0.5


@pytest.mark.parametrize("prefix", ["", "+", "-", " ", "    ", "# ", "> ", '+    "'])
@pytest.mark.parametrize("newline", ["\n", "\r\n", r"\n", r"\r\n", r"\\n"])
def test_a_private_key_goes_whatever_its_lines_look_like(prefix, newline) -> None:
    lines = [BEGIN, "Proc-Type: 4,ENCRYPTED", "", *BODY.splitlines(), "aB3=", END]
    text = newline.join(["before", *(prefix + line for line in lines), "after()"])

    scrubbed, count = scrub(text)

    assert count == 1
    assert scrubbed == newline.join(["before", prefix + "[private key]", "after()"])


def test_a_private_key_on_one_line_goes() -> None:
    assert scrub(f"a {BEGIN} {'aB3d' * 30} {END} b") == ("a [private key] b", 1)


NAMES = ["password", "api_key", "X-Api-Key", "clientSecret", "DB_PASSWORD", "API_KEY"]
NAMES += ["API_KEYS", "API_KEY2", "DB_PASSWORD1", "auth.token", "SECRET_KEY"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("before", ["", "+", "-", "-    ", " x ", r"\n", "{", "- "])
def test_named_secrets_go_in_every_place(before: str, name: str) -> None:
    value = "abcd1234efgh"
    for form in (
        '{0} = "{1}"',
        "{0}='{1}'",
        '"{0}": "{1}"',
        r"\"{0}\": \"{1}\"",
        "{0}: {1}",
        "{0}={1}",
        '["{0}"] = "{1}"',
        "?{0}={1}&x=1",
    ):
        text = before + form.format(name, value)
        assert scrub(text) == (text.replace(value, "[secret]"), 1), text


@pytest.mark.parametrize("before", ["-", "+", "x\n-", r"x\n-", "=", '"', "("])
@pytest.mark.parametrize(
    "key",
    [
        fake("gh", "p_", MIXED),
        fake("AKIA", "ABCDEFGH12345678"),
        fake("sk", "-proj-", MIXED),
        fake("eyJ", MIXED, ".", MIXED, ".", MIXED),
    ],
)
def test_keys_go_in_every_place(before: str, key: str) -> None:
    assert scrub(before + key) == (before + "[secret]", 1)


@pytest.mark.parametrize(
    "value", ["corr$ect(horse", "ab(cdefgh12", "abcd#efgh12", "hunter2&xyz9kk"]
)
def test_an_env_line_loses_its_whole_value(value: str) -> None:
    assert scrub(f"+DB_PASSWORD={value}\n+X=1") == ("+DB_PASSWORD=[secret]\n+X=1", 1)


@pytest.mark.parametrize(
    "text",
    [
        "def f(cookie: str=None, x: int=3):",
        "{cookie: (req)=>req.headers.cookie, other: keepThis}",
        "this.password=getPassword();",
        "x();this.password=getPassword1();y()",
        """'{"password": "' + pw + '", "user": "x"}'""",
        "token_limit = 1_000_000",
        "token_ratio = 0.33333333",
        "PRIMARY_KEY: integer",
        "    SECRET_KEY: Secret = field()",
        "SORT_KEY=lambda x: x",
        "token_url: https://auth1.example/token",
        "private_key_path = ~/.ssh/id_ed25519",
        'token_endpoint_auth_method="client_secret_basic"',
        'TOKEN_URL = "https://auth.example/oauth/token"',
        "    TOKEN: data.token1,",
        "+KEY_V2: handler2,",
    ],
)
def test_more_ordinary_code_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


def test_no_mixture_of_pieces_is_slow() -> None:
    pieces = [BEGIN, END, "BEGIN", "aB3d" * 16, " ", " " * 30, "\n", r"\n", "\\", "+"]
    pieces += ["-", '"', "'", '"""', ":", "=", "://", "@", ".", ",", ";", "/home/"]
    pieces += ["password", "API_KEY", "token", "_", "sk-", "eyJ", "cookie", "bearer"]
    pieces += ["authorization", "setenv(", "f", "x1", "hooks.slack.com/services/", "&"]
    dice = random.Random(1)
    repeated = (
        "".join(chosen) * (20_000 // len("".join(chosen)))
        for chosen in itertools.chain(
            itertools.product(pieces, repeat=1),
            (dice.choices(pieces, k=dice.randint(2, 6)) for _ in range(40)),
        )
    )
    for text in repeated:
        started = time.process_time()
        scrub(text)
        assert time.process_time() - started < 0.5, text[:80]


KEY = "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f'export ENCRYPTION_KEY="{KEY}"', KEY),
        (f'SIGNING_KEY = "{KEY}"', KEY),
        (f"SSH_KEY='{KEY}'", KEY),
        (f'"ENCRYPTION_KEY": "{KEY}"', KEY),
        (f'signing_key = "{KEY}"', KEY),
        (f'"signingKey": "{KEY}"', KEY),
        ('_password = "hunter2222"', "hunter2222"),
        ('+_API_TOKEN = "abcd1234efgh"', "abcd1234efgh"),
        ('    __token = "abcd1234efgh"', "abcd1234efgh"),
        ('private _apiKey: string = "abcd1234efgh"', "abcd1234efgh"),
        (
            "//registry.npmjs.org/:_authToken=1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f",
            "1a2b3c4d-1a2b-1a2b-1a2b-1a2b3c4d5e6f",
        ),
        ("password: MyP@$$w0rd!", "MyP@$$w0rd!"),
        ("+  POSTGRES_PASSWORD: pa$$w0rd123", "pa$$w0rd123"),
        ("+  POSTGRES_PASSWORD: corr$ect@horse", "corr$ect@horse"),
        ("+      - POSTGRES_PASSWORD=pa$$w0rd123", "pa$$w0rd123"),
        ("password: P@ssw0rd#1xx", "P@ssw0rd#1xx"),
        ("  password: Tr0ub4dor&3  # old", "Tr0ub4dor&3"),
        (r"a:\n  password: Tr0ub4dor&3\nb: 1", "Tr0ub4dor&3"),
        (r'"password": "longpass\"word123"', r"longpass\"word123"),
        (r'password = "abc\"defghij1"', r"abc\"defghij1"),
        (r"password = 'it\'s-hunter2222'", r"it\'s-hunter2222"),
        ('os.getenv("DB_PASSWORD", "hunter2222")', "hunter2222"),
        ('os.environ.get("API_KEY", "hunter2222")', "hunter2222"),
        ('process.env.API_KEY || "hunter2222"', "hunter2222"),
        ("process.env.API_KEY ?? 'hunter2222'", "hunter2222"),
        ("mysql --password hunter2222 db", "hunter2222"),
        (f"tool --api-key {KEY}", KEY),
        (f'tool --api-key "{KEY}"', KEY),
        ("curl -s -u admin:hunter2222 https://x.example", "hunter2222"),
        ("curl --user 'admin:hunter2222' https://x.example", "hunter2222"),
        ('credentials = "hunter2222"', "hunter2222"),
        ("TOKENS=abcd1234efgh", "abcd1234efgh"),
        ("PASSWORDS=abcd1234efgh", "abcd1234efgh"),
        ("const token = `abcd1234efgh`", "abcd1234efgh"),
    ],
)
def test_more_forms_of_named_secrets_go(text: str, secret: str) -> None:
    expected = text.replace(secret, "[secret]")

    assert scrub(text) == (expected, 1)
    assert scrub(expected) == (expected, 0)


@pytest.mark.parametrize(
    "text",
    [
        'SORT_KEY = "created_at"',
        '"primaryKey": "customer_id1"',
        'ssh_key = "~/.ssh/id_ed25519"',
        "MAX_TOKENS=128000",
        "  MAX_TOKENS: 128000",
        "TOKENS_PER_MINUTE=100000",
        '"max_tokens": "128000"',
        'fetch(url, {credentials: "same-origin"})',
        "    password: getPassword(user1)",
        "    password: users[1].password",
        "    password: ${{ secrets.DB_PASSWORD1 }}",
        "      - DB_PASSWORD=$DB_PASSWORD1",
        "      - DB_PASSWORD=${DB_PASSWORD1}",
        "    password: this.config1.password,",
        "docker run -u 1000:1000 image",
        "curl -u $USER:$PASSWORD1 https://x.example",
        "curl -u admin:$PASSWORD1 https://x.example",
        "tool --max-tokens 128000",
        "tool --password-file /run/secrets/db1",
        "tool --password $PASSWORD1",
        "tool --token <your-token-1>",
        "const token = `${prefix1}-${suffix}`",
        "The `token`: `read_token`",
        'credentials = f"{client_id1}:{client_secret1}"',
        'os.environ.get("API_KEY", "")',
    ],
)
def test_text_like_the_new_forms_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


@pytest.mark.parametrize("last", ["aB3=", "aB3d" * 9, "aB3d" * 12])
@pytest.mark.parametrize(
    "line",
    [
        '"{}\\n"',
        '    "{}\\n"',
        "'{}\\n' +",
        '+  "{}\\n",',
        '"{}\\n" \\',
        "// {}",
        "{}\n",
    ],
)
def test_a_private_key_in_quoted_lines_goes_whole(line: str, last: str) -> None:
    lines = [BEGIN, *BODY.splitlines(), last, END]
    text = "\n".join(["before()", *(line.format(part) for part in lines), "after()"])

    scrubbed, count = scrub(text)

    assert count == 1
    assert "aB3" not in scrubbed and "PRIVATE KEY-----" not in scrubbed
    assert scrubbed.startswith("before()\n") and scrubbed.endswith("\nafter()")


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            "Cookie: theme=dark; session=abcdef123456",
            "theme=dark; session=abcdef123456",
        ),
        ("Server=db;User Id=sa;Password=P@$$w0rd;", "P@$$w0rd"),
        ("Server=db;User Id=sa;Password=Pa(ss)w0rd1;", "Pa(ss)w0rd1"),
        ("Server=db;User Id=sa;Pwd=a{b}c[d]", "a{b}c[d]"),
        ("curl \\\n  -u user:hunter2222 https://x.example", "hunter2222"),
        ("+curl -s \\\n+  --user user:letmeinnow \\\n+  https://x", "letmeinnow"),
        ('tool --password "letmeinnow"', "letmeinnow"),
        ("tool --password 'let me in now'", "let me in now"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
        ('"Authorization": "Bearer abcdefghijklmnop"', "abcdefghijklmnop"),
        ("DB_PASS=hunter2222", "hunter2222"),
        ("  DB_PASS: hunter2222", "hunter2222"),
        ("MYSQL_PWD=hunter2222", "hunter2222"),
        ('pwd = "hunter2222"', "hunter2222"),
        ("pass = 'hunter2222'", "hunter2222"),
        ('smtp_pass: "hunter2222"', "hunter2222"),
        ('settings.CACHE_KEY = "x"; app.CACHE_KEY=abcd1234efgh', "abcd1234efgh"),
        (r'x\n-password = "hunter2222"', "hunter2222"),
        (fake("gsk", "_", MIXED), fake("gsk", "_", MIXED)),
        (fake("xai", "-", MIXED), fake("xai", "-", MIXED)),
        (fake("whsec", "_", MIXED), fake("whsec", "_", MIXED)),
        (fake("pypi", "-", MIXED), fake("pypi", "-", MIXED)),
        (fake("ya29", ".", MIXED), fake("ya29", ".", MIXED)),
        (fake("dop_v1", "_", MIXED), fake("dop_v1", "_", MIXED)),
        (fake("SG", ".", MIXED, ".", MIXED), fake("SG", ".", MIXED, ".", MIXED)),
    ],
)
def test_forms_that_the_readme_promises_go(text: str, secret: str) -> None:
    expected = text.replace(secret, "[secret]")

    assert scrub(text) == (expected, 1)
    assert scrub(expected) == (expected, 0)


@pytest.mark.parametrize("after", ["", " x", '"', ",", "/x", "\n"])
def test_a_home_folder_with_a_dot_in_its_name_is_scrubbed(after: str) -> None:
    assert scrub(f"/home/john.doe{after}") == (f"/home/[user]{after}", 1)


@pytest.mark.parametrize(
    "text",
    [
        "PWD=/srv/project1",
        'bypass = "hunter2222"',
        "BYPASS=hunter2222",
        'pass_through = "hunter2222"',
        "PASS: 12 tests in 34s",
        "    pass  # 12345678",
        "a();password=getPassword1();b()",
        "Server=db;Password={password1};",
        "Server=db;Password=${DB_PASSWORD1};",
        "Server=db;Password=$DB_PASSWORD1;",
        'tool --password "$DB_PASSWORD1"',
        "Authorization: Bearer <your-token>",
        "Authorization: Bearer ${TOKEN1}",
        "authorization: string",
        "Cookie: a=b; c=d",
        "/home/index.html",
        'PASSWORD = "HUNTER_TWO"',
    ],
)
def test_text_like_those_forms_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


@pytest.mark.parametrize(
    "text",
    [
        'tokenValue = "hunter2222xy"',
        'passwordValue = "hunter2222xy"',
        'secretValue: "hunter2222xy"',
        'secretKeyBase = "hunter2222xy"',
        'apiKeyProd = "hunter2222xy"',
        'accessKeyId = "hunter2222xy"',
        'accesstoken="hunter2222xy"',
        'dbpassword = "hunter2222xy"',
        "clientsecret: hunter2222xy",
        "DBPASS=hunter2222xy",
        'DBPASS="hunter2222xy"',
        "PGPASS=hunter2222xy",
        'headers["Cookie"] = "sid=hunter2222xy"',
        '("Cookie", "sid=hunter2222xy")',
        '{"Cookie": "sid=hunter2222xy"}',
        r"{\"Cookie\": \"sid=hunter2222xy\"}",
        'Cookie: sid="hunter2222xy"',
        'Cookie: a="b"; sid="hunter2222xy"',
        'headers["Authorization"] = "hunter2222xy"',
        'headers["Authorization"] = "hunterhunter"',
        '("Authorization", "Bearer hunterhunter")',
        r"{\"Authorization\": \"Bearer hunterhunter\"}",
        "---password hunter2222xy",
        '---password="hunter2222xy"',
        "+--api-key hunter2222xy",
    ],
)
def test_names_and_headers_in_other_forms_go(text: str) -> None:
    scrubbed, count = scrub(text)

    assert count == 1
    assert "hunter" not in scrubbed
    assert scrub(scrubbed) == (scrubbed, 0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (r"C:\Users\John Smith\x", r"C:\Users\[user]\x"),
        (r"c:\users\bob\x", r"c:\users\[user]\x"),
        (r"C:\\Users\\John Smith\\x", r"C:\\Users\\[user]\\x"),
        (r"in C:\Users\bob", r"in C:\Users\[user]"),
    ],
)
def test_windows_home_folders_go(text: str, expected: str) -> None:
    assert scrub(text) == (expected, 1)
    assert scrub(expected) == (expected, 0)


@pytest.mark.parametrize(
    "text",
    [
        'passwordField = "login-form-1"',
        'tokenType = "bearer-1"',
        'tokenizer = "cl100k_base"',
        'passwordless = "enabled1"',
        'secret_name = "my-secret-1"',
        "TRESPASS=hunter2222",
        'def f() -> _AuthToken:\n    """Return a current token."""',
        '("authorization", "proxy-authorization", "x-amz-content-sha256")',
        "COMPASS=hunter2222",
        "f(cookie, token1=abcdefgh)",
        "GET /users/12345678/tokens",
        'headers["Authorization"] = f"Bearer {token1}"',
        'headers["Authorization"] = "SERVICE_TOKEN"',
    ],
)
def test_text_like_those_names_stays_as_it_is(text: str) -> None:
    assert scrub(text) == (text, 0)


@pytest.mark.parametrize("length", [600, 5_000, 20_000])
@pytest.mark.parametrize(
    "form",
    [
        "AWS_SESSION_TOKEN={}",
        "export AWS_SESSION_TOKEN={}",
        "x AWS_SESSION_TOKEN={} y",
        "aws_session_token = {}",
        "  session_token: {}",
        "  session_token: {}%",
        'session_token = "{}"',
        '{{"session_token": "{}"}}',
        "https://oauth2:{}@git.example.com/x.git",
        "https://{}:x@git.example.com/x.git",
        "deploy --token {} now",
        'deploy --token "{}" now',
        "curl -u bob:{} https://x.example",
        "Server=db;Password={};",
        "https://x.example/?api_key={}&x=1",
        "Cookie: a=b; sid={}",
        'Cookie: sid="{}"',
        "Authorization: Bearer {}",
        '"Authorization": "{}"',
        "https://hooks.slack.com/services/{}",
    ],
)
def test_long_secrets_go_whole(form: str, length: int) -> None:
    secret = ("aB3dE5fG7hJ9" * (length // 12 + 1))[:length]

    scrubbed, count = scrub(form.format(secret))

    assert count == 1
    assert "aB3d" not in scrubbed
    assert scrub(scrubbed) == (scrubbed, 0)


def test_a_header_with_many_cookies_goes_whole() -> None:
    header = "Cookie: " + "; ".join(f"name{number}=abcdef12" for number in range(200))

    assert scrub(header) == ("Cookie: [secret]", 1)


SECRET = fake("hV7kQz2m", "Xw9RtLp4")


@pytest.mark.parametrize(
    "form",
    [
        "The diff commits `DB_PASSWORD={}` in .env.",
        "`API_KEY: {}` is in config.yaml",
        "`api_key: {}`",
        "**api_key: {}**",
        "`export DB_PASSWORD={}`",
        "set (DB_PASSWORD={})",
        "[DB_PASSWORD={}]",
        "<code>DB_PASSWORD={}</code>",
        "run(DB_PASSWORD={})",
        "{{DB_PASSWORD: {}}}",
        "environment: {{DB_PASSWORD: {}, A: b}}",
        "{{password: {}, user: x}}",
        "{{user: x, password: {}}}",
        "cache:6380,password={},ssl=True",
        "connect(password={}, user=x)",
        "`deploy --token {}`",
        "(deploy --token={})",
        "`curl -u bob:{}`",
        "`Server=db;Password={}`",
        "`https://x.example/?api_key={}`",
        "`Authorization: Bearer {}`",
        "`Cookie: session={}`",
        "`https://bob:{}@git.example.com`",
        'It sets `password = "{}"` in config.py.',
        "```\nDB_PASSWORD={}\n```",
        "- `password: {}`: remove it",
    ],
)
def test_secrets_quoted_in_a_message_go(form: str) -> None:
    text = form.format(SECRET)

    scrubbed, count = scrub(text)

    assert SECRET not in scrubbed
    assert count == 1
    assert scrub(scrubbed) == (scrubbed, 0)
    # What stands around the secret stays.
    assert scrubbed.startswith(
        text[: text.index(SECRET)].split("bob:")[0].split("session=")[0]
    )


@pytest.mark.parametrize(
    "text",
    [
        "Call `connect(password=password1)` and `f(token=token_2)`.",
        "f(api_key=config.api_key1, x=1)",
        "{token: accessToken2, password: dbPassword1}",
        "f(password=sha256(data1))",
        "`API_KEY: str`, `DB_PASSWORD=OTHER_NAME`",
        "Dict[token: Base64String]",
        "`max_tokens=4096`, (max_tokens=100000000)",
        "`token_url: https://auth1.example/token`",
        "https://x.example/a:b?mail=pat, git@host",
    ],
)
def test_code_quoted_in_a_message_stays(text: str) -> None:
    assert scrub(text) == (text, 0)


@pytest.mark.parametrize("password", ["p@{}", "{}@p", "a@b@{}", "{}@", "p@{}:x"])
def test_a_url_password_with_an_at_sign_goes_whole(password: str) -> None:
    password = password.format(SECRET)
    text = f"postgresql+asyncpg://user:{password}@host:5432/db?mail=a@b"

    assert scrub(text) == (
        "postgresql+asyncpg://[credentials]@host:5432/db?mail=a@b",
        1,
    )


@pytest.mark.parametrize("prefix", ["", "+", "# ", '    "'])
@pytest.mark.parametrize("newline", ["\n", r"\n"])
@pytest.mark.parametrize("last", ["6Onq6+zt7u/w8fLz9PX29/j5", "aB3d" * 16])
def test_a_pgp_key_goes_with_its_checksum(prefix, newline, last) -> None:
    begin = BEGIN.replace("KEY-", "KEY BLOCK-").replace("RSA", "PGP")
    end = END.replace("KEY-", "KEY BLOCK-").replace("RSA", "PGP")
    lines = [begin, "Version: X", "", *["aB3d" * 16] * 3, last, "=aB3d", end, "after"]

    scrubbed, _ = scrub(newline.join(prefix + line for line in lines))

    assert scrubbed == f"{prefix}[private key]{newline}{prefix}after"
