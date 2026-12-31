"""The scoreboard: whose work the person kept, by project. Every job here is made up."""

import json
import random

import pytest
from test_projectpage import DAY, desk  # noqa: F401  (a fixture)

from retep import commands, scoreboard
from retep.models import RETEP

NOTE = "Its work was discarded. A copy of the changes is in diff.patch."


class Jobs:
    """Adds jobs that ended in one way or another."""

    def __init__(self, desk):  # noqa: F811
        self.desk = desk
        self.count = 0

    def add(self, agent, **fields):
        self.count += 1
        values = {"agent": agent, "state": "succeeded", "finished_at": self.desk.now - DAY, "changed_files": ["a.py"], "branch": "retep/x"}
        values.update(fields)
        return self.desk.job(f"{self.count:06x}", **values)

    def kept(self, agent, **fields):
        return self.add(agent, landed_at=self.desk.now, **fields)

    def dropped(self, agent, **fields):
        return self.add(agent, state="cancelled", branch=None, changed_files=[], note=NOTE, **fields)


@pytest.fixture
def made(desk):  # noqa: F811
    return Jobs(desk)


def counts(project="engine"):
    found = {}
    for board in scoreboard.read()["projects"]:
        if board["project"] == project:
            for agent in board["agents"]:
                found[agent["agent"]] = (agent["kept"], agent["dropped"], agent["failed"], agent["waiting"])
    return found


def test_what_was_merged_counts_for_and_what_was_discarded_against(made):
    made.kept("codex")
    made.kept("codex")
    made.dropped("codex")
    made.add("codex", state="failed", error="No.", error_by="codex")
    made.add("claude")
    assert counts() == {"codex": (2, 1, 1, 0), "claude": (0, 0, 0, 1)}


def test_work_that_was_merged_and_then_cleaned_up_stays_merged(made):
    made.dropped("codex", landed_at=made.desk.now)
    assert counts() == {"codex": (1, 0, 0, 0)}


def test_what_says_nothing_about_an_agent_is_left_out(made):
    made.add("codex", profile="read", changed_files=[], branch=None)
    made.add("codex", state="cancelled")
    made.add("codex", state="failed", error="The disk is full.", error_by=RETEP)
    made.add("codex", state="running", finished_at=None)
    assert counts() == {}


def test_a_team_counts_for_the_agents_that_wrote(made):
    team = made.kept("claude", is_team=True)
    made.add("codex", parent_id=team.id, role="worker", piece=1)
    made.add("codex", parent_id=team.id, role="worker", piece=2)
    made.add("claude", parent_id=team.id, role="reviewer")
    assert counts() == {"codex": (1, 0, 0, 0)}


def test_few_jobs_make_no_winner(made):
    for _ in range(3):
        made.kept("codex")
        made.dropped("claude")
    [board] = scoreboard.read()["projects"]
    assert board["better"] is None


def test_a_clear_difference_makes_one(made):
    for _ in range(12):
        made.kept("codex")
        made.dropped("claude")
    [board] = scoreboard.read()["projects"]
    assert board["better"] == "codex" and board["try_next"] == "codex"


def test_the_agent_that_was_tried_less_is_worth_a_try(made):
    for _ in range(4):
        made.kept("codex")
    made.dropped("codex")
    [board] = scoreboard.read()["projects"]
    assert board["better"] is None and board["try_next"] == "claude"


def test_the_range_is_wide_at_first_and_holds_the_share():
    assert scoreboard.likely(0, 0) == (0.0, 1.0)
    low, high = scoreboard.likely(8, 2)
    assert 0 < low < 0.8 < high < 1
    closer_low, closer_high = scoreboard.likely(80, 20)
    assert low < closer_low < 0.8 < closer_high < high
    assert scoreboard.likely(5, 0)[1] == 1.0 and scoreboard.likely(0, 5)[0] == 0.0


def test_looking_after_every_job_seldom_names_a_winner_between_equals():
    chance = random.Random(180)
    wrong = 0
    for _ in range(300):
        tally = {"codex": [0, 0], "claude": [0, 0]}
        named = False
        for _ in range(100):
            for agent in tally:
                tally[agent][0 if chance.random() < 0.6 else 1] += 1
            if scoreboard.better(tally) is not None:
                named = True
        wrong += named
    assert wrong <= 0.05 * 300


def test_it_shows_each_project_and_what_to_try(made, capsys):
    made.kept("codex")
    made.dropped("claude", project="other")
    assert commands.dispatch("scoreboard", []) == 0
    said = capsys.readouterr().out
    assert "engine" in said and "1 of 1 kept" in said and "0 of 1 kept" in said and "Too early to say" in said
    assert "retep run engine <task> --agent claude" in said
    assert commands.dispatch("scoreboard", ["other"]) == 0
    assert "engine" not in capsys.readouterr().out


def test_an_empty_one_says_how_it_fills(desk, capsys):  # noqa: F811
    assert commands.dispatch("scoreboard", []) == 0
    assert "retep review" in capsys.readouterr().out


def test_a_wrong_project_is_refused(made, capsys):
    assert commands.dispatch("scoreboard", ["nowhere"]) == 1
    assert "nowhere" in capsys.readouterr().err


def test_json(made, capsys):
    made.kept("codex")
    assert commands.dispatch("scoreboard", ["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["projects"][0]["project"] == "engine"
