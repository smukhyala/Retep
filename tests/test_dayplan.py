"""plan: what the person does today and when, and what agents could do. All of it is made up."""

import json

import pytest
from test_week import DAY, NOW, at, event, google, todo_item, work

from retep import client, commands, dayplan, jobcommands, today
from retep.jobcommands import AWAY


def item(number, title, due=None, **changes):
    return todo_item(number, title, due, category="Projects", project=None, job_id=None, is_new=0, created_at=NOW, state="open", **changes)


def split(answer, todos=(), offered=(), assignments=(), problems=None, now=NOW):
    found = {"jobs": [], "todos": list(todos), "canvas": {"assignments": list(assignments)}}
    if answer is not None:
        found["google"] = answer
    return dayplan.split(found, problems or {}, list(offered), now)


def times(plan):
    found = {}
    for mine in plan["yours"]:
        found[mine["title"]] = None if mine["start"] is None else ((mine["start"] - at(1, 0)) / 3600, (mine["end"] - at(1, 0)) / 3600)
    return found


def test_yours_go_into_the_gaps_between_events_in_the_order_they_are_due():
    calendar = google(event("Class", at(1, 15, 30), at(1, 17)))
    plan = split(calendar, [item(1, "Tomorrow thing", at(2, 12)), item(2, "Today thing (2h)", at(1, 23, 59))])
    # It is 14:10. The first gap has 75 minutes left, which is too short for two hours.
    assert times(plan) == {"Today thing (2h)": (17, 19), "Tomorrow thing": (14.25, 15.25)}


@pytest.mark.parametrize(
    ("title", "minutes"),
    [("Essay", 60), ("Call (30m)", 30), ("Read (1.5h)", 90), ("Read (2 hours)", 120), ("Mail (15 min)", 15), ("Buy 2h of parking", 60), ("Odd (0m)", 60), ("Trip (90h)", 60)],
)
def test_a_length_in_brackets_counts_and_else_it_is_an_hour(title, minutes):
    assert dayplan.minutes_of(title) == minutes


def test_what_has_no_room_is_said_and_not_dropped():
    calendar = google(event("Workshop", at(1, 14), at(1, 20)))
    plan = split(calendar, [item(1, "One", at(1, 23)), item(2, "Two", at(1, 23))])
    assert times(plan) == {"One": (20, 21), "Two": None}


def test_without_a_calendar_there_are_no_times():
    plan = split(None, [item(1, "One", at(1, 23))], problems={"google": "Google did not answer."})
    assert times(plan) == {"One": None} and "Google did not answer." in plan["notices"][0]


def test_what_agents_can_do_is_theirs_and_not_yours():
    fix = item(1, "Fix the login", at(1, 23))
    mail = item(2, "Email Sam the plots", at(1, 23))
    plan = split(google(), [fix, mail], offered=[fix, mail])
    assert [one["id"] for one in plan["agents"]] == [1]
    assert list(times(plan)) == ["Email Sam the plots"]


def test_only_what_is_near_is_yours_and_a_free_day_is_filled_a_little():
    todos = [item(1, "Due in five days", NOW + 5 * DAY), item(2, "Someday"), item(3, "Bob owes me"), item(4, "Old", NOW - 30 * DAY)]
    todos[2]["category"] = "Waiting on"
    plan = split(google(), todos)
    assert list(times(plan)) == ["Due in five days", "Someday"]
    many = []
    for number in range(9):
        many.append(item(number, f"Now {number}", at(1, 23)))
    many.append(item(20, "Someday"))
    assert "Someday" not in times(split(google(), many))


def test_canvas_work_that_is_not_on_the_list_counts_too():
    plan = split(google(), assignments=[work("Essay", at(2, 17))])
    assert list(times(plan)) == ["Essay (MATH 1)"]


@pytest.fixture
def shell(monkeypatch, capsys):
    posted = []
    fix = item(1, "Fix the login", at(1, 23))
    fix["project"] = "app"
    tests = item(2, "Add tests")
    tests["project"] = "app"

    class Daemon:
        def get(self, path, timeout=0):
            assert path == "/night"
            return {"night": None, "offered": [fix, tests]}

        def post(self, path, body=None, timeout=0):
            posted.append((path, body))
            if path == "/jobs" and body["prompt"].startswith("Fix"):
                raise client.RequestFailed("No agent may work there.")
            return {"job": {"id": "a1b2c3"}}

    found = {"jobs": [], "todos": [fix, tests, item(3, "Write the essay", at(1, 23))], "google": google()}
    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(commands.launcher, "ensure_running", lambda *given, **named: None)
    monkeypatch.setattr(commands.launcher, "check_version", lambda: None)
    monkeypatch.setattr(today, "read", lambda only=None: (found, {}))
    monkeypatch.setattr(dayplan.time, "time", lambda: NOW)
    monkeypatch.setenv("COLUMNS", "120")

    def run(*words, typed=None, code=0):
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda: typed is not None)
        monkeypatch.setattr("builtins.input", lambda question="": typed)
        assert commands.dispatch("plan", list(words)) == code
        said = capsys.readouterr()
        return said.out + said.err

    run.posted = posted
    return run


def test_it_shows_both_lists_and_starts_nothing_by_itself(shell):
    said = shell()
    assert "YOURS" in said and "14:15–15:15" in said and "Write the essay" in said
    assert "YOUR AGENTS" in said and "Fix the login" in said and "Add tests" in said
    assert shell.posted == [] and "Nothing was started" in shell(typed="n") and shell.posted == []


def test_enter_starts_a_team_for_each_and_one_that_is_refused_stops_no_other(shell):
    said = shell(typed="", code=1)
    assert "No agent may work there." in said and "retep watch a1b2c3" in said
    [first, second, noted] = shell.posted
    assert first[1]["prompt"] == "Fix the login" + AWAY and second[1]["team"] is True and second[1]["profile"] == "edit"
    assert noted == ("/todos/2/change", {"job_id": "a1b2c3"})


def test_numbers_start_only_those(shell):
    shell(typed="2")
    assert [body["prompt"] for path, body in shell.posted if path == "/jobs"] == ["Add tests" + AWAY]


def test_json_starts_nothing(shell):
    answer = json.loads(shell("--json", typed=""))
    assert len(answer["agents"]) == 2 and shell.posted == []
