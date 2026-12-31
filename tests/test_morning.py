"""morning: the first screen of a day. All of it is made up."""

import json
from contextlib import closing
from datetime import date, datetime

import pytest
from conftest import make_repo
from rich.console import Console
from test_week import event, google

from retep import config, goalreading, interface, morning, nightshift, paths
from retep.config import Config
from retep.goalstore import GoalStore
from retep.models import Checkout, FoundProject
from retep.todostore import TodoStore

DAY = 86400


def at(hour, day=2):
    return datetime(2026, 6, day, hour).timestamp()


NOW = at(8)


def show(told, width=110):
    console = Console(width=width, color_system=None, record=True)
    console.print(morning.render_morning(told, NOW, width))
    return console.export_text()


@pytest.fixture
def desk(tmp_path, store, jobs):
    config.save(Config(roots=[], exclude=[]))
    repo = make_repo(tmp_path / "engine")
    store.sync_projects([FoundProject(str(repo), "git", repo, None, [Checkout(repo, True, NOW - 60)])])
    jobs.allow(store.projects()[0].id, None)
    todos = TodoStore(paths.db_path())
    todos.add("Write the essay", "School", NOW, at(20), "you", None, "", None)
    todos.add("Fix the login", "Projects", NOW, None, "you", None, "", "engine")
    yield todos
    todos.close()


def night(ended_at, why=nightshift.ALL_DONE, **result):
    item = {"todo": 9, "title": "Add tests", "project": "engine", "job": "a1b2c3", "skipped": None}
    item["result"] = {"state": "succeeded", "did": "Tested the parser", "waits_for_you": True, **result}
    return {"until": at(7), "ended_at": ended_at, "why": why, "stopping": False, "waits_until": None, "items": [item]}


def test_it_joins_the_night_the_day_and_one_question(desk):
    told = morning.read_stored(NOW)
    told["night"] = night(at(3))
    told["quiet"] = {"project": "old-app", "at": NOW - 20 * DAY, "left": "2 uncommitted"}
    text = show(told)
    assert "Good morning" in text and "Tuesday, 2 June" in text
    parts = ["START WITH", "Write the essay", "OVERNIGHT", "Add tests", "retep review a1b2c3", "TODAY", "YOUR AGENTS", "Fix the login", "old-app"]
    place = 0
    for part in parts:
        assert part in text[place:], (part, text)
        place = text.index(part, place)
    assert "2 uncommitted" in text and "retep quiet" in text


def test_events_and_your_own_work_stand_in_one_list_by_the_clock(desk):
    told = morning.read_stored(NOW)
    told["found"]["google"] = google(event("Class", at(11), at(12)), event("Dentist", at(9), at(10)))
    told["found"]["google"]["accounts"][0]["read_at"] = NOW
    told = morning.join(told["found"], {}, None, told["plan"]["agents"], told["done"], None, NOW)
    rows = morning.day_rows(told, NOW)
    assert [text.split("  ")[0] for _, text in rows] == ["Dentist", "Write the essay", "Class"]
    assert [when for when, _ in rows] == ["09:00–10:00", "10:00–11:00", "11:00–12:00"]


def test_an_old_night_is_not_told_again(desk):
    told = morning.read_stored(NOW)
    told["night"] = night(NOW - 30 * 3600)
    assert "OVERNIGHT" not in show(told)


def test_habits_that_need_today_are_there(desk):
    with closing(GoalStore(paths.db_path())) as goals:
        assert morning._goals(goals, NOW) == []
        [goal] = goalreading.parse("Swim every day", date(2026, 6, 1))
        goals.add(goal, at(9, 1))
        [book] = goalreading.parse("Read 200 books by end of year", date(2026, 6, 1))
        goals.add(book, at(9, 1))
    assert "Swim" in show(morning.read_stored(NOW))


def test_it_opens_by_itself_once_a_morning_and_not_on_the_first_day(retep_home):
    assert not morning.is_due(at(8, 2))  # The first day ever: the overview introduces Retep.
    assert not morning.is_due(at(9, 2))
    assert not morning.is_due(at(3, 3))
    assert morning.is_due(at(8, 3))
    morning.note_shown(at(8, 3))
    assert not morning.is_due(at(9, 3)) and not morning.is_due(at(15, 4)) and morning.is_due(at(5, 5))


def test_the_prompt_opens_with_it_and_do_goes_by_it(desk, monkeypatch, capsys):
    monkeypatch.setattr(interface.time, "time", lambda: NOW)
    monkeypatch.setattr(interface.launcher, "is_running", lambda: True)
    monkeypatch.setattr(interface.Interface, "_wake", lambda shown: None)
    monkeypatch.setenv("COLUMNS", "120")
    morning.note_shown(NOW - DAY)
    shown = interface.Interface()
    shown.show_home(is_opening=True)
    first = capsys.readouterr().out
    shown.show_home(is_opening=True)
    second = capsys.readouterr().out
    assert "Good morning" in first and "Good morning" not in second
    assert "Write the essay" in json.loads((paths.home() / "today.json").read_text())["items"][0]["text"]


def test_trouble_with_it_leaves_the_overview(desk, monkeypatch, capsys):
    monkeypatch.setattr(interface.time, "time", lambda: NOW)
    monkeypatch.setattr(interface.launcher, "is_running", lambda: True)
    monkeypatch.setattr(interface.Interface, "_wake", lambda shown: None)

    def fail(now):
        raise ValueError("odd")

    monkeypatch.setattr(morning, "read_stored", fail)
    morning.note_shown(NOW - DAY)
    interface.Interface().show_home(is_opening=True)
    said = capsys.readouterr().out
    assert "Good morning" not in said and "Write the essay" in said


def test_an_empty_day_says_so(store, jobs):
    config.save(Config(roots=[], exclude=[]))
    text = show(morning.read_stored(NOW))
    assert "Good morning" in text and "Nothing" in text
