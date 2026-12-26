"""Tests for the terminal layout of jobs."""

import io
import time

import pytest
from rich.console import Console

from retep.jobrender import render_event, render_job, render_jobs

NOW = time.mktime((2026, 12, 21, 20, 41, 0, 0, 0, -1))


def job(**changes):
    """A job as the daemon answers it."""
    result = {
        "id": "7f3a01",
        "project_id": "p1",
        "project_name": "ledger",
        "prompt": "Fix the tests\nThen tidy up.",
        "agent": "codex",
        "profile": "edit",
        "origin": "cli",
        "machine": "local",
        "state": "succeeded",
        "created_at": NOW - 600,
        "finished_at": NOW - 120,
        "base_ref": "main",
        "base_commit": "abc1234def5678",
        "branch": "retep/7f3a01",
        "worktree": "/r/worktrees/7f3a01",
        "report": {"outcome": "done", "summary": "Fixed it.\nAdded a test.", "requested_profile": None, "reason": None},
        "error": None,
        "note": None,
        "from_ref": None,
        "uncommitted": 0,
        "changed_files": ["src/a.py", "tests/test_a.py"],
    }
    result.update(changes)
    return result


def show(renderable, width=200, crop=False):
    output = io.StringIO()
    console = Console(file=output, width=width, force_terminal=False, color_system=None)
    console.print(renderable, crop=crop)
    return output.getvalue()


def event(kind, text, **data):
    return {"number": 1, "attempt": 1, "at": NOW, "kind": kind, "text": text, "data": data}


def report(outcome, profile=None, reason=None):
    return {"outcome": outcome, "summary": "Stopped early.", "requested_profile": profile, "reason": reason}


def test_job_list_keeps_the_given_order():
    jobs = [job(id="aaaaaa", state="needs_approval"), job(id="bbbbbb", project_name="Harbor")]

    text = show(render_jobs(jobs, NOW))

    assert text.index("aaaaaa") < text.index("bbbbbb")
    assert "needs approval" in text and "Harbor" in text and "10 min ago" in text
    assert "Fix the tests" in text and "Then tidy up" not in text


def test_no_jobs_says_how_to_start_one():
    assert "retep run <project> <task>" in show(render_jobs([], NOW))


def test_one_job_shows_report_branch_files_and_next_step():
    text = show(render_job(job(uncommitted=3, note="Started fresh."), NOW))

    assert "job 7f3a01 · ledger · succeeded" in text
    assert "Fix the tests" in text and "Then tidy up." in text
    assert "codex · edit · submitted 10 min ago · finished 2 min ago" in text
    assert "started from main at abc1234" in text
    assert "branch retep/7f3a01" in text
    assert "/r/worktrees/7f3a01" in text
    assert "3 uncommitted changes in the main folder were not included" in text
    assert "note: Started fresh." in text
    assert "Fixed it." in text and "Added a test." in text
    assert "src/a.py" in text and "tests/test_a.py" in text
    assert "git diff abc1234def56 retep/7f3a01" in text


def test_job_without_a_report_or_a_worktree():
    bare = job(
        state="failed", report=None, branch=None, worktree=None, base_ref=None, base_commit=None,
        changed_files=[], finished_at=None, error="The setup command failed.",
    )

    text = show(render_job(bare, NOW))

    assert "error: The setup command failed." in text
    assert "retep resume 7f3a01" in text
    assert "Changed files" not in text and "branch" not in text and "git diff" not in text


def test_next_step_follows_the_state():
    asks = job(state="needs_approval", report=report("needs_approval", "edit+network", "install a package"))
    yours = job(state="needs_approval", report=report("needs_approval", None, "push the branch"))

    assert "retep approve 7f3a01" in show(render_job(asks, NOW))
    assert "install a package" in show(render_job(asks, NOW))
    assert "edit+network" in show(render_job(asks, NOW))
    text = show(render_job(yours, NOW))
    assert "retep approve" not in text
    assert "Only you can do this" in text and "retep resume 7f3a01" in text
    assert "retep resume 7f3a01" in show(render_job(job(state="interrupted"), NOW))
    for state in ["queued", "running"]:
        text = show(render_job(job(state=state), NOW))
        assert "retep logs 7f3a01 --follow" in text and "retep stop 7f3a01" in text
    assert "retep resume" not in show(render_job(job(state="cancelled"), NOW))


def test_events_are_one_entry_each():
    shown = [
        show(render_event(event("started", "codex started"))),
        show(render_event(event("setup", "uv sync", exit_code=1))),
        show(render_event(event("message", "Looking.\nFound it."))),
        show(render_event(event("command", "pytest", exit_code=0, output="quiet"))),
        show(render_event(event("command", "pytest", exit_code=2, output="1\n2\n3\n4\n5\n6\nboom\n"))),
        show(render_event(event("file", "a.py", change="update"))),
        show(render_event(event("usage", "10 in, 2 out", input_tokens=10, output_tokens=2))),
        show(render_event(event("finished", "succeeded", state="succeeded"))),
    ]

    assert shown[0] == "20:41  codex started\n"
    assert "setup: uv sync (exit 1)" in shown[1]
    assert "Looking." in shown[2] and "Found it." in shown[2]
    assert shown[3] == "20:41  $ pytest\n"
    assert "$ pytest (exit 2)" in shown[4] and "boom" in shown[4]
    assert "      1\n" not in shown[4]
    assert "update a.py" in shown[5]
    assert "10 in, 2 out" in shown[6]
    assert "succeeded" in shown[7]


def test_job_text_is_escaped():
    nasty = "[red]x\x1b[2J\x07\x9b‮\udcff[/]"
    hostile = job(
        project_name=nasty, prompt=nasty, agent=nasty, base_ref=nasty, branch=nasty, worktree=nasty,
        error=nasty, note=nasty, changed_files=[nasty],
        report={"outcome": "blocked", "summary": nasty, "requested_profile": nasty, "reason": nasty},
    )
    shown = [
        show(render_jobs([hostile], NOW), width=400),
        show(render_job(hostile, NOW), width=400),
        show(render_event(event("command", nasty, exit_code=1, output=nasty)), width=400),
        show(render_event(event(nasty, nasty)), width=400),
    ]

    for text in shown:
        assert "[red]x[2J[/]" in text
        for bad in ["\x1b", "\x07", "\x9b", "‮", "\udcff"]:
            assert bad not in text


@pytest.mark.parametrize("width", [30, 40, 45, 79, 80, 100])
def test_job_list_never_cuts_ids_and_states(width):
    task = "Fix the parser test that fails on every second Tuesday"
    jobs = []
    for state in ["needs_approval", "running", "succeeded"]:
        jobs.append(job(id="b035ab", state=state, prompt=task, project_name="ProjectEngine"))
    text = show(render_jobs(jobs, NOW), width)
    assert text.count("b035ab") == 3
    assert "ProjectEngine" in text
    if width >= 40:
        for state in ["needs approval", "running", "succeeded"]:
            assert state in text
    for line in text.splitlines():
        assert len(line.rstrip()) <= width
    if 40 <= width < 80:
        # Two lines for each, of which the second may wrap, and an empty one between them.
        assert len(text.splitlines()) <= 3 * 3 + 2
        assert "b035ab · needs approval · 10 min ago\n" in text


@pytest.mark.parametrize("width", [30, 45, 80])
def test_commands_stay_whole_lines(width):
    text = show(render_job(job(base_commit="a" * 40), NOW), width)
    assert f"\n    git diff {'a' * 12} retep/7f3a01\n" in text
    assert '\n    retep resume 7f3a01 "<message>"\n' in text


def test_interrupted_job_can_be_dropped_and_failed_one_shows_its_output():
    assert "retep stop 7f3a01" in show(render_job(job(state="interrupted"), NOW))
    assert "retep logs 7f3a01 --raw" in show(render_job(job(state="failed"), NOW))


def test_setup_is_shown_as_it_starts():
    assert show(render_event(event("setup_started", "npm ci"))) == "20:41  setup started: npm ci\n"


def test_a_phone_job_says_so():
    assert "from phone" in show(render_job(job(origin="icloud"), NOW))
    assert "from phone" not in show(render_job(job(), NOW))


def test_failed_job_can_be_tried_again_without_a_message():
    text = show(render_job(job(state="failed"), NOW))
    assert "\n    retep resume 7f3a01\n" in text and "Ask for more" not in text


def test_a_job_whose_copy_was_cleared_is_not_said_to_go_on():
    text = show(render_job(job(worktree=None), NOW))
    assert "branch retep/7f3a01" in text and "retep resume" not in text
    # In a folder without a repository there never was a copy.
    assert "retep resume" in show(render_job(job(worktree=None, branch=None), NOW))


def test_a_chosen_model_is_shown():
    assert "codex (opus) · edit" in show(render_job(job(model="opus"), NOW))
