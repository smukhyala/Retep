"""The guided setup, as a conversation: what it asks, what it does after each answer.

The daemon's routes and the look for projects are real. Small scripts stand in for the agents.
"""

import json
import os
import pty
import select
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import git, make_repo, make_script
from fastapi.testclient import TestClient

from retep import (
    agentcheck, client, commands, config, daemon, firstsetup, interface, launchd, launcher, paths, refresh, refresher,
    setup_commands,
)  # fmt: skip
from retep.agentcheck import Standing
from retep.jobstore import JobStore
from retep.store import Store

READY = Standing("codex", "ready", "signed in"), Standing("claude", "ready", "signed in")
WHICH = "  Which ones? Numbers, or Enter for none: "
FOLDERS_END = "[Y/n, or type other folders] "


class Here:
    """The daemon, without a process or a socket. It begins when setup starts it."""

    def __init__(self):
        self.app = None
        self.sent = []
        self.before = None
        self.stores = []
        # Which agents each daemon finds that is started, the last one for all that follow.
        self.finds = [{"codex": True, "claude": True}]
        # The same for where it finds them. None is a daemon that does not say.
        self.programs = None
        self.starts = 0

    def start(self, quietly=False):
        if self.app is not None:
            return
        self.config = config.load()
        assert self.config is not None
        store = Store(paths.db_path())
        self.jobs = JobStore(paths.db_path())
        self.stores = [store, self.jobs]
        runner = SimpleNamespace(agent_problem=lambda project, agent: None)
        self.app = TestClient(daemon.create_app(store, self.config, runner, self.jobs))
        self.found = self.finds[min(self.starts, len(self.finds) - 1)]
        self.starts += 1

    def stop(self):
        self.app = None
        return True

    def get(self, path, timeout=10):
        return self._ask("GET", path, None)

    def post(self, path, body=None, timeout=120):
        self.sent.append((path, body))
        return self._ask("POST", path, body)

    def _ask(self, method, path, body):
        if self.app is None:
            raise client.DaemonUnavailable("The Retep daemon is not running.")
        if self.before is not None:
            self.before(method, path)
        answer = client._read(self.app.request(method, path, json=body))
        if path == "/health":
            # The real one looks on the PATH of whoever runs the tests.
            del answer["agents"]
            answer.pop("programs", None)
            if self.found is not None:
                answer["agents"] = self.found
            if self.programs is not None:
                answer["programs"] = self.programs[min(self.starts, len(self.programs)) - 1]
        return answer

    def allowed(self):
        """Return the setup command of each project where agents may work."""
        found = {}
        for project in self.stores[0].projects():
            is_allowed, command = self.jobs.permission(project.id)
            if is_allowed:
                found[project.name] = command
        return found


@pytest.fixture
def here(monkeypatch):
    stand_in = Here()
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    monkeypatch.setattr(launcher, "ensure_running", stand_in.start)
    monkeypatch.setattr(launcher, "start", stand_in.start)
    monkeypatch.setattr(launcher, "stop", stand_in.stop)
    monkeypatch.setattr(launcher, "check_path", lambda: None, raising=False)
    # Every way to start a real one is replaced above.
    monkeypatch.delenv(launcher.OFF_SWITCH, raising=False)
    monkeypatch.setattr(launcher, "check_version", lambda: None)
    monkeypatch.setattr(launcher, "is_running", lambda: stand_in.app is not None)
    monkeypatch.setattr(firstsetup, "_has_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "120")
    yield stand_in
    for store in stand_in.stores:
        store.close()


@pytest.fixture
def person(monkeypatch):
    """Give the answers in turn. What was asked is returned."""
    asked = []
    answers = []

    def answer(question=""):
        print(question, end="")
        asked.append(question)
        assert answers, f"one question too many: {question}"
        given = answers.pop(0)
        if given in (EOFError, KeyboardInterrupt):
            raise given
        print(given)
        return given

    monkeypatch.setattr("builtins.input", answer)

    def begin(*given):
        asked.clear()
        answers[:] = given
        code = firstsetup.run(False)
        assert answers == []
        return code

    begin.asked = asked
    return begin


@pytest.fixture
def agents(monkeypatch):
    """Say how the agents stand, first Codex and then Claude."""

    def stand(codex, claude):
        states = {"codex": codex, "claude": claude}
        standings = []
        for name, state in states.items():
            standings.append(Standing(name, state, f"{name} is {state}"))
        monkeypatch.setattr(agentcheck, "check_all", lambda: standings)

    stand("ready", "ready")
    return stand


def user():
    return paths.true_path(Path.home())


def add_repo(place, days=0, lock=None):
    repo = make_repo(user() / place)
    if lock is not None:
        (repo / lock).write_text("{}")
    at = f"{int(time.time()) - days * 86400} +0000"
    os.environ["GIT_COMMITTER_DATE"] = at
    try:
        git(repo, "commit", "--quiet", "--amend", "--no-edit", "--date", at)
    finally:
        del os.environ["GIT_COMMITTER_DATE"]
    for file in [*repo.iterdir(), *(repo / ".git").rglob("*"), repo / ".git", repo]:
        os.utime(file, (time.time() - days * 86400,) * 2)
    return repo


@pytest.fixture
def two(here):
    add_repo("code/website", 0, "package-lock.json")
    add_repo("code/api", 3, "uv.lock")


def test_from_nothing_to_ready(two, here, person, capsys, monkeypatch, tmp_path):
    (tmp_path / "bin").mkdir()
    make_script(tmp_path / "bin" / "codex", "echo 'Logged in' >&2")
    said = """[ "$1" = --version ] && echo 2.1.355 && exit\necho '{"loggedIn": true, "email": "a@example.com"}'"""
    make_script(tmp_path / "bin" / "claude", said)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")

    assert person("", "1 2") == 0

    assert len(person.asked) == 2
    assert person.asked[0].endswith(FOLDERS_END) and person.asked[1] == WHICH
    expected = config.suggested()
    assert expected.roots == [user() / "code"]
    assert config.load() == expected
    assert here.allowed() == {"website": "npm ci", "api": "uv sync"}
    output = capsys.readouterr().out
    for line in ["  ✓ Codex    signed in", "  ✓ Claude   signed in", "  Found 2 projects."]:
        assert line in output.splitlines()
    assert "runs as you, with the network and outside that protection" in output
    assert "example.com" not in output
    lines = output.splitlines()
    assert "Ready: 2 agents, 2 projects, agents may work in 2." in lines
    assert 'Try it:  retep run website "Fix a typo in the README" --solo --limit 300k' in lines
    assert "Setup:   retep projects check website  (tries its setup command, without an agent)" in lines
    assert "  Retep now runs in the background. To end it: retep daemon stop" in lines
    assert output.index("website") < output.index("api ")


def test_nothing_is_opened_before_the_yes(two, here, person, agents, monkeypatch):
    real = {"scandir": os.scandir, "listdir": os.listdir}
    code = str(user() / "code")

    def guard(name):
        def look(path="."):
            if type(path) is not int:
                assert not os.path.realpath(path).startswith(code), path
            return real[name](path)

        return look

    monkeypatch.setattr(os, "scandir", guard("scandir"))
    monkeypatch.setattr(os, "listdir", guard("listdir"))
    assert person("n") == 0
    assert config.load().roots == [] and here.app is None


# Agents


@pytest.fixture
def signing_in(monkeypatch, tmp_path):
    """A Claude Code that is signed out until its sign-in ran."""
    folder = tmp_path / "bin"
    folder.mkdir()
    done = tmp_path / "done"
    make_script(folder / "codex", "exit 0")
    make_script(
        folder / "claude",
        f"""[ "$1" = --version ] && echo 2.1.355 && exit
if [ "$*" = "auth login" ]; then env > {tmp_path}/env; pwd > {tmp_path}/pwd; touch {done}; exit; fi
[ -e {done} ] && echo '{{"loggedIn": true}}' || echo '{{"loggedIn": false}}'""",
    )
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up")
    monkeypatch.setenv("SSH_CONNECTION", "made-up-too")
    return tmp_path


def test_a_yes_signs_in_here_and_looks_again(here, person, signing_in, capsys):
    assert person("", "") == 0
    assert person.asked[0] == "    Sign in now? This runs: claude auth login  [Y/n] "
    output = capsys.readouterr().out
    assert "  ! Claude   installed, not signed in\n" in output
    assert output.index("not signed in") < output.index("  ✓ Claude   signed in\n")
    assert "Ready: 2 agents" in output
    given = (signing_in / "env").read_text()
    assert "ANTHROPIC_API_KEY" not in given and "SSH_CONNECTION=made-up-too" in given
    assert not Path((signing_in / "pwd").read_text().strip()).exists()


def test_a_no_to_signing_in_goes_on(here, person, signing_in, capsys):
    assert person("n", "") == 0
    assert not (signing_in / "done").exists()
    output = capsys.readouterr().out
    assert "    Later: claude auth login\n" in output and "Ready: 1 agent, 0 projects" in output
    assert set(config.load().team.values()) == {"codex"}


def test_the_sign_in_shown_is_the_one_that_reaches_the_jobs(here, person, signing_in, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/made/up")
    person("", "")
    assert "This runs: env -u CLAUDE_CONFIG_DIR claude auth login  [Y/n]" in person.asked[0]
    assert "CLAUDE_CONFIG_DIR" not in (signing_in / "env").read_text()


def test_a_sign_in_that_cannot_start_is_said(here, person, agents, capsys, monkeypatch):
    agents("ready", "signed_out")
    monkeypatch.setattr(agentcheck, "sign_in_command", lambda name: ["no-such-program"])
    monkeypatch.setattr(agentcheck, "check", lambda name: Standing(name, "signed_out", ""))
    assert person("y", "") == 0
    assert "could not be started" in capsys.readouterr().out


SIGN_IN_THERE = """
import sys, termios
from retep import agentcheck, agentsetup
agentcheck.sign_in_command = lambda name: [sys.argv[1]]
before = termios.tcgetattr(0)
agentsetup._sign_in("claude")
print("SAME" if termios.tcgetattr(0) == before else "CHANGED", flush=True)
try:
    input("next? ")
except KeyboardInterrupt:
    print("ENDED")
"""


def test_ctrl_c_ends_the_sign_in_and_not_the_setup(tmp_path):
    program = make_script(tmp_path / "vendor", "stty raw -echo isig; echo waiting; exec sleep 30")
    pid, keyboard = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", SIGN_IN_THERE, str(program)])
    text = ""

    def wait_for(wanted):
        nonlocal text
        end = time.monotonic() + 15
        while wanted not in text:
            assert time.monotonic() < end, text
            if select.select([keyboard], [], [], 0.2)[0]:
                text += os.read(keyboard, 4096).decode()

    try:
        wait_for("waiting")
        os.write(keyboard, b"\x03")
        wait_for("next? ")
        assert "SAME" in text
        # Ctrl-C is the setup's own again.
        os.write(keyboard, b"\x03")
        wait_for("ENDED")
    finally:
        os.close(keyboard)
        os.waitpid(pid, 0)


def test_what_is_missing_or_too_old_is_named_with_its_page(here, person, agents, capsys):
    agents("missing", "too_old")
    assert person("") == 1
    output = capsys.readouterr().out
    assert f"  ! Codex    not installed. See {agentcheck.INSTALL['codex']}\n" in output
    assert "  ! Claude   claude is too_old" in output and agentcheck.INSTALL["claude"] in output


def test_only_claude_says_once_what_needs_codex(here, person, agents, capsys):
    agents("missing", "ready")
    assert person("") == 0
    assert capsys.readouterr().out.count("  " + agentcheck.CODEX_ONLY + "\n") == 1


def test_roles():
    assert firstsetup.roles(list(READY)) == ("codex", config.TEAM)
    codex, claude = READY
    gone = Standing("codex", "missing", "")
    assert firstsetup.roles([gone, claude]) == ("claude", dict.fromkeys(config.TEAM, "claude"))
    unknown = Standing("claude", "unknown", "")
    assert firstsetup.roles([codex, unknown]) == ("codex", config.TEAM)
    assert firstsetup.roles([codex, Standing("claude", "signed_out", "")]) == (
        "codex",
        dict.fromkeys(config.TEAM, "codex"),
    )
    assert firstsetup.roles([gone, Standing("claude", "missing", "")]) == ("codex", config.TEAM)


def test_without_an_agent_projects_are_still_registered(two, here, person, agents, capsys):
    agents("missing", "missing")
    assert person("", "1") == 1
    output = capsys.readouterr().out
    assert "No agent is ready yet." in output.splitlines() and "Ready" not in output
    assert len(here.get("/projects")["projects"]) == 2


@pytest.mark.parametrize(
    "codex, claude, words",
    [
        ("unknown", "ready", "Ready, if Codex is signed in: 2 agents"),
        ("unknown", "missing", "Ready, if Codex is signed in: 1 agent,"),
        ("unknown", "unknown", "Ready, if Codex and Claude are signed in: 2 agents"),
    ],
)
def test_an_agent_that_could_not_be_checked(here, person, agents, capsys, codex, claude, words):
    agents(codex, claude)
    assert person("") == 0
    output = capsys.readouterr().out
    assert words in output and "  ? Codex    could not check whether it is signed in\n" in output


# Agents that the daemon does not find


def write_service():
    file = Path.home() / "Library" / "LaunchAgents" / f"{launchd.LABEL}.plist"
    file.parent.mkdir(parents=True)
    file.write_bytes(launchd.plist())


def test_a_daemon_that_does_not_find_a_new_agent_is_restarted(two, here, person, agents, capsys):
    here.finds = [{"codex": False, "claude": False}, {"codex": True, "claude": False}]
    agents("missing", "missing")
    assert person("", "1") == 1
    agents("ready", "missing")
    capsys.readouterr()
    assert person("") == 0
    assert here.starts == 2
    output = capsys.readouterr().out
    told = "  Retep's background process does not find Codex yet, so it is started again. Running jobs go on."
    assert output.splitlines().count(told) == 1
    assert "Ready: 1 agent, 2 projects, agents may work in 1.\n" in output
    assert "now runs in the background" not in output


def test_an_agent_that_no_restart_finds_is_not_ready(two, here, person, agents, capsys):
    here.finds = [{"codex": False, "claude": True}]
    settled(here)
    here.start()
    assert person("", "") == 0
    assert here.starts == 2
    assert person.asked[0] == "    Codex is not ready. Let Claude do all the work? [Y/n] "
    assert set(config.load().team.values()) == {"claude"}
    output = capsys.readouterr().out
    assert "  ! Codex    Retep's background service does not find codex. " in output
    assert "Ready: 1 agent, 2 projects" in output


def test_a_login_service_that_finds_no_agent_is_not_restarted(two, here, person, agents, capsys):
    here.finds = [{"codex": False, "claude": False}]
    settled(here)
    write_service()
    assert person("") == 1
    assert here.starts == 1
    output = capsys.readouterr().out
    for name in ("codex", "claude"):
        assert f"Retep's background service does not find {name}. Run: retep daemon install\n" in output
    assert "No agent is ready yet.\nDo what is said above. Then: retep init\n" in output
    assert "Ready" not in output and "Install Codex" not in output
    assert "daemon stop" not in output


def test_a_folder_that_the_service_leaves_out_is_named(two, here, person, agents, capsys, monkeypatch, tmp_path):
    folder = tmp_path / "tools"
    folder.mkdir()
    make_script(folder / "codex", "exit 0")
    folder.chmod(0o775)
    monkeypatch.setenv("PATH", f"{folder}:/usr/local/bin:/usr/bin:/bin")
    here.finds = [{"codex": False, "claude": True}]
    settled(here)
    write_service()
    assert person("", "") == 0
    assert f"does not find codex. It leaves out {folder}, because others can write to it." in capsys.readouterr().out


@pytest.mark.parametrize("typed", ["", "n"])
def test_in_a_new_home_the_service_decides_who_has_work(two, here, person, agents, typed):
    here.finds = [{"codex": False, "claude": True}]
    write_service()
    assert person(*([typed, ""] if typed == "" else [typed])) == 0
    assert config.load().default_agent == "claude"
    assert set(config.load().team.values()) == {"claude"}


def test_a_daemon_that_does_not_say_what_it_finds_is_left_alone(two, here, person, agents, capsys):
    here.finds = [None]
    settled(here)
    assert person("") == 0
    assert here.starts == 1 and "Ready: 2 agents" in capsys.readouterr().out


@pytest.fixture
def two_claudes(tmp_path, monkeypatch):
    """The paths of a Claude Code that the shell finds, and of an older one."""
    made = []
    for folder, version in (("new", "2.1.400"), ("old", "2.0.1")):
        (tmp_path / folder).mkdir()
        made.append(make_script(tmp_path / folder / "claude", f"echo {version}").resolve())
    monkeypatch.setenv("PATH", f"{made[0].parent}:{os.environ['PATH']}")
    return made


def test_a_daemon_that_finds_an_older_claude_is_restarted(two, here, person, agents, capsys, two_claudes):
    new, old = two_claudes
    here.programs = [{"codex": None, "claude": str(old)}, {"codex": None, "claude": str(new)}]
    here.finds = [{"codex": False, "claude": True}]
    settled(here, default_agent="claude", team=dict.fromkeys(config.TEAM, "claude"))
    agents("missing", "ready")
    assert person("") == 0
    assert here.starts == 2
    output = capsys.readouterr().out
    told = f"  Retep's background process finds an older Claude, {old}, so it is started again. Running jobs go on."
    assert output.splitlines().count(told) == 1
    assert "Ready: 1 agent, 2 projects" in output


def test_a_login_service_that_finds_an_older_claude_makes_it_not_ready(two, here, person, agents, capsys, two_claudes):
    old = two_claudes[1]
    here.programs = [{"codex": None, "claude": str(old)}]
    here.finds = [{"codex": False, "claude": True}]
    settled(here, default_agent="claude", team=dict.fromkeys(config.TEAM, "claude"))
    agents("missing", "ready")
    write_service()
    assert person("") == 1
    assert here.starts == 1
    output = capsys.readouterr().out
    assert f"service finds an older claude, {old}, which is too old. Run: retep daemon install\n" in output
    assert "No agent is ready yet.\nDo what is said above." in output


@pytest.mark.parametrize("answer", ["echo 2.1.399", "echo hello", "exit 1", None])
def test_another_claude_alone_changes_nothing(two, here, person, agents, capsys, two_claudes, answer):
    other = two_claudes[1]
    if answer is None:
        other.unlink()
    else:
        make_script(other, answer)
    here.programs = [{"codex": None, "claude": str(other)}]
    settled(here)
    assert person("") == 0
    assert here.starts == 1 and "Ready: 2 agents" in capsys.readouterr().out


def test_an_agent_that_is_not_signed_in_restarts_nothing(two, here, person, agents, monkeypatch):
    here.finds = [{"codex": True, "claude": False}]
    settled(here, team=dict.fromkeys(config.TEAM, "codex"))
    agents("ready", "too_old")
    assert person("") == 0
    assert here.starts == 1


def test_a_home_with_too_long_a_path_is_told_before_any_question(here, person, agents, capsys, monkeypatch):
    def refuse():
        raise launcher.LaunchFailed("Too long. Set RETEP_HOME to a shorter folder.")

    monkeypatch.setattr(launcher, "check_path", refuse)
    assert person() == 3
    assert person.asked == [] and config.load() is None
    assert capsys.readouterr().out == "Too long. Set RETEP_HOME to a shorter folder. Then: retep init\n"


# Folders


def test_the_usual_folders_are_offered_in_order_and_once(monkeypatch):
    assert config.FOLDERS == [
        "projects", "Projects", "code", "Code", "dev", "Developer", "src", "repos", "git",
        "workspace", "GitHub", "Claude/Projects",
    ]  # fmt: skip
    for name in ("Developer", "Code", "Claude/Projects", "Documents", "Desktop"):
        (user() / name).mkdir(parents=True)
    (user() / "src").symlink_to(user() / "Developer")
    (user() / "git").write_text("A file.")
    names = []
    for folder in config.usual_folders():
        names.append(str(folder.relative_to(user())))
    # This Mac's disk opens Code as code too.
    assert names == ["Code", "Developer", "Claude/Projects"]


def test_typed_folders_replace_the_offered(two, here, person, agents, capsys):
    add_repo("My work/shop")
    add_repo("Sam's, old/notes")
    add_repo("more/cards")
    assert person('"~/Sam\'s, old" , ~/My\\ work,~/more', "") == 0
    assert config.load().roots == [user() / "Sam's, old", user() / "My work", user() / "more"]
    assert "Found 3 projects." in capsys.readouterr().out


@pytest.mark.parametrize("typed", ["~/My work", "'~/My work'", '"{home}/My work"', "{home}/My\\ work", "  ~/My work/ "])
def test_a_folder_is_read_as_meant(here, person, agents, typed):
    add_repo("My work/shop")
    person(typed.replace("{home}", str(user())), "")
    assert config.load().roots == [user() / "My work"]


@pytest.mark.parametrize(
    "typed, reason",
    [
        ("~/nowhere", "is not a folder"),
        ("~", "holds your whole home folder"),
        ("~/Library", "holds data of your apps"),
        ("~nobody-here/x", "is not a folder"),
        ("/a\0b", "is not a folder"),
        (",", "folder"),
        ("~/code, ~/code/website", "already looks there"),
        ("~/code, ~/nowhere", "is not a folder"),
        ("~/no\x1b[2Jwhere", "is not a folder"),
        ("~/locked/inside", "cannot be read: Permission denied"),
        ("~/" + "x" * 300, "cannot be read: File name too long"),
    ],
)
def test_a_folder_that_cannot_be_is_refused_in_one_line(two, here, person, agents, capsys, typed, reason):
    (user() / "Library").mkdir()
    (user() / "locked" / "inside").mkdir(parents=True)
    (user() / "locked").chmod(0)
    try:
        assert person(typed, "n") == 0
    finally:
        (user() / "locked").chmod(0o700)
    assert len(person.asked) == 2 and person.asked[1].endswith(FOLDERS_END)
    refusal = capsys.readouterr().out.split(FOLDERS_END)[1].partition("\n")[2].split("\n  May")[0]
    assert reason in refusal and refusal.count("\n") == 0
    assert "\x1b" not in refusal
    assert config.load().roots == []


def test_folders_that_cannot_be_looked_at_end_nothing(here, person, agents, capsys):
    (user() / "Claude" / "Projects").mkdir(parents=True)
    (user() / "projects" / "old").mkdir(parents=True)
    add_repo("code/shop")
    for name in ("Claude", "projects"):
        (user() / name).chmod(0)
    try:
        assert person("", "") == 0
        output = capsys.readouterr().out
        assert "on this Mac:  ~/projects  ~/code\n" in output
        assert "do not let Retep read it" in output and "Found 1 project." in output
        settings = config.load()
        assert settings.roots == [user() / "code"]
        settings.roots.append(user() / "Claude" / "Projects")
        config.save(settings)
        assert person("") == 0
        assert "Retep looks in ~/Claude/Projects  (it cannot be read: Permission denied)" in capsys.readouterr().out
    finally:
        for name in ("Claude", "projects"):
            (user() / name).chmod(0o700)


def test_settings_that_cannot_be_saved_are_one_line(here, person, agents, capsys, monkeypatch):
    def fail(settings):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config, "save", fail)
    assert person("n") == 1
    last = capsys.readouterr().err.splitlines()[-1]
    assert "No space left on device" in last and last.endswith("Then: retep init")


def test_a_typed_repository_is_a_project_itself(here, person, agents, capsys):
    shop = add_repo("work/shop", lock="uv.lock")
    assert person("~/work/shop", "1") == 0
    assert config.load().roots == [] and config.load().extra == [shop]
    assert here.allowed() == {"shop": "uv sync"}
    output = capsys.readouterr().out
    assert "Found 1 project." in output and "agents may work in 1." in output
    here.sent.clear()
    assert person() == 0
    assert here.sent == []
    assert "Ready: 2 agents, 1 project, agents may work in 1.\n" in capsys.readouterr().out


def test_a_typed_repository_that_holds_others_is_a_folder_to_look_in_too(here, person, agents, capsys):
    shop = add_repo("work/shop")
    add_repo("work/shop/plugins/cards")
    assert person("~/work/shop", "") == 0
    assert config.load().roots == config.load().extra == [shop]
    output = capsys.readouterr().out
    assert "  Looking through ~/work/shop...\n" in output and "Found 2 projects." in output
    assert person("") == 0
    assert capsys.readouterr().out.count("Retep looks in ~/work/shop\n") == 1


@pytest.mark.parametrize("what", ["ignored", "worktree"])
def test_a_typed_repository_with_only_its_own_in_it_is_no_folder_to_look_in(here, person, agents, what):
    shop = add_repo("work/shop")
    if what == "ignored":
        (shop / ".gitignore").write_text("vendor\n")
        make_repo(shop / "vendor" / "cards")
    else:
        git(shop, "worktree", "add", "--quiet", "-b", "other", str(shop / "copies" / "other"))
    assert person("~/work/shop", "") == 0
    assert config.load().roots == [] and config.load().extra == [shop]


def test_a_repository_and_a_folder_typed_together(two, here, person, agents, capsys):
    shop = add_repo("work/shop", days=9)
    assert person("~/work/shop, ~/code", "3") == 0
    assert config.load().roots == [user() / "code"] and config.load().extra == [shop]
    assert "Found 3 projects." in capsys.readouterr().out
    assert here.allowed() == {"shop": None}


def test_a_repository_typed_twice_is_one_project(here, person, agents):
    shop = add_repo("work/shop")
    assert person("~/work/shop, ~/work/shop", "") == 0
    assert config.load().extra == [shop]


def test_a_repository_goes_to_a_home_without_folders(here, person, agents):
    shop = add_repo("work/shop")
    settled(here, roots=[], max_jobs=7)
    assert person("~/work/shop", "") == 0
    assert here.sent[0] == ("/projects", {"path": str(shop)})
    assert config.load().extra == [shop] and config.load().max_jobs == 7


def test_a_usual_folder_that_is_a_repository_counts_with_what_is_in_it(two, here, person, agents, capsys):
    make_repo(user() / "code")
    assert person("", "") == 0
    assert config.load().roots == config.load().extra == [user() / "code"]
    assert "Found 3 projects." in capsys.readouterr().out


def test_without_usual_folders_it_asks_for_one(here, person, agents, capsys):
    add_repo("elsewhere/shop")
    assert person("~/elsewhere", "") == 0
    assert "Found 1 project." in capsys.readouterr().out
    assert config.load().roots == [user() / "elsewhere"]


def test_what_is_skipped_is_shown(two, here, person, agents, capsys):
    add_repo("projects/old/hidden")
    assert person("", "") == 0
    assert "~/projects/old" in capsys.readouterr().out
    assert config.load().exclude == [user() / "projects" / "old"]


def test_a_long_first_look_leaves_out_the_next_question(two, here, person, agents, capsys, monkeypatch):
    monkeypatch.setattr(refresher.Refresher, "wait_for_first_look", lambda self: False)
    assert person("") == 0
    output = capsys.readouterr().out
    assert "  Retep goes on looking. See them soon: retep projects\n" in output
    assert "WHERE AGENTS" not in output and "Ready: 2 agents.\n" in output


@pytest.mark.parametrize("has_folder", [False, True])
def test_without_a_repository_it_says_how_to_add_one(here, person, agents, capsys, has_folder):
    folder = user() / "code" / "notes"
    folder.mkdir(parents=True)
    if has_folder:
        (folder / "README.md").write_text("Notes")
    assert person("") == 0
    output = capsys.readouterr().out
    assert "retep projects add <path>" in output and "WHERE AGENTS" not in output
    assert f"Ready: 2 agents, {'1 project' if has_folder else '0 projects'}" in output


# Where agents may work


def test_at_most_ten_and_the_last_changed_first(here, person, agents, capsys):
    for number in range(12):
        add_repo(f"code/p{number:02}", days=20 - number)
    (user() / "code" / "notes").mkdir()
    (user() / "code" / "notes" / "README.md").write_text("Notes")
    assert person("", "1") == 0
    assert here.allowed() == {"p11": None}
    output = capsys.readouterr().out
    assert " 10  p02" in output and "p01" not in output and "notes" not in output
    assert "2 more: retep projects allow <name>" in output
    assert "no setup" in output
    assert "Ready: 2 agents, 13 projects, agents may work in 1.\n" in output


@pytest.mark.parametrize(
    "typed, expected",
    [
        ("1 2", [1, 2]), ("1,2", [1, 2]), ("1-2", [1, 2]), ("2 - 3, 1", [2, 3, 1]), ("1 1", [1]), ("", []),
        ("none", []), ("n", []), ("4", None), ("0", None), ("1-9999999999999", None), ("3-1", None),
        ("x", None), ("1 x", None), ("-1", None), ("²", None), ("9" * 5000, None),
    ],
)  # fmt: skip
def test_numbers(typed, expected):
    assert firstsetup.numbers(typed, 3) == expected


def test_a_number_that_is_not_there_is_asked_again(two, here, person, agents, capsys):
    assert person("", "1 7", "2") == 0
    assert person.asked[1:] == [WHICH, WHICH]
    assert "Choose numbers from 1 to 2" in capsys.readouterr().out
    assert here.allowed() == {"api": "uv sync"}


def test_enter_allows_none(two, here, person, agents, capsys):
    assert person("", "") == 0
    assert here.allowed() == {}
    output = capsys.readouterr().out
    assert "agents may work in none." in output and "retep projects allow <name>" in output


def test_a_long_command_is_whole_below_its_row(here, person, agents, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    add_repo("code/shop", lock="requirements.txt")
    person("", "1")
    command = here.allowed()["shop"]
    lines = capsys.readouterr().out.splitlines()
    row = lines.index(f"      setup: {command}") - 1
    assert lines[row].startswith("   1  shop  ") and "setup" not in lines[row]


def test_a_command_that_cannot_be_shown_is_not_offered(two, here, person, agents, capsys, monkeypatch):
    def propose(folder):
        return "npm ci\nrm -r /" if folder.name == "website" else "uv sync"

    monkeypatch.setattr(setup_commands, "propose", propose)
    assert person("", "1") == 0
    assert here.allowed() == {"api": "uv sync"}
    output = capsys.readouterr().out
    assert "rm -r" not in output and "retep projects allow website" in output


def test_what_was_shown_is_what_is_allowed(two, here, person, agents, capsys):
    """The files change while the person reads."""

    def change(method, path):
        if path == "/projects/allow":
            (user() / "code" / "website" / "package-lock.json").unlink(missing_ok=True)
            (user() / "code" / "website" / "yarn.lock").write_text("")

    here.before = change
    person("", "1")
    assert here.allowed() == {"website": "npm ci"}


def test_a_project_that_moved_meanwhile_is_not_allowed(two, here, person, agents, capsys):
    moved = user() / "code" / "elsewhere" / "website"

    def move(method, path):
        if path == "/projects/allow" and not moved.exists():
            moved.parent.mkdir()
            (user() / "code" / "website").rename(moved)
            refresh.find_projects(here.config, here.stores[0], [])

    here.before = move
    assert person("", "1") == 0
    assert here.allowed() == {}
    output = capsys.readouterr().out
    assert "website is now in" in output and "agents may work in none." in output


def test_a_project_without_a_repository_is_not_one_to_try(two, here, person, agents, capsys):
    (user() / "code" / "notes").mkdir()
    (user() / "code" / "notes" / "README.md").write_text("Notes")
    person("", "")
    here.post("/projects/allow", {"name": "notes", "setup_command": None})
    capsys.readouterr()
    assert person() == 0
    output = capsys.readouterr().out
    assert "agents may work in 1.\n" in output and "Try it" not in output
    here.post("/projects/allow", {"name": "api", "setup_command": None})
    person()
    assert "Try it:  retep run api " in capsys.readouterr().out


def test_a_repository_without_a_commit_is_shown_and_not_offered(two, here, person, agents, capsys):
    make_repo(user() / "code" / "empty", commit=False)
    assert person("", "1 2") == 0
    assert here.allowed() == {"website": "npm ci", "api": "uv sync"}
    output = capsys.readouterr().out
    row = [line for line in output.splitlines() if "~/code/empty" in line]
    assert len(row) == 1 and row[0].startswith("      empty ") and row[0].endswith("no commit yet")
    assert "Try it:  retep run website " in output and "git commit" not in output


def test_with_only_a_repository_without_a_commit_it_says_how_to_make_one(here, person, agents, capsys):
    make_repo(user() / "code" / "my shop", commit=False)
    assert person("") == 0
    output = capsys.readouterr().out
    assert "An agent starts from the last commit, and my shop has none yet." in output
    place = user() / "code" / "my shop"
    assert f"""  cd '{place}' && git add <files> && git commit -m "First commit"\n""" in output
    assert "Try it" not in output and "retep projects allow" not in output.split("Ready")[1]
    here.post("/projects/allow", {"name": "my shop", "setup_command": None})
    assert person() == 0
    output = capsys.readouterr().out
    assert "Try it" not in output and "An agent starts from the last commit" in output


def test_try_it_passes_over_a_project_without_a_commit(two, here, person, agents, capsys):
    make_repo(user() / "code" / "empty", commit=False)
    person("", "2")
    here.post("/projects/allow", {"name": "empty", "setup_command": None})
    capsys.readouterr()
    assert person() == 0
    output = capsys.readouterr().out
    assert "Try it:  retep run api " in output and "retep projects check api " in output


def test_a_setup_whose_program_is_missing_is_marked(two, here, person, agents, capsys, monkeypatch):
    real = shutil.which
    missing = ["npm"]

    def which(name, *args, **kwargs):
        return None if name in missing else real(name, *args, **kwargs) or f"/made/up/{name}"

    monkeypatch.setattr(shutil, "which", which)
    assert person("", "1") == 0
    output = capsys.readouterr().out
    assert "setup: npm ci  (npm is not installed)\n" in output and "setup: uv sync\n" in output
    # It is what was marked that runs, without the mark.
    assert here.allowed() == {"website": "npm ci"}


def test_a_program_that_only_the_shell_finds_is_not_called_missing(two, here, person, agents, capsys, monkeypatch):
    monkeypatch.setattr(setup_commands, "missing_program", lambda command: "sh", raising=False)
    assert person("", "") == 0
    assert "  (Retep's background service does not find sh)\n" in capsys.readouterr().out


def test_a_git_that_does_not_know_the_person_is_told_once(two, here, person, agents, capsys):
    told = "git config --global user.name"
    person("", "1 2")
    assert told not in capsys.readouterr().out
    for name in ("website", "api"):
        git(user() / "code" / name, "config", "--unset", "user.email")
    assert person() == 0
    output = capsys.readouterr().out
    assert output.count(told) == 1 and output.count("git config --global user.email") == 1
    assert "test@example.com" not in output
    (Path.home() / ".gitconfig").write_text("[user]\n\tname = A Person\n\temail = person@example.com\n")
    person()
    output = capsys.readouterr().out
    assert told not in output and "A Person" not in output and "person@" not in output


def test_the_first_screen_names_the_page(here, person, agents, capsys):
    person("")
    lines = capsys.readouterr().out.split("AGENTS")[0]
    assert "https://github.com/smukhyala/Retep/blob/main/docs/what-retep-touches.md" in lines
    assert "Everything it knows" not in lines


# Again, and stopping


def settled(here, **changes):
    made = config.suggested()
    for name, value in changes.items():
        setattr(made, name, value)
    config.save(made)
    return made


def test_again_asks_nothing_that_is_answered(two, here, person, agents, capsys):
    person("", "2")
    before = config.file().read_text()
    capsys.readouterr()
    here.sent.clear()
    assert person() == 0
    assert here.sent == [] and config.file().read_text() == before
    output = capsys.readouterr().out
    assert "~/code" in output and "Ready: 2 agents, 2 projects, agents may work in 1.\n" in output
    assert "retep run api" in output


def test_again_goes_on_where_it_was_stopped(two, here, person, agents, capsys):
    for stop in (KeyboardInterrupt, EOFError):
        assert person(stop) == 130
        assert config.load() is None
    assert person("", KeyboardInterrupt) == 130
    assert config.load().roots == [user() / "code"] and here.allowed() == {}
    assert "Traceback" not in capsys.readouterr().out
    assert person("1") == 0
    assert person.asked == [WHICH]
    assert here.allowed() == {"website": "npm ci"}


def test_stopping_says_how_to_go_on(here, person, agents, capsys):
    agents("ready", "signed_out")
    person(EOFError)
    assert capsys.readouterr().out.endswith("Stopped. What you agreed to is kept. Go on with: retep init\n")


def test_ctrl_c_while_the_agents_are_asked(here, person, monkeypatch):
    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(agentcheck, "check_all", interrupted)
    assert person() == 130


def test_a_home_without_folders_is_asked_for_them(two, here, person, agents):
    settled(here, roots=[], max_jobs=7)
    assert person("", "") == 0
    assert here.sent[0] == ("/folders", {"action": "add", "path": str(user() / "code")})
    assert config.load().roots == [user() / "code"] and config.load().max_jobs == 7


def test_a_folder_that_is_skipped_is_not_sent(two, here, person, agents, capsys):
    settled(here, roots=[], exclude=[user() / "code" / "api"])
    assert person("~/code/api", "~/code", "") == 0
    assert "is skipped" in capsys.readouterr().out
    assert len(here.sent) == 1


def test_work_of_an_agent_that_is_not_ready_can_move(two, here, person, agents, capsys):
    made = settled(here)
    agents("ready", "missing")
    assert person("n", "") == 0
    assert person.asked[0] == "    Claude is not ready. Let Codex do all the work? [Y/n] "
    assert config.load() == made
    assert person("", "") == 0
    assert config.load().team == dict.fromkeys(config.TEAM, "codex")
    assert here.config.team == dict.fromkeys(config.TEAM, "codex")
    made.team = dict.fromkeys(config.TEAM, "codex")
    assert config.load() == made


def test_only_the_roles_of_that_agent_move(two, here, person, agents):
    settled(here, team={**config.TEAM, "tester": "claude"})
    agents("missing", "ready")
    person("", "")
    assert config.load().default_agent == "claude"
    assert set(config.load().team.values()) == {"claude"}


@pytest.mark.parametrize("state, asks", [("ready", True), ("unknown", False), ("signed_out", False)])
def test_work_can_be_shared_once_the_other_is_ready(two, here, person, agents, monkeypatch, state, asks):
    made = settled(here, team=dict.fromkeys(config.TEAM, "codex"))
    agents("ready", state)
    monkeypatch.setattr(agentcheck, "check", lambda name: Standing(name, state, ""))
    if not asks:
        person(*(["n", ""] if state == "signed_out" else [""]))
        assert config.load() == made
        return
    person("n", "")
    assert person.asked[0] == "    Share the work between both? [Y/n] "
    assert config.load() == made
    person("y", "")
    assert config.load().team == config.TEAM and config.load().default_agent == "codex"


def test_no_role_moves_to_an_agent_that_is_not_ready(two, here, person, agents):
    settled(here)
    agents("missing", "missing")
    assert person("") == 1
    assert person.asked == [WHICH]


def test_the_daemon_takes_only_roles_that_exist(here, agents):
    settled(here)
    here.start()
    for body in (
        {"default_agent": "nobody", "team": {}},
        {"default_agent": "codex", "team": {"tester": "nobody"}},
        {"default_agent": "codex", "team": {"cook": "codex"}},
    ):
        with pytest.raises(client.RequestFailed):
            here.post("/roles", body)
    assert config.load().team == config.TEAM


def test_a_daemon_that_does_not_start(two, here, person, agents, capsys, monkeypatch):
    def fail(quietly=False):
        raise launcher.LaunchFailed("The daemon did not start: no\x1b[2J room")

    monkeypatch.setattr(launcher, "ensure_running", fail)
    assert person("") == 3
    output = capsys.readouterr().out
    last = output.splitlines()[-1]
    assert last.startswith("The daemon did not start: no") and last.endswith("Then: retep init")
    assert "\x1b" not in output
    assert config.load().roots == [user() / "code"]


@pytest.mark.parametrize("is_old_window", [False, True])
def test_a_daemon_of_another_version(two, here, person, agents, capsys, monkeypatch, is_old_window):
    def refuse():
        raise launcher.OtherVersion()

    settled(here)
    monkeypatch.setattr(launcher, "check_version", refuse)
    monkeypatch.setattr(launcher, "own_version", lambda: "old" if is_old_window else launcher.code_version())
    assert person() == 3
    last = capsys.readouterr().out.splitlines()[-1]
    assert "Nothing was done" not in last and "doctor" not in last
    if is_old_window:
        assert last.endswith("Leave it with /quit, open retep again, then: retep init")
    else:
        assert last.endswith("another version of Retep. Run: retep daemon restart, then: retep init")


def test_a_daemon_from_before_the_settings_were_deleted_begins_anew(two, here, person, agents):
    here.config = settled(here, roots=[])
    here.start()
    config.file().unlink()

    assert person("", "1") == 0
    assert here.allowed() == {"website": "npm ci"}


# Without a terminal, and from the interface


def test_json_has_the_agents_and_asks_nothing_new(two, here, agents, monkeypatch, capsys):
    agents("ready", "signed_out")
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert commands.dispatch("init", ["--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer == {
        "roots": [str(user() / "code")],
        "exclude": [],
        "written": True,
        "agents": [{"name": "codex", "state": "ready"}, {"name": "claude", "state": "signed_out"}],
    }
    assert here.app is None


def test_without_a_terminal_the_agents_are_left_alone(two, here, monkeypatch, capsys):
    monkeypatch.setattr(firstsetup, "_has_terminal", lambda: False)
    monkeypatch.setattr(agentcheck, "check_all", lambda: pytest.fail("nobody asked for that"))
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert commands.dispatch("init", []) == 0
    assert "Saved. Next: retep status" in capsys.readouterr().out


@pytest.fixture
def opened(monkeypatch):
    """The interface, with what it would show recorded instead."""
    shown = SimpleNamespace(_show_picture=lambda console, lines: None, homes=[])

    def read(now):
        if config.load() is None:
            raise launcher.NotSetUp("Retep is not set up yet. Run: retep init")
        shown.homes.append(now)
        raise RuntimeError("far enough")

    shown._read_stored = read
    shown.show_home = lambda is_opening=False: interface.Interface.show_home(shown, is_opening)
    return shown


@pytest.mark.parametrize("answer", ["n", KeyboardInterrupt, EOFError])
def test_retep_alone_can_be_left_without_a_setup(here, person, opened, monkeypatch, capsys, answer):
    asked = []

    def say(question):
        asked.append(question)
        if answer != "n":
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", say)
    opened.show_home(is_opening=True)
    assert asked == ["Set up Retep now? [Y/n] "]
    assert opened.homes == [] and config.load() is None
    assert "/init" in capsys.readouterr().out
    opened.show_home()
    assert len(asked) == 1


def test_retep_alone_sets_up_and_then_shows_the_overview(two, here, agents, opened, monkeypatch, capsys):
    answers = ["", "", "1"]
    monkeypatch.setattr("builtins.input", lambda question: answers.pop(0))
    opened.show_home(is_opening=True)
    assert answers == [] and len(opened.homes) == 1
    assert here.allowed() == {"website": "npm ci"}
