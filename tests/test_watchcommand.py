"""Tests for `watch`: what it asks, prints and shows, with a stand-in for the daemon."""

import io
import json
import re
import threading

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from watch_snapshots import agent, snapshot, team

from retep import client, commands, usage, watchcommand, watchview

WATCH = "/jobs/7f3a01/watch"
RECAP = "It saves every picture now."


def listed(job_id, state):
    return {"id": job_id, "state": state}


def ended(state="done", **fields):
    values = {
        "state": state,
        "headline": "gardens · finished in 13 minutes",
        "recap_parts": [{"text": RECAP, "by": "codex"}],
        "next": {"words": "Look at the changes", "command": "review 7f3a01"},
    }
    values.update(fields)
    return snapshot([agent(1, state, label="Fixed the export", new_tokens=64_000)], **values)


class Daemon:
    """Answers GET requests, and has no other kind. The last of several answers is repeated."""

    def __init__(self):
        self.asked = []
        self.answers = {WATCH: [team()]}

    def get(self, path, timeout=10):
        self.asked.append(path)
        answers = self.answers[path]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if issubclass(type(answer), BaseException):
            raise answer
        return answer


class Reader(usage.PlanReader):
    """Stands in for a vendor's program."""

    def __init__(self, name, used=None, wait=None):
        self.agent = name
        self.used = used
        self.wait = wait
        self.count = 0

    def read(self):
        self.count += 1
        if self.wait is not None:
            self.wait.wait(30)
        if self.used is None:
            raise usage.UsageProblem("It is not installed.")
        return usage.Plan(self.agent, windows=[usage.Window("Week", self.used, None, 604800)])


@pytest.fixture
def daemon(monkeypatch):
    stand_in = Daemon()
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    monkeypatch.setattr(watchcommand, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(usage, "READERS", [])
    monkeypatch.setenv("COLUMNS", "80")
    return stand_in


@pytest.fixture
def screen(daemon, monkeypatch):
    """A terminal of 80 columns and 24 lines: .send_text types, and .shown has what was written."""
    monkeypatch.setattr(watchcommand, "_has_screen", lambda: True)
    shown = io.StringIO()
    output = Vt100_Output(shown, lambda: Size(rows=24, columns=80), term="xterm-256color")
    with create_pipe_input() as keyboard:
        with create_app_session(input=keyboard, output=output):
            keyboard.shown = shown
            yield keyboard


def live(shown=None):
    return watchcommand.LiveView(client.Client(), shown or team())


def plain(view, columns=80, rows=24):
    return re.sub(r"\x1b\[[0-9;]*m", "", view.text(columns, rows))


def test_newest_prefers_a_running_job():
    jobs = [listed("c", "queued"), listed("b", "running"), listed("a", "running")]
    assert watchcommand.newest(jobs)["id"] == "b"
    assert watchcommand.newest([listed("d", "failed"), listed("c", "succeeded")])["id"] == "d"
    assert watchcommand.newest([]) is None


def test_without_a_terminal_it_prints_once(daemon, capsys):
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert "\x1b" not in output
    assert output.startswith("gardens · running for 12 minutes\n")
    assert "Worker 1 is fixing the export" in output and "q leave" not in output
    assert daemon.asked == [WATCH]


def test_both_ends_must_be_a_terminal(monkeypatch):
    class Stream(io.StringIO):
        def __init__(self, is_terminal):
            super().__init__()
            self.is_terminal = is_terminal

        def isatty(self):
            return self.is_terminal

    for keys, window in [(True, True), (True, False), (False, True)]:
        monkeypatch.setattr("sys.stdin", Stream(keys))
        monkeypatch.setattr("sys.stdout", Stream(window))
        assert watchcommand._has_screen() is (keys and window)


def test_json_prints_the_snapshot(screen, capsys):
    assert watchcommand.run_watch(["7f3a01"], True) == 0
    assert json.loads(capsys.readouterr().out) == team()
    assert screen.shown.getvalue() == ""


def test_without_an_id_it_takes_the_newest(daemon, capsys):
    daemon.answers["/jobs"] = [{"jobs": [listed("aa", "failed"), listed("7f3a01", "running")]}]
    assert watchcommand.run_watch([], False) == 0
    assert daemon.asked == ["/jobs", WATCH]


def test_without_jobs_it_says_how_to_start_one(daemon, capsys):
    daemon.answers["/jobs"] = [{"jobs": []}]
    assert watchcommand.run_watch([], False) == 0
    assert capsys.readouterr().out == "No jobs yet. Start one with: retep run <project> <task>\n"
    assert watchcommand.run_watch([], True) == 0
    assert json.loads(capsys.readouterr().out) == {"id": None}


def test_wrong_arguments_and_ids(daemon):
    for args in (["a", "b"], ["--follow"]):
        with pytest.raises(commands.UsageError):
            watchcommand.run_watch(args, False)
    with pytest.raises(client.RequestFailed, match="There is no job ../x"):
        watchcommand.run_watch(["../x"], False)
    daemon.answers["/jobs/ff/watch"] = [client.RequestFailed("There is no job ff.")]
    with pytest.raises(client.RequestFailed, match="There is no job ff"):
        watchcommand.run_watch(["ff"], False)


@pytest.mark.parametrize("state", ["done", "failed", "needs_you"])
def test_an_ended_job_is_printed_without_a_live_screen(state, daemon, screen, capsys):
    daemon.answers[WATCH] = [ended(state)]
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert output.count(RECAP) == 1
    assert output.endswith("\nLook at the changes: retep review 7f3a01\n")
    assert screen.shown.getvalue() == ""


def test_a_queued_job_is_watched(daemon, screen, capsys):
    daemon.answers[WATCH] = [snapshot([agent(1, "waiting")], state="waiting")]
    screen.send_text("q")
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    assert "q leave" in screen.shown.getvalue()


def test_a_long_command_is_printed_unwrapped(daemon, monkeypatch, capsys):
    command = "resume 7f3a01 " + "x" * 100
    daemon.answers[WATCH] = [ended(next={"words": "Go on", "command": command})]
    monkeypatch.setenv("COLUMNS", "40")
    watchcommand.run_watch(["7f3a01"], False)
    assert f"\n  retep {command}\n" in capsys.readouterr().out


RIGHT, LEFT, UP, DOWN = "\x1b[C", "\x1b[D", "\x1b[A", "\x1b[B"


@pytest.mark.parametrize(
    "keys, name, opened",
    [
        (RIGHT, "● Orchestrator", False),
        (RIGHT + DOWN, "◐ Worker 1", False),
        (LEFT, "○ Reviewer", False),
        (LEFT + UP, "○ Tester", False),
        (RIGHT + LEFT, "● Orchestrator", False),
        (LEFT + RIGHT, "○ Reviewer", False),
        ("\r", "◐ Worker 1", True),
        ("\r\r", "◐ Worker 1", False),
        (RIGHT * 3 + "\r", "● Worker 2", True),
        (RIGHT + "\r" + RIGHT, "◐ Worker 1", True),
    ],
)
def test_keys(keys, name, opened, daemon, screen, capsys):
    screen.send_text(keys + "q")
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert f"[{name}]" in output
    assert ("  Tokens: " in output) is opened


def test_enter_opens_the_only_agent_where_none_is_shown():
    view = live(snapshot([agent(1, "waiting")]))
    view.toggle(80)
    assert (view.chosen, view.opened) == ("a1", True)
    view = live(snapshot([agent(1, "done"), agent(2, "done")]))
    view.toggle(80)
    assert (view.chosen, view.opened) == ("a2", True)
    nobody = live(snapshot([]))
    nobody.toggle(80)
    nobody.move(1, 80)
    assert nobody.chosen is None


@pytest.mark.parametrize("key", ["q", "\x03", "\x1b"])
def test_leaving_keeps_the_last_view_and_the_job(key, daemon, screen, capsys):
    screen.send_text(key)
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert output.count("gardens · running for 12 minutes") == 1
    assert "q leave" not in output
    assert output.endswith("\nThe job goes on. Back to it: retep watch 7f3a01\n")
    # The stand-in has no way to send anything but GET requests.
    assert set(daemon.asked) == {WATCH}


def test_it_stops_by_itself_when_the_job_ends(daemon, screen, capsys):
    daemon.answers[WATCH] = [team(), team(), ended()]
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert output.startswith("gardens · finished in 13 minutes\n")
    assert output.count(RECAP) == 1
    assert output.endswith("\nLook at the changes: retep review 7f3a01\n")


def test_it_goes_on_after_the_daemon_restarts(daemon, screen, capsys):
    gone = client.DaemonUnavailable("gone")
    daemon.answers[WATCH] = [team(), gone, client.NoAnswer("busy"), ended()]
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    assert capsys.readouterr().out.startswith("gardens · finished in 13 minutes\n")


def test_a_silent_daemon_is_noted_below_the_last_view(daemon):
    view = live()
    before = plain(view)
    daemon.answers[WATCH] = [client.DaemonUnavailable("gone"), client.DaemonUnavailable("gone"), team()]
    assert view.look() is True
    noted = plain(view)
    assert watchcommand.SILENT in noted and "Worker 1 is fixing" in noted
    # Nothing is drawn again where nothing changed.
    assert view.look() is False
    assert view.look() is True
    assert plain(view) == before
    assert view.look() is False


def test_a_job_that_is_gone_ends_the_view_with_an_error(daemon, screen, capsys):
    daemon.answers[WATCH] = [team(), client.RequestFailed("There is no job 7f3a01.")]
    with pytest.raises(client.RequestFailed, match="There is no job 7f3a01"):
        watchcommand.run_watch(["7f3a01"], False)
    assert "Worker 1 is fixing the export" in capsys.readouterr().out


def test_plans_come_later_and_may_fail(daemon, monkeypatch):
    go_on = threading.Event()
    readers = [Reader("codex", 2.0, go_on), Reader("claude")]
    monkeypatch.setattr(usage, "READERS", readers)
    view = live()
    view.read_plans()
    assert "whole account" not in plain(view)
    go_on.set()
    for thread in view.readings.values():
        thread.join(30)
    assert "Left for your whole account: Codex 98%" in plain(view)
    assert "Claude 9" not in plain(view)


def test_plans_are_read_again_at_the_end(daemon, screen, monkeypatch, capsys):
    reader = Reader("codex", 2.0)
    monkeypatch.setattr(usage, "READERS", [reader])
    read = reader.read

    def growing():
        plan = read()
        reader.used += 10
        return plan

    reader.read = growing
    monkeypatch.setattr(watchcommand, "PLAN_SECONDS", 30)
    views = []
    make = watchcommand.LiveView

    def made(*args):
        views.append(make(*args))
        return views[0]

    monkeypatch.setattr(watchcommand, "LiveView", made)

    def once_the_plan_is_known(path, timeout=10):
        # So that the number at the end can only come from the second reading.
        return ended() if views and views[0].plans() else team()

    daemon.get = once_the_plan_is_known
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    assert reader.count == 2
    assert "Left for your whole account: Codex 88%" in capsys.readouterr().out


@pytest.mark.parametrize("answers", [[team()], [team(), ended()]])
def test_a_plan_that_does_not_come_holds_nothing_up(answers, daemon, screen, monkeypatch, capsys):
    never = threading.Event()
    monkeypatch.setattr(usage, "READERS", [Reader("codex", 2.0, never)])
    monkeypatch.setattr(watchcommand, "PLAN_SECONDS", 0.05)
    daemon.answers[WATCH] = answers
    if len(answers) == 1:
        screen.send_text("q")
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    assert "whole account" not in capsys.readouterr().out
    never.set()


@pytest.mark.parametrize("columns", [40, 60, 80, 120])
@pytest.mark.parametrize("rows", [12, 24])
def test_the_screen_never_gets_higher_or_wider_than_the_window(columns, rows):
    shown = team(workers=4)
    for member in shown["agents"]:
        member.update(about="Words. " * 200, summary="More words. " * 200)
    view = live(shown)
    view.move(1, columns)
    view.toggle(columns)
    text = plain(view, columns, rows)
    lines = text.split("\n")
    assert len(lines) <= rows
    for line in lines:
        assert len(line) <= columns
    assert lines[-1] == watchcommand.KEYS
    if rows == 24:
        assert "Used so far: " in text and "Reviewer" in text and "\n… more" in text


def test_another_width_is_laid_out_anew():
    view = live()
    assert "╭──▶" in plain(view, 80)
    assert "├─◐ Worker 1" in plain(view, 60)


def test_an_agents_words_reach_the_terminal_as_text_only():
    bad = "\x1b]0;title\x07\x1b[2J\x9b31m\x01hidden\x02 <b>bold</b> {x} [red]red[/red]"
    shown = team(headline=bad, recap_parts=[{"text": bad, "by": "codex"}, {"text": bad, "by": None}])
    shown["agents"][1].update(
        name=bad, label=bad, about=bad, summary=bad, decisions=[{"what": bad, "why": bad}],
    )
    view = live(shown)
    view.move(1, 80)
    view.move(1, 80)
    view.toggle(80)
    fragments = to_formatted_text(ANSI(view.text(120, 60)))
    text = ""
    for style, part, *_ in fragments:
        assert "ZeroWidthEscape" not in style
        text += part
    for character in ("\x1b", "\x07", "\x9b", "\x01", "\x02"):
        assert character not in text
    assert "hidden <b>bold</b> {x} [red]red[/red]" in text


DETAILS = {
    "about": RECAP, "summary": "Awaited flush(). Untested on Windows.",
    "decisions": [{"what": "Wait for the last picture", "why": "It got lost before."}],
}


@pytest.mark.parametrize("is_live", [False, True])
def test_an_ended_job_is_printed_with_its_details(is_live, daemon, screen, capsys):
    whole = ended()
    whole["agents"][0].update(DETAILS)
    daemon.answers[WATCH] = [team(), whole] if is_live else [whole]
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert "Wait for the last picture. It got lost before." in output
    assert "Untested on Windows." in output
    assert output.count(RECAP) == 1
    assert "The whole report" not in output


def test_an_ended_team_says_where_its_whole_report_is(daemon, capsys):
    daemon.answers[WATCH] = [team(state="done")]
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert output.endswith("\nThe whole report: retep jobs 7f3a01\n")
    assert "Tokens: " not in output
    daemon.answers[WATCH] = [team()]
    watchcommand.run_watch(["7f3a01"], False)
    assert "The whole report" not in capsys.readouterr().out


@pytest.mark.parametrize("late", [ended(), client.RequestFailed("There is no job 7f3a01.")])
def test_an_answer_that_comes_after_leaving_changes_nothing(late, daemon, screen, monkeypatch, capsys):
    asked = threading.Event()
    go_on = threading.Event()
    follower = []

    def get(path, timeout=10):
        if not follower:
            follower.append(None)
            return team()
        follower[0] = threading.current_thread()
        asked.set()
        go_on.wait(30)
        if type(late) is client.RequestFailed:
            raise late
        return late

    daemon.get = get
    printed = watchcommand._print

    def after_the_answer(*args):
        go_on.set()
        follower[0].join(30)
        printed(*args)

    monkeypatch.setattr(watchcommand, "_print", after_the_answer)

    def leave():
        asked.wait(30)
        screen.send_text("q")

    threading.Thread(target=leave, daemon=True).start()
    assert watchcommand.run_watch(["7f3a01"], False) == 0
    output = capsys.readouterr().out
    assert output.startswith("gardens · running for 12 minutes\n")
    assert output.endswith("\nThe job goes on. Back to it: retep watch 7f3a01\n")


def test_nothing_is_taken_in_once_the_person_has_left(daemon):
    view = live()
    before = view.snapshot
    view.leave()
    daemon.answers[WATCH] = [ended()]
    assert view.look() is False
    assert view.snapshot is before


def test_leaving_a_screen_that_is_closed_is_no_error():
    class Screen:
        is_running = False
        is_done = False

        def exit(self):
            raise AssertionError("It is not running.")

    watchcommand._leave(Screen())


def test_a_plan_still_being_read_when_the_job_ends_is_read_again(daemon, monkeypatch):
    go_on = threading.Event()
    reader = Reader("codex", 2.0, go_on)
    monkeypatch.setattr(usage, "READERS", [reader])
    monkeypatch.setattr(watchcommand, "PLAN_SECONDS", 30)
    view = live()
    view.read_plans()
    waiting = threading.Thread(target=view._wait_for_plans)
    waiting.start()
    go_on.set()
    waiting.join(30)
    assert not waiting.is_alive()
    assert reader.count == 2


def test_a_chosen_agent_stays_chosen_when_it_gets_its_job(daemon):
    waiting = team()
    waiting["agents"][2]["id"] = "tester"
    view = live(waiting)
    view.chosen = "tester"
    started = team()
    started["agents"][2]["id"] = "bb0002"
    view._client = daemon
    daemon.answers[WATCH] = [started, team(workers=1)]
    view.look()
    assert view.chosen == "bb0002"
    # Planned again, there is nobody in its place.
    view.look()
    assert view.chosen == "bb0002" and watchview.shown(view.snapshot["agents"], view.chosen)["name"] == "Worker 1"
