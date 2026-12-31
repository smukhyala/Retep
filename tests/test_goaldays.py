"""Logging another day than today, the way a person says it. Every goal here is made up."""

from datetime import date

import pytest
from test_goalcommands import TODAY, add, goal_store, no_terminal, shell  # noqa: F401  (fixtures)

LONG_AGO = date(2026, 5, 3)
FRIDAY, THURSDAY, TUESDAY = date(2027, 1, 1), date(2026, 12, 31), date(2026, 12, 29)


def days(store, goal_id):
    found = []
    for entry in store.entries(goal_id):
        found.append(entry["day"])
    return sorted(str(day) for day in found)


@pytest.mark.parametrize(
    ("line", "wanted"),
    [
        ("done gym yesterday", [FRIDAY]),
        ("done yesterday gym", [FRIDAY]),
        ("done gym last night", [FRIDAY]),
        ("done gym this morning", [TODAY]),
        ("done dec 29 gym", [TUESDAY]),
        ("done gym tue thu", [TUESDAY, THURSDAY]),
        ("done gym tue, thu and yesterday", [TUESDAY, THURSDAY, FRIDAY]),
        ("gym yesterday", [FRIDAY]),
        ("gym tue and thu", [TUESDAY, THURSDAY]),
    ],
)
def test_a_day_is_understood_the_way_it_is_said(shell, goal_store, line, wanted):  # noqa: F811
    gym = add(goal_store, "Go to the gym 4x a week", LONG_AGO)
    assert shell(line) == 0
    assert days(goal_store, gym) == sorted(str(day) for day in wanted)


def test_several_days_are_logged_together_or_not_at_all(shell, goal_store, capsys):  # noqa: F811
    gym = add(goal_store, "Go to the gym 4x a week", LONG_AGO)
    assert shell("done gym yesterday and tomorrow") == 1
    assert "has not come yet" in capsys.readouterr().err
    assert shell("done gym nov 1 and yesterday") == 1
    assert "last 31 days" in capsys.readouterr().err
    assert days(goal_store, gym) == []


def test_a_weekday_in_a_title_is_no_second_day(shell, goal_store):  # noqa: F811
    run = add(goal_store, "Long run tue weekly", LONG_AGO)
    assert shell("done long run tue thu") == 0
    assert days(goal_store, run) == [str(THURSDAY)]


def test_a_day_alone_logs_only_a_habit(shell, goal_store, capsys):  # noqa: F811
    books = add(goal_store, "Read 20 books by 12/31/2027", LONG_AGO)
    assert shell("books yesterday") == 1
    assert days(goal_store, books) == []
    assert "No goal fits" in capsys.readouterr().err


def test_the_list_says_how_to_log_another_day(shell, goal_store, capsys):  # noqa: F811
    add(goal_store, "Swim 4x a week", LONG_AGO)
    assert shell("") == 0
    assert "Another day: goals done swim yesterday, or tue and thu" in " ".join(capsys.readouterr().out.split())
