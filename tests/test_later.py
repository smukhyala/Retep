"""later: reminders and notes the person writes down for themselves. All of them are made up."""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from retep import client, commands, config, daemon, home, later, morning, notifier, repl
from retep.config import Config


def at(day, hour, minute=0):
    return datetime(2026, 6, day, hour, minute).timestamp()


NOW = at(2, 14, 10)  # A Tuesday.


@pytest.mark.parametrize(
    ("said", "text", "when"),
    [
        ("Call the bank tomorrow 9am", "Call the bank", at(3, 9)),
        ("call the bank tomorrow at 9:30", "call the bank", at(3, 9, 30)),
        ("Call the bank at 5", "Call the bank", at(2, 17)),
        ("Call the bank at 9", "Call the bank", at(3, 9)),
        ("Stretch in 20 minutes", "Stretch", at(2, 14, 30)),
        ("in 2 hours check the oven", "check the oven", at(2, 16, 10)),
        ("Water plants in 3 days", "Water plants", at(5, 9)),
        ("Buy milk on friday", "Buy milk", at(5, 9)),
        ("Buy milk friday 6pm", "Buy milk", at(5, 18)),
        ("Buy milk at 6pm on friday", "Buy milk", at(5, 18)),
        ("Pay rent jun 30", "Pay rent", at(30, 9)),
        ("Send it today", "Send it", at(2, 18)),
        ("Send it tomorrow evening", "Send it", at(3, 19)),
        ("Send it in the morning", "Send it", at(3, 9)),
        ("remind me to call Ann at noon", "call Ann", at(3, 12)),
        ("remind me tomorrow to call Ann", "call Ann", at(3, 9)),
        ("Remind me on friday at 3pm to call Ann", "call Ann", at(5, 15)),
    ],
)
def test_a_time_at_either_end_makes_a_reminder(said, text, when):
    assert later.read(said, NOW) == (text, when)


@pytest.mark.parametrize(
    "said",
    ["Idea: a map of all my projects", "Today I learned about e-values", "Watch the sun", "Ann likes room 5", "Read chapter 12", "Say good morning", "Founded 2020-01-01"],
)
def test_without_one_it_is_a_note_as_it_was_typed(said):
    assert later.read(said, NOW) == (said, None)


def test_note_keeps_a_time_as_words():
    assert later.read("note The party is friday", NOW) == ("The party is friday", None)


@pytest.mark.parametrize("said", ["", "tomorrow 9am", "remind me", "Call Ann today at 9am", "Call Ann tomorrow at 25:00", "key sk-abcdefghijklmnopqrstuvwxyz"])
def test_what_cannot_be_kept_is_refused(said):
    with pytest.raises(ValueError):
        later.read(said, NOW)


def test_a_reminder_comes_once_also_late_and_with_notifications_off(jobs):
    kept = later.Later()
    kept.add("Call Ann at 3pm", NOW)
    kept.add("An idea", NOW)
    told = []
    made = notifier.Notifier(jobs, Config(roots=[], exclude=[], notify=False), lambda *said: told.append(said), lambda: [], lambda: [])
    made.later = kept
    made.look(at(2, 14, 59))
    assert told == []
    # The Mac slept through it.
    made.look(at(2, 17))
    made.look(at(2, 17, 1))
    made.later = later.Later()  # Retep was restarted.
    made.look(at(2, 17, 2))
    [(title, text)] = told
    assert title == "Reminder" and "Call Ann" in text and "retep later done 1" in text


def test_a_reminder_that_macos_refused_is_tried_again(jobs):
    kept = later.Later()
    kept.add("Call Ann at 3pm", NOW)
    told = []

    def show(title, text):
        told.append(title)
        if len(told) == 1:
            raise OSError

    made = notifier.Notifier(jobs, Config(roots=[], exclude=[]), show, lambda: [], lambda: [])
    made.later = kept
    for minute in range(3):
        made.look(at(2, 15, minute))
    assert len(told) == 2


def test_a_file_that_cannot_be_read_is_not_written_over(retep_home):
    kept = later.Later()
    kept.add("An idea", NOW)
    later.file().write_text("{broken")
    with pytest.raises(ValueError, match="later.json"):
        kept.add("Another", NOW)
    assert later.file().read_text() == "{broken" and later.shown() == []


@pytest.fixture
def shell(store, jobs, monkeypatch, capsys):
    web = TestClient(daemon.create_app(store, Config(roots=[], exclude=[]), None, jobs))

    class Direct:
        def get(self, path, timeout=0):
            return web.get(path).json()

        def post(self, path, body=None, timeout=0):
            answer = web.post(path, json=body or {})
            if answer.status_code != 200:
                raise client.RequestFailed(answer.json()["detail"])
            return answer.json()

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(commands.launcher, "ensure_running", lambda *given, **named: None)
    monkeypatch.setattr(commands.launcher, "check_version", lambda: None)
    monkeypatch.setattr(later.time, "time", lambda: NOW)

    def run(line, code=0):
        words = repl.split_line(line)
        assert commands.dispatch(words[0].removeprefix("/"), words[1:]) == code
        said = capsys.readouterr()
        return said.out + said.err

    return run


def test_write_list_and_tick_off(shell):
    assert "tomorrow 09:00" in shell("/later Call Sam's bank tomorrow 9am")
    assert "Kept" in shell("/later An idea [red]\x1b[2J")
    said = shell("/later")
    assert said.index("Call Sam's bank") < said.index("An idea") and "[red]" in said and "\x1b" not in said
    assert "Call Sam's bank" in shell("/later done 1")
    assert "Call Sam's bank" not in shell("/later")
    assert "no 9" in shell("/later done 9", code=1)
    assert json.loads(shell("/later --json"))["items"][0]["text"].startswith("An idea")
    # Numbers are not given twice.
    assert "3" in shell("/later Third")


def test_remind_me_needs_no_command_and_no_model(shell, capsys):
    assert commands.request("remind me to call Ann tomorrow at 9") == 0
    assert "tomorrow 09:00" in capsys.readouterr().out
    assert "call Ann" in shell("/later")


def test_the_overview_and_the_morning_show_what_is_near(shell):
    config.save(Config(roots=[], exclude=[]))
    shell("/later Call Ann at 5pm")
    shell("/later Next week's thing in 6 days")
    shell("/later An idea")
    console = Console(width=100, color_system=None, record=True)
    console.print(home.render_home(home.read(NOW), NOW))
    console.print(morning.render_morning(morning.read_stored(NOW), NOW, 100))
    first, second = console.export_text().split("Good morning")
    for text in (first, second):
        assert "Call Ann" in text and "17:00" in text and "Next week's thing" not in text
    assert "2 more written down for later: /later" in first and "retep later done" in second
