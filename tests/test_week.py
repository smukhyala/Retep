import json
import time
from datetime import datetime

import pytest
from rich.console import Console

from retep import client, github, week

DAY = 86400


def at(day, hour, minute=0):
    """A time in the week that begins on Monday, 1 June 2026."""
    return datetime(2026, 6, day, hour, minute).timestamp()


NOW = at(1, 14, 10)


def event(title, start, end, all_day=False, place=""):
    return {"ref": "aaaaaa", "account": "me@example.com", "title": title, "start": start, "end": end, "all_day": all_day, "place": place}


def google(*events, **changes):
    account = {"account": "me@example.com", "error": None, "read_at": NOW - 5, "capped": False, "mail_only": False, **changes}
    return {"accounts": [account], "error": None, "events": list(events), "mail": [], "course_mail": []}


def work(name, due_at, **changes):
    return {"name": name, "course": "MATH 1", "due_at": due_at, "missing": False, "elsewhere": False, "url": "https://c/" + name, **changes}


def todo_item(number, title, due, **changes):
    return {"id": number, "title": title, "due": due, "found_due": due, "source": "you", "source_key": None, **changes}


def lay_out(answer, todos=(), assignments=(), problems=None, now=NOW):
    found = {"jobs": [], "todos": list(todos), "canvas": {"assignments": list(assignments)}}
    if answer is not None:
        found["google"] = answer
    return week.lay_out(found, problems or {}, now)


def show(laid_out, now=NOW):
    console = Console(width=140, color_system=None, record=True)
    console.print(week.render_week(laid_out, now))
    return console.export_text()


def section(text, start, end):
    return text[text.index(start) : text.index(end)]


def test_each_day_has_its_events_and_what_is_due_by_the_clock():
    essay = work("Essay", at(2, 17))
    todos = [
        todo_item(4, "Essay (MATH 1)", essay["due_at"], source="canvas", source_key=essay["url"]),
        todo_item(5, "Send the form", at(2, 23, 59)), todo_item(6, "Old thing", at(1, 9) - 3 * DAY),
        todo_item(7, "No day", None), todo_item(8, "Far", at(20, 12)),
        todo_item(9, "Canvas next Monday", at(8, 10), source="canvas", source_key="https://c/gone"),
    ]
    events = [
        event("Lecture", at(2, 10), at(2, 11), place="Room 2"), event("This morning", at(1, 8), at(1, 9)),
        event("Visit", at(2, 18), at(2, 19)), event("Eighth day", at(8, 9), at(8, 10)),
    ]
    found = lay_out(google(*events), todos, [essay])
    assert len(found["days"]) == 7 and found["days"][0]["date"] == "2026-06-01" and found["days"][6]["date"] == "2026-06-07"
    text = show(found)
    tuesday = section(text, "TOMORROW, TUESDAY, 2 JUN", "WEDNESDAY, 3 JUN")
    places = [tuesday.index(part) for part in ("10:00–11:00", "due 17:00", "18:00–19:00", "Send the form · to-do 5", "free")]
    assert places == sorted(places)
    assert "Lecture · Room 2" in tuesday and "Essay (MATH 1) · to-do 4" in tuesday
    assert text.count("Essay") == 1 and "Old thing" in section(text, "LATE", "TODAY, MONDAY, 1 JUN")
    assert "Canvas next Monday" in text[text.index("JUST AFTER") :], "what `today` calls due this week is never left out"
    for absent in ("This morning", "Eighth day", "No day", "Far", "Problem"):
        assert absent not in text


def test_free_time_is_what_events_leave_of_the_day():
    events = [
        event("Call", at(1, 14), at(1, 15)), event("Class", at(2, 10), at(2, 12)), event("Overlap", at(2, 11), at(2, 13)),
        event("Soon after", at(2, 13, 30), at(2, 14)), event("Holiday", at(3, 0), at(4, 0), all_day=True),
        event("Trip", at(4, 12), at(6, 12)),
    ]
    found = lay_out(google(*events))
    free = [day["free"] for day in found["days"]]
    assert free[0] == [(at(1, 15), at(1, 21))], "what has passed of today is not free"
    assert free[1] == [(at(2, 9), at(2, 10)), (at(2, 14), at(2, 21))], "half an hour is too short"
    assert free[2] == [(at(3, 9), at(3, 21))]
    assert free[3] == [(at(4, 9), at(4, 12))] and free[4] == [] and free[5] == [(at(6, 12), at(6, 21))]
    text = show(found)
    assert "09:00–10:00, 14:00–21:00" in text and "All-day events do not count" in text
    friday = section(text, "FRIDAY, 5 JUN", "SATURDAY, 6 JUN")
    assert "still on" in friday and "Trip" in friday and "Nothing planned" not in friday
    assert "Nothing planned" in text[text.index("SUNDAY, 7 JUN") :]
    late = lay_out(google(), now=at(1, 22))
    assert late["days"][0]["free"] == []


def test_a_long_event_is_told_once_and_then_only_as_still_on():
    text = show(lay_out(google(event("Camp", at(1, 0), at(4, 0), all_day=True))))
    assert "Camp · until Wednesday, 3 Jun" in text
    assert text.count("still on") == 2 and "Camp" not in text[text.index("THURSDAY") :]


def test_what_is_both_an_event_and_due_shows_once():
    todos = [
        todo_item(4, "Essay (MATH 1)", at(2, 23, 59), source="canvas", source_key="https://c/Essay"),
        todo_item(5, "Dentist", at(3, 23, 59)), todo_item(6, "Quiz 2 (MATH 1)", at(4, 11), source="canvas"),
        todo_item(7, "Pay rent", at(5, 23, 59)),
    ]
    events = [
        event("Essay [MATH 1]", at(2, 23, 59), at(2, 23, 59)), event("Dentist", at(3, 10), at(3, 11)),
        event("Quiz 2", at(4, 10), at(4, 11)), event("Quiz 1", at(4, 12), at(4, 13)),
        event("Pay rent", at(5, 0), at(6, 0), all_day=True),
    ]
    text = show(lay_out(google(*events, dict(events[1], account="school@example.edu")), todos))
    for name in ("Essay", "Dentist", "Quiz 2", "Quiz 1", "Pay rent"):
        assert text.count(name) == 1, name
    assert "Dentist · due this day · to-do 5" in text and "Quiz 2 · due 11:00 · to-do 6" in text
    assert "Pay rent · to-do 7" in text


@pytest.mark.parametrize(
    ("answer", "problems", "said"),
    [
        (None, {"google": "It did not answer."}, "could not be read, so events and free time are missing: It did not answer."),
        ({**google(), "accounts": []}, {}, "No calendar is connected"),
        (google(mail_only=True), {}, "No calendar is connected"),
        (google(read_at=None, error="Sign in again."), {}, "me@example.com could not be read, so its events and your free time are missing: Sign in again."),
        (google(read_at=NOW - 3 * DAY, error="Offline."), {}, "last read 3 days ago, and may have changed: Offline."),
    ],
)
def test_without_the_calendar_no_day_is_called_free(answer, problems, said):
    found = lay_out(answer, [todo_item(5, "Send the form", at(2, 23, 59))], problems=problems)
    text = show(found)
    assert said in text and text.index(said) < text.index("TODAY")
    assert "Send the form" in text and "Nothing planned" not in text and "free  " not in text
    for day in found["days"]:
        assert day["free"] is None


def test_an_older_calendar_is_shown_with_its_age():
    lecture = event("Lecture", at(2, 10), at(2, 11))
    text = show(lay_out(google(lecture, read_at=NOW - 7200, error="Offline.")))
    assert "last read 2 hours ago, and may have changed: Offline." in text and "Lecture" in text and "free" in text
    # After a restart without a network, only the whole answer has the error.
    text = show(lay_out({**google(lecture, read_at=NOW - 7200), "error": "Offline."}))
    assert "last read 2 hours ago" in text
    text = show(lay_out(google(lecture, read_at=None, error="Gmail is off.")))
    assert "may be out of date: Gmail is off." in text and "Lecture" in text


def test_a_source_of_deadlines_that_fails_is_named():
    text = show(lay_out(google(), problems={"canvas": "no token", "todos": "It failed."}))
    assert "Problem with Canvas, so something due may be missing: no token" in text
    assert "Problem with your to-do list" in text and "Nothing planned" not in text


def test_the_command_asks_only_what_it_shows(monkeypatch, capsys):
    now = time.time()
    asked = []

    class Daemon:
        def get(self, path):
            asked.append(path)
            answers = {
                "/jobs": {"jobs": []}, "/todos": {"items": [todo_item(5, "Send the form", now + 60)]},
                "/canvas": {"site": None, "assignments": [], "error": None, "checked_at": None},
            }
            return answers[path]

        def post(self, path, body=None, timeout=0):
            asked.append(path)
            return google(read_at=now)

    def unwanted():
        raise AssertionError("GitHub was asked")

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(github, "my_pulls", unwanted)
    assert week.run_week([], True) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["notices"] == [] and len(answer["days"]) == 7
    assert sorted(asked) == ["/canvas", "/google/refresh", "/jobs", "/todos"]
    assert week.run_week([], False) == 0
    assert "Send the form" in capsys.readouterr().out
    with pytest.raises(week.commands.UsageError):
        week.run_week(["next"], False)
