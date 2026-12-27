"""Deciding about to-dos one by one, and refusing a daemon of another version. All to-dos are made up."""

import json
import sqlite3
import time

import pytest
from test_todo import facts, finder, shell, thinker, todos, web, world  # noqa: F401
from test_upgrade import make_old

from retep import client, commands, home, jobcommands, launcher, todo, triage
from retep import config as settings
from retep.todostore import TodoStore

DAY = 86400


def work(number, due=None):
    return {"name": f"HW {number}", "course": "MATH 1", "url": f"https://c.example/{number}", "due_at": due, "missing": False, "elsewhere": False}


@pytest.fixture
def desk(shell, world, todos, monkeypatch):  # noqa: F811
    """One item of each kind that needs a decision, and two that do not."""
    now = time.time()
    world.config.canvas = "canvas.example.com"
    facts(world.store, "canvas.closed", {"courses": [], "addresses": []})
    facts(world.store, "canvas.assignment", work(5), work(6, now + DAY))
    todos.add("Pay the bill", "Personal", now, now - 2 * DAY)
    todos.add("Send Sam the plots", "Research", now, None, "mail", "mail:a1", "Plots · Sam")
    todos.add("Learn the capo song", "Personal", now - 30 * DAY)
    todos.add("Typed today", "Personal", now)
    todos.add("Export the invoices", "For Skydive", now - 30 * DAY)
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    return shell


def type_in(monkeypatch, *answers):
    waiting = list(answers)

    def read(question=""):
        if not waiting:
            raise EOFError
        return waiting.pop(0)

    monkeypatch.setattr("builtins.input", read)
    return waiting


def listed(shell, capsys):  # noqa: F811
    capsys.readouterr()
    assert shell("triage", ["--json"]) == 0
    found = []
    for entry in json.loads(capsys.readouterr().out)["entries"]:
        found.append((entry["kind"], entry["title"]))
    return found


def test_only_what_needs_a_decision_is_asked_about(desk, capsys):
    assert listed(desk, capsys) == [
        ("late", "Pay the bill"), ("new", "Send Sam the plots"), ("canvas", "HW 5 (MATH 1)"), ("stale", "Learn the capo song"),
    ]


def test_each_answer_counts_at_once_and_nothing_is_asked_twice(desk, todos, thinker, world, monkeypatch, capsys):  # noqa: F811
    type_in(monkeypatch, "d", "in 3 days", "k", "x")
    assert desk("triage", []) == 0
    said = capsys.readouterr().out
    assert "1 done, 1 given a date, 1 kept, 1 dropped." in said and "retep todo reopen 3" in said
    states = {}
    for item in [*todos.items(None), *todos.items("deleted")]:
        states[item["title"]] = (item["state"], item["due"] is not None)
    assert states["Pay the bill"][0] == "done" and states["Learn the capo song"][0] == "deleted"
    assert states["Send Sam the plots"] == ("open", True) and states["HW 5 (MATH 1)"] == ("open", False)
    assert listed(desk, capsys) == []
    assert thinker.prompts == [] and world.jobs.jobs() == [], "no model, and no agent"
    # What the person put on the list stays there, whatever Canvas says of its date.
    assert desk("todo", ["all"]) == 0 and "HW 5 (MATH 1)" in capsys.readouterr().out


def test_canvas_work_that_was_dropped_or_done_does_not_come_back(desk, web, world, capsys):  # noqa: F811
    for number, (action, state) in enumerate((("deleted", "deleted"), ("done", "done")), 7):
        url = f"https://c.example/{number}"
        facts(world.store, "canvas.assignment", work(5), work(number))
        answer = web.post("/todos/canvas", json={"url": url, "state": action})
        assert answer.json()["item"]["state"] == state
        assert ("canvas", f"HW {number} (MATH 1)") not in listed(desk, capsys)
    assert web.post("/todos/canvas", json={"url": "https://c.example/99", "state": "open"}).status_code == 400
    assert web.post("/todos/canvas", json={"url": "https://c.example/5", "state": "lost"}).status_code == 400


def test_skipping_stopping_and_not_understanding_change_nothing(desk, todos, monkeypatch, capsys):  # noqa: F811
    before = todos.items()
    left = type_in(monkeypatch, "what", "", "q", "d")
    assert desk("triage", []) == 0
    said = capsys.readouterr().out
    assert "Not understood" in said and "Nothing was changed. 3 not looked at yet" in said and left == ["d"]
    type_in(monkeypatch)
    assert desk("triage", []) == 0, "the input can end"
    after = [item for item in todos.items() if item["source"] != "canvas"]
    assert after == [item for item in before if item["source"] != "canvas"]


def test_a_whole_group_needs_a_yes(desk, todos, monkeypatch, capsys):  # noqa: F811
    now = time.time()
    todos.add("Water the plants", "Personal", now, now - 3 * DAY)
    type_in(monkeypatch, "x all", "n", "x all", "y", "q")
    assert desk("triage", []) == 0
    assert "2 dropped." in capsys.readouterr().out
    deleted = [item["title"] for item in todos.items("deleted")]
    assert deleted == ["Pay the bill", "Water the plants"]


def test_kept_items_rest_for_two_weeks_unless_they_become_late():
    now = 1_780_000_000.0
    item = {
        "id": 1, "title": "x", "category": "Personal", "state": "open", "due": None, "source": "you", "source_key": None,
        "about": "", "is_new": 0, "created_at": now - 90 * DAY, "found_due": None, "moved_by": None,
    }

    def kinds(kept, **changes):
        return [entry["kind"] for entry in triage.queue([{**item, **changes}], kept, [], now)]

    assert kinds({}) == ["stale"] and kinds({1: now - DAY}) == [] and kinds({1: now - 15 * DAY}) == ["stale"]
    assert kinds({1: now - 3 * DAY}, due=now - DAY) == ["late"], "it became late after that"
    assert kinds({1: now - DAY}, due=now - 3 * DAY) == [], "it was late then already"


def test_without_a_terminal_it_only_lists(desk, todos, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: False)
    before = len(todos.items())
    assert desk("triage", []) == 0
    said = capsys.readouterr().out
    assert "LATE" in said and "Pay the bill" in said and "run this in a terminal" in said
    assert len(todos.items()) in (before, before + 1)  # Dated Canvas work adds itself.
    assert desk("triage", ["now"]) == 2


def test_the_list_says_how_many_need_a_decision(desk, capsys):
    assert desk("todo", ["all"]) == 0
    assert "4 could use a quick decision: retep triage" in capsys.readouterr().out


@pytest.mark.parametrize("words", [["all"], []])
def test_looking_at_the_list_decides_nothing(desk, todos, world, capsys, words):  # noqa: F811
    """`todo all` once said "9 could use a quick decision", and triage then found none."""
    for number in range(8):
        todos.add(f"Answer letter {number}", "Personal", time.time(), None, ("mail", "granola")[number % 2], f"mail:b{number}")
    settings.save(world.config)  # The start screen reads it, and counts by itself.
    before = listed(desk, capsys)
    assert len(before) == 12
    for _ in range(2):
        assert desk("todo", words) == 0
        assert "12 could use a quick decision: retep triage" in capsys.readouterr().out
        assert listed(desk, capsys) == before
        assert home.read(time.time())["to_sort"] == 12
    # Only the word "new" goes, once everything was shown.
    marked = [item["title"] for item in todos.items() if item["is_new"] and item["source"] != "canvas"]
    assert len(marked) == (0 if words else 9)


def test_what_the_person_decided_elsewhere_is_not_asked_about(desk, todos, capsys):  # noqa: F811
    now = time.time()
    dated = todos.add("Book the room", "Personal", now, None, "mail", "mail:c1")
    back = todos.add("Call the bank", "Personal", now, None, "mail", "mail:c2")
    given = todos.add("Send the form", "Personal", now, now + 3 * DAY, "mail", "mail:c3")
    # An agent's job for it, which Retep may start by itself, is no decision of the person.
    helped = todos.add("Compare the prices", "Personal", now, None, "granola", "granola:c4")
    todos.change(helped["id"], job_id="aaaa01")
    assert desk("todo", ["assign", "date", str(dated["id"]), "tomorrow"]) == 0
    assert desk("todo", ["complete", str(back["id"])]) == 0 and desk("todo", ["reopen", str(back["id"])]) == 0
    asked = [title for kind, title in listed(desk, capsys) if kind == "new"]
    assert sorted(asked) == sorted(["Send Sam the plots", given["title"], helped["title"]])


@pytest.mark.parametrize("suggested", [True, False])
def test_the_suggested_day_or_none_is_a_choice_too(desk, todos, capsys, monkeypatch, suggested):  # noqa: F811
    """The stored days are the same before and after, so only the choice itself can tell."""
    now = time.time()
    day = todo.parse_date("in 3 days", now) if suggested else None
    words = time.strftime("%Y-%m-%d", time.localtime(day)) if suggested else "none"
    item = todos.add("Book the room", "Personal", now, day, "mail", "mail:c1")
    assert ("new", "Book the room") in listed(desk, capsys)
    assert desk("todo", ["assign", "date", str(item["id"]), words]) == 0
    stored = next(each for each in todos.items() if each["id"] == item["id"])
    assert stored["due"] == stored["found_due"] == day
    assert "Book the room" not in [title for _, title in listed(desk, capsys)]
    kinds = []
    for days in (2, 13, 20, 60):
        for entry in triage.queue(todos.items(None), todos.kept(), [], now + days * DAY):
            if entry["id"] == item["id"]:
                kinds.append((days, entry["kind"]))
    # Never found anew. It can become late, or be forgotten once its rest is over.
    assert kinds == ([(13, "late"), (20, "late"), (60, "late")] if suggested else [(20, "stale"), (60, "stale")])


def test_the_choice_of_a_day_is_saved_with_the_day_or_not_at_all(desk, todos, web):  # noqa: F811
    item = todos.add("Book the room", "Personal", time.time(), None, "mail", "mail:c1")
    before = snapshot(todos)
    break_at_the_last_step(todos)
    with pytest.raises(sqlite3.Error):
        web.post(f"/todos/{item['id']}/change", json={"due": time.time() + DAY, "category": "School"})
    assert snapshot(todos) == before
    todos._connection.execute("DROP TRIGGER broken")
    assert web.post("/todos/999/change", json={"no_due": True}).status_code == 400
    assert snapshot(todos) == before, "nothing is noted about an item that does not exist"


def test_only_a_day_from_the_person_counts_as_a_choice(desk, todos, web, finder, world):  # noqa: F811
    item = todos.add("Book the room", "Personal", time.time(), None, "mail", "mail:c1")
    for body in ({"category": "School"}, {"title": "Book a room"}, {"job_id": "aaaa01"}, {}):
        assert web.post(f"/todos/{item['id']}/change", json=body).status_code == 200
    # Canvas gives work a day, and then another one.
    for days in (2, 4):
        facts(world.store, "canvas.assignment", work(6, time.time() + days * DAY))
        finder.follow_canvas(time.time())
    assert todos.kept() == {}


def test_found_items_that_an_older_retep_had_shown_are_asked_about_once(tmp_path):
    """Version 8 took the mark "new" off as well, and did not store what was decided."""
    path = tmp_path / "older.db"
    make_old(path)
    now = 1_780_000_000.0
    with sqlite3.connect(path) as connection:
        for number, (source, due, found_due, state, by) in enumerate(
            [("mail", None, None, "open", None), ("granola", now + DAY, now + DAY, "open", None),
             ("mail", now + DAY, None, "open", None), ("mail", None, None, "open", "you"),
             ("mail", None, None, "done", "you"), ("paste", None, None, "open", None)]
        ):
            connection.execute(
                "INSERT INTO todos (title, category, state, due, source, source_key, about, is_new, can_research, created_at, found_due, moved_by)"
                " VALUES (?, 'School', ?, ?, ?, ?, '', 0, 0, ?, ?, ?)",
                (f"Found {number}", state, due, source, f"{source}:{number}", now - DAY, found_due, by),
            )
    connection.close()
    migrated = TodoStore(path)

    def new():
        entries = triage.queue(migrated.items(None), migrated.kept(), [], now)
        return [entry["title"] for entry in entries if entry["kind"] == "new"]

    try:
        assert sorted(new()) == ["Found 0", "Found 1"]
        for item in migrated.items():
            if item["title"] in ("Found 0", "Found 1"):
                # No day for the first and the suggested one for the second, as they have already.
                migrated.change(item["id"], decided_at=now, due=item["due"])
        assert new() == []
        # After the two weeks of rest it may count as forgotten, but never as new again.
        later = triage.queue(migrated.items(None), migrated.kept(), [], now + 20 * DAY)
        assert "new" not in [entry["kind"] for entry in later]
    finally:
        migrated.close()


def snapshot(todos):  # noqa: F811
    return [*todos.items(None), *todos.items("deleted")], todos.kept()


def break_at_the_last_step(todos):  # noqa: F811
    """Let the database refuse the last part of a decision, for as long as this trigger is there."""
    todos._connection.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON meta WHEN NEW.key LIKE 'todo kept:%'"
        " BEGIN SELECT RAISE(ABORT, 'made to fail'); END"
    )


@pytest.mark.parametrize("answer", ["friday", "d", "x", "k"])
def test_a_decision_is_saved_as_a_whole_or_not_at_all(world, todos, answer):  # noqa: F811
    now = time.time()
    todos.add("Pay the bill", "Personal", now, now - DAY)
    before = snapshot(todos)
    action, due, _ = triage.read_answer(answer, now)
    state = triage.STATES.get(action, "open")
    break_at_the_last_step(todos)
    with pytest.raises(sqlite3.Error, match="made to fail"):
        todos.decide(1, now, state, due)
    with pytest.raises(sqlite3.Error, match="made to fail"):
        todos.decide_canvas("HW 5", "https://c.example/5", "MATH 1", now, state, due)
    assert snapshot(todos) == before
    todos._connection.execute("DROP TRIGGER broken")
    assert todos.decide(1, now, state, due)["state"] == state


class Unsteady:
    """Passes requests on, but fails at one decision, before or after it is saved."""

    def __init__(self, real, number, error, saved):
        self.real, self.number, self.error, self.saved = real, number, error, saved

    def get(self, path, timeout=0):
        return self.real.get(path)

    def post(self, path, body=None, timeout=0):
        self.number -= 1
        if self.number != 0:
            return self.real.post(path, body)
        if self.saved:
            self.real.post(path, body)
        raise self.error


@pytest.mark.parametrize(
    "error, saved, code, told",
    [
        (client.RequestFailed("The disk is full."), False, 1, "Not saved: Water the plants: The disk is full."),
        (client.NoAnswer(), True, 3, "may or may not be saved: Water the plants"),
        (client.NoAnswer(), False, 3, "may or may not be saved: Water the plants"),
        (client.DaemonUnavailable(), False, 3, "Not saved, because Retep's daemon is gone: Water the plants"),
    ],
)
def test_a_group_that_fails_midway_says_what_was_saved(desk, todos, monkeypatch, capsys, error, saved, code, told):  # noqa: F811
    now = time.time()
    todos.add("Water the plants", "Personal", now, now - 3 * DAY)
    todos.add("Call the dentist", "Personal", now, now - 4 * DAY)
    real = client.Client()
    monkeypatch.setattr(client, "Client", lambda: Unsteady(real, 2, error, saved))
    type_in(monkeypatch, "in 3 days all", "y", "q")
    assert desk("triage", []) == code
    said = capsys.readouterr()
    late = {}
    for item in todos.items():
        late[item["title"]] = item["due"] < now if item["due"] else None
    assert told in said.err and late["Pay the bill"] is False and late["Water the plants"] is not saved
    if code == 1:
        assert "2 given a date." in said.out and late["Call the dentist"] is False
    else:
        assert "1 given a date. 5 not looked at yet" in said.out and late["Call the dentist"] is True


# A daemon of another version


@pytest.fixture
def older(monkeypatch):
    """A daemon that was started before an update. Returns what it was asked."""
    asked = []

    class Older:
        def get(self, path, timeout=0):
            asked.append(path)
            return {"ok": True, "pid": 5, "code": "older"}

        def post(self, path, body=None, timeout=0):
            asked.append(path)
            return {"job": {"id": "aaaa01", "state": "cancelled"}}

    monkeypatch.setattr(client, "Client", Older)
    monkeypatch.setattr(launcher, "is_running", lambda: True)
    return asked


@pytest.mark.parametrize(
    "words",
    [
        ["run", "app", "Fix it", "--model", "small"], ["run", "app", "Fix it"], ["resume", "aaaa01", "--after-reset"],
        ["jobs", "app"], ["jobs", "copies"], ["triage"], ["todo", "auto", "granola", "off"], ["triage", "--json"],
    ],
)
def test_a_daemon_of_another_version_is_asked_nothing_else(older, capsys, words):
    assert commands.dispatch(words[0], words[1:]) == 3
    said = capsys.readouterr()
    assert older == ["/health"] and said.out == ""
    assert "Nothing was done" in said.err and "retep daemon restart" in said.err and said.err.count("\n") == 1


def test_a_job_can_be_stopped_whatever_the_version(older):
    commands.dispatch("stop", ["aaaa01"])
    assert "/jobs/aaaa01/stop" in older


def test_only_commands_that_ask_the_daemon_first_are_guarded(monkeypatch):
    free = {name for name, command in commands.COMMANDS.items() if command.needs_daemon and command.any_version}
    assert free == {"stop"}


def test_an_update_while_the_interface_is_open_does_not_hide_a_difference(older, monkeypatch):
    own = launcher.own_version()
    monkeypatch.setattr(launcher, "code_version", lambda: "older")  # The files are now those of the daemon.
    assert launcher.own_version() == own
    with pytest.raises(launcher.OtherVersion):
        launcher.check_version()
