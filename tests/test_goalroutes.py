"""The daemon's routes for goals. Every goal here is made up."""

import logging
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from retep import daemon, goalroutes, paths
from retep.config import Config
from retep.goalstore import GoalStore

NOW = datetime(2027, 1, 2, 12).timestamp()  # a Saturday


@pytest.fixture
def goal_store(store):
    made = GoalStore(paths.db_path())
    yield made
    made.close()


@pytest.fixture
def web(store, goal_store, monkeypatch):
    monkeypatch.setattr(goalroutes, "time", SimpleNamespace(time=lambda: NOW))
    return TestClient(daemon.create_app(store, Config(roots=[], exclude=[]), goals=goal_store))


def add(web, text):
    answer = web.post("/goals", json={"text": text})
    assert answer.status_code == 200
    return answer.json()["goals"]


def test_words_are_shown_before_they_are_saved(web):
    text = "Plans:\n1. Swim 3x a week\n\n2) Read 20 books by end of year"
    shown = web.post("/goals", json={"text": text, "save": False}).json()["goals"]
    assert [goal["line"] for goal in shown] == ["Swim 3x a week", "Read 20 books by end of year"]
    assert shown[1]["understood"] == "Read 20 books · 20 books by 31 Dec 2027 · about 2 a month"
    assert web.get("/goals").json() == {"goals": []}
    saved = add(web, text)
    assert [(goal["id"], goal["title"]) for goal in saved] == [(1, "Swim"), (2, "Read 20 books")]
    assert saved[1]["due"] == "2027-12-31" and saved[0]["progress"]["done_this_week"] == 0
    assert web.get("/goals").json()["goals"][0]["title"] == "Swim"


def test_logging_says_how_it_stands_and_when_it_is_met(web):
    add(web, "Read 2 books\nSwim 3x a week")
    first = web.post("/goals/1/log", json={"value": 1, "day": "2027-01-01"}).json()
    assert first["entry"]["day"] == "2027-01-01" and first["met"] is False
    assert first["goal"]["progress"]["value"] == 1
    assert web.post("/goals/1/log", json={"value": 1, "day": "2027-01-02"}).json()["met"] is True
    assert web.post("/goals/1/log", json={"value": 1, "day": "2027-01-02"}).json()["met"] is False, "it is said once"
    assert web.post("/goals/2/log", json={"value": 1, "day": "2027-01-02"}).json()["entry"] is not None
    assert web.post("/goals/2/log", json={"value": 1, "day": "2027-01-02"}).json()["entry"] is None
    assert len(web.get("/goals/1").json()["goal"]["entries"]) == 3
    undone = web.post("/goals/undo").json()
    assert undone["goal"]["title"] == "Swim" and undone["what"] == "entry" and undone["day"] == "2027-01-02"


def test_a_measure_says_where_it_started(web):
    add(web, "Get to 70 kg by June")
    assert web.get("/goals").json()["goals"][0]["start"] is None
    web.post("/goals/1/log", json={"value": 74, "day": "2027-01-02"})
    web.post("/goals/1/log", json={"value": 76, "day": "2026-12-30"})
    goal = web.get("/goals").json()["goals"][0]
    assert goal["start"] == 76 and goal["progress"]["value"] == 74


def test_steps_and_states(web):
    add(web, "Learn piano (scales, one sonata)\nPlant a tree")
    goal = web.post("/goals/1/step", json={"title": "chords"}).json()["goal"]
    assert [step["title"] for step in goal["steps"]] == ["scales", "one sonata", "chords"]
    for step in goal["steps"]:
        answer = web.post("/goals/1/step", json={"done": step["id"]}).json()
        assert answer["step"]["title"] == step["title"]
    assert answer["met"] is True
    assert web.post("/goals/1/step", json={"done": goal["steps"][0]["id"]}).json()["step"] is None
    assert web.post("/goals/2/step", json={"done": goal["steps"][0]["id"]}).status_code == 400, "a step of another goal"
    assert web.post("/goals/2/step", json={}).status_code == 400
    assert web.post("/goals/2/move", json={"state": "done"}).json()["goal"]["state"] == "done"
    assert len(web.get("/goals").json()["goals"]) == 1 and len(web.get("/goals?all=1").json()["goals"]) == 2
    assert web.post("/goals/2/move", json={"state": "lost"}).status_code == 400


def test_edit_takes_one_goal(web):
    add(web, "Read 20 books")
    web.post("/goals/1/log", json={"value": 3, "day": "2027-01-02"})
    goal = web.post("/goals/1/edit", json={"text": "Read 30 books by June"}).json()["goal"]
    assert goal["target"] == 30 and goal["progress"]["value"] == 3 and goal["due"] == "2027-06-30"
    assert web.post("/goals/1/edit", json={"text": "Read 3 books\nSwim daily"}).status_code == 400
    assert web.post("/goals/1/edit", json={"text": "Swim daily"}).status_code == 400, "3 books are no days"


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/goals", {"text": "--- \n ..."}), ("/goals", {}), ("/goals/1/log", {"value": 1, "day": "2027-01-03"}),
        ("/goals/1/log", {"value": 1, "day": "2026-11-01"}), ("/goals/1/log", {"value": 1, "day": "soon"}),
        ("/goals/9/log", {"value": 1, "day": "2027-01-02"}), ("/goals/99999999999999999999999/move", {"state": "done"}),
    ],
)
def test_what_cannot_be_done_is_refused_in_one_line(web, goal_store, path, body):
    add(web, "Swim 3x a week")
    answer = web.post(path, json=body)
    assert answer.status_code == 400 and "\n" not in answer.json()["detail"]
    assert goal_store.entries(1) == []


def test_undo_of_a_new_goal_changes_nothing(web, goal_store):
    assert web.post("/goals/undo").json()["detail"] == "There is nothing left from the last day to take back."
    add(web, "Swim 3x a week")
    answer = web.post("/goals/undo").json()
    assert (answer["what"], answer["undone"], answer["goal"]["id"]) == ("added", False, 1) and len(goal_store.goals()) == 1


def test_a_list_is_saved_whole_or_not_at_all(web, goal_store, monkeypatch):
    kept = goal_store.add

    def fail_at_the_second(goal, now, beside=()):
        if beside:
            raise OSError("no")
        return kept(goal, now, beside)

    monkeypatch.setattr(goal_store, "add", fail_at_the_second)
    assert web.post("/goals", json={"text": "Swim daily\nPlant a tree"}).status_code == 400
    assert goal_store.goals() == []


def test_no_words_reach_the_log(web, caplog):
    caplog.set_level(logging.DEBUG)
    add(web, "Zanzibar 3x a week")
    web.post("/goals/1/log", json={"value": 1, "day": "2029-01-02"})
    web.post("/goals/1/edit", json={"text": "Zanzibar\nZanzibar"})
    web.post("/goals/1/step", json={"title": "Zanzibar"})
    web.post("/goals", json={"text": {"Zanzibar": 1}})
    web.post("/goals/1/move", json={"state": "Zanzibar"})
    web.get("/goals/1")
    assert "Zanzibar" not in caplog.text


def test_the_routes_need_a_store(store):
    web = TestClient(daemon.create_app(store, Config(roots=[], exclude=[])))
    assert web.get("/goals").status_code == 404


def test_a_list_can_be_pasted_twice(web):
    web.post("/goals", json={"text": "Swim 3x a week\nPlant a tree"})
    text = "  SWIM  daily\nplant   a Tree\nFold a crane"
    for save in (False, True):
        found = web.post("/goals", json={"text": text, "save": save}).json()["goals"]
        assert [found[0]["already"], found[1]["already"], found[2]["already"]] == [1, 2, None]
    assert [goal["title"] for goal in web.get("/goals").json()["goals"]] == ["Swim", "Plant a tree", "Fold a crane"]
    # What is finished or dropped can be taken up again.
    web.post("/goals/1/move", json={"state": "dropped"})
    assert web.post("/goals", json={"text": "Swim daily"}).json()["goals"][0]["already"] is None
