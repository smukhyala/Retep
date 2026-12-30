"""How each agent stands. Small scripts stand in: no test runs a real Codex or Claude Code."""

import logging
import os
import sys
import threading
import time

import psutil
import pytest
from conftest import make_script

from retep import agentcheck, claude_cli, codex_cli, processes
from retep.agentcheck import Standing, check, check_all, is_usable

SIGNED_IN = '{"loggedIn": true, "email": "a@example.com", "orgName": "Example Bakery"}'
NEW = "echo '2.1.355 (Claude Code)'"


@pytest.fixture(autouse=True)
def nothing_installed(monkeypatch):
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)


@pytest.fixture
def codex(tmp_path, monkeypatch):
    """Install a Codex that does this when it is asked for its login status."""

    def install(body):
        text = f'[ "$*" = "login status" ] || exit 64\n{body}'
        file = make_script(tmp_path / "codex", text)
        monkeypatch.setattr(codex_cli, "find_codex", lambda: file)
        return file

    return install


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """Install a Claude Code that does this when it is asked who is signed in."""

    def install(body, version=NEW):
        text = f'if [ "$*" = "--version" ]; then\n{version}\nexit\nfi\n'
        text += f'[ "$*" = "auth status" ] || exit 64\n{body}'
        file = make_script(tmp_path / "claude", text)
        monkeypatch.setattr(claude_cli, "find_claude", lambda: file)
        return file

    return install


def wait_until_gone(file):
    """Wait until the process whose ID is in the file is gone."""
    pid = int(file.read_text())
    deadline = time.monotonic() + 5
    while psutil.pid_exists(pid):
        assert time.monotonic() < deadline
        time.sleep(0.05)


@pytest.mark.parametrize(
    "body, state",
    [
        ("echo 'Logged in using ChatGPT' >&2", "ready"),
        ("echo 'Logged in using an API key' >&2", "ready"),
        ("echo 'Not logged in' >&2; exit 1", "signed_out"),
        ("echo 'Not logged in'; exit 1", "signed_out"),
        ("echo 'The settings cannot be read' >&2; exit 1", "unknown"),
        ("echo 'Not logged in' >&2; exit 2", "unknown"),
        ("kill -9 $$", "unknown"),
    ],
)
def test_codex(codex, body, state):
    codex(body)
    standing = check("codex")
    assert (standing.name, standing.state) == ("codex", state)


@pytest.mark.parametrize(
    "body, state",
    [
        (f"echo '{SIGNED_IN}'", "ready"),
        (f"echo 'A warning' >&2; echo '{SIGNED_IN}'", "ready"),
        ("""echo '{"loggedIn": true, "authMethod": "api_key"}'""", "ready"),
        ("""echo '{"loggedIn": false}'""", "signed_out"),
        ("""echo '{"loggedIn": false}'; exit 1""", "signed_out"),
        ("""echo '{"loggedIn": "yes"}'""", "unknown"),
        ("""echo '{"email": "a@example.com"}'""", "unknown"),
        ("echo '[true]'", "unknown"),
        ("echo 'Signed in as a@example.com'", "unknown"),
        ("exit 0", "unknown"),
    ],
)
def test_claude(claude, caplog, capfd, body, state):
    caplog.set_level(logging.DEBUG)
    claude(body)
    standing = check("claude")
    assert (standing.name, standing.state) == ("claude", state)
    printed = capfd.readouterr()
    for text in [standing.detail, caplog.text, printed.out, printed.err]:
        assert "example.com" not in text and "Example Bakery" not in text


def test_claude_that_is_too_old_is_not_asked_who_is_signed_in(claude, tmp_path):
    claude(f"touch {tmp_path}/asked", version="echo '2.1.354 (Claude Code)'")
    standing = check("claude")
    assert standing.state == "too_old"
    assert "2.1.354 is too old" in standing.detail
    assert not (tmp_path / "asked").exists()


def test_claude_without_a_version_could_not_be_checked(claude):
    claude(f"echo '{SIGNED_IN}'", version="echo hello")
    assert check("claude").state == "unknown"


def test_what_is_missing_is_named_with_its_install_page():
    standings = check_all()
    assert [standing.name for standing in standings] == ["codex", "claude"]
    for standing in standings:
        assert standing.state == "missing"
        assert agentcheck.INSTALL[standing.name] in standing.detail


def test_who_is_signed_out_is_told_the_command(codex, claude):
    codex("echo 'Not logged in' >&2; exit 1")
    claude("""echo '{"loggedIn": false}'""")
    assert check("codex").detail == "not signed in; run: codex login"
    assert check("claude").detail == "not signed in; run: claude auth login"


def test_the_advice_signs_in_where_jobs_look(codex, claude, monkeypatch):
    codex("echo 'Not logged in' >&2; exit 1")
    claude("""echo '{"loggedIn": false}'""")
    monkeypatch.setenv("CODEX_HOME", "/elsewhere")
    assert check("codex").detail == "not signed in; run: env -u CODEX_HOME codex login"
    assert check("claude").detail == "not signed in; run: claude auth login"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    assert check("claude").detail == "not signed in; run: env -u CLAUDE_CONFIG_DIR claude auth login"


def test_program_that_cannot_be_started(codex, claude):
    codex("").write_bytes(b"\x00\x01")
    claude("").chmod(0o600)
    assert check("codex").state == "unknown"
    assert check("claude").state == "unknown"


def test_an_unknown_name_is_refused():
    with pytest.raises(ValueError):
        check("gemini")


@pytest.mark.parametrize("state, usable", [
    ("ready", True), ("unknown", True), ("signed_out", False), ("too_old", False), ("missing", False),
])
def test_usable(state, usable):
    assert is_usable(Standing("codex", state, "")) is usable


def test_a_program_that_ignores_being_asked_to_end_is_gone_within_the_limit(codex, monkeypatch, tmp_path):
    monkeypatch.setattr(agentcheck, "SECONDS", 5)
    codex(f"trap '' TERM\necho $$ > {tmp_path}/pid\nwhile true; do sleep 0.1; done")
    began = time.monotonic()
    assert check("codex").state == "unknown"
    assert time.monotonic() - began < 5
    wait_until_gone(tmp_path / "pid")


@pytest.mark.parametrize("where", ["version", "status"])
def test_the_limit_is_for_all_of_claudes_answers(claude, monkeypatch, tmp_path, where):
    monkeypatch.setattr(agentcheck, "SECONDS", 5)
    hanging = f"echo $$ > {tmp_path}/pid; sleep 60"
    if where == "version":
        claude(f"echo '{SIGNED_IN}'", version=hanging)
    else:
        claude(hanging)
    began = time.monotonic()
    assert check("claude").state == "unknown"
    assert time.monotonic() - began < 5
    wait_until_gone(tmp_path / "pid")


@pytest.mark.parametrize("ends", [True, False])
def test_children_that_keep_the_output_open_are_ended(codex, monkeypatch, tmp_path, ends):
    """Also one in a session of its own, which ending the program's group would miss."""
    monkeypatch.setattr(agentcheck, "SECONDS", 7)
    child = tmp_path / "child.py"
    child.write_text(
        "import os, time\n"
        "os.setsid()\n"
        f"open({str(tmp_path / 'made')!r}, 'w').write(str(os.getpid()))\n"
        f"os.rename({str(tmp_path / 'made')!r}, {str(tmp_path / 'pid')!r})\n"
        "time.sleep(60)\n"
    )
    last = "exit 0" if ends else "sleep 60"
    codex(f"'{sys.executable}' {child} &\nwhile [ ! -e {tmp_path}/pid ]; do sleep 0.05; done\n{last}")
    began = time.monotonic()
    assert check("codex").state == ("ready" if ends else "unknown")
    assert time.monotonic() - began < 7
    wait_until_gone(tmp_path / "pid")


def test_endless_output_does_not_hold_it_up(codex, monkeypatch):
    monkeypatch.setattr(agentcheck, "SECONDS", 5)
    codex("exec yes")
    began = time.monotonic()
    assert check("codex").state == "unknown"
    assert time.monotonic() - began < 5


def test_what_could_not_be_ended_is_logged_without_its_output(claude, monkeypatch, caplog):
    stop = processes.Family.stop

    def survived(family, grace):
        stop(family, grace)
        return False

    monkeypatch.setattr(processes.Family, "stop", survived)
    file = claude(f"echo '{SIGNED_IN}'")
    assert check("claude").state == "ready"
    messages = []
    for record in caplog.records:
        messages.append(record.getMessage())
    # Once for the version and once for the status.
    assert messages == [f"something that {file} started for a check could not be ended"] * 2


def test_nothing_is_logged_when_all_of_it_ended(claude, caplog):
    claude(f"echo '{SIGNED_IN}'")
    check("claude")
    assert caplog.records == []


def test_no_terminal_no_input_and_nothing_of_a_running_session(claude, monkeypatch, tmp_path):
    for name in ["CLAUDECODE", "CLAUDE_CODE_MESSAGING_TOKEN", "CODEX_SANDBOX", "ANTHROPIC_API_KEY"]:
        monkeypatch.setenv(name, "of-a-session")
    seen = tmp_path / "seen"
    claude(
        f"env > {seen}\npwd >> {seen}\nread line && echo GOT-INPUT >> {seen}\n"
        f"for number in 0 1 2; do [ -t $number ] && echo TERMINAL >> {seen}; done\n"
        f"(: < /dev/tty) 2>/dev/null && echo TERMINAL >> {seen}\n"
        f"echo '{SIGNED_IN}'"
    )
    assert check("claude").state == "ready"
    text = seen.read_text()
    assert "of-a-session" not in text and "GOT-INPUT" not in text and "TERMINAL" not in text
    assert f"HOME={os.environ['HOME']}" in text
    # A project's own settings must not count.
    assert os.getcwd() not in text.splitlines()


def test_both_are_asked_at_the_same_time(codex, claude, tmp_path):
    """Each waits for the other to have started."""

    def meet(mine, other):
        return f"touch {tmp_path}/{mine}\nwhile [ ! -e {tmp_path}/{other} ]; do sleep 0.05; done\n"

    codex(meet("codex-asked", "claude-asked"))
    claude(meet("claude-asked", "codex-asked") + f"echo '{SIGNED_IN}'")
    assert [(one.name, one.state) for one in check_all()] == [("codex", "ready"), ("claude", "ready")]


def test_ctrl_c_ends_what_was_started(codex, monkeypatch, tmp_path):
    codex(f"echo $$ > {tmp_path}/made; mv {tmp_path}/made {tmp_path}/pid; sleep 60")

    def interrupted(standings):
        while not (tmp_path / "pid").exists():
            time.sleep(0.02)
        raise KeyboardInterrupt

    monkeypatch.setattr(agentcheck, "_results", interrupted)
    began = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        check_all()
    assert time.monotonic() - began < 6
    wait_until_gone(tmp_path / "pid")
    for thread in threading.enumerate():
        assert not thread.name.startswith("agentcheck")
