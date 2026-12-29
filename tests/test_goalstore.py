"""The goals in the database. All that is stored here is made up."""

import math
import time
from datetime import date, datetime, timedelta

import pytest

from retep import goalreading, goalstore
from retep.goalstore import GoalStore

TODAY = date(2026, 12, 28)


def at(day: date, hour: int = 12) -> float:
    return datetime(day.year, day.month, day.day, hour).timestamp()


NOW = at(TODAY)


@pytest.fixture
def store(tmp_path):
    made = GoalStore(tmp_path / "retep.db")
    yield made
    made.close()


def add(store, words: str, now: float = NOW) -> dict:
    [goal] = goalreading.parse(words, TODAY)
    return store.add(goal, now)


def values(store, goal_id: int) -> list[tuple]:
    found = []
    for entry in store.entries(goal_id):
        found.append((entry["day"], entry["value"]))
    return found


def step_names(store, goal_id: int) -> list[tuple]:
    found = []
    for step in store.steps(goal_id):
        found.append((step["title"], step["done_at"] is not None))
    return found


def test_a_goal_comes_back_as_it_was_read(store):
    made = add(store, "Read 20 books by end of year")
    assert (made["title"], made["kind"], made["target"], made["unit"]) == ("Read 20 books", "count", 20, "books")
    assert (made["due"], made["added"], made["state"]) == (date(2027, 12, 31), TODAY, "active")
    assert store.goals() == [made]
    piano = add(store, "Learn piano (scales, one sonata)")
    assert piano["due"] is None and step_names(store, piano["id"]) == [("scales", False), ("one sonata", False)]


def test_what_is_stored_stays(tmp_path):
    first = GoalStore(tmp_path / "retep.db")
    made = add(first, "Swim 3x a week")
    first.log(made["id"], TODAY, 1, NOW)
    first.close()
    second = GoalStore(tmp_path / "retep.db", read_only=True)
    assert second.goals() == [made] and values(second, made["id"]) == [(TODAY, 1)]
    second.close()


def test_move(store):
    made = add(store, "Plant a tree")
    assert store.move(made["id"], "done", NOW)["finished_at"] == NOW
    assert store.goals() == [] and store.goals("done")[0]["id"] == made["id"]
    assert store.move(made["id"], "dropped", NOW)["state"] == "dropped"
    assert len(store.goals(None)) == 1
    assert store.move(made["id"], "active", NOW)["finished_at"] is None
    with pytest.raises(ValueError, match="not a state"):
        store.move(made["id"], "gone", NOW)
    with pytest.raises(ValueError, match="no goal 99"):
        store.move(99, "done", NOW)


def test_a_habit_counts_a_day_once(store):
    made = add(store, "Swim 3x a week")
    assert store.log(made["id"], TODAY, 1, NOW)["value"] == 1
    assert store.log(made["id"], TODAY, 1, NOW) is None
    assert store.log(made["id"], TODAY - timedelta(days=1), 4, NOW)["value"] == 1
    assert values(store, made["id"]) == [(TODAY - timedelta(days=1), 1), (TODAY, 1)]


def test_the_days_that_can_be_logged(store):
    made = add(store, "Row 500 km")
    assert store.log(made["id"], TODAY - timedelta(days=31), 5, NOW) is not None
    with pytest.raises(ValueError, match="not come yet"):
        store.log(made["id"], TODAY + timedelta(days=1), 5, NOW)
    with pytest.raises(ValueError, match="31 days"):
        store.log(made["id"], TODAY - timedelta(days=32), 5, NOW)
    assert len(store.entries(made["id"])) == 1


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_only_numbers_are_logged(store, value):
    made = add(store, "Get to 70 kg")
    with pytest.raises(ValueError, match="not a number"):
        store.log(made["id"], TODAY, value, NOW)
    assert store.entries(made["id"]) == []


def test_a_count_takes_a_correction_but_stays_above_nothing(store):
    made = add(store, "Row 500 km")
    store.log(made["id"], TODAY, 5, NOW)
    store.log(made["id"], TODAY, -2, NOW)
    with pytest.raises(ValueError, match="below 0"):
        store.log(made["id"], TODAY, -4, NOW)
    store.log(made["id"], TODAY, -3, NOW)
    assert values(store, made["id"]) == [(TODAY, 5), (TODAY, -2), (TODAY, -3)]


def test_what_has_no_number_is_not_logged(store):
    made = add(store, "Plant a tree")
    with pytest.raises(ValueError, match="no number"):
        store.log(made["id"], TODAY, 1, NOW)
    swim = add(store, "Swim 3x a week")
    with pytest.raises(ValueError, match="goals done"):
        store.log(swim["id"], TODAY, 0, NOW)


def test_steps(store):
    made = add(store, "Learn piano")
    store.add_step(made["id"], "scales", NOW)
    second = store.add_step(made["id"], "  one\x1b sonata ", NOW)
    assert step_names(store, made["id"]) == [("scales", False), ("one sonata", False)]
    assert store.finish_step(second["id"], NOW)["done_at"] == NOW
    assert store.finish_step(second["id"], NOW) is None
    with pytest.raises(ValueError, match="no steps"):
        store.add_step(add(store, "Swim 3x a week")["id"], "a step", NOW)
    with pytest.raises(ValueError, match="needs a name"):
        store.add_step(made["id"], "  ", NOW)


def test_edit_keeps_the_history(store):
    made = add(store, "Row 500 km")
    store.log(made["id"], TODAY, 5, NOW)
    [words] = goalreading.parse("Row 600 km by June", TODAY)
    changed = store.edit(made["id"], words, NOW)
    assert (changed["title"], changed["target"], changed["due"]) == ("Row 600 km", 600, date(2027, 6, 30))
    assert (changed["added"], changed["id"]) == (TODAY, made["id"])
    assert values(store, made["id"]) == [(TODAY, 5)]


def test_edit_keeps_finished_steps(store):
    made = add(store, "Learn piano (scales, one sonata, a waltz)")
    store.finish_step(store.steps(made["id"])[0]["id"], NOW)
    [words] = goalreading.parse("Learn the piano (A Waltz, a duet)", TODAY)
    store.edit(made["id"], words, NOW)
    assert step_names(store, made["id"]) == [("scales", True), ("a waltz", False), ("a duet", False)]
    [words] = goalreading.parse("Learn the organ", TODAY)
    store.edit(made["id"], words, NOW)
    assert len(store.steps(made["id"])) == 3


def test_undo_takes_back_the_last_of_any_goal(store):
    swim = add(store, "Swim 3x a week")
    piano = add(store, "Learn piano")
    store.add_step(piano["id"], "scales", NOW)
    store.log(swim["id"], TODAY, 1, NOW)
    store.finish_step(store.steps(piano["id"])[0]["id"], NOW + 1)
    taken = store.undo(NOW + 10)
    assert (taken["goal"]["id"], taken["what"], taken["step"]) == (piano["id"], "step", "scales")
    assert step_names(store, piano["id"]) == [("scales", False)]
    taken = store.undo(NOW + 10)
    assert (taken["goal"]["id"], taken["what"], taken["day"], taken["value"]) == (swim["id"], "entry", TODAY, 1)
    assert store.entries(swim["id"]) == [] and store.undo(NOW + 10)["what"] == "step added"


def test_undo_reaches_back_one_day(store):
    made = add(store, "Row 500 km")
    # Made now, though for an earlier day.
    store.log(made["id"], TODAY - timedelta(days=9), 5, NOW)
    assert store.undo(NOW + 86_401) is None
    assert store.undo(NOW + 86_399)["value"] == 5


def test_an_entry_stays_on_its_day_in_another_time_zone(store, monkeypatch):
    made = add(store, "Swim 3x a week")
    try:
        monkeypatch.setenv("TZ", "America/Los_Angeles")
        time.tzset()
        store.log(made["id"], TODAY, 1, at(TODAY, 23))
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        assert values(store, made["id"]) == [(TODAY, 1)] and store.goals()[0]["added"] == TODAY
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_goal_with_entries_keeps_its_kind(store):
    made = add(store, "Row 500 km")
    store.log(made["id"], TODAY, 5, NOW)
    [words] = goalreading.parse("Swim 3x a week", TODAY)
    with pytest.raises(ValueError, match=f"goals drop {made['id']}, then goals add") as caught:
        store.edit(made["id"], words, NOW)
    assert "\n" not in str(caught.value) and store.goals()[0]["title"] == "Row 500 km"
    store.undo(NOW)
    assert store.edit(made["id"], words, NOW)["kind"] == "habit"


@pytest.mark.parametrize("state", ["done", "dropped"])
def test_nothing_is_logged_for_a_finished_or_dropped_goal(store, state):
    made = add(store, "Row 500 km")
    store.move(made["id"], state, NOW)
    with pytest.raises(ValueError, match=state):
        store.log(made["id"], TODAY, 5, NOW)
    assert store.entries(made["id"]) == []


@pytest.mark.parametrize("state", ["done", "dropped"])
def test_undo_takes_back_a_goal_finished_or_dropped_last(store, state):
    made = add(store, "Row 500 km")
    store.log(made["id"], TODAY, 5, NOW)
    store.move(made["id"], state, NOW + 1)
    taken = store.undo(NOW + 10)
    assert (taken["what"], taken["goal"]["state"], taken["goal"]["finished_at"]) == (state, "active", None)
    assert values(store, made["id"]) == [(TODAY, 5)]
    assert store.undo(NOW + 10)["what"] == "entry"
    assert store.undo(NOW + 10)["what"] == "added"


def test_undo_gives_back_the_state_before(store):
    made = add(store, "Row 500 km")
    store.move(made["id"], "done", NOW)
    store.move(made["id"], "dropped", NOW + 1)
    # Saying it again changes nothing.
    store.move(made["id"], "dropped", NOW + 2)
    assert store.undo(NOW + 10)["goal"]["state"] == "done"
    assert store.undo(NOW + 10)["goal"]["state"] == "active"


def test_undo_leaves_an_old_move_and_takes_back_an_opening(store):
    made = add(store, "Row 500 km")
    store.move(made["id"], "done", NOW)
    assert store.undo(NOW + 86_401) is None
    store.move(made["id"], "active", NOW + 1)
    assert store.undo(NOW + 86_402) is None
    # Opening it is taken back too, and it is finished when it was before.
    assert store.undo(NOW + 10)["what"] == "active" and store.goals("done")[0]["finished_at"] == NOW
    assert store.undo(NOW + 10)["what"] == "done"


def test_undo_does_not_undo_an_edit(store):
    made = add(store, "Row 500 km")
    store.log(made["id"], TODAY, 5, NOW)
    [words] = goalreading.parse("Row 600 km", TODAY)
    store.edit(made["id"], words, NOW)
    refused = store.undo(NOW)
    assert (refused["what"], refused["undone"], refused["goal"]["id"]) == ("edited", False, made["id"])
    assert store.goals()[0]["target"] == 600 and len(store.entries(made["id"])) == 1


def test_an_open_goal_is_not_added_twice(store):
    made = add(store, "Plant a tree")
    assert add(store, "  plant   a TREE") is None
    assert store.titled("PLANT A  tree") == [made] and len(store.goals()) == 1
    store.move(made["id"], "done", NOW)
    assert store.titled("Plant a tree") == [] and add(store, "Plant a tree") is not None


def test_a_step_can_be_finished_for_an_earlier_day(store):
    made = add(store, "Learn piano (scales, one sonata)")
    swim = add(store, "Swim daily")
    store.log(swim["id"], TODAY, 1, NOW)
    step = store.steps(made["id"])[0]
    yesterday = TODAY - timedelta(days=1)
    assert date.fromtimestamp(store.finish_step(step["id"], NOW + 1, yesterday)["done_at"]) == yesterday
    moved = store.move(swim["id"], "done", NOW + 2, yesterday)
    assert date.fromtimestamp(moved["finished_at"]) == yesterday
    # Taken back in the order in which they were done, whatever their days.
    assert store.undo(NOW + 3)["what"] == "done" and store.undo(NOW + 3)["what"] == "step"
    assert store.undo(NOW + 3)["what"] == "entry"
    for day in (TODAY + timedelta(days=1), TODAY - timedelta(days=40)):
        with pytest.raises(ValueError):
            store.finish_step(step["id"], NOW, day)
        with pytest.raises(ValueError):
            store.move(swim["id"], "done", NOW, day)


def test_a_goal_is_not_opened_beside_one_with_its_title(store):
    made = add(store, "Plant a tree")
    store.move(made["id"], "dropped", NOW)
    add(store, "Plant a tree")
    with pytest.raises(ValueError, match="open already"):
        store.move(made["id"], "active", NOW)


def test_undo_never_reaches_past_what_it_cannot_take_back(store):
    swim = add(store, "Swim 3x a week")
    store.log(swim["id"], TODAY, 1, NOW)
    piano = add(store, "Learn piano (scales, one sonata)")
    for _ in range(2):
        refused = store.undo(NOW + 5)
        assert (refused["what"], refused["undone"], refused["goal"]["id"]) == ("added", False, piano["id"])
    store.finish_step(store.steps(piano["id"])[0]["id"], NOW)
    store.add_step(piano["id"], "a duet", NOW)
    assert store.undo(NOW + 5)["what"] == "step added"
    # Drop and open at the same moment, and each is taken back in turn.
    store.move(piano["id"], "dropped", NOW)
    store.move(piano["id"], "active", NOW)
    assert store.undo(NOW + 5)["goal"]["state"] == "dropped" and store.undo(NOW + 5)["goal"]["state"] == "active"
    assert store.undo(NOW + 5)["what"] == "step added"
    assert len(store.entries(swim["id"])) == 1 and step_names(store, piano["id"])[0] == ("scales", True)


def test_the_store_knows_the_days_a_habit_had_before(store):
    swim = add(store, "Swim 3x a week")
    [words] = goalreading.parse("Swim 5x a week", TODAY)
    store.edit(swim["id"], words, at(TODAY + timedelta(days=8)))
    store.edit(swim["id"], words, at(TODAY + timedelta(days=9)))
    assert store.goals()[0]["earlier_targets"] == [{"until": TODAY + timedelta(days=8), "target": 3}]


def test_nothing_to_log_is_said(store):
    made = add(store, "Row 500 km")
    with pytest.raises(ValueError, match="nothing to log"):
        store.log(made["id"], TODAY, 0, NOW)
    quiet = add(store, "Get to 0 cigarettes")
    assert store.log(quiet["id"], TODAY, 0, NOW)["value"] == 0


def test_an_unreadable_goal_can_be_dropped(store):
    made = add(store, "Row 500 km")
    store._connection.execute("UPDATE goals SET due = 'soon'")
    store._connection.commit()
    with pytest.raises(goalstore.Unreadable) as caught:
        store.goals()
    assert caught.value.goal_id == made["id"] and "soon" not in str(caught.value)
    with pytest.raises(goalstore.Unreadable):
        store.move(made["id"], "dropped", NOW)
    assert store.goals() == [] and store.plain(made["id"])["state"] == "dropped"
