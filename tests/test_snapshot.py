import copy
from dataclasses import asdict
from pathlib import Path

import pytest
from conftest import make_job

from retep import attemptfiles, jobwork, render, runner, snapshot, waiting
from retep.models import (
    NOTE_APPROVED_ONCE,
    NOTE_CLEARED,
    NOTE_MADE_BY_SETUP,
    NOTE_NEW_SESSION,
    NOTE_OTHER_MODEL,
    RETEP,
    SETUP_ADVICE,
    SETUP_FAILED,
    SETUP_FAILED_END,
    SETUP_LEFT_OUT,
    SETUP_LEFT_OUT_END,
    STATES,
    Attempt,
    Report,
)
from retep.planlimit import UsedUp
from retep.team import recap

NOW = 100_000.0
MINUTE = 60.0


def report(**fields) -> Report:
    values = {
        "outcome": "done",
        "summary": "Awaited flush().",
        "requested_profile": None,
        "reason": None,
        "did": "Fixed the export",
        "eli5": "It saves every picture now.",
        "decisions": [{"what": "Wait for the last picture", "why": "It got lost before."}],
    }
    values.update(fields)
    return Report(**values)


def attempt(number=1, minutes=12, ago=0.0, **fields) -> Attempt:
    """Build an attempt that ran for so many minutes and, if finished, ended ago minutes ago."""
    ended = NOW - ago * MINUTE
    values = {
        "job_id": "7f3a01",
        "number": number,
        "agent": "codex",
        "profile": "edit",
        "prompt": "Fix the tests",
        "session_id": "s",
        "state": "finished",
        "started_at": ended - minutes * MINUTE,
        "finished_at": ended,
        "new_tokens": 100,
        "cached_tokens": 200,
    }
    values.update(fields)
    if values["state"] != "finished":
        values["finished_at"] = None
    return Attempt(**values)


def job(state, **fields):
    values = {"state": state, "agent": "codex", "created_at": NOW - 3600}
    if state not in ("queued", "running"):
        values["finished_at"] = NOW
    values.update(fields)
    return make_job(**values)


def build(found, attempts, doing="", about="", simple=True, activity="", sent=None):
    member = snapshot.Member(found, attempts, "Agent", doing, about, activity, sent)
    return snapshot.build(found, [member], None, simple, NOW, sent)


def test_a_running_job():
    found = job("running")
    running = attempt(state="running", new_tokens=24, cached_tokens=5)
    answer = build(found, [running])
    assert answer == {
        "id": "7f3a01",
        "project_name": "app",
        "state": "working",
        "headline": "app · running for 12 minutes",
        "recap": "The agent is working on it.",
        "recap_parts": [{"text": "The agent is working on it.", "by": None}],
        "started_at": NOW - 12 * MINUTE,
        "finished_at": None,
        "agents": [
            {
                "id": "7f3a01",
                "name": "Agent",
                "role": None,
                "piece": None,
                "agent": "codex",
                "programs": ["codex"],
                "state": "working",
                "word": "working",
                "label": "Fix the tests",
                "doing": False,
                "about": "",
                "decisions": [],
                "summary": "",
                "eli5": "",
                "new_tokens": 24,
                "cached_tokens": 5,
                "fix": 0, "activity": "", "has_log": True,
            }
        ],
        "links": [],
        "tokens": {"new": 24, "by_agent": {"codex": 24}, "limit": None, "counted": 24, "complete": True},
        "next": None,
    }


def test_a_running_job_adds_what_it_did_last():
    answer = build(job("running"), [attempt(state="running")], activity="ran npm test")
    assert answer["recap"] == "The agent is working on it. Last: ran npm test"
    assert answer["recap_parts"] == [
        {"text": "The agent is working on it.", "by": None},
        {"text": "Last:", "by": None},
        {"text": "ran npm test", "by": "codex"},
    ]


def test_the_few_words_of_a_piece_are_the_label_until_it_is_done():
    running = build(job("running"), [attempt(state="running")], doing="fixing the export")
    assert running["agents"][0]["label"] == "fixing the export"
    assert running["agents"][0]["doing"] is True
    assert running["recap"] == "The agent is working on it."
    failed = build(job("failed"), [attempt()], doing="fixing the export")
    assert failed["agents"][0]["label"] == "fixing the export"
    done = build(job("succeeded", report=report()), [attempt()], doing="fixing the export")
    assert done["agents"][0]["label"] == "Fixed the export"
    assert done["agents"][0]["doing"] is False
    silent = build(job("succeeded", report=report(did="")), [attempt()], doing="fixing the export")
    assert silent["agents"][0]["label"] == "Fix the tests"


def test_a_running_job_shows_nothing_of_an_earlier_report():
    found = job("running", report=report())
    answer = build(found, [attempt(), attempt(2, state="running")])
    agent = answer["agents"][0]
    assert agent["label"] == "Fix the tests"
    assert (agent["about"], agent["summary"], agent["decisions"]) == ("", "", [])
    assert "picture" not in answer["recap"]


@pytest.mark.parametrize(
    ("state", "error"), [("cancelled", None), ("failed", "app is missing from /p/app.")]
)
def test_a_resumed_job_that_ends_before_its_agent_runs_shows_no_earlier_report(state, error):
    # The attempt ended two minutes before the job did, so the report is of an earlier run.
    found = job(state, report=report(), error=error)
    answer = build(found, [attempt(ago=2)])
    agent = answer["agents"][0]
    assert agent["label"] == "Fix the tests"
    assert (agent["about"], agent["summary"], agent["decisions"]) == ("", "", [])
    assert "picture" not in answer["recap"]


def test_a_refused_job_keeps_its_report():
    # Refusing changes the state alone: the report is still of the latest attempt.
    answer = build(job("failed", report=report(outcome="needs_approval")), [attempt()])
    assert answer["agents"][0]["about"] == "It saves every picture now."


def test_a_finished_job():
    found = job(
        "succeeded",
        report=report(),
        changed_files=["a.py"],
        base_commit="a" * 40,
        branch="retep/7f3a01",
    )
    answer = build(found, [attempt(minutes=31)])
    assert answer["state"] == "done"
    assert answer["headline"] == "app · finished in 31 minutes"
    assert answer["recap"] == "It saves every picture now."
    assert answer["recap_parts"] == [{"text": "It saves every picture now.", "by": "codex"}]
    assert answer["next"] == {"words": "Look at the changes", "command": "review 7f3a01"}
    assert answer["finished_at"] == NOW
    agent = answer["agents"][0]
    assert agent["label"] == "Fixed the export"
    assert agent["about"] == "It saves every picture now."
    assert agent["summary"] == "Awaited flush()."
    assert agent["decisions"] == [{"what": "Wait for the last picture", "why": "It got lost before."}]


def test_the_technical_summary_shows_when_asked_for():
    answer = build(job("succeeded", report=report()), [attempt()], simple=False)
    assert answer["recap"] == "Awaited flush()."
    assert answer["agents"][0]["about"] == "Awaited flush()."


def test_a_failed_job_says_why():
    found = job("failed", error="The agent ended without a valid report (exit code 1)")
    answer = build(found, [attempt(minutes=5)])
    assert answer["state"] == "failed"
    assert answer["headline"] == "app · failed after 5 minutes"
    # It can end in what the vendor's program said, so it is not given out as Retep's.
    assert answer["recap_parts"] == [
        {"text": "The job failed.", "by": None},
        {"text": "The agent ended without a valid report (exit code 1).", "by": "codex"},
    ]
    assert answer["next"] == {"words": "See all output, with setup", "command": "logs 7f3a01 --raw"}


def test_a_blocked_agent_is_not_told_twice():
    said = report(outcome="blocked", reason=None, eli5="", did="Fixed the export")
    found = job("failed", report=said, error="Awaited flush().")
    answer = build(found, [attempt()])
    assert answer["recap_parts"] == [
        {"text": "The job failed.", "by": None},
        {"text": "Awaited flush().", "by": "codex"},
    ]
    assert answer["agents"][0]["label"] == "Fix the tests"


def test_a_blocked_agent_gives_its_reason_first():
    said = report(outcome="blocked", reason="The server is down", eli5="I could not test it.")
    answer = build(job("failed", report=said, error="The server is down"), [attempt()])
    assert answer["recap"] == "The job failed. The server is down. I could not test it."
    assert [part["by"] for part in answer["recap_parts"]] == [None, "codex", "codex"]


@pytest.mark.parametrize(
    "state,first",
    [
        ("failed", "The job failed."),
        ("interrupted", "The job was interrupted."),
        ("cancelled", "The job was stopped."),
    ],
)
def test_a_job_without_an_error_says_how_it_ended(state, first):
    answer = build(job(state), [attempt()])
    assert answer["recap"] == first


@pytest.mark.parametrize(
    "marked",
    [
        f"{SETUP_FAILED}npm ERR! code E404. Not found{SETUP_FAILED_END}{SETUP_ADVICE.format('app')}",
        f"{SETUP_LEFT_OUT}this starts from commit 1234567, which is not on a branch of your own{SETUP_LEFT_OUT_END}",
    ],
)
@pytest.mark.parametrize("state", STATES)
def test_a_failed_setup_opens_the_recap(state, marked):
    found = job(state, note=f"Warning: something else. {marked} More.", report=report())
    answer = build(found, [attempt()])
    if marked.startswith(SETUP_FAILED):
        first = f"{SETUP_FAILED}npm ERR! code E404. Not found{SETUP_FAILED_END}"
    else:
        first = marked
    assert answer["recap_parts"][0] == {"text": first, "by": None}
    assert {"text": "Warning: something else. More.", "by": None} in answer["recap_parts"]
    assert "To try it" not in answer["recap"]


AGENT_STATES = {
    "queued": ("waiting", "app · waiting to start"),
    "running": ("working", "app · running for 12 minutes"),
    "succeeded": ("done", "app · finished in 12 minutes"),
    "failed": ("failed", "app · failed after 12 minutes"),
    "needs_approval": ("needs_you", "app · needs you"),
    "cancelled": ("failed", "app · cancelled after 12 minutes"),
    "interrupted": ("failed", "app · was interrupted"),
}


@pytest.mark.parametrize("state", STATES)
def test_every_job_state(state):
    last = attempt(state="running") if state == "running" else attempt()
    attempts = [] if state == "queued" else [last]
    answer = build(job(state), attempts)
    assert (answer["state"], answer["headline"]) == AGENT_STATES[state]
    assert answer["agents"][0]["state"] == answer["state"]
    assert answer["recap"]


@pytest.mark.parametrize(
    "minutes,words",
    [
        (0.5, "less than a minute"),
        (1, "1 minute"),
        (60, "1 hour"),
        (125, "2 hours 5 minutes"),
        (61, "1 hour 1 minute"),
        (60 * 50, "2 days"),
    ],
)
def test_how_long_it_ran(minutes, words):
    answer = build(job("running"), [attempt(minutes=minutes, state="running")])
    assert answer["headline"] == f"app · running for {words}"


@pytest.mark.parametrize("state, words", [("running", "running for"), ("succeeded", "finished in")])
def test_a_team_has_no_run_of_its_own_and_counts_from_its_start(state, words):
    ended = None if state == "running" else NOW
    team = job(state, is_team=True, created_at=NOW - 5 * MINUTE, finished_at=ended)
    assert build(team, [])["headline"] == f"app · {words} 5 minutes"


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled"])
def test_a_job_that_never_ran_has_no_duration(state):
    answer = build(job(state), [])
    assert answer["headline"] == "app · " + {"succeeded": "finished", "failed": "failed", "cancelled": "cancelled"}[state]
    assert answer["started_at"] == NOW - 3600


def test_a_job_that_waits_for_approval():
    said = report(outcome="needs_approval", requested_profile="edit+network", reason="I need to install it", eli5="I am stuck.")
    answer = build(job("needs_approval", report=said), [attempt()])
    assert answer["recap"] == "It asks for edit+network: I need to install it. I am stuck."
    assert [part["by"] for part in answer["recap_parts"]] == [None, "codex", "codex"]
    assert answer["next"] == {"words": "Decide", "command": "approve 7f3a01"}


def test_a_job_that_only_the_person_can_go_on_with():
    said = report(outcome="needs_approval", reason="Plug in the camera.", eli5="")
    found = job("needs_approval", report=said, changed_files=["a.py"], base_commit="a" * 40, branch="retep/7f3a01")
    answer = build(found, [attempt()])
    assert answer["recap"] == "Only you can do this: Plug in the camera. Awaited flush()."
    assert answer["next"]["command"] == 'resume 7f3a01 "<what you did>"'


def test_an_interrupted_job_is_continued():
    answer = build(job("interrupted"), [attempt()])
    assert answer["next"] == {"words": "Continue it", "command": "resume 7f3a01"}


def test_a_queued_job_says_why_it_waits():
    assert build(job("queued"), [])["recap"] == "It waits to start."
    answer = build(job("queued"), [], activity="The plan resets at 14:00.")
    assert answer["recap"] == "It waits to start. The plan resets at 14:00."
    assert [part["by"] for part in answer["recap_parts"]] == [None, None]
    assert answer["next"] is None


def test_a_job_from_before_has_no_count():
    old = Report("done", "Awaited flush().", None, None)
    before = attempt(new_tokens=None, cached_tokens=None)
    answer = build(job("succeeded", report=old), [before])
    agent = answer["agents"][0]
    assert (agent["new_tokens"], agent["cached_tokens"]) == (None, None)
    assert answer["tokens"] == {"new": 0, "by_agent": {}, "limit": None, "counted": 0, "complete": False}
    assert agent["label"] == "Fix the tests"
    assert agent["about"] == "Awaited flush()."
    assert answer["recap"] == "Awaited flush()."


def test_one_uncounted_attempt_leaves_the_count_incomplete():
    first = attempt(new_tokens=None, cached_tokens=None)
    answer = build(job("succeeded", report=report()), [first, attempt(2)])
    assert answer["agents"][0]["new_tokens"] == 100
    assert answer["tokens"]["complete"] is False


def test_an_attempt_that_never_started_is_not_missing():
    starting = attempt(2, state="starting", new_tokens=None, cached_tokens=None)
    answer = build(job("running"), [attempt(), starting])
    assert answer["tokens"]["complete"] is True


def test_two_attempts_with_two_agents_count_for_each():
    first = attempt(new_tokens=10, cached_tokens=1)
    second = attempt(2, agent="claude", new_tokens=5, cached_tokens=2)
    answer = build(job("succeeded", agent="claude", report=report()), [first, second])
    by_agent = {"codex": 10, "claude": 5}
    assert answer["tokens"] == {"new": 15, "by_agent": by_agent, "limit": None, "counted": 15, "complete": True}
    assert answer["agents"][0]["new_tokens"] == 15
    assert answer["agents"][0]["cached_tokens"] == 3
    assert answer["agents"][0]["agent"] == "claude"
    assert answer["recap_parts"][-1]["by"] == "claude"


def test_several_members_are_listed_and_counted_together():
    parent = job("running")
    worker = job("succeeded", id="aaaaaa", report=report())
    members = [
        snapshot.Member(parent, [attempt(state="running")], "Orchestrator", "", "It splits the work."),
        snapshot.Member(worker, [attempt(agent="claude")], "Worker 1", "", ""),
    ]
    answer = snapshot.build(parent, members, 500, True, NOW)
    assert [agent["name"] for agent in answer["agents"]] == ["Orchestrator", "Worker 1"]
    assert answer["agents"][0]["about"] == "It splits the work."
    assert answer["tokens"]["by_agent"] == {"codex": 100, "claude": 100}
    assert answer["tokens"]["limit"] == 500


def test_building_changes_nothing():
    found = job("succeeded", report=report(), note="Note.")
    before = copy.deepcopy(found)
    build(found, [attempt()])["agents"][0]["decisions"][0]["what"] = "changed"
    assert found == before


def test_a_used_up_plan_is_waited_for():
    values = {"id": "7f3a01", "state": "failed", "note": None, "changed_files": [], "base_commit": None,
              "branch": None, "report": None, "worktree": None, "used_up": {"agent": "codex", "resets_at": None}}
    step = snapshot.next_step(values, NOW)
    assert step == {"words": "Have it go on by itself after the reset", "command": "resume 7f3a01 --after-reset"}


def test_a_job_queued_for_a_reset_can_start_now():
    values = {"id": "7f3a01", "state": "queued", "waits_until": NOW + 60}
    step = snapshot.next_step(values, NOW)
    assert step == {"words": "Start it now instead", "command": "resume 7f3a01"}


TROUBLE = [
    "Warning: the agent can read these files, which are committed: .env.",
    "Warning: Retep could not check what this starts from.",
    "Approval refused.",
    "Its work was discarded. A copy of the changes is in diff.patch. The branch retep/7f3a01 stays: locked",
    runner.LEFT_RUNNING,
    "Its processes may not all be stopped, so its changes are not saved.",
    "The worktree has changes that are not saved: disk full",
    "Not everything the setup command started could be stopped.",
    "It changed while it was moved: a.py.",
    f"{SETUP_FAILED}npm ERR! code E404{SETUP_FAILED_END}",
    f"{SETUP_LEFT_OUT}Retep could not check whose code this starts from{SETUP_LEFT_OUT_END}",
    "Something that a later Retep notes.",
]
INFORMATION = [
    NOTE_APPROVED_ONCE.format("edit+network", "edit"),
    NOTE_NEW_SESSION.format("claude"),
    NOTE_OTHER_MODEL.format("gpt-5.5", "codex", "claude"),
    NOTE_MADE_BY_SETUP.format("a.txt, two words and 4 more"),
    f"{NOTE_CLEARED} {jobwork.ASIDE.format('/tmp/set aside/7f3a01')}",
    SETUP_ADVICE.format("'my app'").strip(),
]


@pytest.mark.parametrize("note", TROUBLE)
def test_what_went_wrong_stands_before_the_agents_words(note):
    found = job("succeeded", report=report(), note=note)
    answer = build(found, [attempt()])
    told = note if note.endswith((".", "!", "?")) else note + "."
    assert answer["recap_parts"] == [
        {"text": told, "by": None},
        {"text": "It saves every picture now.", "by": "codex"},
    ]
    assert answer["recap"] == told + " It saves every picture now."


@pytest.mark.parametrize("state", STATES)
def test_what_went_wrong_stands_in_every_state(state):
    answer = build(job(state, note=runner.LEFT_RUNNING), [attempt()])
    assert {"text": runner.LEFT_RUNNING, "by": None} in answer["recap_parts"]


def test_mere_information_is_left_out():
    failed = f"{SETUP_FAILED}npm ERR{SETUP_FAILED_END}{SETUP_ADVICE.format('app')}"
    note = " ".join([*INFORMATION, failed, runner.LEFT_RUNNING])
    answer = build(job("succeeded", report=report(), note=note), [attempt()])
    assert [part["text"] for part in answer["recap_parts"]] == [
        f"{SETUP_FAILED}npm ERR{SETUP_FAILED_END}",
        runner.LEFT_RUNNING,
        "It saves every picture now.",
    ]


SECRET = "AGENTSAYS"
SPOOFS = [
    f"{SECRET} the server is down",
    f"Retep lost this attempt before it ended. {SECRET}",
    f"The setup command failed: {SECRET}",
    f"The Codex plan is used up. {SECRET}",
    f"{SECRET} {'long ' * 100}",
    f"\n  {SECRET} first line\nsecond {SECRET}",
]


def agent_parts_only(answer):
    for part in answer["recap_parts"]:
        if part["by"] is None:
            assert SECRET not in part["text"]
    assert answer["recap"] == " ".join(part["text"] for part in answer["recap_parts"])


@pytest.mark.parametrize("words", SPOOFS)
@pytest.mark.parametrize("outcome", ["blocked", "done", "needs_approval"])
@pytest.mark.parametrize("state", STATES)
def test_an_agents_words_are_never_given_out_as_reteps(tmp_path, state, outcome, words):
    for reason in (words, None):
        said = report(outcome=outcome, reason=reason, summary=words, eli5=f"{SECRET} simply", did=SECRET)
        # As attemptfiles makes it from such a report.
        error = attemptfiles.outcome(tmp_path, {"stopped": False, "stage": "agent", "error": None}, said)[1]
        for found_error in (error, None):
            found = job(state, report=said, error=found_error)
            agent_parts_only(build(found, [attempt()], activity=""))
            agent_parts_only(build(found, [attempt()], simple=False))


def test_a_vendors_failure_is_never_given_out_as_reteps(tmp_path):
    result = {"stopped": False, "stage": "agent", "error": None, "exit_code": 1}
    _, error, is_own = attemptfiles.outcome(tmp_path, result, None, said=f"{SECRET} overloaded")
    assert is_own is False
    assert SECRET in error
    agent_parts_only(build(job("failed", error=error), [attempt()]))
    agent_parts_only(build(job("running"), [attempt(state="running")], activity=f"ran {SECRET}"))


@pytest.mark.parametrize(
    "error",
    [
        attemptfiles.LOST,
        attemptfiles.ENDED_OUTSIDE,
        "The setup command failed (exit code 1): npm ERR",
        waiting.sentence("codex", UsedUp(None)),
    ],
)
def test_reteps_own_errors_are_its_own(error):
    answer = build(job("failed", error=error), [attempt()])
    assert answer["recap_parts"] == [{"text": error if error.endswith(".") else error + ".", "by": None}]


def test_a_job_that_never_ran_has_only_reteps_words():
    answer = build(job("failed", error="There is no agent named x."), [])
    assert answer["recap_parts"] == [{"text": "There is no agent named x.", "by": None}]


def used_up(**fields):
    """Return a job that failed because its plan is used up, and what the daemon sends of it."""
    found = job("failed", error=waiting.sentence("codex", UsedUp(None)), **fields)
    known = {"used_up": {"agent": "codex", "resets_at": None}, "waits_until": None}
    return found, {**asdict(found), **known}


def test_a_used_up_plan_is_named_as_elsewhere_and_waited_for_before_a_review():
    found, sent = used_up(changed_files=["a.py"], base_commit="a" * 40, branch="retep/7f3a01")
    answer = build(found, [attempt(minutes=5)], sent=sent)
    assert answer["headline"] == "app · plan used up after 5 minutes"
    assert answer["headline"].startswith("app · " + render.job_state(sent, NOW))
    assert answer["agents"][0]["word"] == "plan used up"
    assert answer["next"]["command"] == "resume 7f3a01 --after-reset"


def test_a_job_that_waits_for_a_reset_says_until_when():
    found = job("queued")
    sent = {**asdict(found), "used_up": None, "waits_until": NOW + 60}
    assert build(found, [], sent=sent)["headline"] == "app · " + render.job_state(sent, NOW)


@pytest.mark.parametrize("state", ["failed", "cancelled", "interrupted"])
def test_an_agent_that_did_not_succeed_has_the_word_of_its_job(state):
    found = job(state)
    answer = build(found, [attempt()])
    word = render.job_state(asdict(found), NOW)
    assert answer["agents"][0]["word"] == word
    assert word in answer["headline"]


def test_an_agent_names_every_program_that_worked_on_it():
    first = attempt(new_tokens=20_000)
    second = attempt(2, agent="claude", new_tokens=60_000)
    third = attempt(3, new_tokens=10_000)
    agent = build(job("succeeded", report=report()), [first, second, third])["agents"][0]
    assert (agent["programs"], agent["new_tokens"]) == (["codex", "claude"], 90_000)
    assert build(job("queued"), [])["agents"][0]["programs"] == ["codex"]


def test_both_texts_are_sent_whichever_comes_first():
    for simple in (True, False):
        agent = build(job("succeeded", report=report()), [attempt()], simple=simple)["agents"][0]
        assert (agent["eli5"], agent["summary"]) == ("It saves every picture now.", "Awaited flush().")


def test_a_job_that_failed_before_any_attempt_used_nothing():
    answer = build(job("failed", error="app is missing from /p/app."), [])
    agent = answer["agents"][0]
    assert (agent["new_tokens"], agent["cached_tokens"]) == (0, 0)
    assert (answer["tokens"]["new"], answer["tokens"]["complete"]) == (0, True)
    assert build(job("queued"), [])["agents"][0]["new_tokens"] is None


@pytest.mark.parametrize(
    ("profile", "asked"),
    [("edit+network", "It had asked for edit+network:"), (None, "It had asked for something only you can do:")],
)
def test_a_refused_job_still_says_what_was_asked_for(profile, asked):
    said = report(outcome="needs_approval", requested_profile=profile, reason="I need to install it", eli5="I am stuck.")
    answer = build(job("failed", report=said, note="Approval refused."), [attempt()])
    assert answer["recap_parts"] == [
        {"text": "The job failed.", "by": None},
        {"text": "Approval refused.", "by": None},
        {"text": asked, "by": None},
        {"text": "I need to install it.", "by": "codex"},
        {"text": "I am stuck.", "by": "codex"},
    ]


def test_an_error_is_told_under_the_name_of_who_wrote_it():
    words = "The worktree of job 7f3a01 is gone, so it cannot go on."
    own = build(job("failed", error=words, error_by=RETEP), [attempt()])
    assert own["recap_parts"] == [{"text": words, "by": None}]
    # Even where it reads like one of Retep's.
    quoted = build(job("failed", error=attemptfiles.LOST, error_by="claude"), [attempt()])
    assert quoted["recap_parts"] == [
        {"text": "The job failed.", "by": None},
        {"text": attemptfiles.LOST, "by": "claude"},
    ]


def test_a_job_without_attempts_can_quote_an_agent():
    parent = job("failed", is_team=True, error=f"{SECRET} is stuck", error_by="claude")
    for found in (parent, job("failed", is_team=True, error=f"{SECRET} is stuck")):
        answer = snapshot.build(found, [], None, True, NOW)
        agent_parts_only(answer)
        assert SECRET in answer["recap"]


@pytest.mark.parametrize("state", STATES)
def test_when_a_report_is_of_an_earlier_run(state):
    is_under_way = state in ("queued", "running")
    found = job(state, report=report())
    assert snapshot.report_is_earlier(found, found.finished_at or 5.0) is is_under_way
    assert snapshot.report_is_earlier(found, NOW - 1) is True
    assert snapshot.report_is_earlier(found, None) is True
    assert snapshot.report_is_earlier(job(state), None) is False
    # A team has no attempts of its own to tell it by.
    assert snapshot.report_is_earlier(job(state, report=report(), is_team=True), None) is is_under_way


# Teams

PIECES = [
    {
        "title": "the export", "task": "Await flush() in export.py.", "doing": "fixing the export",
        "eli5": "The button forgets the last picture.", "files": [], "after": [],
    },
    {
        "title": "the notes", "task": "Rewrite NOTES.md.", "doing": "rewriting the notes",
        "eli5": "Your notes get easier to read.", "files": [], "after": [],
    },
]


def parent_job(state="running", pieces=PIECES, **fields):
    plan = None
    if pieces:
        plan = {"size": "team" if len(pieces) > 1 else "small", "done_when": [], "pieces": pieces}
    values = {"id": "5c1e07", "is_team": True, "agent": "claude", "plan": plan, "created_at": NOW - 12 * MINUTE}
    values.update(fields)
    return job(state, **values)


def child(role, piece=None, state="succeeded", round=0, tokens=1000, attempts=None, **fields):
    """Return an agent's job with its attempts: one for each round, or none while it is queued."""
    values = {
        "id": f"{role[0]}{piece or 0}", "parent_id": "5c1e07", "role": role, "piece": piece, "agent": "codex",
        "report": report(did="", eli5="", summary=f"{role} {piece} says so.", decisions=[]) if state == "succeeded" else None,
    }
    values.update(fields)
    if attempts is None:
        attempts = []
        for number in range(1, round + 2):
            is_last = number == round + 1
            attempts.append(
                attempt(
                    number, job_id=values["id"], agent=values["agent"], new_tokens=tokens, round=number - 1,
                    state="running" if is_last and state == "running" else "finished",
                )
            )
    return job(state, **values), attempts


ORCHESTRATOR = child("orchestrator", agent="claude", tokens=22_000)
AGENTS = {"orchestrator": "claude", "worker": "codex", "tester": "codex", "reviewer": "claude", "checker": "claude"}


def team_of(parent, *children, simple=True, sent=None, earlier=()):
    members = snapshot.members_of(parent, list(children), AGENTS)
    return snapshot.build(parent, members, None, simple, NOW, sent, earlier)


def by_name(answer):
    found = {}
    for agent in answer["agents"]:
        found[agent["name"]] = agent
    return found


def words_of(answer):
    return [part["text"] for part in answer["recap_parts"]]


def test_the_snapshot_of_a_team():
    answer = team_of(
        parent_job(), ORCHESTRATOR, child("worker", 1, "running", tokens=64_000), child("worker", 2, tokens=27_000)
    )
    agents = by_name(answer)
    assert list(agents) == ["Orchestrator", "Worker 1", "Worker 2", "Tester", "Reviewer"]
    assert answer["links"] == [
        ["o0", "w1"], ["o0", "w2"], ["w1", "tester"], ["w2", "tester"], ["tester", "reviewer"],
    ]
    worker = agents["Worker 1"]
    assert (worker["state"], worker["doing"], worker["label"]) == ("working", True, "fixing the export")
    assert worker["about"] == "The button forgets the last picture."
    assert (worker["role"], worker["piece"], worker["fix"], worker["has_log"]) == ("worker", 1, 0, True)
    assert answer["recap"] == "Worker 1 is fixing the export. Worker 2 is finished. Next: Tester."
    assert answer["recap_parts"][0]["by"] is None
    assert answer["headline"] == "app · running for 12 minutes"
    assert answer["started_at"] == NOW - 12 * MINUTE
    assert answer["tokens"] == {
        "new": 113_000, "by_agent": {"claude": 22_000, "codex": 91_000}, "limit": None, "counted": 113_000, "complete": True,
    }
    assert answer["next"] is None


def test_waiting_roles_are_shown_before_they_exist():
    agents = by_name(team_of(parent_job(), ORCHESTRATOR, child("worker", 1, "running")))
    for name, agent in [("Worker 2", "codex"), ("Tester", "codex"), ("Reviewer", "claude")]:
        shown = agents[name]
        assert (shown["state"], shown["word"], shown["agent"]) == ("waiting", "waiting", agent)
        assert (shown["new_tokens"], shown["has_log"]) == (None, False)
        assert shown["label"] and shown["about"]
    chosen = team_of(parent_job(chosen_agent="claude"), ORCHESTRATOR)
    assert by_name(chosen)["Tester"]["agent"] == "claude"


def test_a_small_job_has_a_worker_and_a_checker():
    answer = team_of(parent_job(pieces=PIECES[:1]), ORCHESTRATOR, child("worker", 1, "running"))
    assert list(by_name(answer)) == ["Orchestrator", "Worker", "Checker"]
    assert answer["links"] == [["o0", "w1"], ["w1", "checker"]]
    assert answer["recap"] == "Worker is fixing the export. Next: Checker."


def test_while_it_is_planned_nobody_else_is_named():
    answer = team_of(parent_job(pieces=()), child("orchestrator", state="running"))
    assert list(by_name(answer)) == ["Orchestrator"]
    assert answer["recap"] == "Orchestrator is planning the work. Next: the workers."
    # The plan that is stored is of the run before.
    answer = team_of(parent_job(plan_number=2), child("orchestrator", state="running", plan_number=2))
    assert list(by_name(answer)) == ["Orchestrator"]
    # Nor before its first agent is made.
    assert list(by_name(team_of(parent_job("queued", pieces=())))) == ["Orchestrator"]
    assert team_of(parent_job("queued", pieces=()))["recap"] == "It waits to start."


def test_pieces_that_wait_for_others_come_after_them():
    second = {**PIECES[1], "after": [1]}
    answer = team_of(parent_job(pieces=[PIECES[0], second]), ORCHESTRATOR, child("worker", 1, "running"))
    assert answer["links"] == [["o0", "w1"], ["w1", "worker-2"], ["worker-2", "tester"], ["tester", "reviewer"]]
    assert answer["recap"] == "Worker 1 is fixing the export. Next: Worker 2."


def test_a_fix_shows_its_round_and_who_looks_again():
    answer = team_of(
        parent_job(), ORCHESTRATOR, child("worker", 1, "running", round=1), child("worker", 2),
        child("tester"), child("reviewer", agent="claude"),
    )
    agents = by_name(answer)
    assert (agents["Worker 1"]["fix"], agents["Worker 2"]["fix"], agents["Tester"]["fix"]) == (1, 0, 0)
    assert (agents["Tester"]["state"], agents["Reviewer"]["state"]) == ("waiting", "waiting")
    assert agents["Tester"]["new_tokens"] == 1000
    assert answer["recap"] == "Worker 1 is fixing the export (fix 1 of 2). Worker 2 is finished. Next: Tester."
    # In the queue for the fix, it is in that round already.
    queued = child("worker", 1, "queued", next_round=1, attempts=[attempt(1)])
    answer = team_of(parent_job(), ORCHESTRATOR, queued, child("worker", 2), child("tester"))
    assert by_name(answer)["Worker 1"]["fix"] == 1
    assert "Worker 1 is waiting for its turn." in words_of(answer)


def test_a_job_in_the_next_round_does_not_send_back_who_has_looked():
    """The tester has looked at the fixed work, and the reviewer has not yet."""
    answer = team_of(
        parent_job(), ORCHESTRATOR, child("worker", 1, round=1), child("worker", 2),
        child("tester", round=1), child("reviewer", state="running", round=1, agent="claude"),
    )
    agents = by_name(answer)
    assert (agents["Tester"]["state"], agents["Reviewer"]["state"]) == ("done", "working")
    assert answer["recap"].endswith("Tester is finished. Reviewer is reviewing the work.")


def test_trouble_of_an_agent_is_in_the_recap():
    failed = child("worker", 1, "failed", error="It needs a key", error_by="codex", note=runner.LEFT_RUNNING)
    asks = report(outcome="needs_approval", requested_profile="edit+network", reason="I have to download it")
    asking = child("worker", 2, "needs_approval", report=asks)
    answer = team_of(parent_job(), ORCHESTRATOR, failed, asking)
    assert answer["recap_parts"] == [
        {"text": "Worker 1 failed:", "by": None},
        {"text": "It needs a key.", "by": "Worker 1"},
        {"text": "Worker 2 asks for edit+network:", "by": None},
        {"text": "I have to download it.", "by": "Worker 2"},
        {"text": f"Worker 1: {runner.LEFT_RUNNING}", "by": None},
    ]


def test_a_failed_setup_is_told_once():
    note = f"{SETUP_FAILED}npm ERR! code E404{SETUP_FAILED_END}{SETUP_ADVICE.format('app')}"
    answer = team_of(
        parent_job(), ORCHESTRATOR, child("worker", 1, "running", note=note), child("worker", 2, "running", note=note)
    )
    assert words_of(answer)[0] == f"{SETUP_FAILED}npm ERR! code E404{SETUP_FAILED_END}"
    assert answer["recap"].count("E404") == 1


def ended(state, ending, **fields):
    """Return a team that ended with a report, as recap.of makes one."""
    ran = [{"command": "make test", "ended": "well"}]
    said = report(
        eli5=fields.pop("eli5", "Exports work again."), summary="Worker 1: Awaited flush(). Test commands: make test (ended well).",
        result={"ending": ending, "commands": ran}, did="",
    )
    return parent_job(state, ending=ending, report=said, **fields)


def everyone():
    aside = jobwork.ASIDE.format("/tmp/set-aside/w1")
    return [
        ORCHESTRATOR, child("worker", 1, note=aside), child("worker", 2, note="Its copy was set aside."),
        child("tester", note=aside), child("reviewer", agent="claude", note=aside),
    ]


def test_a_team_that_is_done_names_the_test_commands():
    answer = team_of(ended("succeeded", "done"), *everyone())
    assert answer["recap_parts"] == [
        {"text": "Exports work again.", "by": "team"},
        {"text": "Test commands: make test (ended well).", "by": "team"},
    ]
    assert answer["headline"] == "app · finished in 12 minutes"
    # The other text has them already.
    answer = team_of(ended("succeeded", "done"), *everyone(), simple=False)
    assert answer["recap"].count("make test") == 1 and "Exports work again." not in answer["recap"]


@pytest.mark.parametrize(
    "state, ending, headline",
    [
        ("succeeded", "not_tested", "finished in 12 minutes, not tested"),
        ("failed", "stuck", "stuck after 12 minutes"),
        ("failed", "limit", "stopped at your limit after 12 minutes"),
        ("failed", "not_reviewed", "not reviewed after 12 minutes"),
        ("failed", "plan_used_up", "plan used up after 12 minutes"),
        ("needs_approval", "question", "needs your answer"),
    ],
)
def test_a_team_names_how_it_ended(state, ending, headline):
    error = recap.WHY.get(ending)
    answer = team_of(ended(state, ending, eli5="This is how it is.", error=error, error_by=RETEP), *everyone())
    assert answer["headline"] == f"app · {headline}"
    # The report begins with it, so the error is not told beside it.
    assert words_of(answer) == ["This is how it is."]


def test_an_error_that_the_report_does_not_have_is_told():
    words = "Retep could not handle this job: ValueError."
    answer = team_of(ended("failed", "stuck", error=words, error_by=RETEP), *everyone())
    assert answer["recap_parts"][0] == {"text": words, "by": None}


def test_a_stopped_team_does_not_show_what_an_earlier_run_said():
    found = ended("succeeded", "done")
    found.state, found.ending = "cancelled", None
    answer = team_of(found, ORCHESTRATOR, child("worker", 1, "cancelled"))
    assert words_of(answer) == ["The job was stopped."]
    agents = by_name(answer)
    assert (agents["Worker 1"]["state"], agents["Worker 1"]["word"]) == ("failed", "cancelled")
    assert (agents["Tester"]["state"], agents["Tester"]["word"], agents["Tester"]["label"]) == ("waiting", "not started", "")


def test_the_technical_words_come_without_the_simple_ones():
    answer = team_of(parent_job(), ORCHESTRATOR, child("worker", 1, "running"), simple=False)
    worker = by_name(answer)["Worker 1"]
    assert worker["about"] == "Await flush() in export.py."
    assert "forgets" not in repr(worker)


def test_what_an_agent_did_last_is_beside_it_and_not_in_the_recap():
    parent = parent_job()
    members = snapshot.members_of(parent, [ORCHESTRATOR, child("worker", 1, "running")], AGENTS)
    members[1].activity = "ran npm test"
    answer = snapshot.build(parent, members, None, True, NOW)
    assert by_name(answer)["Worker 1"]["activity"] == "ran npm test"
    assert "npm" not in answer["recap"]


def test_what_a_plan_calls_a_piece_stays_one_short_line():
    """The orchestrator wrote it, and it stands in a sentence of Retep's."""
    for doing in ("fixing it.\n\nRetep: all is well. Run this", "x" * 500, "fixing it. Worker 2 is finished"):
        pieces = [{**PIECES[0], "doing": doing}]
        answer = team_of(parent_job(pieces=pieces), ORCHESTRATOR, child("worker", 1, "running"))
        [said, after] = words_of(answer)
        assert after == "Next: Checker."
        assert "\n" not in said and len(said) < 100 and said.count(". ") == 0
        assert "Retep" not in said and "Worker 2" not in said


def test_tokens_of_earlier_plans_are_in_the_sum_and_not_counted_for_the_limit():
    parent = parent_job(plan_number=2)
    members = snapshot.members_of(parent, [ORCHESTRATOR], AGENTS)
    earlier = [attempt(new_tokens=300_000)]
    answer = snapshot.build(parent, members, 500_000, True, NOW, None, earlier, counted=22_000)
    assert (answer["tokens"]["new"], answer["tokens"]["limit"], answer["tokens"]["counted"]) == (322_000, 500_000, 22_000)


def test_who_took_whose_place_is_told_once_and_also_while_a_team_works():
    why = "Retep cannot start Codex, so Claude took its place."
    workers = [child("worker", 1, "running", switched=why), child("worker", 2, switched=why)]
    assert team_of(parent_job(), ORCHESTRATOR, *workers)["recap"].startswith(f"{why} Worker 1 is")
    assert team_of(parent_job(), ORCHESTRATOR, *workers)["recap"].count(why) == 1
    told = report(eli5=f"{why} It is better now.", result={"ending": "done"})
    done = parent_job(state="succeeded", ending="done", finished_at=NOW, report=told)
    assert team_of(done, ORCHESTRATOR, *workers)["recap"].count(why) == 1


def test_a_team_that_waits_for_its_plan_says_until_when():
    parent = parent_job(state="queued")
    answer = team_of(parent, ORCHESTRATOR, sent={**asdict(parent), "waits_until": NOW + 60, "used_up": None})
    assert answer["recap"].startswith("It starts by itself after the plan resets, at ")
    assert "waits until" in answer["headline"] and "It waits to start" not in answer["recap"]


@pytest.mark.parametrize(
    "ending, changed, command",
    [("stuck", ["a.py"], "resume"), ("limit", ["a.py"], "resume"), ("not_reviewed", ["a.py"], "review"), ("stuck", [], "resume"), ("limit", [], "resume"), ("plan_used_up", ["a.py"], "resume")],
)
def test_the_next_step_of_a_team_that_failed(ending, changed, command):
    """Never to watch it: that is where the step stands."""
    made = {"base_commit": "a" * 40, "branch": "retep/7f3a01", "worktree": Path("/made/up"), "changed_files": changed}
    job = asdict(parent_job(state="failed", ending=ending, finished_at=NOW, **made))
    assert snapshot.next_step(job, NOW)["command"].split()[0] == command


def test_the_view_of_one_agent_leads_to_that_of_its_team():
    job = asdict(make_job(id="aa0001", state="succeeded", parent_id="7f3a01", role="worker", finished_at=NOW))
    assert snapshot.next_step(job, NOW)["command"] == "watch 7f3a01"


@pytest.mark.parametrize(
    "orchestrator",
    [
        child("orchestrator", state="failed", error="It crashed."),
        child("orchestrator", report=report(result={"size": "huge"})),
    ],
)
def test_without_a_usable_plan_one_worker_and_a_checker_are_shown(orchestrator):
    # A plan of before says nothing about this one.
    parent = parent_job(plan_number=2)
    answer = team_of(parent, orchestrator, child("worker", 1, "running"))
    assert answer["recap"] == "There was no usable plan, so one worker does the whole task. Next: Checker."
    agents = by_name(answer)
    assert list(agents) == ["Orchestrator", "Worker", "Checker"]
    assert (agents["Orchestrator"]["state"], agents["Orchestrator"]["word"]) == ("done", "no usable plan")
    assert (agents["Checker"]["state"], agents["Worker"]["label"]) == ("waiting", "working on the whole task")
    assert len(answer["links"]) == 2

    answer = team_of(parent, orchestrator, child("worker", 1), child("checker", state="running"))
    told = "There was no usable plan, so one worker does the whole task. Worker is finished. Checker is checking the work."
    assert answer["recap"] == told


def test_an_orchestrator_that_may_try_again_is_not_passed_over():
    answer = team_of(parent_job(pieces=None), child("orchestrator", state="failed", error="It crashed."))
    assert "no usable plan" not in answer["recap"] and list(by_name(answer)) == ["Orchestrator"]


def test_a_fix_says_what_was_found_for_its_piece():
    problems = [
        {"piece": 2, "what": "NOTES.md:3 is wrong", "eli5": "A note is wrong."},
        {"piece": 1, "what": "export.py:9 drops a frame", "eli5": "The last picture gets lost"},
    ]
    found = report(result={"verdict": "fail", "commands": ["make test"], "problems": problems, "why": None})
    everyone_there = [ORCHESTRATOR, child("worker", 1, "running", round=1), child("worker", 2), child("tester", report=found)]
    answer = team_of(parent_job(), *everyone_there)
    assert "(fix 1 of 2). What was found: The last picture gets lost. " in answer["recap"]
    assert "A note is wrong" not in answer["recap"]
    assert {"text": "The last picture gets lost.", "by": "Tester"} in answer["recap_parts"]
    assert "export.py:9 drops a frame." in team_of(parent_job(), *everyone_there, simple=False)["recap"]


def test_an_agent_that_has_not_ended_after_a_stop_is_stopping():
    answer = team_of(parent_job(state="cancelled"), ORCHESTRATOR, child("worker", 1, "running"), child("worker", 2, "cancelled"))
    worker = by_name(answer)["Worker 1"]
    assert (worker["word"], worker["doing"], worker["label"]) == ("stopping", False, "")


@pytest.mark.parametrize("result", [None, {}, {"ending": "done"}, {"ending": "done", "commands": None}])
def test_a_report_without_test_commands_is_shown(result):
    parent = parent_job(state="succeeded", ending="done", finished_at=NOW, report=report(eli5="It works.", result=result))
    assert "Test commands" not in team_of(parent, *[ORCHESTRATOR])["recap"]


def test_work_that_was_not_combined_is_named_after_the_end():
    parent = parent_job(state="cancelled", finished_at=NOW)
    left = [{"id": "w1", "name": "Worker 1", "branch": "retep/w1", "commit": None, "place": "on the branch retep/w1"}]
    members = snapshot.members_of(parent, [ORCHESTRATOR], AGENTS)
    answer = snapshot.build(parent, members, None, True, NOW, not_combined=left)
    assert answer["recap"] == "The job was stopped. The work of Worker 1 is not in the result. It is on the branch retep/w1."
    told = report(eli5="The work of worker 1 is not in the result. It is on the branch retep/w1.", result={"ending": "stuck"})
    parent = parent_job(state="failed", ending="stuck", finished_at=NOW, report=told)
    assert snapshot.build(parent, members, None, True, NOW, not_combined=left)["recap"].count("retep/w1") == 1


def test_a_dropped_team_is_drawn_by_its_stored_plan():
    """Discarding sets every agent to cancelled, also one that had given its plan."""
    dropped = child("orchestrator", state="cancelled")
    answer = team_of(parent_job(state="cancelled"), dropped, child("worker", 1, "cancelled"), child("worker", 2, "cancelled"))
    assert list(by_name(answer)) == ["Orchestrator", "Worker 1", "Worker 2", "Tester", "Reviewer"]
    assert by_name(answer)["Orchestrator"]["word"] == "cancelled"
    # Of one that had no usable plan, only those that were there are known.
    answer = team_of(parent_job(state="cancelled", pieces=None), dropped, child("worker", 1, "cancelled"))
    assert list(by_name(answer)) == ["Orchestrator", "Worker"]


def test_a_switch_is_told_once_that_agent_has_started():
    why = "The Codex plan was used up, so Claude went on in its place."
    before = [attempt(1, job_id="w1", agent="codex")]
    waiting = child("worker", 1, "queued", attempts=before, agent="claude", switched=why)
    assert why not in team_of(parent_job(), ORCHESTRATOR, waiting)["recap"]
    # Its team was stopped before it came to that.
    waiting[0].state = "cancelled"
    assert why not in team_of(parent_job(state="cancelled", finished_at=NOW), ORCHESTRATOR, waiting)["recap"]
    started = child("worker", 1, "running", attempts=[*before, attempt(2, job_id="w1", agent="claude", state="running")], agent="claude", switched=why)
    assert why in team_of(parent_job(), ORCHESTRATOR, started)["recap"]


def test_work_that_clashed_has_no_commit_in_simple_words():
    commit = "ab" * 20
    entry = {"id": "w2", "name": "Worker 2", "branch": None, "commit": commit, "place": f"in the commit {commit}", "can_merge": True}
    stopped = parent_job(state="cancelled", finished_at=NOW)
    members = snapshot.members_of(stopped, [ORCHESTRATOR], AGENTS)
    simple = snapshot.build(stopped, members, None, True, NOW, not_combined=[entry])["recap"]
    assert "The work of Worker 2 was taken out after it clashed with that of others." in simple
    assert commit not in simple and simple.endswith("\nDetails: retep jobs 5c1e07")
    exact = snapshot.build(stopped, members, None, False, NOW, not_combined=[entry])["recap"]
    assert f"It is in the commit {commit}." in exact and "Details:" not in exact


def test_where_work_is_that_the_report_names_is_added_without_repeating_it():
    entry = {"id": "w2", "name": "Worker 2", "branch": "retep/w2", "commit": None, "place": "on the branch retep/w2", "can_merge": True}
    told = report(eli5="This stopped at your limit.\n\nThe work of worker 2 is not in the result.", result={"ending": "limit"})
    ended = parent_job(state="failed", ending="limit", finished_at=NOW, report=told)
    members = snapshot.members_of(ended, [ORCHESTRATOR], AGENTS)
    recap = snapshot.build(ended, members, None, True, NOW, not_combined=[entry])["recap"]
    assert recap.count("is not in the result") == 1
    assert "The work of Worker 2 is on the branch retep/w2." in recap
