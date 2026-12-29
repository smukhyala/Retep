"""The one reminder a day, also of habits. Every goal and to-do here is made up."""

import logging
import socket
from datetime import date, datetime

import pytest
from phone_stand_ins import StandInAwake, StandInInbox

from retep import daemon, goalreading, paths
from retep.config import Config
from retep.evening import Evening, words
from retep.goalstore import GoalStore
from retep.notifier import Notifier

WEDNESDAY = date(2026, 12, 30)
AT = datetime(2026, 12, 30, 19, 5).timestamp()


def due(title, when="tomorrow"):
    return {"title": title, "when": when, "due": datetime(2026, 12, 31, 12).timestamp()}


def nothing(now):
    return []


def named(*titles):
    return lambda now: list(titles)


def test_habits_alone_are_named_kindly(retep_home):
    assert Evening(nothing, named("Swim", "Piano practice")).look(AT, 19) == (
        "Your habits today", "Still open today: Swim, Piano practice. See: retep goals",
    )


def test_at_most_three_habits_are_named(retep_home):
    said = Evening(nothing, named("Swim", "Sing", "Stretch", "Floss", "Draw")).look(AT, 19)
    assert said[1] == "Still open today: Swim, Sing, Stretch and 2 more. See: retep goals"


def test_habits_and_what_is_due_are_one_notification(retep_home):
    title, text = Evening(lambda now: [due("Send the form")], named("Swim")).look(AT, 19)
    assert title == "1 thing still open, due by tomorrow night"
    assert text == "Send the form (tomorrow). Still open today: Swim. See: retep todo, retep goals"


def test_long_titles_leave_room_for_the_habits_in_a_notification(retep_home):
    long = "A title that goes on and on for much longer than any notification has room for"
    items = [due(f"One. {long}", "tomorrow, 23:59"), due(f"Two. {long}", "tomorrow, 23:59"), due("Three")]
    habits = [f"Swim. {long}", f"Sing. {long}", f"Draw. {long}", "Floss"]
    text = words(items, habits)[1]
    assert len(text) <= 180
    for there in ("One.", "Two.", "and 1 more", "Swim.", "Sing.", "Draw.", "retep todo, retep goals"):
        assert there in text


def test_titles_are_cleaned_as_the_others_are(retep_home):
    text = Evening(nothing, named("Swim\x1b[2J\nfast‮")).look(AT, 19)[1]
    assert text == "Still open today: Swim[2J. See: retep goals"


def test_it_is_still_told_once_a_day(retep_home):
    evening = Evening(nothing, named("Swim"))
    assert evening.look(AT - 3600, 19) is None, "too early"
    assert evening.look(AT, 19) is not None
    assert evening.look(AT + 60, 19) is None
    assert evening.look(AT + 86400, 19) is not None


def test_without_habits_or_work_nothing_is_told(retep_home):
    assert Evening(nothing, nothing).look(AT, 19) is None


def test_nothing_is_read_or_told_with_notifications_off(jobs):
    asked = []
    told = []
    config = Config(roots=[], exclude=[])
    evening = Evening(nothing, lambda now: asked.append(now) or ["Swim"])
    notifier = Notifier(jobs, config, lambda *said: told.append(said), sessions=lambda: None, plans=list, evening=evening)
    notifier.look(AT)
    assert (asked, told) == ([], [])
    config.notify = True
    notifier.look(AT)
    assert len(told) == 1


def test_a_habit_logged_just_before_it_is_sent_is_not_named(store):
    goal_store = GoalStore(paths.db_path())
    for title in ("Swim daily", "Sing daily"):
        goal_store.add(goalreading.parse(title, date(2026, 12, 1))[0], AT - 86400 * 20)

    def slow(now):
        # The person logs one while what is due is still being looked up.
        goal_store.log(1, WEDNESDAY, 1, AT)
        return []

    said = Evening(slow, lambda now: daemon._open_habits(goal_store, now)).look(AT, 19)
    goal_store.close()
    assert said[1] == "Still open today: Sing. See: retep goals"


def test_only_habits_that_need_today_are_named(store):
    goal_store = GoalStore(paths.db_path())
    for words_of in ("Swim daily", "Sing 3x a week", "Read 20 books", "Learn to juggle", "Draw daily"):
        goal_store.add(goalreading.parse(words_of, date(2026, 12, 1))[0], AT - 86400 * 20)
    goal_store.move(5, "dropped", AT)
    assert daemon._open_habits(goal_store, AT) == ["Swim"]
    saturday = datetime(2027, 1, 2, 19).timestamp()
    assert daemon._open_habits(goal_store, saturday) == ["Swim"]
    sunday_and_two_to_go = datetime(2027, 1, 1, 19).timestamp()
    assert daemon._open_habits(goal_store, sunday_and_two_to_go) == ["Swim", "Sing"]
    goal_store.close()


def test_habits_that_cannot_be_read_hold_nothing_back(retep_home, caplog):
    def broken(now):
        raise ValueError("Could not read 'Swim in the quarry'")

    with caplog.at_level(logging.DEBUG):
        said = Evening(lambda now: [due("Send the form")], broken).look(AT, 19)
    assert said[1] == "Send the form (tomorrow). See: retep todo"
    assert "the goals could not be read" in caplog.text and "quarry" not in caplog.text


def test_the_daemon_gives_the_evening_its_habits(store, jobs, monkeypatch):
    goal_store = GoalStore(paths.db_path())
    goal_store.add(goalreading.parse("Swim daily", date(2026, 12, 1))[0], AT - 86400 * 20)
    goal_store.close()
    config = Config(roots=[], exclude=[])
    notifier = Notifier(jobs, config, lambda *said: None, sessions=lambda: None, plans=list)
    said = []

    class Server:
        def run(self, sockets):
            said.append(notifier.evening.look(AT, 19))

    monkeypatch.setattr(daemon, "Inbox", StandInInbox)
    monkeypatch.setattr(daemon, "KeepAwake", StandInAwake)
    monkeypatch.setattr(daemon, "_make_server", lambda app: Server())
    with socket.socket() as listener:
        daemon._serve_with_phone(store, config, None, jobs, notifier, listener)
    assert said == [("Your habits today", "Still open today: Swim. See: retep goals")]
