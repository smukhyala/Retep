import json
import shutil

import pytest
from rich.text import Text
from typer.testing import CliRunner

from retep import cli, client, codex_cli, commands, config, daemon, launchd, paths, render, repl

VIEW = {"active": [], "quiet": ["app"]}
PROJECTS = {
    "projects": [
        {
            "id": "1",
            "name": "[red]app",
            "kind": "git",
            "path": "/p/app",
            "missing": False,
            "checkouts": 2,
        }
    ]
}
SUMMARY = {"statements": [{"text": "All quiet", "fact_ids": ["a"]}], "error": None}


class FakeDaemon:
    """Records requests. An answer that is an exception is raised."""

    def __init__(self):
        self.requests = []
        self.answers = {
            "/status": VIEW,
            "/refresh": VIEW,
            "/projects": PROJECTS,
            "/projects/relink": PROJECTS,
            "/explain": SUMMARY,
            "/health": {"ok": True, "pid": 42},
        }

    def get(self, path):
        return self._answer("GET", path, None)

    def post(self, path, body=None, timeout=120):
        return self._answer("POST", path, body)

    def _answer(self, method, path, body):
        self.requests.append((method, path, body))
        answer = self.answers[path]
        if issubclass(type(answer), Exception):
            raise answer
        return answer


@pytest.fixture
def fake(monkeypatch):
    daemon_fake = FakeDaemon()
    monkeypatch.setattr(client, "Client", lambda: daemon_fake)
    monkeypatch.setattr(render, "render_status", lambda view, now: Text("FACTS"))
    monkeypatch.setattr(render, "render_explanation", lambda result, view: Text("INFERRED"))
    return daemon_fake


def shell(*words, typed=None):
    return CliRunner().invoke(cli.app, list(words), input=typed)


def prompt(*lines):
    waiting = list(lines)

    def read(message):
        if not waiting:
            raise EOFError
        line = waiting.pop(0)
        if line is KeyboardInterrupt:
            raise KeyboardInterrupt
        return line

    return repl.run_prompt(read)


def test_shell_and_prompt_use_the_same_commands(monkeypatch):
    assert set(commands.COMMANDS) == {"init", "status", "projects", "doctor", "daemon"}
    calls = []

    def record(args, as_json):
        calls.append((args, as_json))
        return 0

    for command in commands.COMMANDS.values():
        monkeypatch.setattr(command, "run", record)
    for name in commands.COMMANDS:
        assert shell(name, "x", "--flag", "--json").exit_code == 0
        assert prompt(f"/{name} x --flag --json") == 0
    assert calls == [(["x", "--flag"], True)] * 10
    help_text = shell("--help").output
    for name in commands.COMMANDS:
        assert name in help_text


def test_retep_alone_opens_the_prompt(monkeypatch):
    monkeypatch.setattr(repl, "run_prompt", lambda: 7)
    assert shell().exit_code == 7


@pytest.mark.parametrize(
    "words", [["status"], ["status", "--refresh"], ["status", "--explain"], ["projects"]]
)
def test_status_without_daemon_exits_3_with_one_line(fake, words):
    for path in fake.answers:
        fake.answers[path] = client.DaemonUnavailable()
    result = shell(*words)
    assert result.exit_code == 3
    assert len(result.output.strip().splitlines()) == 1
    assert "retep daemon run" in result.output
    assert "Traceback" not in result.output


def test_failed_request_prints_its_detail_on_one_line(fake):
    fake.answers["/projects/relink"] = client.RequestFailed("No project \x1b[2J\nnamed x.")
    result = shell("projects", "relink", "x", "/p")
    assert result.exit_code == 1
    assert len(result.output.strip().splitlines()) == 1
    assert "named x." in result.output and "\x1b" not in result.output


def test_status_reads_and_refresh_posts(fake):
    assert shell("status").output.strip() == "FACTS"
    assert shell("status", "--refresh").exit_code == 0
    assert fake.requests == [("GET", "/status", None), ("POST", "/refresh", None)]


def test_explain_prints_facts_first_then_summary(fake):
    result = shell("status", "--explain")
    assert result.exit_code == 0
    assert result.output.split() == ["FACTS", "INFERRED"]


@pytest.mark.parametrize(
    "answer",
    [
        {"statements": [], "error": "codex timed\nout"},
        client.RequestFailed("codex timed out"),
        client.DaemonUnavailable("codex timed out"),
    ],
)
def test_failed_summary_still_shows_facts(fake, answer):
    fake.answers["/explain"] = answer
    result = shell("status", "--explain")
    lines = result.output.strip().splitlines()
    assert result.exit_code == 0
    assert len(lines) == 2 and lines[0] == "FACTS"
    assert "summary failed" in lines[1].lower()


def test_json_output_is_parseable(fake):
    assert json.loads(shell("status", "--json").output) == VIEW
    assert json.loads(shell("projects", "--json").output) == PROJECTS
    explained = json.loads(shell("status", "--explain", "--json").output)
    assert explained["quiet"] == ["app"] and explained["explanation"] == SUMMARY
    fake.answers["/explain"] = client.RequestFailed("no codex")
    failed = shell("status", "--explain", "--json")
    assert failed.exit_code == 0
    assert json.loads(failed.output)["explanation"] == {"statements": [], "error": "no codex"}


def test_projects_are_listed_without_markup(fake):
    output = shell("projects").output
    assert "[red]app" in output and "/p/app" in output and "2" in output


def test_projects_add_and_relink_send_absolute_paths(fake, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert shell("projects", "add", "here").exit_code == 0
    assert shell("projects", "relink", "app", "~/there").exit_code == 0
    home = paths.Path.home()
    assert fake.requests == [
        ("POST", "/projects", {"path": str(tmp_path.resolve() / "here")}),
        ("POST", "/projects/relink", {"name": "app", "path": str((home / "there").resolve())}),
    ]


@pytest.mark.parametrize(
    "words",
    [["status", "--bogus"], ["projects", "add"], ["projects", "nope"], ["daemon"], ["init", "x"]],
)
def test_bad_arguments_exit_2_with_usage(fake, words):
    result = shell(*words)
    assert result.exit_code == 2
    assert "Usage: retep" in result.output
    assert fake.requests == []


def test_init_shows_folders_and_writes_only_after_yes():
    for typed in ["n\n", "\n", ""]:
        result = shell("init", typed=typed)
        for root in config.suggested().roots:
            assert str(root) in result.output
        assert str(config.suggested().exclude[0]) in result.output
        assert config.load() is None
    assert shell("init", typed="yes\n").exit_code == 0
    assert config.load() == config.suggested()


def test_init_keeps_an_existing_config():
    kept = config.Config(roots=[paths.Path("/kept")], exclude=[])
    config.save(kept)
    result = shell("init", typed="y\n")
    assert result.exit_code == 0 and "/kept" in result.output
    assert config.load() == kept


def test_init_json_keeps_stdout_parseable():
    result = shell("init", "--json", typed="y\n")
    assert json.loads(result.stdout)["written"] is True


def test_install_prints_plist_and_needs_confirmation(monkeypatch):
    installed = []
    monkeypatch.setattr(launchd, "plist", lambda: b"<plist>definition</plist>")
    monkeypatch.setattr(launchd, "install", lambda: installed.append(True))
    result = shell("daemon", "install", typed="n\n")
    assert "<plist>definition</plist>" in result.output
    assert installed == []
    assert shell("daemon", "install", typed="y\n").exit_code == 0
    assert installed == [True]


def test_daemon_run_and_uninstall(monkeypatch):
    calls = []
    monkeypatch.setattr(daemon, "serve", lambda: calls.append("run"))
    monkeypatch.setattr(launchd, "uninstall", lambda: calls.append("uninstall"))
    assert shell("daemon", "run").exit_code == 0
    assert shell("daemon", "uninstall").exit_code == 0
    assert calls == ["run", "uninstall"]


def test_daemon_run_failure_is_one_line(monkeypatch):
    def refuse():
        raise RuntimeError("Retep is already running.")

    monkeypatch.setattr(daemon, "serve", refuse)
    result = shell("daemon", "run")
    assert result.exit_code == 1
    assert result.output.strip() == "Retep is already running."


def test_doctor_reports_everything_and_changes_nothing(fake, monkeypatch):
    monkeypatch.setattr(codex_cli, "find_codex", lambda: paths.Path("/x/codex"))
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/git")
    config.save(config.suggested())
    before = sorted(paths.home().iterdir())
    result = shell("doctor", "--json")
    checks = {}
    for check in json.loads(result.output)["checks"]:
        checks[check["name"]] = check["ok"]
    assert result.exit_code == 0
    assert checks == {
        "config": True,
        "daemon": True,
        "database": False,
        "git": True,
        "codex": True,
    }
    assert sorted(paths.home().iterdir()) == before


def test_doctor_names_problems(fake, monkeypatch):
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    fake.answers["/health"] = client.DaemonUnavailable()
    result = shell("doctor")
    assert result.exit_code == 1
    assert "retep init" in result.output and "retep daemon run" in result.output
    for name in ["config", "daemon", "database", "git", "codex"]:
        assert name in result.output


def test_unknown_prompt_command_does_not_exit(fake, capsys):
    assert prompt("/nope", "status", '/status "', "", KeyboardInterrupt, "/status") == 0
    output = capsys.readouterr()
    assert "nope" in output.out + output.err
    assert "FACTS" in output.out
    assert fake.requests == [("GET", "/status", None)]


def test_prompt_survives_errors_and_leaves_on_exit(fake, capsys):
    fake.answers["/status"] = KeyError("boom")
    assert prompt("/status", "/help", "/exit", "/projects") == 0
    output = capsys.readouterr()
    assert "boom" in output.err and "/doctor" in output.out
    assert len(fake.requests) == 1
