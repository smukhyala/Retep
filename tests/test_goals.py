"""How a goal stands. Every goal here is made up."""

from datetime import date, timedelta

import pytest

from retep import goalreading, goals

TODAY = date(2026, 12, 28)  # a Monday
YEAR_END = date(2027, 12, 31)


def one(words: str, today: date = TODAY) -> dict:
    [goal] = goalreading.parse(words, today)
    return goal


def goal(kind: str, target: float | None = None, due: date | None = None, added: date = TODAY, **more) -> dict:
    return {"title": "Made up", "kind": kind, "target": target, "unit": "", "due": due, "added": added, **more}


def logged(*days: date, value: float = 1.0) -> list[dict]:
    found = []
    for day in days:
        found.append({"day": day, "value": value})
    return found


def entry(day: date, value: float) -> dict:
    return {"day": day, "value": value}


# Added on 1 January 2027 and due ten days later: ten days, one unit a day.
ADDED = date(2027, 1, 1)


@pytest.mark.parametrize("day, value, state, behind", [
    (1, 0, "on_pace", 0),
    (1, 2, "ahead", 0),
    (6, 5, "on_pace", 0),
    (6, 4.5, "on_pace", 0),
    (6, 3, "behind", 2),
    (10, 9, "on_pace", 0),
    (10, 8, "behind", 1),
    (10, 10, "met", 0),
    (11, 9, "behind", 1),
])
def test_pace(day, value, state, behind):
    counted = goal("count", 10, date(2027, 1, 10), ADDED)
    found = goals.progress(counted, logged(ADDED, value=value), [], date(2027, 1, day))
    assert (found["state"], found["behind"], found["value"]) == (state, behind, value)
    assert found["fraction"] == min(value / 10, 1)


@pytest.mark.parametrize("target, due, needs", [
    (13, YEAR_END, "2 a month"),
    (150, YEAR_END, "3 a week"),
    (360, YEAR_END, "1 a day"),
    (500, YEAR_END, "10 a week"),
    (20, date(2027, 1, 1), "4 a day"),
])
def test_what_gets_there(target, due, needs):
    counted = goal("count", target, due, date(2026, 1, 1))
    assert goals.progress(counted, [], [], TODAY)["needs"] == needs


def test_a_count_never_goes_below_nothing():
    found = goals.progress(goal("count", 10, YEAR_END), logged(TODAY, value=-3), [], TODAY)
    assert (found["value"], found["fraction"], found["needs"]) == (0, 0, "")


def test_a_measure_goes_down_or_up():
    down = goal("measure", 70, date(2027, 1, 10), ADDED)
    nothing = goals.progress(down, [], [], ADDED)
    assert (nothing["state"], nothing["value"], nothing["fraction"]) == ("unstarted", None, None)
    # The start is the first by day, whatever was logged first.
    entries = [entry(date(2027, 1, 5), 74), entry(ADDED, 80)]
    found = goals.progress(down, entries, [], date(2027, 1, 6))
    assert (found["state"], found["value"], found["fraction"]) == ("ahead", 74, 0.6)
    found = goals.progress(down, entries, [], date(2027, 1, 9))
    assert (found["state"], found["behind"], found["needs"]) == ("behind", 2, "2 a day")
    for value in (70, 68):
        found = goals.progress(down, [*entries, entry(date(2027, 1, 9), value)], [], date(2027, 1, 9))
        assert (found["state"], found["fraction"]) == ("met", 1)
    up = goal("measure", 100, date(2027, 1, 10), ADDED)
    found = goals.progress(up, [entry(ADDED, 80), entry(date(2027, 1, 2), 60)], [], date(2027, 1, 2))
    assert (found["state"], found["fraction"]) == ("behind", 0)
    assert goals.progress(up, [entry(ADDED, 80), entry(date(2027, 1, 2), 120)], [], date(2027, 1, 2))["state"] == "met"


def test_a_measure_that_starts_at_its_target():
    same = goal("measure", 70, date(2027, 1, 10), ADDED)
    found = goals.progress(same, [entry(ADDED, 70)], [], ADDED)
    assert (found["state"], found["fraction"]) == ("met", 1)
    found = goals.progress(same, [entry(ADDED, 70), entry(date(2027, 1, 2), 72)], [], date(2027, 1, 8))
    assert (found["state"], found["fraction"], found["behind"]) == ("open", 0, 0)


def test_the_week_of_a_habit():
    days = logged(date(2026, 12, 28), date(2026, 12, 30))
    found = goals.progress(goal("habit", 3), days, [], date(2026, 12, 31))
    assert found["week"] == [True, False, True, False, None, None, None]
    assert (found["done_this_week"], found["value"], found["target"], found["state"]) == (2, 2, 3, "on_pace")
    met = goals.progress(goal("habit", 2), days, [], date(2026, 12, 31))
    assert (met["state"], met["fraction"]) == ("met", 1)


def test_an_entry_stays_on_its_day_when_today_is_earlier():
    """As after flying west: what was logged for a day is still shown on it."""
    found = goals.progress(goal("habit", 3), logged(date(2027, 1, 1)), [], date(2026, 12, 31))
    assert found["week"] == [False, False, False, False, True, None, None]


def test_a_streak_of_days():
    daily = goal("habit", 7)
    days = logged(date(2026, 12, 29), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2))
    # Today is not logged yet, which does not break it. The year turns.
    found = goals.progress(daily, days, [], date(2027, 1, 3))
    assert (found["streak"], found["streak_unit"]) == (3, "days")
    assert goals.progress(daily, days, [], date(2027, 1, 2))["streak"] == 3
    assert goals.progress(daily, days, [], date(2027, 1, 4))["streak"] == 0


def test_a_streak_of_days_over_a_change_of_the_clock():
    days = []
    for number in range(5):
        days.append(date(2027, 3, 12) + timedelta(days=number))
    assert goals.progress(goal("habit", 7), logged(*days), [], date(2027, 3, 16))["streak"] == 5


def test_a_streak_of_weeks():
    weekly = goal("habit", 2)
    days = logged(
        date(2026, 12, 14), date(2026, 12, 15),  # met
        date(2026, 12, 22),  # missed
        date(2026, 12, 29), date(2027, 1, 3),  # met, over the year's turn
        date(2027, 1, 4), date(2027, 1, 7),  # met
        date(2027, 1, 11),
    )
    found = goals.progress(weekly, days, [], date(2027, 1, 12))
    assert (found["streak"], found["streak_unit"]) == (2, "weeks")
    found = goals.progress(weekly, [*days, *logged(date(2027, 1, 12))], [], date(2027, 1, 12))
    assert found["streak"] == 3


@pytest.mark.parametrize("day, needs", [(1, False), (2, True), (3, False)])
def test_needs_today(day, needs):
    """Friday, Saturday and Sunday, with 1 of 3 done."""
    days = logged(date(2026, 12, 28))
    assert goals.progress(goal("habit", 3), days, [], date(2027, 1, day))["needs_today"] is needs


def test_needs_today_no_more_once_logged():
    days = logged(date(2026, 12, 28), date(2027, 1, 2))
    assert goals.progress(goal("habit", 3), days, [], date(2027, 1, 2))["needs_today"] is False


def test_steps():
    plain = goal("steps")
    found = goals.progress(plain, [], [], TODAY)
    assert (found["state"], found["fraction"], found["next_step"]) == ("open", None, None)
    assert goals.progress({**plain, "state": "done"}, [], [], TODAY)["state"] == "met"
    steps = [{"title": "scales", "done_at": 1.0}, {"title": "one sonata", "done_at": None}]
    found = goals.progress(plain, [], steps, TODAY)
    assert (found["state"], found["value"], found["target"], found["fraction"]) == ("open", 1, 2, 0.5)
    assert found["next_step"] == "one sonata"
    steps[1]["done_at"] = 2.0
    assert goals.progress(plain, [], steps, TODAY)["state"] == "met"


@pytest.mark.parametrize("day", [date(2026, 12, 29), date(2027, 1, 1), date(2027, 1, 3)])
def test_a_daily_habit_needs_today_after_missed_days(day):
    daily = goal("habit", 7)
    assert goals.progress(daily, [], [], day)["needs_today"] is True
    assert goals.progress(daily, logged(day), [], day)["needs_today"] is False


def test_a_habit_of_some_days_is_silent_once_the_week_cannot_be_met():
    assert goals.progress(goal("habit", 3), [], [], date(2027, 1, 2))["needs_today"] is False


WEDNESDAY = date(2026, 12, 30)


def test_the_week_a_habit_was_added_asks_no_more_than_its_days():
    """Added on a Wednesday, five days are left of a habit of 6."""
    six = goal("habit", 6, added=WEDNESDAY)
    found = goals.progress(six, [], [], WEDNESDAY)
    assert (found["needs_today"], found["target"]) == (True, 6)
    days = []
    for number in range(5):
        days.append(WEDNESDAY + timedelta(days=number))
    found = goals.progress(six, logged(*days), [], date(2027, 1, 3))
    assert (found["state"], found["done_this_week"], found["target"], found["streak"]) == ("met", 5, 6, 1)
    assert found["fraction"] == 5 / 6
    # The next week asks for all 6 again.
    found = goals.progress(six, logged(*days), [], date(2027, 1, 4))
    assert (found["streak"], found["needs_today"]) == (1, False)
    assert goals.progress(six, logged(*days), [], date(2027, 1, 5))["needs_today"] is True


def test_a_small_habit_added_late_in_a_week():
    three = goal("habit", 3, added=date(2027, 1, 2))  # a Saturday
    assert goals.progress(three, [], [], date(2027, 1, 2))["needs_today"] is True
    found = goals.progress(three, logged(date(2027, 1, 2), date(2027, 1, 3)), [], date(2027, 1, 3))
    assert (found["state"], found["streak"]) == ("met", 1)


def test_the_week_a_habit_was_added_breaks_no_streak():
    two = goal("habit", 2, added=WEDNESDAY)
    # Two weeks before it was added, logged afterwards, and a week after it.
    days = logged(date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 21), date(2026, 12, 22), date(2027, 1, 4), date(2027, 1, 5))
    assert goals.progress(two, days, [], date(2027, 1, 6))["streak"] == 3
    days += logged(date(2026, 12, 30), date(2026, 12, 31))
    assert goals.progress(two, days, [], date(2027, 1, 6))["streak"] == 4


def test_the_pace_of_a_measure_runs_from_its_first_value():
    down = goal("measure", 70, date(2027, 1, 20), ADDED)
    first = entry(date(2027, 1, 11), 80)
    found = goals.progress(down, [first], [], date(2027, 1, 11))
    assert (found["state"], found["behind"]) == ("on_pace", 0)
    # Ten days from the first value to the due day, one a day.
    found = goals.progress(down, [first], [], date(2027, 1, 14))
    assert (found["state"], found["behind"]) == ("behind", 3)


def test_a_first_value_on_the_due_day():
    first = date(2027, 1, 10)
    down = goal("measure", 70, date(2027, 1, 10), ADDED)
    found = goals.progress(down, [entry(first, 80)], [], first)
    assert (found["state"], found["behind"]) == ("on_pace", 0)
    found = goals.progress(down, [entry(first, 80)], [], first + timedelta(days=1))
    assert (found["state"], found["behind"], found["needs"]) == ("behind", 10, "the date has passed")


def test_a_measure_without_a_due_day_has_no_pace():
    found = goals.progress(goal("measure", 70, added=ADDED), [entry(ADDED, 80)], [], date(2028, 1, 1))
    assert (found["state"], found["behind"]) == ("open", 0)


@pytest.mark.parametrize("kind", ["count", "measure", "steps"])
def test_after_the_due_day(kind):
    late = goal(kind, 10 if kind != "steps" else None, date(2027, 1, 10), ADDED)
    steps = [{"title": "one", "done_at": None}] if kind == "steps" else []
    entries = [entry(ADDED, 2)] if kind != "steps" else []
    found = goals.progress(late, entries, steps, date(2027, 1, 11))
    assert (found["state"], found["needs"]) == ("behind", "the date has passed")
    assert goals.progress(late, entries, steps, date(2027, 1, 10))["needs"] != "the date has passed"
    assert goals.progress({**late, "state": "done"}, entries, steps, date(2027, 1, 11))["state"] == "met"


def test_days_before_a_habit_was_added_are_not_missed():
    habit = {**goal("habit", 3), "added": date(2026, 12, 30)}
    found = goals.progress(habit, logged(date(2026, 12, 28)), [], date(2027, 1, 1))
    assert found["week"] == [True, None, False, False, False, None, None]
    assert found["done_this_week"] == 1


@pytest.mark.parametrize("target, made, day, state", [
    (500, 0, date(2027, 1, 2), "on_pace"),  # one day of 365: 1.4 behind, but ten a week are asked
    (500, 0, date(2027, 1, 8), "on_pace"), (500, 0, date(2027, 1, 9), "behind"),
    (500, 5, date(2027, 1, 9), "on_pace"), (10000, 0, date(2027, 1, 2), "on_pace"), (10000, 0, date(2027, 1, 7), "on_pace"), (10000, 0, date(2027, 1, 9), "behind"),
    (24, 0, date(2027, 1, 20), "on_pace"), (24, 0, date(2027, 1, 31), "on_pace"), (24, 0, date(2027, 3, 1), "behind"),
])
def test_behind_is_a_period_or_more(target, made, day, state):
    count = goal("count", target, YEAR_END, ADDED)
    found = goals.progress(count, [entry(ADDED, made)] if made else [], [], day)
    assert found["state"] == state
    if state == "on_pace":
        assert (found["behind"], found["needs"]) == (0, "")


def test_nothing_done_by_the_due_day_is_behind():
    found = goals.progress(goal("count", 10, date(2027, 1, 10), ADDED), [], [], date(2027, 1, 10))
    assert (found["state"], found["behind"], found["needs"]) == ("behind", 9, "10 a day")


def test_the_gap_that_is_shown_is_the_real_one():
    found = goals.progress(goal("count", 500, YEAR_END, ADDED), [], [], date(2027, 1, 12))
    assert (found["behind"], found["needs"]) == (15, "10 a week")


def test_a_past_week_goes_by_the_days_it_was_to_have():
    days = [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 15), date(2026, 12, 16)]
    habit = {**goal("habit", 4), "added": date(2026, 11, 30), "earlier_targets": [{"until": date(2026, 12, 21), "target": 2}]}
    days += [date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)]
    assert goals.progress(habit, logged(*days), [], date(2026, 12, 28))["streak"] == 4
    assert goals.target_in(habit, date(2026, 12, 14)) == 2 and goals.target_in(habit, date(2026, 12, 21)) == 4


@pytest.mark.parametrize("value, unit, said", [
    (1, "books", "1 book"), (2, "books", "2 books"), (1, "", "1"), (1, "km", "1 km"), (1, "miles", "1 mile"),
    (1, "travel notes", "1 travel note"), (1, "movies", "1 movie"), (1, "stories", "1 story"), (1, "lunches", "1 lunch"),
    (1, "push-ups", "1 push-up"), (1, "glass", "1 glass"), (1.5, "miles", "1.5 miles"), (-1, "books", "-1 book"), (1, "$", "$1"),
    (1, "people", "1 person"), (1, "lbs", "1 lb"),
])
def test_one_is_singular(value, unit, said):
    assert goals.amount_words(value, unit) == said


def test_money_a_day_has_its_sign():
    money = {**goal("count", 9000, YEAR_END, ADDED), "unit": "$"}
    assert goals.progress(money, [], [], date(2027, 2, 1))["needs"].startswith("$")
    assert "about $" in goalreading.understood(one("Save $9,000"), TODAY)


def test_a_goal_of_one_a_day_does_not_go_back_and_forth():
    walk = goal("count", 366, YEAR_END, TODAY)
    states = []
    for number in range(16):
        states.append(goals.progress(walk, [], [], TODAY + timedelta(days=number))["state"])
    assert states == ["on_pace"] * 8 + ["behind"] * 8


def test_once_behind_with_nothing_logged_it_stays_behind():
    for target in (50, 90, 150, 280, 310, 340, 366, 500, 730, 1000, 1500, 2000):
        for length in range(10, 401, 6):
            due = TODAY + timedelta(days=length - 1)
            was_behind = False
            for number in range(length):
                found = goals.progress(goal("count", target, due, TODAY), [], [], TODAY + timedelta(days=number))
                is_behind = found["state"] == "behind"
                assert is_behind or not was_behind, (target, length, number)
                assert not (is_behind and length > 14 and number < 6), (target, length, number)
                was_behind = is_behind
            assert was_behind, (target, length)
