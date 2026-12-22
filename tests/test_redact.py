import time

from retep.redact import is_secret_name, redact


def test_redact_common_keys():
    secrets = ["sk-" + "a" * 40, "ghp_" + "a" * 36, "AKIA" + "A" * 16, "API_KEY=hunter2hunter2"]
    for secret in secrets:
        result = redact("before " + secret + " after")
        assert secret not in result
        assert "[redacted]" in result
        assert result.startswith("before ")
        assert result.endswith(" after")


def test_redact_other_formats():
    cases = [
        ("github_pat_" + "b" * 40, "b" * 40),
        ("sk-ant-api03-" + "c" * 40, "c" * 40),
        ("password: hunter2", "hunter2"),
        ('{"client_secret": "two words"}', "two words"),
        ("https://me:hunter2@example.com/x", "hunter2"),
        ("Authorization: Bearer abcdefghijklmnop.qrst", "abcdefghijklmnop"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
        ("-----BEGIN PRIVATE KEY-----\nMIIabc", "MIIabc"),
    ]
    for text, secret in cases:
        assert secret not in redact(text), text


def test_redact_leaves_ordinary_text():
    cases = [
        "Fix tokenizer: handle empty input",
        "feat(token): refresh before expiry",
        "Add task-risk-assessment page",
        "https://example.com:8080/path",
    ]
    for text in cases:
        assert redact(text) == text


def test_redact_twice_changes_nothing_more():
    once = redact("API_KEY=hunter2hunter2 and ghp_" + "a" * 36)
    assert redact(once) == once


def test_redact_is_fast_on_long_text():
    started = time.monotonic()
    redact("a-" * 100_000)
    redact("token" * 40_000)
    assert time.monotonic() - started < 5


def test_secret_names():
    secret = [
        ".env", ".env.local", "server.pem", "tls.key", "id_ed25519",
        "aws_credentials.json", "my-secret.txt", "token.json", "API_TOKEN", "Server.PEM",
    ]
    for name in secret:
        assert is_secret_name(name), name
    for name in ["README.md", "environment.py", "keyboard.py", "valid_id.txt"]:
        assert not is_secret_name(name), name
