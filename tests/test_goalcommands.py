"""The goals command: what is typed, what it says, and how it looks. Every goal here is made up."""

import io
import itertools
import json
import os
import pty
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from prompt_toolkit import PromptSession
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.cells import cell_len
from rich.console import Console

from retep import client, commands, daemon, goalcommands, goalreading, goalroutes, goalwords, goals, jobcommands, paths, repl
from retep.completion import SUBCOMMANDS
from retep.config import Config
from retep.goalstore import GoalStore

TODAY = date(2027, 1, 2)  # a Saturday


def at(day):
    return datetime(day.year, day.month, day.day, 12).timestamp()


NOW = at(TODAY)


@pytest.fixture
def goal_store(store):
    made = GoalStore(paths.db_path())
    yield made
    made.close()


@pytest.fixture
def shell(store, goal_store, monkeypatch):
    """Run commands against a daemon of the test's own, on a Saturday."""
    # Each look at the clock is a second later, so that one change comes after the other.
    seconds = itertools.count()
    clock = SimpleNamespace(time=lambda: NOW + next(seconds))
    monkeypatch.setattr(goalroutes, "time", clock)
    monkeypatch.setattr(goalcommands, "time", clock)
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "80")
    web = TestClient(daemon.create_app(store, Config(roots=[], exclude=[]), goals=goal_store))

    class Direct:
        def _read(self, answer):
            if answer.status_code != 200:
                raise client.RequestFailed(answer.json()["detail"])
            return answer.json()

        def get(self, path, timeout=0):
            return self._read(web.get(path))

        def post(self, path, body=None, timeout=0):
            return self._read(web.post(path, json=body or {}))

    monkeypatch.setattr(client, "Client", Direct)

    def run(line):
        words = repl.split_line("goals " + line)
        return commands.dispatch(words[0], words[1:])

    return run


@pytest.fixture
def no_terminal(monkeypatch):
    def leave():
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda: False)
        monkeypatch.setattr("builtins.input", lambda question="": pytest.fail("it asked"))

    return leave


def type_in(monkeypatch, *answers):
    waiting = list(answers)
    asked = []

    def read(question=""):
        asked.append(question)
        if not waiting:
            raise EOFError
        return waiting.pop(0)

    monkeypatch.setattr("builtins.input", read)
    return asked


def add(goal_store, words, day=TODAY):
    [goal] = goalreading.parse(words, day)
    return goal_store.add(goal, at(day))["id"]


def log(goal_store, goal_id, day, value=1):
    goal_store.log(goal_id, day, value, at(day))


@pytest.fixture
def picture(goal_store):
    """The goals of the picture in the design, on a Saturday."""
    long_ago = date(2026, 5, 3)
    swim = add(goal_store, "Swim 4x a week", long_ago)
    practice = add(goal_store, "Piano practice daily", long_ago)
    read = add(goal_store, "Read 24 books by 7/20/2027", long_ago)
    weight = add(goal_store, "Get to 70 kg by 3/6/2027", long_ago)
    piano = add(goal_store, "Learn piano (scales, one sonata, a duet)", long_ago)
    monday = date(2026, 12, 28)
    for number in (0, 1, 3):
        log(goal_store, swim, monday + timedelta(days=number))
    for number in range(6):
        log(goal_store, practice, monday + timedelta(days=number))
    log(goal_store, read, date(2026, 11, 1), 11)
    log(goal_store, weight, date(2026, 12, 1), 76)
    log(goal_store, weight, date(2026, 12, 30), 74)
    goal_store.finish_step(goal_store.steps(piano)[0]["id"], at(date(2026, 12, 30)))


def shown(shell, monkeypatch, capsys, width, line=""):
    monkeypatch.setenv("COLUMNS", str(width))
    capsys.readouterr()
    assert shell(line) == 0
    lines = []
    for each in capsys.readouterr().out.splitlines():
        assert cell_len(each) <= width, each
        lines.append(each.rstrip())
    return lines


HABITS = [
    "GOALS                                    Sat 2 Jan",
    "Habits",
    "  1  Swim            ■ ■ □ ■ □ □ ·   3 of 4 this week",
    "  2  Piano practice  ■ ■ ■ ■ ■ ■ ·   6 days in a row",
]


def test_the_picture(shell, picture, monkeypatch, capsys):
    assert shown(shell, monkeypatch, capsys, 86) == [
        *HABITS,
        "Progress",
        "  3  Read 24 books        ━━━━━━──────  11 of 24 · 2 behind · 2 a month gets you there",
        "  4  Get to 70 kg         ━━━━────────  74 kg, from 76 · on pace",
        "Resolutions",
        "  5  Learn piano          1 of 3 · next: one sonata",
        "",
        "Log: goals done swim, goals log books 1",
        "Another day: goals done swim yesterday, or tue and thu",
    ]
    # Its longest line has 86 columns, so at 80 the columns move together.
    assert shown(shell, monkeypatch, capsys, 80) == [
        *HABITS,
        "Progress",
        "  3  Read 24 books  ━━━━━━──────  11 of 24 · 2 behind · 2 a month gets you there",
        "  4  Get to 70 kg   ━━━━────────  74 kg, from 76 · on pace",
        "Resolutions",
        "  5  Learn piano          1 of 3 · next: one sonata",
        "",
        "Log: goals done swim, goals log books 1",
        "Another day: goals done swim yesterday, or tue and thu",
    ]


def test_narrow_windows(shell, goal_store, picture, monkeypatch, capsys):
    add(goal_store, "Practise the 旅行 songs that everybody at home likes to hear 5x a week")
    add(goal_store, "Write 40 pages about the long history of lighthouses by June")
    for width in (79, 60, 59, 50, 40, 30, 20):
        lines = shown(shell, monkeypatch, capsys, width)
        text = "\n".join(lines)
        assert ("━" in text) == (width >= 60)
        assert ("■" in text) == (width >= 59), "beside squares, a title keeps 14 columns"
        assert "…" in text and " ".join(" ".join(lines[2:4]).split()).startswith("1 Swim")


def test_short_titles_keep_their_squares(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Swim 3x a week")
    assert "  1  Swim  · · · · · □ ·   0 of 3 this week" in shown(shell, monkeypatch, capsys, 50)


def test_a_title_is_whole_as_long_as_the_rest_can_wrap(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Build a birdhouse (a plan, some wood, the roof)")
    add(goal_store, "Sail around a small island")
    assert "\n".join(shown(shell, monkeypatch, capsys, 50)[2:5]) == (
        "  1  Build a birdhouse           0 of 3\n                                 next: a plan\n  2  Sail around a small island  open"
    )


def test_the_whole_title_is_on_its_own_page(shell, goal_store, monkeypatch, capsys):
    title = "Practise the songs that everybody at home likes to hear on a rainy evening"
    add(goal_store, title + " 5x a week")
    assert title not in " ".join(shown(shell, monkeypatch, capsys, 80))
    assert title in " ".join(shown(shell, monkeypatch, capsys, 80, "songs"))


def test_no_goals_explains_how_to_start(shell, capsys):
    assert shell("") == 0
    said = capsys.readouterr().out
    assert said.count("goals add ") == 2 and "paste" in said


def test_control_characters_and_markup_do_nothing(shell, goal_store, capsys):
    goal_store.add({"title": "Swim\x1b[2J [red]fast", "kind": "habit", "target": 3, "unit": "", "due": None, "steps": []}, NOW)
    goal_store.add({"title": "Learn", "kind": "steps", "target": None, "unit": "", "due": None, "steps": ["a\x1b[2Jb"]}, NOW)
    for line in ("", "1", "2", "done 1", "done 2 1", "all", "drop 1"):
        assert shell(line) == 0
        said = capsys.readouterr().out
        assert "\x1b" not in said and "\x9b" not in said
    assert "[red]fast" in said


PASTED = "1. Swim 3x a week\r\n\r\n2. Read 20 books by end of year\n- Learn piano (scales, one sonata)\n* Get to 70 kg by 3/1"


def test_a_pasted_list_is_asked_about_once(shell, goal_store, monkeypatch, capsys):
    asked = type_in(monkeypatch, "n")
    assert shell("add " + PASTED) == 0
    said = capsys.readouterr().out
    assert len(asked) == 1 and "all 4" in asked[0] and goal_store.goals() == [] and "Nothing was saved" in said
    assert "2  Read 20 books · 20 books by 31 Dec 2027 · about 2 a month" in said
    asked = type_in(monkeypatch, "")
    assert shell("add " + PASTED) == 0
    assert len(asked) == 1 and [goal["title"] for goal in goal_store.goals()] == ["Swim", "Read 20 books", "Learn piano", "Get to 70 kg"]
    assert "Saved 4" in capsys.readouterr().out


def test_one_line_can_be_said_differently(shell, goal_store, monkeypatch, capsys):
    asked = type_in(monkeypatch, "2", "Read 15 books by June", "7", "what", "1", "", "")
    assert shell("add Swim 3x a week\nRead some books") == 0
    assert "Read 15 books · 15 books by 30 Jun 2027" in capsys.readouterr().out
    assert [goal["title"] for goal in goal_store.goals()] == ["Swim", "Read 15 books"] and len(asked) == 7


@pytest.mark.parametrize("answers", [(), ("no",), ("q",)])
def test_nothing_is_saved_without_a_yes(shell, goal_store, monkeypatch, answers):
    type_in(monkeypatch, *answers)
    assert shell("add Swim 3x a week") == 0 and goal_store.goals() == []


def test_add_alone_asks_for_the_goals(shell, goal_store, monkeypatch, capsys):
    type_in(monkeypatch, "Swim 3x a week", "Don't skip lunch", "", "")
    assert shell("add") == 0
    assert [goal["title"] for goal in goal_store.goals()] == ["Swim", "Don't skip lunch"]
    type_in(monkeypatch, "")
    assert shell("add") == 0 and "Nothing was saved" in capsys.readouterr().out


def test_without_a_terminal_it_saves_and_says_how_it_was_understood(shell, goal_store, no_terminal, capsys):
    no_terminal()
    assert shell("add Swim 3x a week\nPlant a tree") == 0
    said = capsys.readouterr().out
    assert "1  Swim · 3 days a week" in said and "2  Plant a tree · open until you mark it done" in said
    assert shell("add Read 20 books --json") == 0
    assert json.loads(capsys.readouterr().out)["goals"][0]["title"] == "Read 20 books"
    assert shell("--json") == 0
    assert len(json.loads(capsys.readouterr().out)["goals"]) == 3
    assert shell("add ...") == 1


def said_by(shell, capsys, line, code=0):
    capsys.readouterr()
    assert shell(line) == code, line
    out = capsys.readouterr()
    return " ".join((out.err if code else out.out).split())


def test_logging_a_habit(shell, goal_store, capsys):
    swim = add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    assert said_by(shell, capsys, "done swim").startswith("Swim: 1 of 3 this week")
    assert "is logged already" in said_by(shell, capsys, "done swim")
    assert said_by(shell, capsys, "done swim yesterday").startswith("Fri 1 Jan · Swim: 2 of 3 this week")
    met = said_by(shell, capsys, "log swim thursday")
    assert met.startswith("Thu 31 Dec · Swim: 3 of 3 this week") and "well done" in met
    assert "well done" not in said_by(shell, capsys, "log swim 1500 m on tuesday")
    assert "Sun 27 Dec" in said_by(shell, capsys, "done swim 12/27")
    assert "has not come yet" in said_by(shell, capsys, "done swim tomorrow", 1)
    assert "has not come yet" in said_by(shell, capsys, "done swim jan 5", 1)
    assert "last 31 days" in said_by(shell, capsys, "done swim nov 5", 1)
    days = [entry["day"] for entry in goal_store.entries(swim)]
    assert days == [date(2026, 12, 27), date(2026, 12, 29), date(2026, 12, 31), date(2027, 1, 1), TODAY]


def test_the_short_first_week_is_no_contradiction(shell, goal_store, capsys):
    add(goal_store, "Swim 5x a week", date(2027, 1, 1))
    log(goal_store, 1, date(2027, 1, 1))
    log(goal_store, 1, date(2026, 12, 31))
    assert said_by(shell, capsys, "done swim").startswith("Swim: 3 of 5 this week · full marks for a short week")
    listed = said_by(shell, capsys, "")
    assert "3 of 5 this week" in listed and "met" not in listed


def test_logging_a_count(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Read 5 books by end of year")
    assert said_by(shell, capsys, "log books 1").startswith("Read 5 books: 1 of 5 · ahead")
    assert "2 of 5" in said_by(shell, capsys, "log books +1")
    assert "3 of 5" in said_by(shell, capsys, "done read")
    assert "4 of 5" in said_by(shell, capsys, "log 1 1 book yesterday")
    assert "3 of 5" in said_by(shell, capsys, "log books -1")
    assert "5 of 5 · You did it!" in said_by(shell, capsys, "log 2 books")
    again = said_by(shell, capsys, "done read 1")
    assert "6 of 5" in again and "You did it" not in again
    asked = type_in(monkeypatch, "1", "")
    assert "7 of 5" in said_by(shell, capsys, "log books")
    assert "How many books" in asked[0]
    assert "7 of 5" in said_by(shell, capsys, "") and len(goal_store.entries(1)) == 8
    said_by(shell, capsys, "log books")
    assert len(goal_store.entries(1)) == 8, "Enter leaves it"


def test_what_is_not_done_whole_is_asked_for(shell, goal_store, monkeypatch, no_terminal, capsys):
    add(goal_store, "Row 500 km by June")
    add(goal_store, "Save $5,000 by June")
    type_in(monkeypatch, "12.5 km")
    assert "12.5 of 500" in said_by(shell, capsys, "done row")
    assert "$50 of $5,000" in said_by(shell, capsys, "log save $50")
    assert "$1,050 of $5,000" in said_by(shell, capsys, "log 2 1.000 dollars")
    assert "km" in said_by(shell, capsys, "log row 3 miles", 1)
    assert "counted in $" in said_by(shell, capsys, "log save €50", 1)
    no_terminal()
    assert "goals log 1 <number>" in said_by(shell, capsys, "done row", 1)
    assert len(goal_store.entries(1)) == 1


def test_a_title_said_in_full_is_no_amount(shell, goal_store, no_terminal, capsys):
    add(goal_store, "Read 24 books")
    no_terminal()
    assert "goals log 1 <number>" in said_by(shell, capsys, "log read 24 books", 1)
    assert "1 of 24" in said_by(shell, capsys, "done read 24 books")
    assert "3 of 24" in said_by(shell, capsys, "log read 24 books 2")


def test_logging_a_measure(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Get to 70 kg by 3/1")
    assert "Where are you now? goals log 1 <number>" in said_by(shell, capsys, "")
    assert said_by(shell, capsys, "log weight 76 kg yesterday").startswith("Fri 1 Jan · Get to 70 kg: 76 kg")
    assert said_by(shell, capsys, "log weight 74kg").startswith("Get to 70 kg: 74 kg, from 76 · ")
    type_in(monkeypatch, "70")
    assert "You did it!" in said_by(shell, capsys, "done kg")
    assert "lb" in said_by(shell, capsys, "log weight 160 lb", 1)
    # A number alone is no other goal's.
    assert "No open goal fits" in said_by(shell, capsys, "log height 180", 1)


def test_steps(shell, goal_store, monkeypatch, no_terminal, capsys):
    add(goal_store, "Learn piano (scales, one sonata)")
    add(goal_store, "Plant a tree")
    assert "1 of 2 · next: one sonata" in said_by(shell, capsys, "done learn piano scales")
    assert "done already" in said_by(shell, capsys, "done piano 1")
    assert "1 of 3" in said_by(shell, capsys, "step learn piano piano duet with Sam's band")
    assert goal_store.steps(1)[2]["title"] == "piano duet with Sam's band"
    asked = type_in(monkeypatch, "3")
    assert "2 of 3" in said_by(shell, capsys, "done piano") and len(asked) == 1
    done = said_by(shell, capsys, "done sonata")
    assert "3 of 3" in done and "You did it!" in done
    assert "Plant a tree: done" in said_by(shell, capsys, "done tree")
    assert [goal["state"] for goal in goal_store.goals(None)] == ["active", "done"]
    assert "no number to log" in said_by(shell, capsys, "log piano 3", 1)
    assert "Learn piano: done" in said_by(shell, capsys, "done piano")
    said = said_by(shell, capsys, "undo")
    assert "Learn piano" in said and goal_store.goals()[0]["id"] == 1
    said_by(shell, capsys, "step piano a waltz")
    no_terminal()
    assert "a waltz" in said_by(shell, capsys, "done piano", 1)
    assert "Learn piano: done" in said_by(shell, capsys, "done piano all")


def test_the_hint_for_steps_goes_once_one_is_used(shell, goal_store, capsys):
    add(goal_store, "Plant a tree")
    add(goal_store, "Sail to an island")
    said = said_by(shell, capsys, "")
    assert said.count("Break it into steps: goals step <n> <words>") == 1 and "open" in said
    goal_store.add_step(1, "a spade", NOW)
    assert "Break it" not in said_by(shell, capsys, "")


def test_two_goals_that_fit_ask_which(shell, goal_store, monkeypatch, no_terminal, capsys):
    add(goal_store, "Read 24 books")
    add(goal_store, "Read the news daily")
    asked = type_in(monkeypatch, "2")
    said = said_by(shell, capsys, "done read")
    assert "1 Read 24 books" in said and "2 Read the news" in said and len(asked) == 1
    assert len(goal_store.entries(2)) == 1
    type_in(monkeypatch, "")
    assert "Nothing was changed" in said_by(shell, capsys, "drop read")
    type_in(monkeypatch, "5")
    assert "Nothing was changed" in said_by(shell, capsys, "drop read")
    no_terminal()
    refused = said_by(shell, capsys, "done read", 1)
    assert "1 Read 24 books" in refused and "2 Read the news" in refused
    assert goal_store.entries(1) == [] and len(goal_store.goals()) == 2
    assert "No open goal fits" in said_by(shell, capsys, "done juggling", 1)


def test_edit_keeps_the_history(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Read 24 books")
    add(goal_store, "Swim 3x a week")
    log(goal_store, 1, TODAY, 4)
    log(goal_store, 2, TODAY)
    type_in(monkeypatch, "")
    assert "4 of 30" in said_by(shell, capsys, "edit read Read 30 books by June")
    type_in(monkeypatch, "n")
    assert "Nothing was changed" in said_by(shell, capsys, "edit 1 Read 40 books")
    type_in(monkeypatch, "", "")
    assert "1 of 5 this week" in said_by(shell, capsys, "edit swim 5x a week")
    said_by(shell, capsys, "edit books by 5/1")
    kept = goal_store.goals()
    assert (kept[0]["title"], kept[0]["target"], kept[0]["due"]) == ("Read 30 books", 30, date(2027, 5, 1))
    assert (kept[1]["title"], kept[1]["target"]) == ("Swim", 5)
    type_in(monkeypatch, "")
    assert "goals drop 1" in said_by(shell, capsys, "edit 1 Read daily", 1)


def test_drop_undo_and_all(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week")
    add(goal_store, "Plant a tree")
    said = said_by(shell, capsys, "drop swim")
    assert "Dropped: Swim" in said and "goals undo" in said
    said_by(shell, capsys, "done tree")
    assert "No open goals" in said_by(shell, capsys, "")
    everything = said_by(shell, capsys, "all")
    assert "Done 2 Plant a tree" in everything and "Dropped 1 Swim" in everything
    assert "Dropped" in said_by(shell, capsys, "swim")
    said_by(shell, capsys, "undo")
    assert "Swim" in said_by(shell, capsys, "undo") and len(goal_store.goals()) == 2
    said_by(shell, capsys, "done swim")
    assert "Swim: 0 of 3" in said_by(shell, capsys, "undo") and goal_store.entries(1) == []
    assert "goals drop 2" in said_by(shell, capsys, "undo", 1), "the last change left is that it was added"


def test_behind_ahead_and_a_day_that_passed(shell, goal_store, capsys):
    start = date(2026, 12, 3)
    add(goal_store, "Visit 10 museums by 1/12/2027", start)
    add(goal_store, "Bake 10 cakes by 1/12/2027", start)
    add(goal_store, "Write 4 poems by 12/31/2026", start)
    log(goal_store, 2, start, 9)
    said = said_by(shell, capsys, "")
    assert "0 of 10 · 7 behind · 1 a day gets you there" in said and "9 of 10 · ahead" in said
    assert "0 of 4 · the date has passed" in said and "goals edit 3 <words>, or goals drop 3" in said


def test_the_page_of_a_habit(shell, goal_store, picture, monkeypatch, capsys):
    lines = shown(shell, monkeypatch, capsys, 80, "swim")
    assert lines[0] == "1  Swim"
    text = "\n".join(lines)
    assert "28 Dec  ■ ■ □ ■ □ □ ·  3 of 4" in text and text.count(" of 4") == 8 + 1
    assert "goals done 1" in text and "goals edit 1 <words>" in text
    shown(shell, monkeypatch, capsys, 40, "swim")


def test_the_page_of_a_count_a_measure_and_steps(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Read 24 books", date(2026, 12, 10))
    for number in range(12):
        log(goal_store, 1, date(2026, 12, 10) + timedelta(days=number), number + 3)
    page = "\n".join(shown(shell, monkeypatch, capsys, 80, "books"))
    assert "Mon 21 Dec  14 books" in page and "Sat 12 Dec  5 books" in page and "Fri 11 Dec" not in page and "2 earlier" in page
    assert "by 31 Dec 2027" in page
    add(goal_store, "Get to 70 kg", date(2026, 12, 10))
    log(goal_store, 2, date(2026, 12, 20), 74.5)
    assert "Sun 20 Dec  74.5 kg" in "\n".join(shown(shell, monkeypatch, capsys, 80, "2"))
    add(goal_store, "Learn piano (scales, one sonata)")
    goal_store.finish_step(goal_store.steps(3)[0]["id"], at(date(2027, 1, 1)))
    page = "\n".join(shown(shell, monkeypatch, capsys, 80, "piano"))
    assert "1  scales" in page and "done 1 Jan" in page and "2  one sonata" in page and "goals done 3 <step>" in page
    assert shell("piano --json") == 0
    assert json.loads(capsys.readouterr().out)["goal"]["title"] == "Learn piano"


def test_a_slip_is_pointed_out(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week")
    assert "goals done" in said_by(shell, capsys, "dnoe swim", 1)
    assert "Usage" in said_by(shell, capsys, "undo now", 2)
    for line in ("done", "log", "drop", "step 1", "edit 1"):
        assert "goals " in said_by(shell, capsys, line, 2)


@pytest.mark.parametrize(
    ("typed", "day"),
    [
        ("today", TODAY), ("yesterday", date(2027, 1, 1)), ("monday", date(2026, 12, 28)), ("on sat", TODAY),
        ("last saturday", date(2026, 12, 26)), ("3 days ago", date(2026, 12, 30)), ("a week ago", date(2026, 12, 26)),
        ("dec 27", date(2026, 12, 27)), ("27 december", date(2026, 12, 27)), ("12/27", date(2026, 12, 27)),
        ("2026-12-27", date(2026, 12, 27)), ("12/27/2026", date(2026, 12, 27)), ("tomorrow", date(2027, 1, 3)),
        ("1/1/27", date(2027, 1, 1)), ("01/01/2027", date(2027, 1, 1)), ("1 jan", date(2027, 1, 1)), ("jan 1", date(2027, 1, 1)),
        ("1st", date(2027, 1, 1)), ("the 30th", date(2026, 12, 30)), ("31st", date(2026, 12, 31)), ("2 days ago", date(2026, 12, 31)),
        ("2/30", None), ("soon", None), ("32nd", None), ("1-4", None), ("30.12", None), ("3 days", None), ("4", None),
    ],
)
def test_days_that_were(typed, day):
    left, found = goalwords.split_day(["swim", *typed.split()], TODAY)
    assert found == day and (day is None or left == ["swim"])


@pytest.mark.parametrize(
    ("words", "unit", "value"),
    [
        ("1", "books", 1), ("+2", "books", 2), ("-1", "books", -1), ("74 kg", "kg", 74), ("74kg", "kg", 74), ("12,5", "km", 12.5),
        ("12 kilometers", "km", 12), ("$50", "$", 50), ("50 bucks", "$", 50), ("50€", "€", 50), ("5.000 euros", "€", 5000),
        ("20%", "%", 20), ("20 percent", "%", 20), ("3 points", "", 3), ("many", "books", None), ("1.2.3", "books", None),
    ],
)
def test_amounts(words, unit, value):
    assert goalwords.read_amount(words.split(), unit) == value


@pytest.mark.parametrize(("words", "unit"), [("3 lb", "kg"), ("€5", "$"), ("5 euros", "$"), ("2 pages", "books")])
def test_an_amount_in_another_unit_is_refused(words, unit):
    with pytest.raises(ValueError, match="counted in"):
        goalwords.read_amount(words.split(), unit)


def test_the_interface_keeps_what_was_typed():
    assert repl.split_line('/goals add Learn Sam\'s "Blue" song\nSwim daily') == ["/goals", "add", 'Learn Sam\'s "Blue" song\nSwim daily']
    assert repl.split_line("retep goals add Swim daily --json") == ["goals", "add", "Swim daily", "--json"]
    assert repl.split_line("goals step 5 don't stop") == ["goals", "step", "5 don't stop"]
    assert repl.split_line('goals edit "learn piano" Learn to play') == ["goals", "edit", "learn piano", "Learn to play"]
    assert repl.split_line("goals add") == ["goals", "add"]
    assert repl.split_line("goals done swim yesterday") == ["goals", "done", "swim", "yesterday"]
    assert SUBCOMMANDS["goals"][0] == "all" and set(goalcommands.VERBS) == set(SUBCOMMANDS["goals"])


def test_a_paste_reaches_the_command_whole():
    """A terminal marks a paste, and its line ends must not send the line early."""
    with create_pipe_input() as keyboard:
        keyboard.send_text("/goals add \x1b[200~1. Swim daily\r\n2. Plant a tree\r\n\x1b[201~\r")
        line = PromptSession(input=keyboard, output=DummyOutput()).prompt("> ")
    assert repl.split_line(line) == ["/goals", "add", "1. Swim daily\n2. Plant a tree"]


def test_blank_lines_in_a_paste_do_not_end_the_list():
    """Else the rest of the list would answer the question after it, and then run as commands."""
    main, side = pty.openpty()
    code = "from retep import goalcommands; print(goalcommands._read_lines().split('\\n'))"
    with subprocess.Popen([sys.executable, "-c", code], stdin=side, stdout=subprocess.PIPE, text=True) as reader:
        os.close(side)
        os.write(main, b"1. Swim daily\n\n\n2. Plant a tree\n\n")
        said = reader.communicate(timeout=30)[0]
    os.close(main)
    assert "['1. Swim daily', '2. Plant a tree']" in said


def test_render_goals_takes_an_answer(goal_store, picture):
    listed = []
    for goal in goal_store.goals():
        listed.append(goalroutes.shown(goal_store, goal, TODAY))
    # As it comes over the wire.
    answer = json.loads(json.dumps({"goals": listed}, default=str))
    out = io.StringIO()
    Console(file=out, width=80).print(goalcommands.render_goals(answer, NOW, 80))
    assert out.getvalue().startswith("GOALS")


def test_a_list_pasted_twice_adds_nothing_again(shell, goal_store, monkeypatch, capsys):
    type_in(monkeypatch, "")
    assert shell("add Swim 3x a week") == 0
    capsys.readouterr()
    type_in(monkeypatch, "")
    assert shell("add Swim 3x a week\nPlant a tree") == 0
    said = capsys.readouterr().out
    assert "1  already there: 1 Swim" in said and "Saved 1, left out 1: Swim. See how" in said
    type_in(monkeypatch, "")
    assert shell("add Swim 3x a week\nPlant a tree") == 0
    said = capsys.readouterr().out
    assert "already there: 2 Plant a tree" in said and "Nothing new was saved." in said
    assert len(goal_store.goals()) == 2


def test_without_a_terminal_what_is_there_is_named(shell, goal_store, no_terminal, capsys):
    no_terminal()
    assert shell("add Swim 3x a week") == 0
    capsys.readouterr()
    assert shell("add Swim 3x a week\nPlant a tree") == 0
    said = capsys.readouterr().out
    assert "Saved 1:" in said and "already there: 1 Swim" in said and len(goal_store.goals()) == 2


def test_what_is_there_and_reads_differently_says_how_to_change_it(shell, goal_store, no_terminal, monkeypatch, capsys):
    add(goal_store, "Swim 3x a week")
    add(goal_store, "Learn piano (scales, one sonata)")
    said_how = "already there: 1 Swim · 4 days a week. To change it: goals edit 1 <words>"
    type_in(monkeypatch, "n")
    assert shell("add Swim 4x a week") == 0 and said_how in " ".join(capsys.readouterr().out.split())
    no_terminal()
    assert shell("add Swim 4x a week\nLearn piano (scales, one sonata)\nLearn piano (a waltz, a duet)") == 0
    said = " ".join(capsys.readouterr().out.split())
    assert said_how in said and "already there: 2 Learn piano already there: 2" in said
    assert "already there: 2 Learn piano · 2 steps: a waltz, a duet. To change it: goals edit 2 <words>" in said


@pytest.mark.parametrize("day", ["9/31", "13/1", "1-1", "30.12", "3 days", "0101", "4", "1", "tomorow", "4 janury", "31 feb", "3 weeks", "soon", "-1"])
@pytest.mark.parametrize("verb", ["done", "log"])
def test_a_day_that_is_not_understood_logs_nothing(shell, goal_store, no_terminal, capsys, verb, day):
    add(goal_store, "Swim 3x a week")
    add(goal_store, "Learn piano (scales, one sonata)")
    no_terminal()
    said = said_by(shell, capsys, f"{verb} swim {day}", 1)
    assert "A day can be" in said and "yesterday" in said and "1/4" in said and goal_store.entries(1) == []
    said_by(shell, capsys, f"done piano scales {day}", 1)
    assert goal_store.steps(1 + 1)[0]["done_at"] is None and goal_store.goals()[1]["state"] == "active"


@pytest.mark.parametrize("day", ["9/31", "1-1", "30.12", "3 days", "tomorow", "4 janury", "1.1.27"])
def test_a_count_or_a_measure_ignores_no_word(shell, goal_store, no_terminal, capsys, day):
    add(goal_store, "Read 24 books")
    add(goal_store, "Raise my average to 4")
    no_terminal()
    for line in (f"done books {day}", f"log books 1 {day}", f"log average 3 {day}", f"log 2 3 {day}"):
        assert "A day can be" in said_by(shell, capsys, line, 1), line
    assert goal_store.entries(1) == [] and goal_store.entries(2) == []


def test_how_long_a_habit_took_is_no_day(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    for words, day in (("1500 m", TODAY), ("30 min yesterday", date(2027, 1, 1)), ("2km 12/31", date(2026, 12, 31)), ("20 laps 30th", date(2026, 12, 30))):
        said_by(shell, capsys, f"done swim {words}")
        assert goal_store.entries(1)[0]["day"] == day


def test_a_day_other_than_today_is_named(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    add(goal_store, "Read 24 books", date(2026, 12, 1))
    add(goal_store, "Learn piano (scales, one sonata)", date(2026, 12, 1))
    assert said_by(shell, capsys, "done swim 1/1") == "Fri 1 Jan · Swim: 1 of 3 this week"
    assert said_by(shell, capsys, "done swim") == "Swim: 2 of 3 this week"
    assert said_by(shell, capsys, "done swim 1st").startswith("Fri 1 Jan is logged already")
    assert said_by(shell, capsys, "log books 3 mon").startswith("Mon 28 Dec · Read 24 books: 3 of 24")
    assert said_by(shell, capsys, "done piano scales yesterday").startswith("Fri 1 Jan · Learn piano: 1 of 2")
    assert date.fromtimestamp(goal_store.steps(3)[0]["done_at"]) == date(2027, 1, 1)
    assert said_by(shell, capsys, "done piano all 12/31").startswith("Thu 31 Dec · Learn piano: done")
    assert date.fromtimestamp(goal_store.goals("done")[0]["finished_at"]) == date(2026, 12, 31)
    assert "not come yet" in said_by(shell, capsys, "done swim all tomorrow", 1)
    assert "no longer done" in said_by(shell, capsys, "undo") and "scales" in said_by(shell, capsys, "undo")


def test_days_before_a_habit_was_added_are_not_missed(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Swim 3x a week", date(2026, 12, 31))
    log(goal_store, 1, date(2026, 12, 31))
    assert "  1  Swim  · · · ■ □ □ ·   1 of 3 this week" in shown(shell, monkeypatch, capsys, 80)
    said_by(shell, capsys, "done swim 12/15")
    page = shown(shell, monkeypatch, capsys, 80, "swim")
    assert "  14 Dec  · ■ · · · · ·  1 of 3" in page and "  28 Dec  · · · ■ □ □ ·  1 of 3" in page
    assert "  21 Dec  · · · · · · ·" in page and "0 of 3" not in "\n".join(page)


def test_capital_y_saves_an_edit(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Swim 3x a week")
    type_in(monkeypatch, "Y")
    said_by(shell, capsys, "edit swim 5x a week")
    assert goal_store.goals()[0]["target"] == 5


def test_quotes_around_all_the_words_are_dropped():
    assert repl.split_line('/goals add "Read 20 books"') == ["/goals", "add", "Read 20 books"]
    assert repl.split_line("/goals add 'Swim daily' --json") == ["/goals", "add", "Swim daily", "--json"]
    assert repl.split_line('/goals add "Blue" and "Green"') == ["/goals", "add", '"Blue" and "Green"']
    assert repl.split_line('/goals step piano "a duet"') == ["/goals", "step", "piano", "a duet"]
    assert repl.split_line('/goals step "learn piano" "a duet"') == ["/goals", "step", "learn piano", "a duet"]
    assert repl.split_line('/goals step piano sing "Blue"') == ["/goals", "step", 'piano sing "Blue"']


@pytest.mark.parametrize("word", ["a", "the", "my", "to", "The my"])
def test_a_small_word_picks_no_goal(shell, goal_store, capsys, word):
    add(goal_store, "Send the novel to my aunt (a draft, a letter)")
    for line in (f"done {word}", f"drop {word}", f"step {word} plan"):
        assert "No open goal fits" in said_by(shell, capsys, line, 1)
    assert goal_store.goals()[0]["state"] == "active"
    assert "1 of 2" in said_by(shell, capsys, "done the novel a draft")


@pytest.mark.parametrize("words", ["weight -70", "weight -70 kg", "books 2000000000", "save -1", "average 5000000000", "attendance -3%"])
def test_an_amount_that_nobody_means_is_refused(shell, goal_store, capsys, words):
    for title in ("Get to 70 kg", "Read 24 books", "Save $5,000", "Raise my average to 4", "Get to 90% attendance"):
        add(goal_store, title)
    said_by(shell, capsys, f"log {words}", 1)
    for goal in goal_store.goals():
        assert goal_store.entries(goal["id"]) == []


def test_large_and_negative_amounts_where_they_make_sense(shell, goal_store, capsys):
    add(goal_store, "Get 5 billion views")
    add(goal_store, "Raise my balance to 4")
    assert "2,000,000,000 of" in said_by(shell, capsys, "log views 2000000000")
    assert "-3" in said_by(shell, capsys, "log balance -3")


@pytest.mark.parametrize("width", [50, 40])
def test_no_printed_line_breaks_within_a_word(shell, goal_store, monkeypatch, no_terminal, capsys, width):
    title = "Practise the songs that everybody likes to hear on evenings"
    asked = type_in(monkeypatch, "")
    shown(shell, monkeypatch, capsys, width, f"add {title} 5x a week\nRead 20 books by end of year")
    assert cell_len(asked[0]) <= width
    shown(shell, monkeypatch, capsys, width, "done songs")
    shown(shell, monkeypatch, capsys, width, "drop songs")
    shown(shell, monkeypatch, capsys, width, "undo")
    no_terminal()
    shown(shell, monkeypatch, capsys, width, f"add {title} 4x a week\nLearn piano (scales, one sonata, a duet)")


def test_a_finished_goal_can_be_opened_again(shell, goal_store, capsys):
    add(goal_store, "Plant a tree")
    said_by(shell, capsys, "done tree")
    assert "goals open <n>" in said_by(shell, capsys, "all") and "goals open 1" in said_by(shell, capsys, "tree")
    assert "Open again: Plant a tree" in said_by(shell, capsys, "open tree")
    assert goal_store.goals()[0]["id"] == 1
    assert "No finished" in said_by(shell, capsys, "open tree", 1)
    said_by(shell, capsys, "drop 1")
    add(goal_store, "Plant a tree")
    assert "open already" in said_by(shell, capsys, "open 1", 1)


def test_the_same_title_with_another_date_is_saved_too(shell, goal_store, monkeypatch, no_terminal, capsys):
    pasted = "add Run 100 km in May\nRun 100 km in June\nrun 100 km in May\nSwim daily"
    asked = type_in(monkeypatch, "")
    said = said_by(shell, capsys, pasted)
    assert "3 the same as line 1: run 100 km" in said and "all 3" in asked[0]
    assert "Saved 3" in said and "left out 1: run 100 km" in said
    assert [goal["due"] for goal in goal_store.goals()] == [date(2027, 5, 31), date(2027, 6, 30), None]
    no_terminal()
    again = said_by(shell, capsys, pasted)
    assert "Nothing new was saved" in again and len(goal_store.goals()) == 3
    assert "already there: 1 Run 100 km " in again and "already there: 2 Run 100 km " in again and "To change it" not in again
    assert "To change it: goals edit" in said_by(shell, capsys, "add Run 100 km in July")


@pytest.mark.parametrize(("words", "value", "day"), [
    ("31 dec 2026", 1, date(2026, 12, 31)), ("31 dec", 1, date(2026, 12, 31)), ("2 31 dec 26", 2, date(2026, 12, 31)),
    ("31 on dec 26", 31, date(2026, 12, 26)), ("dec 31 26", 1, date(2026, 12, 31)), ("1 jan 27", 1, date(2027, 1, 1)),
    ("5 dec 27", 5, date(2026, 12, 27)), ("74 dec 26", 74, date(2026, 12, 26)), ("2 12/28", 2, date(2026, 12, 28)),
    ("1st of January", 1, date(2027, 1, 1)), ("3 the 1st of january 2027", 3, date(2027, 1, 1)),
    ("2 on 1/2", 2, TODAY), ("1/2", 1, TODAY), ("2 jan 1", 2, date(2027, 1, 1)),
])
def test_an_amount_and_a_day_are_kept_apart(shell, goal_store, capsys, words, value, day):
    add(goal_store, "Read 24 books", date(2026, 12, 1))
    said_by(shell, capsys, f"done books {words}")
    [entry] = goal_store.entries(1)
    assert (entry["value"], entry["day"]) == (value, day)


def test_two_readings_of_a_day_are_refused(shell, goal_store, no_terminal, capsys):
    add(goal_store, "Read 24 books", date(2026, 12, 1))
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    no_terminal()
    for verb in ("done", "log"):
        said = said_by(shell, capsys, f"{verb} books 31 dec 26", 1)
        assert "dec 31 2026" in said and "31 on dec 26" in said and goal_store.entries(1) == []
    # A habit has no number, so only the day can be meant.
    assert said_by(shell, capsys, "done swim 31 dec 26").startswith("Thu 31 Dec")


@pytest.mark.parametrize(("words", "wanted"), [
    ("average 74 1/2", "74.5"), ("average 5 1/3 yesterday", "5.333"), ("books 2 1/4", "2 on jan 4"),
    ("run 5 1/2", "5.5"), ("run 1 1/2 km", "1.5"), ("swim 2 1/4", "goals done 4 on jan 4"),
])
def test_a_fraction_is_no_day(shell, goal_store, no_terminal, capsys, words, wanted):
    add(goal_store, "Raise my average to 90", date(2026, 12, 1))
    add(goal_store, "Read 24 books", date(2026, 12, 1))
    add(goal_store, "Run 100 km", date(2026, 12, 1))
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    no_terminal()
    assert wanted in said_by(shell, capsys, f"log {words}", 1)
    for number in (1, 2, 3, 4):
        assert goal_store.entries(number) == []


def test_a_goals_number_before_a_day_is_no_fraction(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    said_by(shell, capsys, "done 1 1/2")
    assert goal_store.entries(1)[0]["day"] == TODAY


def test_the_command_after_how_much_keeps_the_day(shell, goal_store, no_terminal, capsys):
    add(goal_store, "Run 100 km", date(2026, 12, 1))
    no_terminal()
    said = said_by(shell, capsys, "log run 12/31", 1)
    assert "goals log 1 <number> on dec 31" in said
    said_by(shell, capsys, "log 1 31 on dec 31")
    assert (goal_store.entries(1)[0]["value"], goal_store.entries(1)[0]["day"]) == (31, date(2026, 12, 31))


@pytest.mark.parametrize(("title", "words", "value"), [
    ("Run 100 km", "5k", 5), ("Run 100 km", "5.5K", 5.5), ("Run 10000 km", "5k km", 5000), ("Save $9,000", "5k", 5000),
    ("Save $9,000", "$5k", 5000), ("Walk 90000 steps", "5k", 5000), ("Write 50000 words", "5k words", 5000),
    ("Row 100 miles", "5k", None), ("Read 24 books", "5k", None), ("Raise my average to 90", "5k", None),
    ("Save 5,000", "2k", 2000),
])
def test_what_5k_means(shell, goal_store, no_terminal, capsys, title, words, value):
    add(goal_store, title, date(2026, 12, 1))
    no_terminal()
    said = said_by(shell, capsys, f"log 1 {words}", 1 if value is None else 0)
    if value is None:
        assert "km" in said and "000" in said and goal_store.entries(1) == []
    else:
        assert goal_store.entries(1)[0]["value"] == value


@pytest.mark.parametrize("width", [50, 40])
def test_an_error_of_the_daemon_breaks_between_words(shell, goal_store, monkeypatch, capsys, width):
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    monkeypatch.setenv("COLUMNS", str(width))
    whole = "There is nothing left from the last day to take back."
    assert shell("undo") == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) > 1 and " ".join(" ".join(lines).split()) == whole
    for line in lines:
        assert cell_len(line) <= width


def test_opening_a_goal_is_taken_back_first(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week")
    add(goal_store, "Plant a tree")
    said_by(shell, capsys, "done swim")
    said_by(shell, capsys, "done tree")
    said_by(shell, capsys, "open tree")
    assert said_by(shell, capsys, "undo") == "Taken back: Plant a tree is done again."
    [goal] = goal_store.goals("done")
    assert goal["title"] == "Plant a tree" and goal["finished_at"] is not None and len(goal_store.entries(1)) == 1
    said_by(shell, capsys, "undo")
    assert "not logged any more" in said_by(shell, capsys, "undo") and goal_store.entries(1) == []


def test_undo_says_what_it_cannot_take_back(shell, goal_store, monkeypatch, capsys):
    type_in(monkeypatch, "", "")
    add(goal_store, "Swim 3x a week", date(2026, 12, 1))
    said_by(shell, capsys, "done swim")
    said_by(shell, capsys, "add Row 100 km")
    said = said_by(shell, capsys, "undo", 1)
    assert "Row 100 km" in said and "goals drop 2" in said and len(goal_store.entries(1)) == 1
    said_by(shell, capsys, "edit row Row 200 km")
    assert "goals edit 2 <words>" in said_by(shell, capsys, "undo", 1)
    assert shell("undo --json") == 1 and json.loads(capsys.readouterr().out)["undone"] is False
    assert len(goal_store.entries(1)) == 1 and goal_store.goals()[1]["target"] == 200


def test_a_second_undo_after_opening_takes_back_the_end(shell, goal_store, capsys):
    add(goal_store, "Plant a tree", date(2026, 12, 1))
    said_by(shell, capsys, "done tree")
    said_by(shell, capsys, "open tree")
    assert "is done again" in said_by(shell, capsys, "undo")
    assert "no longer done" in said_by(shell, capsys, "undo") and len(goal_store.goals()) == 1
    said = said_by(shell, capsys, "undo", 1)
    assert "nothing" in said and "was logged or changed" not in said


@pytest.mark.parametrize(("line", "value"), [
    ("done pies 2", 2), ("log pies 2", 2), ("log 2 pies", 2), ("done 2 pies", 2), ("log 1 2", 2), ("log bake 2", 2),
    ("log bake 2 pies 2", 2), ("done bake 2 pies", 1), ("done bake 2", 1), ("done pies", 1),
])
def test_a_number_equal_to_the_target_is_an_amount(shell, goal_store, no_terminal, capsys, line, value):
    add(goal_store, "Bake 2 pies")
    no_terminal()
    said_by(shell, capsys, line)
    assert goal_store.entries(1)[0]["value"] == value


def test_a_new_large_count_is_not_behind(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Row 500 km", date(2027, 1, 1))
    assert "0 of 500 · on pace" in "\n".join(shown(shell, monkeypatch, capsys, 80))


def test_an_edit_shows_the_whole_reading_and_what_goes(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Row 500 km by June")
    type_in(monkeypatch, "n")
    said = said_by(shell, capsys, "edit row Row 600 km")
    assert "Now: Row 500 km · 500 km by 30 Jun 2027" in said and "Then: Row 600 km · 600 km by 31 Dec 2027" in said
    add(goal_store, "Learn piano (scales, one sonata, a waltz)")
    goal_store.finish_step(goal_store.steps(2)[0]["id"], at(TODAY))
    type_in(monkeypatch, "n")
    said = said_by(shell, capsys, "edit piano Learn piano (a waltz, a duet)")
    assert "Now: Learn piano · 3 steps: scales, one sonata, a waltz" in said and "These steps go: one sonata Nothing" in said
    type_in(monkeypatch, "n")
    assert "steps go" not in said_by(shell, capsys, "edit piano Learn the organ")
    type_in(monkeypatch, "n")
    assert "These steps go: scales, one sonata, a waltz" in said_by(shell, capsys, "edit piano Practise piano 3x a week")


def test_a_past_week_is_shown_with_the_days_it_was_to_have(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Swim 2x a week", date(2026, 12, 14))
    [words] = goalreading.parse("Swim 4x a week", TODAY)
    goal_store.edit(1, words, at(date(2026, 12, 29)))
    page = "\n".join(shown(shell, monkeypatch, capsys, 80, "swim"))
    assert "0 of 2" in page.split("21 Dec")[1].split("\n")[0] and "0 of 4" in page.split("28 Dec")[1].split("\n")[0]


def test_a_resolution_with_a_date_shows_it(shell, goal_store, monkeypatch, capsys):
    add(goal_store, "Plant a tree by June")
    add(goal_store, "Learn piano (scales, one sonata) by June")
    listed = "\n".join(shown(shell, monkeypatch, capsys, 80))
    assert "open · by 30 Jun 2027" in listed and "0 of 2 · by 30 Jun 2027 · next: scales" in listed
    assert "\n".join(shown(shell, monkeypatch, capsys, 80, "piano")).count("by 30 Jun 2027") == 1


@pytest.mark.parametrize("change", ["UPDATE goals SET due = 'soon' WHERE id = 1", "UPDATE goal_entries SET day = 'soon'"])
def test_an_unreadable_day_is_said_plainly_and_the_goal_can_go(shell, goal_store, capsys, change):
    add(goal_store, "Row 500 km")
    add(goal_store, "Swim 3x a week")
    log(goal_store, 1, TODAY)
    goal_store._connection.execute(change)
    goal_store._connection.commit()
    for line in ("", "swim", "done swim", "drop row"):
        said = said_by(shell, capsys, line, 1)
        assert "Goal 1 could not be read" in said and "goals drop 1" in said and "soon" not in said and "iso" not in said
    assert "Dropped: Row 500 km" in said_by(shell, capsys, "drop 1")
    assert "Swim" in said_by(shell, capsys, "") and "Goal 1 could not be read" in said_by(shell, capsys, "all")
    assert "Swim" in said_by(shell, capsys, "swim")


def test_a_locked_database_says_that_nothing_was_logged(shell, goal_store, capsys):
    add(goal_store, "Swim 3x a week")
    goal_store._connection.execute("PRAGMA busy_timeout = 10")
    other = sqlite3.connect(paths.db_path())
    other.execute("BEGIN IMMEDIATE")
    try:
        for line in ("done swim", "drop swim"):
            assert "nothing was logged or changed" in said_by(shell, capsys, line, 1)
    finally:
        other.rollback()
        other.close()
    assert goal_store.entries(1) == [] and len(goal_store.goals()) == 1


def test_a_run_counts_as_cardio_and_undo_takes_back_both(shell, goal_store, capsys):
    run = add(goal_store, "Run 200 miles by 7/20/2027")
    cardio = add(goal_store, "Cardio 3x a week")
    swim = add(goal_store, "Swim 3x a week")
    assert shell("log run 4") == 0
    assert "That counts as cardio too. Cardio: 1 of 3" in " ".join(capsys.readouterr().out.split())
    assert len(goal_store.entries(cardio)) == 1 and goal_store.entries(swim) == []
    # A day counts once, and a second run alone is taken back alone.
    assert shell("log run 2") == 0
    assert "cardio" not in capsys.readouterr().out
    shell("undo")
    assert len(goal_store.entries(run)) == 1 and len(goal_store.entries(cardio)) == 1
    capsys.readouterr()
    shell("undo")
    assert "Its day of cardio went with it." in " ".join(capsys.readouterr().out.split())
    assert goal_store.entries(run) == [] and goal_store.entries(cardio) == []


def test_a_run_of_another_day_marks_that_day_and_a_correction_marks_none(shell, goal_store):
    run = add(goal_store, "Run 200 miles by 7/20/2027", date(2026, 12, 1))
    cardio = add(goal_store, "Cardio 3x a week", date(2026, 12, 1))
    assert shell("log run 5 yesterday") == 0
    [entry] = goal_store.entries(cardio)
    assert entry["day"] == goal_store.entries(run)[0]["day"] == TODAY - timedelta(days=1)
    assert shell("log run -1") == 0
    assert len(goal_store.entries(cardio)) == 1


@pytest.mark.parametrize(
    "words, counts",
    [
        ("Run 3x a week", True), ("Go for a run daily", True), ("Do 40 runs by 7/20/2027", True), ("Running 300 km by 7/20/2027", True),
        ("Run the shop 5x a week", False), ("Raise 100 dollars for the run", False), ("Swim 40 miles by 7/20/2027", False),
    ],
)
def test_what_is_a_run(words, counts):
    [goal] = goalreading.parse(words, TODAY)
    assert goals.is_run(goal) == counts
