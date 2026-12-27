"""The overview: read from the database alone, and short enough for the window."""

import os
import re
import signal
import time
from datetime import date

import pytest
from conftest import make_project
from job_machine import machine  # noqa: F401  (a fixture)
from rich.console import Console
from test_interface import Terminal

from retep import banner, client, config, docommand, home, launcher, paths, portrait, schema, todo
from retep.config import Config
from retep.interface import Interface
from retep.models import Fact, JobRequest
from retep.todostore import TodoStore

NOW = 1_780_000_000.0
DAY = 86400
PAGE = "https://canvas.example/courses/1/assignments/"


def end(days):
    return todo.end_of(date.fromtimestamp(NOW + days * DAY))


def fact(kind, number, value):
    return Fact(f"{kind}:machine:{number}", None, kind.split(".")[0], kind, value, "x", NOW)


def work(number, name, days):
    return {
        "name": name, "course": "MATH 1", "due_at": end(days), "missing": False, "elsewhere": False,
        "url": PAGE + str(number),
    }


def event(title, hours):
    start = NOW + hours * 3600
    return {"account": "a", "ref": title, "title": title, "start": start, "end": start + 3600, "all_day": False, "place": ""}


@pytest.fixture
def todos(retep_home):
    config.save(Config(roots=[], exclude=[]))
    opened = TodoStore(paths.db_path())
    yield opened
    opened.close()


def show(stored, limit=home.MAX_LISTED, width=80):
    console = Console(width=width, color_system=None, record=True)
    console.print(home.render_home(stored, NOW, limit))
    return console.export_text()


def test_it_shows_what_comes_first_and_then_the_rest_of_the_list(store, jobs, todos, tmp_path):
    todos.add("Plan the trip", "Personal", NOW)
    todos.add("Send the slides", "Projects", NOW, end(0))
    todos.add("Problem set (MATH 1)", "School", NOW, end(0), "canvas", PAGE + "1")
    todos.add("Essay (MATH 1)", "School", NOW, end(5), "canvas", PAGE + "2")
    todos.add("[red]Call\x1b[2J", "Personal", NOW, None, "mail", "mail:1")
    todos.add("Long gone (MATH 1)", "School", NOW, end(-30), "canvas", PAGE + "3")
    store.replace_facts("canvas", None, [fact("canvas.assignment", 0, work(1, "Problem set", 0)), fact("canvas.assignment", 1, work(2, "Essay", 5))], None)
    store.replace_facts("google", None, [fact("google.event", 0, event("Seminar", 5)), fact("google.event", 1, event("Dinner", 9))], None)
    jobs.submit(JobRequest("app", "Fix it"), make_project(tmp_path / "app"), "codex", NOW)

    stored = home.read(NOW)
    text = show(stored)
    first, rest = text.split("ALSO TO DO")
    assert re.search(r"1\. +Finish Problem set for MATH 1, due within a day", first)
    assert re.search(r"2\. +Send the slides \(today\) · to-do 2", first)
    assert "/todo complete <its to-do number>" in rest
    # Each thing stands there once, with the number that `todo` knows.
    assert "Problem set" not in rest and "slides" not in rest
    assert re.search(r"4 .*Essay \(MATH 1\) *\n +5 +\[red\]Call\S* +· new *\n +1 +Plan the trip", rest)
    assert "Long gone" not in text and "\x1b" not in text
    assert "Next: " in text and "Seminar" in text and "Dinner" not in text
    assert "1 job waits to start: /status" in text

    short = show(stored, 1)
    assert "and 2 more: /todo all" in short and "Plan the trip" not in short


def test_jobs_are_counted_by_what_they_need(store, jobs, todos, tmp_path):
    for number in range(4):
        todos.add(f"Late {number}", "School", NOW, end(-1))
    states = ("needs_approval", "interrupted", "running", "queued", "failed", "succeeded")
    for number, state in enumerate(states):
        made, _ = jobs.submit(JobRequest("app", f"Task {number}"), make_project(tmp_path / "app"), "codex", NOW)
        ended = None if state in ("running", "queued") else NOW - 60
        if state != "queued":
            jobs.move(made.id, ["queued"], state, finished_at=ended)
    text = " ".join(show(home.read(NOW)).split())
    assert "2 jobs need you · 1 job at work · 1 job waits to start · 2 other jobs ended: /status" in text


def test_an_empty_list_says_how_to_add(todos):
    text = show(home.read(NOW))
    assert "Nothing presses" in text and "/work" in text and "/do 1" not in text and "/status" not in text


def test_without_settings_or_a_database_it_says_so(retep_home):
    with pytest.raises(launcher.NotSetUp):
        home.read(NOW)
    config.save(Config(roots=[], exclude=[]))
    with pytest.raises(RuntimeError):
        home.read(NOW)
    assert not (retep_home / "retep.db").exists()


@pytest.fixture
def window(monkeypatch, todos):
    """Shows the overview in a window of a size, and returns the lines. No daemon is asked."""

    def no_daemon():
        raise AssertionError("the overview must not ask the daemon")

    monkeypatch.setattr(client, "Client", no_daemon)
    monkeypatch.setattr(Interface, "_wake", lambda self: None)
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("COLORTERM", "truecolor")

    def shown(capsys, columns, lines):
        monkeypatch.setenv("COLUMNS", str(columns))
        monkeypatch.setenv("LINES", str(lines))
        capsys.readouterr()
        interface = Interface()
        interface.show_home()
        output = capsys.readouterr()
        assert output.err == ""
        return output.out.splitlines()

    return shown


def test_it_fits_a_normal_window_with_the_turtle(window, todos, capsys):
    for number in range(20):
        todos.add(f"Thing {number}", "Personal", NOW, end(number))
    lines = window(capsys, 80, 24)
    assert "▀" in "".join(lines[: 1 + len(portrait.TURTLE) // 2])
    assert len(lines) + 3 <= 24, "\n".join(lines)
    text = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(lines))
    assert "Thing 5" in text and "Thing 6" not in text
    # `do` goes by this list.
    assert docommand.load(1, NOW)["about"]["title"] == "Thing 0"
    tall = "\n".join(window(capsys, 80, 50))
    assert "Thing 10" in tall and "Thing 11" not in tall


def test_an_own_picture_leaves_room_for_the_list(window, todos, capsys, monkeypatch):
    for number in range(20):
        todos.add(f"Thing {number}", "Personal", NOW, end(number))
    pixels = []
    for _ in range(120):
        pixels.append([(10, 90, 10)] * 120)
    monkeypatch.setattr(banner, "read", lambda file: pixels)
    for height in (46, 60):
        lines = window(capsys, 160, height)
        assert height - 4 <= len(lines) + 3 <= height


def test_a_database_that_is_not_there_yet_is_the_daemons_to_make(retep_home, monkeypatch, capsys):
    config.save(Config(roots=[], exclude=[]))

    class Daemon:
        def get(self, path):
            return {"ok": True}

    monkeypatch.setattr(launcher, "ensure_running", lambda: schema.connect(paths.db_path()).close())
    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(Interface, "_wake", lambda self: None)
    Interface().show_home()
    assert "no facts yet" in capsys.readouterr().out


def test_what_is_wrong_with_the_daemon_is_told_above_the_prompt(todos, monkeypatch):
    running = [True]

    class Daemon:
        def get(self, path):
            return {"code": "older"}

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(launcher, "is_running", lambda: running[0])
    monkeypatch.setattr(launcher, "ensure_running", lambda quietly: None)
    interface = Interface()
    interface._wake()
    monkeypatch.setattr(launcher, "code_version", lambda: "older")
    interface._wake()
    running[0] = False
    interface._wake()

    def fail(quietly):
        raise launcher.LaunchFailed("It broke.")

    monkeypatch.setattr(launcher, "ensure_running", fail)
    interface._wake()
    waiting = interface.notices._waiting
    assert len(waiting) == 3
    assert "/daemon restart" in waiting[0] and "/home" in waiting[1] and waiting[2].startswith("It broke.")


def test_a_daemon_that_does_not_answer_holds_nothing_up(machine):
    os.kill(machine.daemon.pid, signal.SIGSTOP)
    begun = time.monotonic()
    terminal = Terminal(machine)
    try:
        terminal.wait_for("1 active project: /status")
        terminal.wait_for("retep> ")
        # Any answer of the daemon would take GET_TIMEOUT to be missed.
        assert time.monotonic() - begun < client.GET_TIMEOUT - 2
        os.kill(machine.daemon.pid, signal.SIGCONT)
        terminal.type("\x04")
        assert terminal.exit_code() == 0
    finally:
        os.kill(machine.daemon.pid, signal.SIGCONT)
        os.close(terminal.keyboard)
