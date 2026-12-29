"""A fortnight over the end of a year, as a person would live it. Every goal here is made up.

Each day is looked at in four places: the list, a goal's page, today and the evening. All of them
must say the same.
"""

import io
import json
from datetime import date, datetime, timedelta

import pytest
from rich.console import Console

from retep import daemon, goalcommands, goalreading, goalroutes, paths, today
from retep.goalstore import GoalStore

FIRST = date(2026, 12, 28)  # a Monday
SWIM, STRETCH, POEMS, PIANO = 1, 2, 3, 4


def at(day: date, hour: int = 12) -> float:
    return datetime(day.year, day.month, day.day, hour).timestamp()


@pytest.fixture
def goal_store(retep_home):
    made = GoalStore(paths.db_path())
    for words in ("Swim 3x a week", "Stretch daily", "Write 28 poems by 1/10", "Learn piano (scales, one sonata) by 1/6"):
        [goal] = goalreading.parse(words, FIRST)
        made.add(goal, at(FIRST, 8))
    yield made
    made.close()


def text_of(renderable) -> str:
    console = Console(width=80, color_system=None, record=True, file=io.StringIO())
    console.print(renderable)
    return console.export_text()


def line_with(text: str, word: str) -> str:
    """Return the only line with a word, or nothing if there is none."""
    found = ""
    for line in text.split("\n"):
        if word in line:
            assert not found, f"{word} is there twice"
            found = line
    return found


class Look:
    """What the four places say at seven in the evening of a day."""

    def __init__(self, store: GoalStore, day: date):
        now = at(day, 19)
        sent = []
        for goal in store.goals():
            sent.append(goalroutes.shown(store, goal, day))
        # As it comes over the wire.
        sent = json.loads(json.dumps(sent, default=str))
        self.progress = {}
        for goal in sent:
            self.progress[goal["id"]] = goal["progress"]
        self.listed = text_of(goalcommands.render_goals({"goals": sent}, now, 80))
        self.pages = {}
        for goal in sent:
            entries = json.loads(json.dumps(store.entries(goal["id"]), default=str))
            self.pages[goal["id"]] = text_of(goalcommands._render_page({**goal, "entries": entries}, day))
        chosen = today.pick({"jobs": [], "goals": sent}, now)
        self.today = text_of(today.render_today(chosen, {}, now, 80))
        self.evening = daemon._open_habits(store, now)

    def agree(self, day: date) -> None:
        """Check that all places say the same of each goal."""
        for number, name in ((SWIM, "Swim"), (STRETCH, "Stretch")):
            progress = self.progress[number]
            squares = ""
            for done in progress["week"]:
                squares += {None: "·", True: "■", False: "□"}[done] + " "
            assert squares.strip() in line_with(self.listed, f"  {name}"), day
            monday = day - timedelta(days=day.weekday())
            this_week = line_with(self.pages[number], f"  {monday.day} {monday.strftime('%b')}  ")
            assert squares.strip() in this_week and f"{progress['done_this_week']} of" in this_week, day
            assert ("needed today" in line_with(self.today, name)) == progress["needs_today"] == (name in self.evening), day
        poems = self.progress[POEMS]
        is_behind = poems["state"] == "behind"
        for text in (line_with(self.listed, "Write 28 poems"), self.pages[POEMS].split("\n")[1]):
            assert f"{poems['value']:g} of 28" in text and ("behind" in text) == is_behind, day
        assert (f"{poems['behind']} behind" in line_with(self.today, "Write 28 poems")) == is_behind, day


def test_a_fortnight_over_the_end_of_the_year(goal_store):
    store = goal_store
    streaks = []
    states = []
    squares = {}
    for number in range(14):
        day = FIRST + timedelta(days=number)
        # A daily habit, missed on Saturday 2 January and said on Monday the 4th.
        if day != date(2027, 1, 2):
            store.log(STRETCH, day, 1, at(day, 9))
        if day == date(2027, 1, 4):
            before = Look(store, day)
            assert before.progress[STRETCH]["streak"] == 2, "Sunday and today, as Saturday is missing"
            store.log(STRETCH, date(2027, 1, 2), 1, at(day, 10))
        # Three swims in the first week, the last of them at its end, and two in the second.
        if day in (date(2026, 12, 29), date(2027, 1, 1), date(2027, 1, 3), date(2027, 1, 5), date(2027, 1, 9)):
            store.log(SWIM, day, 1, at(day, 9))
        # Two poems a day, none from Friday to Monday, and all the rest at the end.
        if day <= date(2026, 12, 31) or date(2027, 1, 5) <= day <= date(2027, 1, 9):
            store.log(POEMS, day, 2, at(day, 9))
        if day == date(2027, 1, 10):
            store.log(POEMS, day, 10, at(day, 9))
        if day == date(2026, 12, 30):
            store.finish_step(store.steps(PIANO)[0]["id"], at(day, 9))
        look = Look(store, day)
        look.agree(day)
        streaks.append(look.progress[STRETCH]["streak"])
        states.append(look.progress[POEMS]["state"])
        squares[day] = look.progress[SWIM]["week"]
        piano = line_with(look.listed, "Learn piano")
        if day < date(2026, 12, 30):
            assert "0 of 2 · by 6 Jan 2027 · next: scales" in piano
        elif day <= date(2027, 1, 6):
            assert "1 of 2 · by 6 Jan 2027 · next: one sonata" in piano and "Learn piano" not in look.today
        else:
            assert "the date has passed" in piano and "date passed" in line_with(look.today, "Learn piano")

    # Once the late entry was made, nothing is missing.
    assert streaks == [1, 2, 3, 4, 5, 5, 1, 8, 9, 10, 11, 12, 13, 14]
    # The year ends within a week: its days stay together, and the next Monday starts afresh.
    assert squares[date(2027, 1, 3)] == [False, True, False, False, True, False, True]
    assert squares[date(2027, 1, 4)] == [False, None, None, None, None, None, None]
    # The gap grows from 2 January. With a week or less to go, the pace is by the day, and it is told.
    assert states == ["ahead"] * 4 + ["on_pace"] * 3 + ["behind"] * 6 + ["met"]
    last = Look(store, date(2027, 1, 10))
    assert last.evening == ["Swim"] and "2 of 3 this week" in line_with(last.listed, "  Swim")
    assert "3 of 3" in line_with(last.pages[SWIM], "  28 Dec  ") and "2 of 3" in line_with(last.pages[SWIM], "  4 Jan  ")
    assert Look(store, date(2027, 1, 11)).progress[SWIM]["streak"] == 0
