import time

from retep.redact import is_secret_name, redact, redact_value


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
        ("rotate sk_" + "live_" + "a1B2" * 6, "a1B2a1B2"),
        ("glpat-" + "d4E5" * 5, "d4E5"),
        ("hf_" + "f6G7" * 9, "f6G7"),
        ("npm_" + "h8J9" * 9, "h8J9"),
        ("Authorization: Basic dXNlcjpodW50ZXIy", "dXNlcjpodW50ZXIy"),
        ("https://hooks.slack.com/services/T0AB/B0CD/k1L2m3", "k1L2m3"),
        ("postgres://u:pa@ss@h/db", "ss"),
        ("ya29." + "a0Af" * 10, "a0Af"),
        ("refresh 1//0" + "g1H2" * 10, "g1H2"),
        ("GOCSPX-" + "j3K4" * 7, "j3K4"),
        ("1072~" + "m5N6" * 16, "m5N6"),
        ("whsec_" + "p7Q8" * 8, "p7Q8"),
        ("https://" + "r9S0" * 8 + "@git.example.com/x.git", "r9S0"),
        ("deploy --password hunter22", "hunter22"),
        ("DB_PASS=hunter2", "hunter2"),
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQdG\n-----END PGP PRIVATE KEY BLOCK-----", "lQdG"),
    ]
    for text, secret in cases:
        assert secret not in redact(text), text


def test_redact_leaves_ordinary_text():
    cases = [
        "Fix tokenizer: handle empty input",
        "feat(token): refresh before expiry",
        "Add task-risk-assessment page",
        "https://example.com:8080/path",
        "Read npm_config_registry_from_environment first",
        "Basic internationalization support",
        "Merge https://example.com:8080/a and mail me@example.com",
        "Add a --token option and tests that pass = 5",
        "Move it from ~2000 to 1500 lines, see https://example.com/@someone",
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
    redact("-eyJ" * 250_000)
    redact("eyJ" + "-eyJ" * 100_000 + ".a.")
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


def test_every_string_in_a_value_is_redacted():
    secret = "ghp_" + "a" * 36
    value = {"list": [secret, {"deep": secret}], "tuple": (secret,), "number": 3, "none": None}
    assert redact_value(value) == {
        "list": ["[redacted]", {"deep": "[redacted]"}],
        "tuple": ["[redacted]"],
        "number": 3,
        "none": None,
    }


def test_web_tokens_are_masked_wherever_they_stand():
    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abc-def_123"
    for before in ["", "x ", "session-", "a.", "a-eyJ-", '"']:
        shown = redact(before + token + " end")
        assert "eyJzdWIi" not in shown and "abc-def_123" not in shown
        assert shown.endswith("[redacted] end")
