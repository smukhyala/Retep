"""quiet: projects that were left. One question each: go on, park or drop. All made up."""

import json

import pytest
from test_back import STORY, back, converse, teller  # noqa: F401  (a fixture)
from test_projectpage import DAY, commit, desk  # noqa: F401  (a fixture)

from retep import commands, jobcommands, paths, quiet


def view(**quiet_ones):
    marks = {}
    for name in quiet_ones:
        if name.startswith("dropped"):
            marks[name] = False
    return {"quiet": list(quiet_ones), "quiet_last_active": quiet_ones, "marks": marks}


NOW = 1_800_000_000.0


def names(found):
    return [one["project"] for one in found]


def test_it_asks_about_what_was_left_lately_the_latest_first():
    found = quiet.waiting(view(old=NOW - 60 * DAY, new=NOW - 20 * DAY, ancient=NOW - 400 * DAY, never=0, dropped=NOW - 20 * DAY), {}, {}, NOW)
    assert names(found) == ["new", "old"]


def test_what_is_ancient_still_counts_if_work_is_unfinished_there():
    found = quiet.waiting(view(ancient=NOW - 400 * DAY), {"ancient": "2 uncommitted"}, {}, NOW)
    assert names(found) == ["ancient"] and found[0]["left"] == "2 uncommitted"


def test_it_asks_once():
    left = view(app=NOW - 20 * DAY)
    parked = {"app": {"choice": "park", "at": NOW - DAY}}
    assert quiet.waiting(left, {}, parked, NOW) == []
    # Worked on since, and left again.
    parked["app"]["at"] = NOW - 90 * DAY
    assert names(quiet.waiting(left, {}, parked, NOW)) == ["app"]


def test_going_on_is_asked_about_again_after_two_weeks():
    left = view(app=NOW - 40 * DAY)
    assert quiet.waiting(left, {}, {"app": {"choice": "continue", "at": NOW - 5 * DAY}}, NOW) == []
    assert names(quiet.waiting(left, {}, {"app": {"choice": "continue", "at": NOW - 15 * DAY}}, NOW)) == ["app"]


@pytest.fixture
def shell(desk, teller, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(commands, "fresh_status", lambda daemon, say=False: view(engine=desk.now - 20 * DAY, other=desk.now - 30 * DAY))
    commit(desk.engine, "Add the login page", desk.now - 20 * DAY)
    desk.look()

    def run(*words, typed=(), code=0):
        answers = list(typed)
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda: bool(typed))
        monkeypatch.setattr("builtins.input", lambda question="": answers.pop(0))
        assert commands.dispatch("quiet", list(words)) == code
        said = capsys.readouterr()
        assert answers == []
        return said.out + said.err

    return run


def test_without_a_terminal_it_only_lists(shell):
    said = shell()
    assert "engine" in said and "other" in said and not (paths.home() / "quiet.json").exists()


def test_parking_keeps_where_you_were_and_back_shows_it_without_asking_again(shell, desk, teller, capsys, monkeypatch):  # noqa: F811
    said = shell(typed=("p", "Waiting for the new API", "q"))
    assert "Parked" in said and "retep back engine" in said and len(teller.prompts) == 1
    monkeypatch.setattr(commands, "fresh_status", lambda daemon, say=False: {})
    said = back(capsys, "engine")
    assert "Waiting for the new API" in said and STORY["were"] in said and "Parked" in said
    assert len(teller.prompts) == 1


def test_after_new_work_back_asks_anew(shell, desk, teller, capsys, monkeypatch):  # noqa: F811
    shell("park", "engine", "Later")
    assert len(teller.prompts) == 1
    commit(desk.engine, "Go on", desk.now + 2 * 3600)
    desk.now += 3 * 3600
    desk.look()
    monkeypatch.setattr("retep.whereleft.time.time", lambda: desk.now)
    said = back(capsys, "engine")
    assert len(teller.prompts) == 2 and "Later" in said


def test_a_note_with_a_password_is_refused(shell):
    assert "password or key" in shell("park", "engine", "sk-abcdefghijklmnopqrstuvwxyz", code=1)


def test_parking_works_while_the_model_does_not(shell, teller):  # noqa: F811
    teller.error = "Codex is not installed."
    assert "Parked" in shell("park", "engine", "Later")


def test_dropping_takes_it_off_the_active_list_and_can_be_undone(shell, desk):  # noqa: F811
    said = shell(typed=("d", "c"))
    assert "retep status project engine auto" in said and "retep back other" in said
    assert desk.store.marks() == {desk.ids["engine"]: False}
    decided = json.loads((paths.home() / "quiet.json").read_text())
    assert decided["engine"]["choice"] == "drop" and decided["other"]["choice"] == "continue"


def test_nothing_quiet_says_so(shell, monkeypatch):
    monkeypatch.setattr(commands, "fresh_status", lambda daemon, say=False: view())
    assert "No project" in shell()
