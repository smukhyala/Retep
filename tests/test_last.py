"""last: what the person did last is there again after the terminal was closed."""

import json
import os
import stat
import time

import pytest
from job_machine import machine  # noqa: F401  (a fixture)
from test_interface import Terminal

from retep import askcommand, client, commands, last, paths, watchcommand

ANSWER = {"error": None, "statements": [{"text": "The export is left.", "fact_ids": []}], "facts": [], "project_names": {}}


@pytest.fixture
def desk(retep_home, monkeypatch):
    monkeypatch.setattr(last, "_is_person", lambda: True)


def job(state="succeeded", finished_at=None, **changes):
    return {"id": "24abea", "prompt": "Fix the export", "state": state, "finished_at": finished_at, **changes}


def test_the_newest_comes_first_and_each_is_there_once(desk):
    last.note_job("aaaaaa")
    last.note_answer("What is left?", ANSWER)
    last.note_job("bbbbbb")
    last.note_job("aaaaaa")
    found = last.items()
    assert [item.get("id") or item["question"] for item in found] == ["aaaaaa", "bbbbbb", "What is left?"]
    for number in range(9):
        last.note_job(f"job{number}")
    assert len(last.items()) == last.KEPT
    assert stat.S_IMODE((paths.home() / "last.json").stat().st_mode) == 0o600


def test_what_no_person_did_is_not_kept(desk, monkeypatch):
    monkeypatch.setattr(last, "_is_person", lambda: False)
    last.note_job("aaaaaa")
    assert last.items() == []


@pytest.mark.parametrize("words", [["--personal", "What", "now?"], ["What", "now?", "--personal"]])
def test_a_personal_question_is_never_kept(desk, monkeypatch, words):
    class Daemon:
        def post(self, path, body=None, timeout=0):
            return ANSWER

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(commands, "fresh_status", lambda daemon: None)
    assert askcommand.run_ask(words, False) == 0
    assert not (paths.home() / "last.json").exists()
    assert askcommand.run_ask(["What", "now?"], False) == 0
    assert last.items()[0]["question"] == "What now?"


def test_a_question_with_a_secret_is_not_kept(desk):
    last.note_answer("Is ghp_" + "a" * 36 + " still valid?", ANSWER)
    assert last.items() == []


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"items": 3}', '{"items": [{"kind": "job"}]}', '{"items": [{"kind": "ask", "at": "x"}]}'])
def test_a_broken_file_is_as_none(desk, text):
    (paths.home() / "last.json").write_text(text)
    assert last.items() == []
    assert last.lines([job()], time.time()) is None
    last.note_job("aaaaaa")
    assert last.items()[0]["id"] == "aaaaaa"


@pytest.mark.parametrize(
    "state, ended, said",
    [
        ("succeeded", 50, "finished while you were away"), ("succeeded", -50, "finished"),
        ("failed", 50, "did not finish while you were away"), ("cancelled", -50, "stopped"),
        ("running", None, "still at work"), ("queued", None, "waits to start"), ("needs_approval", None, "needs you"),
    ],
)
def test_it_says_what_became_of_a_job(desk, state, ended, said):
    last.note_job("24abea")
    at = last.items()[0]["at"]
    _, rows = last.lines([job(state, None if ended is None else at + ended)], at + 60)
    assert rows == [("1.", f"24abea · Fix the export · {said}")]


def test_old_things_and_jobs_that_are_gone_are_left_out_and_numbers_stay(desk):
    last.note_job("24abea")
    last.note_job("gone00")
    now = time.time()
    assert last.lines([job()], now)[1][0][0] == "2."
    assert last.lines([job()], now + 8 * 86400) is None


def test_last_opens_what_was_done(desk, monkeypatch, capsys):
    assert last.run_last([], False) == 0
    assert "nothing to go back to" in capsys.readouterr().out
    last.note_answer("What is left?", ANSWER)
    last.note_job("24abea")
    opened = []
    monkeypatch.setattr(watchcommand, "run_watch", lambda args, as_json: opened.append(args) or 0)
    assert last.run_last([], False) == 0
    assert opened == [["24abea"]]
    assert last.run_last(["2"], False) == 0
    text = capsys.readouterr().out
    assert "You asked just now: What is left?" in text and "The export is left." in text
    assert last.run_last(["3"], False) == 1
    assert last.run_last([], True) == 0
    assert len(json.loads(capsys.readouterr().out)["items"]) == 2
    with pytest.raises(commands.UsageError):
        last.run_last(["x"], False)


def test_after_the_terminal_was_closed_it_is_there_again(machine):  # noqa: F811
    first = Terminal(machine)
    try:
        first.wait_for("retep> ")
        first.type("/run engine Write apples --solo\r")
        first.wait_for("is queued.")
    finally:
        os.close(first.keyboard)  # As when the window is closed.
    [listed] = machine.json("jobs")["jobs"]
    machine.let_agents_finish()
    machine.wait_for_end(listed["id"])
    second = Terminal(machine)
    try:
        second.wait_for("LAST TIME")
        second.wait_for("Write apples · finished while you were away")
        second.wait_for("retep> ")
        second.type("/last\r")
        second.wait_for("finished in")
        second.type("\x04")
        assert second.exit_code() == 0
    finally:
        os.close(second.keyboard)
