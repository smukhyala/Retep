"""The interface: its parts, and a whole session in a real pseudo-terminal."""

import fcntl
import io
import os
import pty
import re
import select
import shlex
import stat
import struct
import sys
import termios
import time

import pytest
from job_machine import machine  # noqa: F401  (a fixture)
from machine import RETEP, wait_until
from prompt_toolkit.document import Document
from rich.console import Console

from retep import client, launcher, livestate, repl
from retep.completion import OPTIONS, RetepCompleter
from retep.home import render_home
from retep.interface import Interface, Notices
from retep.livestate import LiveState, news

NOW = 1_800_000_000.0


def job(job_id, state, **changes):
    result = {
        "id": job_id,
        "project_id": "p1",
        "project_name": "engine",
        "prompt": "Fix the parser\nand more",
        "agent": "codex",
        "state": state,
        "created_at": NOW - 600,
        "finished_at": None,
        "report": None,
    }
    result.update(changes)
    return result


@pytest.mark.parametrize(
    "line, words",
    [
        ("/run app Fix Bob's and Al's tests", ["app", "Fix Bob's and Al's tests"]),
        ("/run app don't stop --follow", ["app", "--follow", "don't stop"]),
        ('/run app "Say hi" --profile read', ["app", "--profile", "read", "Say hi"]),
        ('/run app rename "a" to "b"', ["app", 'rename "a" to "b"']),
        ('/run app "a" becomes "b"', ["app", '"a" becomes "b"']),
        ("/run \"My App\" it's old", ["My App", "it's old"]),
        ("/run My\\ App go", ["My App", "go"]),
        (f"/run {shlex.quote("bob's app")} go", ["bob's app", "go"]),
        ("/run --profile read app go", ["--profile", "read", "app", "go"]),
        ("/run app --profile read go", ["app", "--profile", "read", "go"]),
        ("/run --agent=claude app go", ["--agent=claude", "app", "go"]),
        ("/run app go --from 'main' --profile=\"read\"", ["app", "--from", "main", "--profile=read", "go"]),
        ("/run app look around\n--profile read", ["app", "--profile", "read", "look around"]),
        ("/run app look around\t--profile  read \n", ["app", "--profile", "read", "look around"]),
        # In the middle, they belong to the task.
        ("/run app Add a --json flag to it", ["app", "Add a --json flag to it"]),
        ("/run app Document the --follow option", ["app", "Document the --follow option"]),
        ("/run app Remove --agent claude from the docs", ["app", "Remove --agent claude from the docs"]),
        ("/run app Explain what --verbose does -- now", ["app", "Explain what --verbose does -- now"]),
        ('/run app "Explain --follow"', ["app", "Explain --follow"]),
        ('/run app "Explain --profle"', ["app", "Explain --profle"]),
        (
            "/run app Explain 'retep run --agent claude' and why it doesn't",
            ["app", "Explain 'retep run --agent claude' and why it doesn't"],
        ),
        ('/run app "--verbose=1 is bad" --profile read', ["app", "--profile", "read", "--", "--verbose=1 is bad"]),
        ('/run app "Explain --profile read"', ["app", "Explain --profile read"]),
        ("/run app", ["app"]),
        ("/run", []),
        ("uv run retep run app go", ["app", "go"]),
    ],
)
def test_a_task_needs_no_quotation_marks(line, words):
    assert repl.split_line(line)[1:] == words


@pytest.mark.parametrize(
    "line, words",
    [
        ("/resume 7f3a01 it's fine", ["/resume", "7f3a01", "it's fine"]),
        ("/resume 7f3a01 it needs --json too", ["/resume", "7f3a01", "it needs --json too"]),
        ("/resume 7f3a01 --agent claude", ["/resume", "7f3a01", "--agent", "claude"]),
        ("uv run retep jobs 7f3a01", ["jobs", "7f3a01"]),
        ("/projects add '/a b/c'", ["/projects", "add", "/a b/c"]),
        ("/todo complete Sam's plots", ["/todo", "complete", "Sam's", "plots"]),
        ("/todo delete Sam's and Al's plots", ["/todo", "delete", "Sam's", "and", "Al's", "plots"]),
        ("/todo complete students' essays", ["/todo", "complete", "students'", "essays"]),
        ("/status project \"Sam's app\" on", ["/status", "project", "Sam's app", "on"]),
        (f"/github {shlex.quote("Sam's app")}", ["/github", "Sam's app"]),
        ("/projects allow app --setup='npm ci'", ["/projects", "allow", "app", "--setup=npm ci"]),
        ("/folders add /a/My\\ School", ["/folders", "add", "/a/My School"]),
        ("  ", []),
    ],
)
def test_lines_are_split_as_a_person_means_them(line, words):
    assert repl.split_line(line) == words


@pytest.mark.parametrize(
    "line",
    [
        "/run bob's app go",
        "/run app look --profle read",
        # Each of these would otherwise start a job that may edit.
        "/run app look --profile",
        "/run app look --profile read please",
        "/run app look --profile read --verbose",
        "/run app look --profile read --follow=yes",
        "/run app look --profile read --from",
        "/run app look --profile = read",
        "/run app look -profile read",
        "/run app look \u2014profile read",
    ],
)
def test_a_line_that_may_mean_something_else_is_refused(line):
    with pytest.raises(ValueError):
        repl.split_line(line)


def test_long_pasted_text_is_split_at_once():
    begun = time.monotonic()
    for middle in [" " * 100_000, "\n" * 100_000, "word it's " * 10_000]:
        assert repl.split_line("/run app a" + middle + "b")[2] == "a" + middle + "b"
    assert time.monotonic() - begun < 2


def test_a_task_of_several_lines_is_kept_exactly():
    task = "Do this:\n  - one  thing\n  - it's two"
    assert repl.split_line("/run app " + task)[2] == task


def test_the_task_reaches_the_daemon_whole(monkeypatch, capsys):
    from retep import commands

    sent = []

    class Refusing:
        def post(self, path, body=None, timeout=0):
            sent.append(body)
            raise client.RequestFailed("asked")

    monkeypatch.setattr(client, "Client", Refusing)
    for task in ["Add a --json flag", "Use --follow here", "a  b -- c", '"--json"', "'--x y'"]:
        commands.dispatch("run", repl.split_line(f"/run app {task} --profile read")[1:])
        assert (sent[-1]["prompt"], sent[-1]["profile"]) == (task.strip("\"'"), "read")


class Known:
    """What a LiveState would have heard."""

    def jobs(self):
        return [job("7f3a01", "running"), job("81c004", "needs_approval"), job("99dd05", "succeeded"), job("9a0b1c", "cancelled")]

    def projects(self):
        return ["engine", "My App", "bad\x1bname"]


def complete(text):
    found = []
    for completion in RetepCompleter(Known()).get_completions(Document(text), None):
        found.append(completion.text)
    return found


@pytest.mark.parametrize(
    "text, expected",
    [
        ("/sta", ["/status"]),
        ("/ex", ["/exit"]),
        ("/q", ["/quit"]),
        ("/run ", ["engine", "'My App'"]),
        ("/run my", ["'My App'"]),
        ("/run engine fix the ", []),
        ("/run engine fix --pro", ["--profile"]),
        ("/run engine fix --profile r", ["read"]),
        ("/run engine fix --from ", []),
        ("/run engine fix --follow ", []),
        ("/run --profile read engine --p", []),
        ("/logs 7", ["7f3a01"]),
        ("/approve ", ["81c004"]),
        ("/stop ", ["7f3a01", "81c004"]),
        ("/resume 9", ["99dd05"]),
        ("/review 9", ["99dd05", "9a0b1c"]),
        ("/jobs c", ["copies"]),
        ("/jobs e", ["engine"]),
        ("/run engine fix --model ", []),
        ("/projects al", ["allow"]),
        ("/projects allow e", ["engine"]),
        ("/daemon re", ["restart"]),
        ("/guide fo", ["folders"]),
        ("/folders s", ["skip"]),
        ("/connect google ", ["add", "off"]),
        ("/todo auto ", ["mail", "granola", "jobs"]),
        ("/todo auto mail o", ["on", "off"]),
        ("/help fol", ["folders"]),
        ("plain words", []),
    ],
)
def test_completions(text, expected):
    assert complete(text) == expected


def test_folders_are_completed_as_they_can_be_read_back(tmp_path):
    for name in ("My School", "music", ".hidden"):
        (tmp_path / name).mkdir()
    (tmp_path / "my-file").write_text("")
    assert complete(f"/folders add {tmp_path}/m") == [f"{tmp_path}/music", f"'{tmp_path}/My School'"]
    for typed in (f"{tmp_path}/My S", f"'{tmp_path}/My S", f"{tmp_path}/My\\ S"):
        found = complete(f"/folders add {typed}")
        assert repl.split_line(f"/folders add {found[0]}") == ["/folders", "add", f"{tmp_path}/My School"]
    (tmp_path / "My School" / "Fall").mkdir()
    assert complete(f"/folders add '{tmp_path}/My School'/") == [f"'{tmp_path}/My School/Fall'"]
    assert complete(f"/connect school {tmp_path}/mu") == [f"{tmp_path}/music"]
    assert complete(f"projects add {tmp_path}/.h") == [f"{tmp_path}/.hidden"]
    assert complete("/folders add ~") == ["~/"]
    assert complete(f"/folders add {tmp_path}/none/x") == []
    assert complete("/run add /") == []


def test_every_option_offered_is_one_the_command_knows(monkeypatch, capsys):
    """The completer has its own table, which must not promise what a command refuses."""
    from retep import commands

    class Refusing:
        def get(self, path):
            raise client.RequestFailed("asked")

        def post(self, path, body=None, timeout=0):
            raise client.RequestFailed("asked")

    monkeypatch.setattr(client, "Client", Refusing)
    words = {"status": [], "ask": ["what?"], "assignments": [], "calendar": [], "mail": [], "run": ["app", "go"], "logs": ["7f"], "resume": ["7f"], "projects": ["allow", "app"], "agents": ["stop", "7f"], "connect": ["google", "me@example.com"]}
    words |= {"review": ["7f"], "handoff": ["app"], "remember": ["note"], "skydive": ["task"], "sessions": ["find", "x"]}
    assert set(words) == set(OPTIONS)
    for command, options in OPTIONS.items():
        for option, values in options.items():
            given = [*words[command], option]
            if values != []:
                given.append((values or ["x"])[0])
            if command == "sessions":
                # It reads files itself, and this machine has no conversations.
                assert commands.dispatch(command, given) == 0, given
                capsys.readouterr()
                continue
            assert commands.dispatch(command, given) == 1, given
            # Signing in to Google looks for a terminal before it asks.
            assert capsys.readouterr().err.strip() in ("asked", "This needs a terminal, and a browser on this Mac.")


def test_news_tells_only_what_ended_since():
    before = [job("a1", "running"), job("b2", "queued"), job("c3", "succeeded", finished_at=NOW - 50)]
    after = [
        job("d4", "failed", finished_at=NOW, created_at=NOW),
        job("a1", "succeeded", finished_at=NOW),
        job("b2", "needs_approval"),
        job("c3", "succeeded", finished_at=NOW - 50),
        job("e5", "succeeded", finished_at=NOW - 9000, created_at=NOW - 9999),
    ]
    assert news(before, after) == [
        "Job b2 needs you · engine · Fix the parser   /approve b2",
        "Job a1 succeeded · engine · Fix the parser   /review a1",
        "Job d4 failed · engine · Fix the parser   /jobs d4",
    ]
    assert news(after, after) == []
    # The same job again, after a resume that was over between two looks.
    assert len(news([job("a1", "succeeded", finished_at=1.0)], [job("a1", "succeeded", finished_at=2.0)])) == 1
    assert news([job("a1", "running")], [job("a1", "cancelled", finished_at=2.0)]) == []


def test_live_state_follows_a_daemon_that_goes_and_comes_back(monkeypatch):
    answers = {
        "/jobs": {"jobs": [job("a1", "running")]},
        "/projects": {"projects": [{"name": "engine", "missing": False}, {"name": "old", "missing": True}]},
    }
    up = [True]

    class Daemon:
        def get(self, path):
            return answers[path]

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(launcher, "is_running", lambda: up[0])
    lines = []
    changes = []
    state = LiveState(lines.append, lambda: changes.append(True))
    state.look(with_projects=True)
    assert state.running() and state.projects() == ["engine"]
    state.look(with_projects=False)
    assert len(changes) == 1
    up[0] = False
    state.look(with_projects=True)
    assert not state.running() and len(state.jobs()) == 1
    answers["/jobs"] = {"jobs": [job("a1", "succeeded", finished_at=NOW)]}
    up[0] = True
    state.look(with_projects=False)
    assert len(lines) == 1 and "a1 succeeded" in lines[0]
    assert len(changes) == 3


def test_notices_wait_while_a_command_prints(capsys):
    notices = Notices()
    notices.add("first")
    assert capsys.readouterr().out == ""
    notices.open()
    assert "first" in capsys.readouterr().out
    notices.add("second")
    assert "second" in capsys.readouterr().out
    notices.close()
    notices.add("third")
    assert capsys.readouterr().out == ""


def test_home_shows_jobs_and_projects_briefly():
    nasty = "[red]x\x1b[2J"
    active = []
    for number in range(8):
        active.append({"name": f"app{number}", "last_active": NOW - 60, "facts": []})
    active[0]["name"] = nasty
    view = {
        "refreshed_at": NOW - 120,
        "refreshing": False,
        "active": active,
        "quiet": ["a", "b"],
        "missing": [],
        "errors": [],
        "running": [{"anything": "is left to status"}],
        "project_names": {"p1": "engine"},
        "jobs": [job("7f3a01", "interrupted"), job("81c004", "running")],
        "job_attempts": {"81c004": {"agent": "claude", "started_at": NOW - 360}},
    }
    jobs = [
        job("99dd05", "succeeded", finished_at=NOW - 7200, prompt=nasty),
        job("99dd06", "succeeded", finished_at=NOW - 2 * 86400),
        job("99dd07", "cancelled", finished_at=NOW - 60),
    ]
    output = io.StringIO()
    Console(file=output, width=100, color_system=None).print(render_home(view, jobs, NOW))
    text = output.getvalue()
    assert text.index("NEEDS YOU") < text.index("RUNNING") < text.index("FINISHED") < text.index("ACTIVE")
    assert "claude · 6 min · Fix the parser" in text
    assert "job 99dd05" in text and "99dd06" not in text and "99dd07" not in text
    assert "app5" in text and "app6" not in text
    assert "2 more active, 2 quiet: /status" in text
    assert "\x1b" not in text and "DUE" not in text

    todos = []
    for number in range(7):
        todos.append({"id": number, "title": f"Thing {number}", "due": NOW + 60, "source": "you", "job_id": None, "is_new": 0})
    todos[1].update(source="canvas", title="Old essay", due=NOW - 20 * 86400)
    view["todos"] = todos + [todos[0] | {"id": 8, "title": "Thing 8"}]
    view["to_review"] = [jobs[0]]
    output = io.StringIO()
    Console(file=output, width=100, color_system=None).print(render_home(view, jobs, NOW))
    text = output.getvalue()
    assert text.index("NEEDS YOU") < text.index("READY TO REVIEW") < text.index("DUE THIS WEEK") < text.index("ACTIVE")
    assert "Thing 0" in text and "Old essay" not in text and "and 1 more: retep todo" in text
    assert text.count("job 99dd05") == 1 and "FINISHED" not in text


@pytest.mark.parametrize(
    "running, states, expected",
    [
        (False, ["running"], " ○ not running"),
        (True, ["succeeded"], " ● no jobs running"),
        (True, ["running", "queued", "failed"], " ● 1 job running · 1 queued"),
        (True, ["running", "running", "interrupted"], " ● 2 jobs running · 1 needs you"),
        (True, ["needs_approval", "interrupted"], " ● no jobs running · 2 need you"),
    ],
)
def test_the_bar_counts_jobs(running, states, expected):
    interface = Interface()
    jobs = []
    for number, state in enumerate(states):
        jobs.append(job(str(number), state))
    interface.state._running = running
    interface.state._jobs = jobs
    text = ""
    for style, part in interface._toolbar():
        text += part
    assert text == expected


class Terminal:
    """A person at `retep` in a terminal of 100 columns."""

    def __init__(self, machine):
        environment = dict(machine.environment)
        del environment["COLUMNS"]
        environment["TERM"] = "xterm-256color"
        self.pid, self.keyboard = pty.fork()
        if self.pid == 0:
            os.chdir(machine.base)
            os.execve(str(RETEP), [str(RETEP)], environment)
        fcntl.ioctl(self.keyboard, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        self.text = ""

    def type(self, text):
        os.write(self.keyboard, text.encode())

    def wait_for(self, wanted):
        """Wait for a text, and forget everything up to its end."""
        end = time.monotonic() + 20
        while wanted not in self.text:
            assert time.monotonic() < end, f"no {wanted!r} in {self.text!r}"
            if select.select([self.keyboard], [], [], 0.2)[0]:
                try:
                    data = os.read(self.keyboard, 65536).decode(errors="replace")
                except OSError:
                    data = ""
                if "\x1b[6n" in data:
                    # It asks where the cursor is, as a terminal knows.
                    os.write(self.keyboard, b"\x1b[20;1R")
                self.text += re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", data)
        self.text = self.text.split(wanted, 1)[1]

    def exit_code(self):
        # macOS lets a program end only once its terminal has read all it wrote.
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if select.select([self.keyboard], [], [], 0.2)[0]:
                try:
                    if not os.read(self.keyboard, 65536):
                        break
                except OSError:
                    break
        return os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])


def test_a_session_in_a_terminal(machine):
    terminal = Terminal(machine)
    try:
        terminal.wait_for("▀")
        terminal.wait_for("ACTIVE PROJECTS")
        terminal.wait_for("retep> ")
        terminal.type("/run engine Write apples, it's quick\r")
        terminal.wait_for("is queued.")
        terminal.wait_for("retep> ")
        wait_until(lambda: len(machine.launches()) == 1)
        # Long enough for the interface to have seen it running.
        time.sleep(livestate.JOBS_SECONDS + 1)
        machine.let_agents_finish()
        # Told by itself, above the prompt.
        terminal.wait_for("succeeded · engine · Write apples, it's quick")
        terminal.type("jobs\r")
        terminal.wait_for("Write apples, it's quick")
        terminal.type("/daemon --json run\r")
        terminal.wait_for("In the interface: /daemon start.")
        terminal.type("/connect canvas\r")
        terminal.wait_for("then Enter: ")
        terminal.type("   \r")
        terminal.wait_for("Nothing was changed.")
        terminal.type("/projects allow engine\r")
        terminal.wait_for("[y/N]")
        terminal.type("n\r")
        terminal.wait_for("Nothing was changed.")
        terminal.type("\x04")
        assert terminal.exit_code() == 0
    finally:
        os.close(terminal.keyboard)
    # Leaving ends nothing.
    assert machine.daemon.poll() is None
    history = machine.retep_home / "history"
    assert "Write apples" in history.read_text()
    assert stat.S_IMODE(history.stat().st_mode) == 0o600


def test_plain_input_is_read_without_the_interface(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("/help\n"))
    assert repl.run_prompt() == 0
    output = capsys.readouterr().out
    assert "/doctor" in output and "\x1b" not in output
