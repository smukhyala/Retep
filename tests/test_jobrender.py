"""Tests for the terminal layout of jobs."""

import io
import time

import pytest
from rich.console import Console

from retep.jobrender import render_event, render_job, render_jobs
from retep.review import render_review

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
    assert "needs you" in text and "Harbor" in text and "10 min ago" in text
    assert "Fix the tests" in text and "Then tidy up" not in text


def test_no_jobs_says_how_to_start_one():
    assert "retep run <project> <task>" in show(render_jobs([], NOW))


def test_one_job_shows_report_branch_files_and_next_step():
    text = show(render_job(job(uncommitted=3, note="Started fresh."), NOW))

    assert "job 7f3a01 · ledger · done" in text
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
        assert "Watch it:" in text and "retep watch 7f3a01" in text and "retep stop 7f3a01" in text
    assert "retep resume" not in show(render_job(job(state="cancelled"), NOW))


def test_a_job_that_went_on_without_setup_points_to_its_log():
    failed_setup = job(note="Setup failed: error: broken. The agent went on without it.")
    text = show(render_job(failed_setup, NOW))
    assert "retep logs 7f3a01 --raw" in text
    assert "retep logs 7f3a01 --raw" not in show(render_job(job(), NOW))
    # A failed job offers it anyway, once.
    failed_setup["state"] = "failed"
    assert show(render_job(failed_setup, NOW)).count("retep logs 7f3a01 --raw") == 1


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
        for state in ["needs you", "running", "done"]:
            assert state in text
    for line in text.splitlines():
        assert len(line.rstrip()) <= width
    if 40 <= width < 80:
        # Two lines for each, of which the second may wrap, and an empty one between them.
        assert len(text.splitlines()) <= 3 * 3 + 2
        assert "b035ab · needs you · 10 min ago\n" in text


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


def test_a_job_on_a_pull_request_names_it():
    text = show(render_job(job(base_ref="refs/retep/pulls/4"), NOW))
    assert "started from pull request #4 at abc1234" in text


def explained(**changes):
    """A report that also says the work in simple words."""
    result = {
        "outcome": "done",
        "summary": "Awaited the last promise in export().",
        "requested_profile": None,
        "reason": None,
        "did": "Fixed the export",
        "eli5": "It saves every picture now.",
        "decisions": [{"what": "Wait for the last picture.", "why": "It got lost before."}],
        "result": None,
    }
    result.update(changes)
    return result


def in_order(text, *parts):
    places = []
    for part in parts:
        assert part in text
        places.append(text.index(part))
    assert places == sorted(places), text


def test_a_job_opens_with_its_explanation():
    text = show(render_job(job(report=explained(), simple=True), NOW))

    in_order(
        text,
        "In short\n  It saves every picture now.\n",
        "Decisions\n  Wait for the last picture. It got lost before.\n",
        "In detail\n  Awaited the last promise in export().\n",
        "Changed files",
    )
    assert "Report" not in text
    # A daemon that does not say has the setting that is the default.
    assert show(render_job(job(report=explained()), NOW)) == text


def test_with_eli5_off_the_summary_comes_first():
    text = show(render_job(job(report=explained(), simple=False), NOW))

    in_order(
        text,
        "Report (done)\n  Awaited the last promise in export().\n",
        "In short\n  It saves every picture now.\n",
        "Decisions\n  Wait for the last picture. It got lost before.\n",
    )
    assert "In detail" not in text


@pytest.mark.parametrize("simple", [True, False])
@pytest.mark.parametrize("eli5", [None, "", "  \n ", "\x1b\x07"])
def test_an_old_report_shows_only_its_summary(simple, eli5):
    old = {"outcome": "done", "summary": "Fixed it.", "requested_profile": None, "reason": None}
    if eli5 is not None:
        old = explained(summary="Fixed it.", eli5=eli5)

    text = show(render_job(job(report=old, simple=simple), NOW))

    assert "Report (done)\n  Fixed it.\n\nChanged files" in text
    assert "In short" not in text and "Decisions" not in text and "In detail" not in text
    review = show(render_review(job(report=old, simple=simple), "", NOW))
    assert "WHAT CODEX SAYS\n  Fixed it.\n" in review
    assert "IN SHORT" not in review and "DECISIONS" not in review and "IN DETAIL" not in review


def test_no_decisions_leaves_their_heading_out():
    text = show(render_job(job(report=explained(decisions=[])), NOW))

    assert "In short" in text and "In detail" in text and "Decisions" not in text


def test_each_decision_is_what_and_why_without_doubled_full_stops():
    decisions = [
        {"what": "Kept the old name", "why": "Others use it"},
        {"what": "Wait for it.", "why": ""},
        {"what": "Asked twice?", "why": "Once was lost!"},
        {"what": " ", "why": ""},
    ]

    text = show(render_job(job(report=explained(decisions=decisions)), NOW))

    assert (
        "Decisions\n  Kept the old name. Others use it.\n  Wait for it.\n"
        "  Asked twice? Once was lost!\n\nIn detail"
    ) in text


@pytest.mark.parametrize("simple", [True, False])
def test_a_question_and_a_failure_keep_their_place(simple):
    asks = explained(outcome="needs_approval", reason="A package is missing", requested_profile="edit+network")
    waiting = job(state="needs_approval", report=asks, note="Setup failed.", simple=simple)
    first = "It saves every picture now." if simple else "Awaited the last promise"

    text = show(render_job(waiting, NOW))

    # The question stays right under what is read first.
    lines = text.split("\n")
    at = next(number for number, line in enumerate(lines) if first in line)
    assert lines[at + 1 : at + 3] == ["  reason: A package is missing", "  asks for: edit+network"]
    in_order(text, "note: Setup failed.", first, "Next")

    failed = job(state="failed", report=explained(outcome="blocked"), error="The disk is full.", simple=simple)
    in_order(show(render_job(failed, NOW)), "error: The disk is full.", first)

    review = show(render_review(waiting, "", NOW))
    first_at = review.index(first)
    asked_at = review.index("Asks for: edit+network")
    second = "IN DETAIL" if simple else "IN SHORT"
    assert first_at < asked_at < review.index(second)
    in_order(review, "Asks for: edit+network", "Look closely: Setup failed.")

    review = show(render_review(failed, "", NOW))
    assert review.index(first) < review.index("The disk is full.") < review.index(second)


def test_a_review_shows_the_explanation():
    text = show(render_review(job(report=explained()), "", NOW))

    in_order(
        text,
        "IN SHORT, FROM CODEX\n  It saves every picture now.\n",
        "DECISIONS\n  Wait for the last picture. It got lost before.\n",
        "IN DETAIL\n  Awaited the last promise in export().\n",
    )
    assert "SAYS" not in text

    text = show(render_review(job(report=explained(), simple=False), "", NOW))

    in_order(text, "WHAT CODEX SAYS\n  Awaited", "IN SHORT", "DECISIONS")
    assert "IN DETAIL" not in text


@pytest.mark.parametrize("simple", [True, False])
def test_an_explanation_cannot_steer_the_terminal_or_break_the_layout(simple):
    hostile = "It\x1b[2J works.\r\x07\n[red]Really\u202e" + "\n" + "x" * 5000
    report = explained(eli5=hostile, decisions=[{"what": "Used\x1b]0;x\x07 one\nfile", "why": "y" * 5000}])
    shown = job(report=report, simple=simple)

    for renderable in [render_job(shown, NOW), render_review(shown, "", NOW)]:
        text = show(renderable, width=80)

        assert "\x1b" not in text and "\x07" not in text and "\r" not in text and "\u202e" not in text
        assert "It[2J works." in text and "[red]Really" in text and "Used]0;x one file." in text
        assert text.count("x") >= 5000 and text.count("y") >= 5000
        assert max(len(line) for line in text.split("\n")) <= 80


@pytest.mark.parametrize("outcome, said", [("blocked", "blocked"), ("needs_approval", "needs you")])
def test_the_first_heading_says_when_the_work_is_not_done(outcome, said):
    report = explained(outcome=outcome)

    text = show(render_job(job(report=report, simple=True), NOW))
    assert f"In short ({said})\n  It saves" in text
    review = show(render_review(job(report=report, simple=True), "", NOW))
    assert f"IN SHORT, FROM CODEX ({said.upper()})\n  It saves" in review

    text = show(render_job(job(report=report, simple=False), NOW))
    assert f"Report ({said})\n  Awaited" in text and "In short\n" in text
    review = show(render_review(job(report=report, simple=False), "", NOW))
    assert f"WHAT CODEX SAYS ({said.upper()})\n  Awaited" in review and "IN SHORT\n" in review


def test_work_that_is_done_has_no_such_word_and_the_agent_is_still_named():
    text = show(render_job(job(report=explained()), NOW))
    assert "In short\n" in text and "codex · edit" in text

    review = show(render_review(job(report=explained()), "", NOW))
    assert "IN SHORT, FROM CODEX\n  It saves" in review and "(DONE)" not in review


def test_equal_texts_do_not_turn_eli5_on():
    report = explained(summary="Same words.", eli5="Same words.")

    text = show(render_job(job(report=report, simple=False), NOW))

    in_order(text, "Report (done)", "In short")
    assert "In detail" not in text


@pytest.mark.parametrize("width", [40, 60])
@pytest.mark.parametrize("simple", [True, False])
def test_no_line_of_agent_text_starts_where_retep_writes(width, simple):
    # Padded so that, wrapped at the screen's edge, a line would start like one of Retep's.
    words = "zzz " * 9 + "Asks for: zzz " * 9 + "z" * 130
    report = explained(
        outcome="needs_approval",
        summary=words,
        eli5=words,
        decisions=[{"what": words, "why": words}],
        reason=words,
        requested_profile="edit+network",
    )
    waiting = job(state="needs_approval", report=report, simple=simple)
    blocked = job(state="failed", report={**report, "outcome": "blocked"}, error=words, simple=simple)

    for shown in [waiting, blocked]:
        for renderable in [render_job(shown, NOW), render_review(shown, "", NOW)]:
            text = show(renderable, width=width)

            assert "zzz" in text
            for line in text.split("\n"):
                if "zz" in line or "Asks for: z" in line:
                    assert line.startswith(("  ", "error: ")), text
                assert len(line) <= width


def test_the_paragraphs_of_a_report_stay_apart():
    report = explained(summary="First.\n\n  - Second.", eli5="One.\n\nTwo.")

    for renderable in [render_job(job(report=report), NOW), render_review(job(report=report), "", NOW)]:
        lines = []
        for line in show(renderable).split("\n"):
            lines.append(line.rstrip())
        text = "\n".join(lines)
        assert "  One.\n\n  Two." in text and "  First.\n\n    - Second." in text


@pytest.mark.parametrize("simple", [True, False])
def test_an_earlier_report_stands_after_the_error_and_says_so(simple):
    known = {"error": "app is missing.", "report": explained(), "report_is_earlier": True, "simple": simple}
    earlier = job(state="failed", **known)
    for renderable in (render_job(earlier, NOW), render_review(earlier, "", NOW)):
        text = show(renderable)
        before, _, after = text.partition("app is missing.")
        assert "from the run before" not in before.lower()
        for words in [earlier["report"]["summary"], earlier["report"]["eli5"]]:
            assert words not in before and words in after
        # Each heading, so that none of them reads as this run's.
        assert after.lower().count("from the run before") == 3
        assert "CODEX" not in text
    now = job(state="failed", **{**known, "report_is_earlier": False})
    for renderable in (render_job(now, NOW), render_review(now, "", NOW)):
        assert "from the run before" not in show(renderable).lower()


def test_a_running_job_shows_an_earlier_report_as_that():
    old = report("done")
    text = show(render_job(job(state="running", finished_at=None, report=old, report_is_earlier=True), NOW))
    assert "\nFrom the run before · Report (done)\n  Stopped early." in text
