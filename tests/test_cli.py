import json
import shutil
import subprocess
import time

import pytest
from conftest import make_script
from rich.text import Text
from typer.testing import CliRunner

from retep import (
    cli,
    client,
    claude_cli,
    codex_cli,
    commands,
    config,
    daemon,
    launchd,
    launcher,
    paths,
    pythonchoice,
    render,
    repl,
    status,
)
from retep.models import CollectorError, Fact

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
        },
        {
            "id": "2",
            "name": "moved",
            "kind": "folder",
            "path": "/p/moved",
            "missing": True,
            "checkouts": 1,
        },
    ]
}
SUMMARY = {"statements": [{"text": "All quiet", "fact_ids": ["a"]}], "facts": [], "error": None}


class FakeDaemon:
    """Records requests. An answer that is an exception is raised."""

    def __init__(self):
        self.requests = []
        self.timeouts = {}
        self.before_answer = None
        self.answers = {
            "/status": VIEW,
            "/refresh": VIEW,
            "/projects": PROJECTS,
            "/projects/relink": PROJECTS,
            "/explain": SUMMARY,
            "/health": {"ok": True, "pid": 42},
            "/inbox": {"on": False, "folder": None, "error": None},
            "/awake": {"on": False, "holding": False, "error": None},
        }

    def get(self, path):
        return self._answer("GET", path, None)

    def post(self, path, body=None, timeout=120):
        self.timeouts[path] = timeout
        return self._answer("POST", path, body)

    def _answer(self, method, path, body):
        self.requests.append((method, path, body))
        if self.before_answer is not None:
            self.before_answer(path)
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
    plan_1 = {"init", "status", "projects", "doctor", "daemon"}
    plan_2 = {"run", "jobs", "logs", "stop", "resume", "approve"}
    plan_3 = {"inbox", "awake"}
    later = {"guide", "banner", "folders", "connect", "assignments", "calendar", "mail"}
    later |= {"github", "usage", "agents", "skydive", "today", "week", "ask", "school", "notes"}
    later |= {"help", "review", "handoff", "remember", "forget", "eli5", "notify", "do", "work", "todo", "harvest", "context", "sessions", "triage", "watch", "goals", "last", "back", "night", "scoreboard", "plan", "quiet", "morning", "learn", "prepare", "later"}
    assert set(commands.COMMANDS) == plan_1 | plan_2 | plan_3 | later
    calls = []

    def record(args, as_json):
        calls.append((args, as_json))
        return 0

    for command in commands.COMMANDS.values():
        monkeypatch.setattr(command, "run", record)
    for name in commands.COMMANDS:
        assert shell(name, "x", "--flag", "--json").exit_code == 0
        assert prompt(f"/{name} x --flag --json") == 0
    # In the interface, all that follows these is one text.
    whole = [(["x --flag"], True)] * len(repl.WHOLE_TEXT)
    separate = [(["x", "--flag"], True)] * (2 * len(commands.COMMANDS) - len(whole))
    assert sorted(calls) == sorted(separate + whole)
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
    assert "retep daemon start" in result.output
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


def test_facts_are_printed_before_the_summary_is_requested(fake, capsys):
    printed = {}

    def look(path):
        printed[path] = capsys.readouterr().out

    fake.before_answer = look
    assert commands.dispatch("status", ["--explain"]) == 0
    assert "FACTS" in printed["/explain"]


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
def test_failure_or_timeout_still_shows_facts(fake, answer):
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
    assert json.loads(failed.output)["explanation"] == {
        "statements": [],
        "facts": [],
        "error": "no codex",
    }


def test_projects_are_listed_without_markup(fake):
    output = shell("projects").output
    assert "[red]app" in output and "/p/app" in output and "2" in output
    for line in output.splitlines():
        assert line.rstrip().endswith("(missing)") == ("/p/moved" in line)


def test_projects_add_and_relink_send_absolute_paths(fake, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert shell("projects", "add", "here").exit_code == 0
    assert shell("projects", "relink", "app", "~/there").exit_code == 0
    home = paths.Path.home()
    assert fake.requests == [
        ("POST", "/projects", {"path": str(tmp_path.resolve() / "here")}),
        ("POST", "/projects/relink", {"name": "app", "path": str((home / "there").resolve())}),
    ]
    # Both wait for a refresh.
    assert fake.timeouts == {"/projects": 600, "/projects/relink": 600}


def test_a_path_with_spaces_may_come_unquoted(fake):
    fake.answers["/folders"] = {"roots": [], "exclude": []}
    assert prompt("/projects add /a/My notes", "/folders add /a/Sam's work") == 0
    assert fake.requests == [
        ("POST", "/projects", {"path": "/a/My notes"}),
        ("POST", "/folders", {"action": "add", "path": "/a/Sam's work"}),
    ]


@pytest.mark.parametrize(
    "looking, said",
    [
        (True, "Retep is still looking for your projects. Try again in a moment."),
        (False, "Retep found no projects yet. See where it looks: retep folders"),
    ],
)
def test_an_empty_list_of_projects_says_why(fake, looking, said):
    fake.answers["/projects"] = {"projects": [], "looking": looking}
    result = shell("projects")
    assert (result.exit_code, result.output) == (0, said + "\n")


def test_projects_are_readable_in_a_narrow_window(fake, monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    path = str(paths.Path.home() / "projects" / "engine")
    project = {"id": "1", "name": "engine", "kind": "git", "path": path, "missing": False, "checkouts": 1}
    fake.answers["/projects"] = {"projects": [project]}
    output = shell("projects").output
    assert "~/projects/engine" in output and "Checkouts" not in output
    assert json.loads(shell("projects", "--json").output)["projects"][0]["path"] == path


def test_help_lists_all_and_explains_one(fake, capsys):
    listed = shell("help").output
    for name in commands.COMMANDS:
        assert f"/{name} " in listed
    for words in (["help", "folders"], ["folders", "--help"], ["folders", "add", "--help"]):
        result = shell(*words)
        assert result.exit_code == 0 and "/folders skip" in result.output
        assert "/projects allow" not in result.output
    assert prompt("/help folders", "/folders --help") == 0
    assert capsys.readouterr().out.count("/folders skip") == 2
    assert shell("help", "nope").exit_code == 2
    assert fake.requests == []


def test_a_slip_is_answered_with_the_nearest_command(fake, capsys):
    assert prompt("/stauts", "stauts", "blorp") == 0
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == "There is no command named stauts. Did you mean status? All commands: retep help"
    assert lines[1] == "That is not a command. Did you mean /status?"
    assert lines[4] == "That is not a command."
    assert "in your own words" in lines[5]


@pytest.mark.parametrize(
    "words",
    [["status", "--bogus"], ["projects", "add"], ["projects", "relink", "x"], ["daemon", "later"], ["init", "x"]],
)
def test_bad_arguments_exit_2_with_usage(fake, words):
    result = shell(*words)
    assert result.exit_code == 2
    assert "Usage: retep" in result.output
    assert fake.requests == []


def make_usual_folders():
    for name in ("projects", "projects/old", "Claude/Projects"):
        (paths.Path.home() / name).mkdir(parents=True)


def test_init_shows_folders_and_writes_only_after_yes():
    make_usual_folders()
    for typed in ["n\n", "\n", ""]:
        result = shell("init", typed=typed)
        for root in config.suggested().roots:
            assert str(root) in result.output
        assert str(config.suggested().exclude[0]) in result.output
        assert not paths.location().exists()
    assert "Next: retep status" in shell("init", typed="yes\n").output
    assert config.load() == config.suggested()


def test_init_suggests_only_folders_that_are_there():
    there = paths.Path.home() / "projects"
    there.mkdir()
    output = shell("init", typed="y\n").output
    assert f"{there}\n" in output and "Next: retep status" in output
    assert "Claude" not in output and "will skip" not in output
    assert config.load().roots == [there] and config.load().exclude == []


def test_init_without_the_usual_folders_leads_to_choosing_one():
    result = shell("init", typed="y\n")
    assert result.exit_code == 0 and str(paths.Path.home() / "projects") not in result.output
    assert "Saved. Now choose a folder: retep folders add <path>" in result.output
    assert config.load().roots == []


def test_init_marks_a_chosen_folder_that_is_gone():
    config.save(config.Config(roots=[paths.Path("/kept")], exclude=[]))
    assert "/kept  (it is not there)" in shell("init").output


def test_init_keeps_an_existing_config():
    kept = config.Config(roots=[paths.Path("/kept")], exclude=[])
    config.save(kept)
    result = shell("init", typed="y\n")
    assert result.exit_code == 0 and "/kept" in result.output
    assert "will skip" not in result.output
    assert config.load() == kept


@pytest.mark.parametrize("text", ["roots = [", "roots = 5"])
@pytest.mark.parametrize("words", [["init"], ["daemon", "run"]])
def test_broken_config_is_one_line(monkeypatch, text, words):
    monkeypatch.setattr(daemon, "serve", config.load)
    paths.home()
    config.file().write_text(text)
    result = shell(*words)
    assert result.exit_code == 1
    assert len(result.output.strip().splitlines()) == 1
    assert "config.toml" in result.output


def test_init_json_keeps_stdout_parseable(agents):
    result = shell("init", "--json", typed="y\n")
    assert json.loads(result.stdout)["written"] is True


class FakeLaunchctl:
    """Stands in for launchctl only. The launchd module itself is real."""

    def __init__(self):
        self.verbs = []
        self.refuse = False

    def __call__(self, args):
        self.verbs.append(args[0])
        code = 113
        if args[0] == "bootstrap" and not self.refuse:
            code = 0
        return subprocess.CompletedProcess(args, code, "", "boom\n")


@pytest.fixture
def launchctl(monkeypatch):
    stand_in = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run_launchctl", stand_in)
    monkeypatch.setattr(launchd, "RETRY_SECONDS", 0)
    # The temporary home of a test has a longer path than a person's.
    monkeypatch.setattr(launcher, "check_path", lambda: None)
    return stand_in


def service_file():
    return paths.Path.home() / "Library" / "LaunchAgents" / "io.github.smukhyala.retep.plist"


def test_install_refuses_without_usable_settings(launchctl):
    result = shell("daemon", "install", typed="y\n")
    assert result.exit_code == 1
    assert result.output.strip() == "Retep is not set up. Run `retep init` first."
    paths.home()
    config.file().write_text("roots = [")
    result = shell("daemon", "install", typed="y\n")
    assert result.exit_code == 1 and "config.toml cannot be read" in result.output
    assert launchctl.verbs == [] and not service_file().exists()


def test_install_prints_plist_and_needs_confirmation(launchctl):
    config.save(config.suggested())
    for typed in ["n\n", ""]:
        result = shell("daemon", "install", typed=typed)
        assert result.exit_code == 0
        # Cleaned line by line, which makes a space of each tab.
        assert launchd.plist().decode().replace("\t", " ") in result.output
        assert "Nothing was installed." in result.output
        assert launchctl.verbs == [] and not service_file().exists()
    result = shell("daemon", "install", "--json", typed="y\n")
    assert json.loads(result.stdout) == {"installed": True}
    assert "bootstrap" in launchctl.verbs and service_file().is_file()
    assert shell("daemon", "uninstall").exit_code == 0
    assert not service_file().exists()


def test_launchd_failure_is_one_line(launchctl):
    config.save(config.suggested())
    launchctl.refuse = True
    result = shell("daemon", "install", typed="y\n")
    assert result.exit_code == 1
    assert result.stderr.strip() == "launchctl could not start the service: boom"
    assert not service_file().exists()


def test_daemon_run_and_uninstall(monkeypatch):
    calls = []
    monkeypatch.setattr(daemon, "serve", lambda: calls.append("run"))
    monkeypatch.setattr(launchd, "uninstall", lambda: calls.append("uninstall"))
    assert shell("daemon", "run").exit_code == 0
    assert shell("daemon", "uninstall").exit_code == 0
    assert calls == ["run", "uninstall"]


@pytest.mark.parametrize("kind", [RuntimeError, SystemExit])
def test_daemon_run_failure_is_one_line(monkeypatch, capsys, kind):
    def refuse():
        raise kind("Retep is already running.")

    monkeypatch.setattr(daemon, "serve", refuse)
    assert prompt("/daemon run", "/help") == 0
    assert "/doctor" in capsys.readouterr().out
    result = shell("daemon", "run")
    assert result.exit_code == 1
    assert result.output.strip() == "Retep is already running."


def test_interrupting_the_daemon_returns_to_the_prompt(monkeypatch, capsys):
    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "serve", interrupted)
    assert prompt("/daemon run", "/help") == 0
    assert "/doctor" in capsys.readouterr().out


@pytest.fixture
def agents(fake, monkeypatch, tmp_path):
    """Set what Codex and Claude Code do when doctor asks. None is one that is not installed."""

    def install(codex=None, claude=None):
        programs = {"codex": None, "claude": None}
        if codex is not None:
            programs["codex"] = make_script(tmp_path / "codex", codex)
        if claude is not None:
            number = claude if claude == CLAUDE_OLD else "2.1.355"
            version = f'[ "$1" = "--version" ] && echo {number} && exit\n'
            programs["claude"] = make_script(tmp_path / "claude", version + claude)
        monkeypatch.setattr(codex_cli, "find_codex", lambda: programs["codex"])
        monkeypatch.setattr(claude_cli, "find_claude", lambda: programs["claude"])

    install()
    return install


def doctor_checks():
    result = shell("doctor", "--json")
    checks = {}
    for check in json.loads(result.output)["checks"]:
        checks[check["name"]] = check
    return result.exit_code, checks


CLAUDE_IN = """echo '{"loggedIn": true, "email": "a@example.com"}'"""
CLAUDE_OUT = """echo '{"loggedIn": false}'; exit 1"""
CLAUDE_OLD = "2.1.354"
CODEX_OUT = "echo 'Not logged in' >&2; exit 1"
NEED_CODEX = "These need Codex: ask, status --explain, work, harvest, "


MARKS = {"ready": "ok", "unknown": "?", "signed_out": "--", "too_old": "--", "missing": "--"}
WORDS = {
    "ready": "signed in; ",
    "unknown": "could not check whether it is signed in; ",
    "signed_out": "not signed in; run: ",
    "too_old": "Claude Code 2.1.354 is too old. ",
    "missing": "not installed; see https://",
}


@pytest.mark.parametrize(
    "codex, claude, code, codex_state, claude_state, told",
    [
        ("exit 0", CLAUDE_IN, 0, "ready", "ready", False),
        ("exit 0", None, 0, "ready", "missing", False),
        ("exit 0", CLAUDE_OLD, 0, "ready", "too_old", False),
        (None, CLAUDE_IN, 0, "missing", "ready", True),
        (CODEX_OUT, CLAUDE_IN, 0, "signed_out", "ready", True),
        ("exit 5", CLAUDE_IN, 0, "unknown", "ready", False),
        ("exit 5", None, 0, "unknown", "missing", False),
        (None, "echo hello", 0, "missing", "unknown", True),
        (None, None, 1, "missing", "missing", False),
        (CODEX_OUT, CLAUDE_OUT, 1, "signed_out", "signed_out", False),
        (None, CLAUDE_OLD, 1, "missing", "too_old", False),
    ],
)
def test_doctor_needs_one_usable_agent(agents, codex, claude, code, codex_state, claude_state, told):
    config.save(config.suggested())
    agents(codex, claude)
    exit_code, checks = doctor_checks()
    assert exit_code == code
    result = shell("doctor")
    assert result.exit_code == code
    assert (NEED_CODEX in result.output) is told
    assert "example.com" not in result.output
    lines = {}
    for line in result.output.splitlines():
        mark, name, detail = line.split(maxsplit=2)
        lines[name] = (mark, detail)
    for name, state in [("codex", codex_state), ("claude", claude_state)]:
        assert sorted(checks[name]) == ["detail", "name", "ok", "state"]
        assert checks[name]["state"] == state
        assert checks[name]["ok"] is (state == "ready")
        mark, detail = lines[name]
        assert mark == MARKS[state]
        assert detail.startswith(WORDS[state])
        assert checks[name]["detail"] == detail
    assert sorted(checks["git"]) == ["detail", "name", "ok"]


def test_doctor_keeps_its_columns(agents):
    agents("exit 5", None)
    lines = shell("doctor").output.splitlines()
    assert any(line.startswith("?   codex     could") for line in lines)
    assert any(line.startswith("--  claude    not") for line in lines)


def test_doctor_says_what_to_do_about_an_agent(agents):
    agents(CODEX_OUT, None)
    output = shell("doctor").output
    assert "codex login" in output and "https://code.claude.com/docs/en/setup" in output


def test_doctor_reports_everything_and_changes_nothing(agents, monkeypatch):
    agents(codex="exit 0")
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
        "identity": False,
        "codex": True,
        "claude": False,
    }
    assert sorted(paths.home().iterdir()) == before


def test_doctor_warns_of_an_intel_uv(agents, monkeypatch, tmp_path):
    agents(codex="exit 0")
    program = tmp_path / "uv"
    program.write_bytes(bytes.fromhex("cffaedfe07000001") + bytes(24))
    monkeypatch.setattr(shutil, "which", lambda name: str(program))
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: True)
    config.save(config.suggested())
    result = shell("doctor", "--json")
    checks = {}
    for check in json.loads(result.output)["checks"]:
        checks[check["name"]] = check
    assert result.exit_code == 0
    assert checks["uv"]["ok"] is False
    assert "Intel" in checks["uv"]["detail"]
    assert "curl -LsSf https://astral.sh/uv/install.sh | sh" in checks["uv"]["detail"]


def test_doctor_says_nothing_of_a_uv_that_is_not_there(agents, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: True)
    names = []
    for check in json.loads(shell("doctor", "--json").output)["checks"]:
        names.append(check["name"])
    assert "git" in names and "uv" not in names


def write_service_file():
    service_file().parent.mkdir(parents=True)
    service_file().write_bytes(launchd.plist())


@pytest.fixture
def shared_claude(tmp_path, monkeypatch):
    """Claude Code in a folder that others can write to, with a name that would steer a terminal."""
    folder = tmp_path / "to\u202eols"
    folder.mkdir()
    make_script(folder / "claude", "exit 0")
    folder.chmod(0o775)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return folder


def test_doctor_names_a_folder_that_the_service_leaves_out(fake, agents, shared_claude):
    config.save(config.suggested())
    agents("exit 0", CLAUDE_IN)
    write_service_file()
    fake.answers["/health"] = {"ok": True, "pid": 42, "agents": {"codex": True, "claude": False}}
    detail = doctor_checks()[1]["service"]["detail"]
    shown = str(shared_claude).replace("\u202e", "")
    assert detail.startswith(
        "Retep's background service does not find claude."
        f" It leaves out {shown}, because others can write to it. Run: chmod go-w "
    )
    assert "\u202e" not in shell("doctor").output
    shared_claude.chmod(0o755)
    assert doctor_checks()[1]["service"]["detail"].endswith("find claude. Run: retep daemon install")
    # A daemon that a command starts has the PATH of the shell, so there a restart helps.
    shared_claude.chmod(0o775)
    service_file().unlink()
    assert doctor_checks()[1]["service"]["detail"].endswith("find claude. Run: retep daemon restart")


def test_install_names_a_folder_that_the_service_leaves_out(launchctl, shared_claude):
    config.save(config.suggested())
    output = shell("daemon", "install", typed="n\n").output
    told = "The service will not find claude. It leaves out "
    assert output.index("</plist>") < output.index(told) < output.index("Install this service")
    assert "will not find codex" not in output and "\u202e" not in output
    shared_claude.chmod(0o755)
    output = shell("daemon", "install", typed="n\n").output
    assert "will not find" not in output
    # The definition holds the folder now, and is shown without what would steer a terminal.
    assert str(shared_claude).replace("\u202e", "") in output and "\u202e" not in output


@pytest.mark.parametrize("label", [None, launchd.LABEL, "com.sanjay.retep"])
def test_doctor_names_an_agent_that_only_the_shell_finds(fake, agents, label, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    config.save(config.suggested())
    agents("exit 0", CLAUDE_OUT)
    if label is not None:
        file = service_file().with_name(label + ".plist")
        file.parent.mkdir(parents=True)
        file.write_bytes(launchd.plist())
    fake.answers["/health"] = {"ok": True, "pid": 42, "agents": {"codex": True, "claude": False}}
    todo = "restart" if label is None else "install"
    told = f"Retep's background service does not find claude. Run: retep daemon {todo}"
    result = shell("doctor")
    assert result.exit_code == 0
    assert f"--  service   {told}" in result.output.splitlines()
    assert "does not find codex" not in result.output
    assert doctor_checks()[1]["service"] == {"name": "service", "ok": False, "detail": told}


@pytest.mark.parametrize(
    "found", [None, {"codex": True, "claude": True}, {"codex": True, "claude": False}]
)
def test_doctor_says_nothing_of_agents_that_the_service_need_not_find(fake, agents, found):
    """One from before does not say what it finds, and here the shell finds no Claude Code either."""
    agents("exit 0", None)
    if found is not None:
        fake.answers["/health"] = {"ok": True, "pid": 42, "agents": found}
    assert "does not find" not in shell("doctor").output


@pytest.mark.parametrize(
    "codex, claude, found, code",
    [
        ("exit 0", CLAUDE_IN, {"codex": False, "claude": False}, 1),
        ("exit 0", CLAUDE_IN, {"codex": False, "claude": True}, 0),
        ("exit 0", CLAUDE_OUT, {"codex": False, "claude": True}, 1),
        ("exit 5", None, {"codex": False, "claude": False}, 1),
        ("exit 0", None, {"codex": True, "claude": False}, 0),
        ("exit 0", None, None, 0),
    ],
)
def test_doctor_fails_when_the_service_finds_no_usable_agent(fake, agents, codex, claude, found, code):
    config.save(config.suggested())
    agents(codex, claude)
    fake.answers["/health"] = {"ok": True, "pid": 42}
    if found is not None:
        fake.answers["/health"]["agents"] = found
    assert shell("doctor").exit_code == code


@pytest.mark.parametrize("version, code", [("2.0.1", 1), ("2.1.399", 0), ("hello", 0), (None, 0)])
def test_doctor_fails_when_the_service_finds_only_an_older_claude(fake, agents, tmp_path, version, code):
    config.save(config.suggested())
    agents(None, CLAUDE_IN)
    (tmp_path / "old").mkdir()
    old = make_script(tmp_path / "old" / "claude", f"echo {version}")
    fake.answers["/health"] = {"ok": True, "pid": 42, "agents": {"codex": False, "claude": True}}
    if version is not None:
        fake.answers["/health"]["programs"] = {"codex": None, "claude": str(old)}
    exit_code, checks = doctor_checks()
    assert exit_code == code
    if code:
        told = f"Retep's background service finds an older claude, {old}, which is too old. Run: retep daemon restart"
        assert checks["service"]["detail"] == told
    else:
        assert "service" not in checks


def test_doctor_says_when_git_does_not_know_the_person(agents):
    config.save(config.suggested())
    agents("exit 0", None)
    code, checks = doctor_checks()
    assert code == 0 and checks["identity"]["ok"] is False
    assert "git config --global user.name" in checks["identity"]["detail"]
    assert "git config --global user.email" in checks["identity"]["detail"]
    (paths.Path.home() / ".gitconfig").write_text("[user]\n\tname = A Person\n\temail = person@example.com\n")
    assert "identity" not in doctor_checks()[1]
    output = shell("doctor").output
    assert "A Person" not in output and "person@" not in output


def test_doctor_creates_nothing_and_survives_a_broken_config(agents):
    assert shell("doctor").exit_code == 1
    assert not paths.location().exists()
    paths.home()
    config.file().write_text("roots = 5")
    result = shell("doctor")
    assert result.exit_code == 1
    assert "roots must be a list" in result.output and "running, pid 42" in result.output


def test_doctor_names_a_folder_that_is_not_there(agents, tmp_path):
    config.save(config.Config(roots=[tmp_path, tmp_path / "gone"], exclude=[]))
    output = shell("doctor", "--json").output
    detail = json.loads(output)["checks"][0]["detail"]
    assert detail == f"2 approved folders; {tmp_path / 'gone'} is not there"


def test_doctor_names_problems(fake, agents):
    paths.home()
    fake.answers["/health"] = client.DaemonUnavailable()
    result = shell("doctor")
    assert result.exit_code == 1
    assert "retep init" in result.output and "not running" in result.output
    for name in ["config", "daemon", "database", "git", "codex"]:
        assert name in result.output


def test_unknown_prompt_command_does_not_exit(fake, capsys):
    assert prompt("/nope", "status", '/status "', "", KeyboardInterrupt, "/status") == 0
    output = capsys.readouterr()
    assert "nope" in output.out + output.err
    assert "FACTS" in output.out
    # The slash may be left out.
    assert fake.requests == [("GET", "/status", None)] * 2


def test_prompt_survives_errors_and_leaves_on_exit(fake, capsys):
    fake.answers["/status"] = KeyError("boom")
    assert prompt("/quit", "/projects") == 0
    assert fake.requests == []
    assert prompt("/status", "/help", "/exit", "/projects") == 0
    output = capsys.readouterr()
    assert "boom" in output.err and "/doctor" in output.out
    assert len(fake.requests) == 1


def test_shell_and_prompt_show_real_rendering(monkeypatch, capsys):
    """Commands, prompt and render together. Only the daemon's answers are made up."""
    now = time.time()
    commit = Fact(
        id="git.commit:p1:0",
        project_id="p1",
        collector="git",
        kind="git.commit",
        value={"subject": "[red]Fix\x1b[2J seams", "at": now - 7200},
        source="git",
        observed_at=now,
    )
    view = status.StatusView(
        generated_at=now,
        refreshed_at=now - 120,
        refreshing=False,
        active=[status.ProjectView("orchard", "git", "/p/orchard", now, [commit])],
        quiet=["museum"],
        missing=[],
        moved={},
        running=[],
        errors=[CollectorError("git", "p1", "timed out", now)],
        project_names={"p1": "orchard", "p2": "museum"},
    )
    stand_in = FakeDaemon()
    stand_in.answers["/status"] = json.loads(json.dumps(status.to_dict(view)))
    stand_in.answers["/refresh"] = stand_in.answers["/status"]
    stand_in.answers["/explain"] = {
        "statements": [{"text": "Seams are fixed.", "fact_ids": ["git.commit:p1:0"]}],
        "error": None,
    }
    monkeypatch.setattr(client, "Client", lambda: stand_in)

    from_shell = shell("status", "--explain")
    assert from_shell.exit_code == 0
    assert prompt("/status --explain") == 0
    for output in [from_shell.output, capsys.readouterr().out]:
        assert "last commit 2 hours ago" in output
        assert '"[red]Fix[2J seams"' in output and "\x1b" not in output
        assert "QUIET (1)" in output and "orchard: git: timed out" in output
        assert output.index("PROBLEMS") < output.index("\n\nInferred")
        assert "based on: orchard git.commit" in output


def test_projects_are_turned_on_and_off_by_name(monkeypatch, capsys):
    asked = []

    class Daemon:
        def get(self, path):
            return {"active": [{"name": "app", "last_active": 0}], "quiet": ["old"], "marks": {"app": True}}

        def post(self, path, body=None, timeout=None):
            asked.append((path, body))
            return {"name": body["name"], "active": body["active"]}

    monkeypatch.setattr(commands.client, "Client", Daemon)
    monkeypatch.setattr(commands.launcher, "ensure_running", lambda: None)
    assert commands.dispatch("status", ["project", "my", "app", "off"]) == 0
    assert commands.dispatch("status", ["projects", "app", "auto"]) == 0
    assert asked == [
        ("/projects/mark", {"name": "my app", "active": False}),
        ("/projects/mark", {"name": "app", "active": None}),
    ]
    assert "my app is inactive" in capsys.readouterr().out
    assert commands.dispatch("status", ["projects", "all"]) == 0
    listed = capsys.readouterr().out
    assert "INACTIVE (1)" in listed and "kept on" in listed
    assert commands.dispatch("status", ["project", "app"]) == 2
    assert commands.dispatch("status", ["project", "on"]) == 2
