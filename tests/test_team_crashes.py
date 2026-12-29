"""Retep is killed at each step of a team, and a new one takes over. Only the agent is fake."""

import os
import signal
import subprocess
import sys
import time

import pytest
from conftest import git
from job_world import TeamWorld, checked, plan, problem, wait_for_file
from test_runner_crashes import SCRIPT

from retep import copies, isolation, paths, waiting
from retep.jobinput import JobError

# In a job with one round of fixes, for each step of the engine, the places to be killed at.
STEPS = {
    "begin": [("retep.jobstore:JobStore.move", "before", "running"), ("retep.jobstore:JobStore.move", "after", "running")],
    "start": [
        ("retep.jobstore:JobStore.add_child", "before", "worker"),
        ("retep.jobstore:JobStore.add_child", "after", "worker"),
        ("retep.jobstore:JobStore.add_child", "after", "checker"),
    ],
    "launch": [
        ("retep.runner:Runner._launch", "before"),
        ("retep.jobstore:JobStore.add_attempt", "before"),
        ("retep.processes:start_supervisor", "after"),
        ("retep.runner:Runner._finish", "before"),
        ("retep.jobstore:JobStore.move", "after", "succeeded"),
    ],
    "merge": [
        ("retep.isolation:merge", "before"),
        ("retep.isolation:_note_move", "after"),
        ("retep.isolation:_not_written", "after"),
        ("retep.isolation:merge", "after"),
    ],
    "merge-noted": [("retep.team.engine:Engine._merge", "after")],
    "again": [
        ("retep.runner:Runner._again", "before"),
        ("retep.isolation:bring_on", "before"),
        ("retep.isolation:bring_on", "after"),
        ("retep.runner:Runner._bring_forward", "after"),
        ("retep.jobstore:JobStore.queue_child", "before"),
        ("retep.jobstore:JobStore.queue_child", "after"),
    ],
    "end": [
        ("retep.team.engine:Engine._end", "before"),
        ("retep.team.recap:of", "after"),
        ("retep.team.engine:Engine._end", "after"),
        ("retep.isolation:set_aside", "before"),
        ("retep.isolation:set_aside", "after"),
    ],
}
POINTS = []
for name, places in STEPS.items():
    for place in places:
        POINTS.append(pytest.param(place, id=f"{name}: {' '.join(place)}"))
FIXED = [
    ("orchestrator", None, 0, None),
    ("worker", 1, 0, None),
    ("checker", None, 0, None),
    ("worker", 1, 1, "fix"),
    ("checker", None, 1, "fix"),
]


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    yield made
    made.runner.close()


def crash(world, task: str, point: tuple):
    """Have a team at work in a Retep that is killed at the point. Return the parent."""
    return crash_doing(world, f"Team: {task}", point)


def crash_doing(world, task: str, point: tuple):
    """Do what crash_at makes of the task in a Retep that is killed at the point. Return the job."""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(SCRIPT.parent)
    command = [sys.executable, str(SCRIPT), str(world.agent.control), task, *point]
    result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=120)
    assert result.returncode == -signal.SIGKILL, result.stderr
    (parent,) = world.jobs.jobs()
    return parent


def check_merges(world, parent, count: int) -> None:
    """Each commit is noted once and merged once, and all of them are in the branch."""
    assert len(parent.merged) == len(set(parent.merged)) == count
    merges = git(world.repo, "rev-list", "--merges", "--parents", f"main..{parent.branch}").splitlines()
    combined = []
    for line in merges:
        combined.append(line.split()[2])
    assert sorted(combined) == sorted(parent.merged)


@pytest.mark.parametrize("point", POINTS)
def test_a_crash_at_any_step_starts_nothing_twice(world, point):
    world.agent.script("worker", {"files": {"a.txt": "one\n"}}, {"files": {"a.txt": "two\n", "b.txt": "b\n"}})
    world.agent.script("checker", checked("fail", "fix", problem(1)), checked("pass", "approve"))
    job = crash(world, "Fix it", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending, parent.error) == ("succeeded", "done", None)
    assert parent.report.eli5 == "It is better now."
    assert world.launched() == FIXED
    check_merges(world, parent, 2)
    assert (world.file(parent, "a.txt"), world.file(parent, "b.txt")) == ("two", "b")
    assert parent.changed_files == ["a.txt", "b.txt"]
    assert git(world.repo, "status", "--porcelain") == ""
    end = time.monotonic() + 30
    while world.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    for child in world.jobs.children(parent.id):
        assert (paths.set_aside_root() / child.id).is_dir()
        assert child.worktree is None


CLASHES = [
    ("retep.isolation:merge", "after", "*Part 2"),
    ("retep.jobstore:JobStore.update_job", "after", "*same.txt."),
    ("retep.jobstore:JobStore.queue_child", "after"),
    ("retep.isolation:bring_on", "after"),
]


@pytest.mark.parametrize("point", CLASHES, ids=" ".join)
def test_a_crash_around_a_clash_counts_it_once(world, point):
    world.agent.script("orchestrator", plan([], []))
    world.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    # It ends later, so its work is the second to be merged.
    world.agent.script("worker 2", {"shell": "sleep 1; echo two > same.txt"}, {"files": {"same.txt": "both\n"}})
    job = crash(world, "Fix it", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert sorted(world.launched(), key=str) == sorted(
        [
            ("orchestrator", None, 0, None),
            ("worker", 1, 0, None),
            ("worker", 2, 0, None),
            ("worker", 2, 0, "clash"),
            ("tester", None, 0, None),
            ("reviewer", None, 0, None),
        ],
        key=str,
    )
    check_merges(world, parent, 2)
    assert world.file(parent, "same.txt") == "both"


@pytest.mark.parametrize(
    "point",
    [
        ("retep.jobstore:JobStore.update_job", "after", "*same.txt."),
        ("retep.isolation:bring_on", "after"),
        ("retep.runner:Runner._again", "after"),
    ],
    ids=" ".join,
)
def test_a_crash_after_a_clash_loses_no_piece_whenever_retep_is_killed(world, point):
    world.agent.script("orchestrator", plan([], []))
    world.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    crashed = {"word": "crash", "shell": "true"}
    world.agent.script("worker 2", {"shell": "sleep 1; echo two > same.txt"}, crashed, {"files": {"same.txt": "both\n"}})
    job = crash(world, "Fix it", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    worker = world.child(parent.id, "worker", 2)
    reasons = []
    for attempt in world.jobs.attempts(worker.id):
        reasons.append(attempt.reason)
        if attempt.reason is not None:
            assert "taken out" in attempt.prompt and f"git diff {parent.base_commit} " in attempt.prompt
    assert reasons == [None, "clash", "crash"]
    assert world.file(parent, "same.txt") == "both"
    check_merges(world, parent, 2)


@pytest.mark.parametrize(
    "point",
    [("retep.isolation:bring_back", "before"), ("retep.isolation:bring_back", "after"), ("retep.isolation:_move_aside", "after")],
    ids=" ".join,
)
def test_a_tester_never_tests_its_own_changes_whenever_retep_is_killed(world, point):
    world.agent.script("worker", {"files": {"a.txt": "one\n"}})
    left = {"word": "crash", "shell": "echo spoilt > a.txt; echo x > scratch.txt"}
    world.agent.script("checker", left, {"shell": 'test "$(cat a.txt)" = one && test ! -e scratch.txt'})
    job = crash(world, "Fix it", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert world.launched()[2:] == [("checker", None, 0, None), ("checker", None, 0, "crash")]


def test_a_launch_that_nobody_can_vouch_for_interrupts_and_goes_on_when_asked(world):
    """As for a job with one agent: nothing proves that the agent did not start."""
    job = crash(world, "Fix it", ("retep.jobstore:JobStore.add_attempt", "after"))
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending) == ("interrupted", "interrupted")
    assert world.agent.launches() == []
    child = world.child(parent.id, "orchestrator")
    world.runner.resume(parent.id, None)
    assert world.wait(parent.id, seconds=60).ending == "done"
    assert world.launched() == [FIXED[0], FIXED[1], FIXED[2]]
    assert world.jobs.attempts(child.id)[1].round == 0


@pytest.mark.parametrize(
    "point",
    [
        ("retep.jobstore:JobStore.end_team", "after"),
        ("retep.runner:Runner._stop_one", "before"),
        ("retep.attemptfiles:end_processes", "after"),
    ],
    ids=" ".join,
)
def test_a_stop_that_was_cut_off_still_ends_every_agent(world, point):
    job = crash(world, "fake:hang", point)
    world.runner.start()
    child = world.wait_for_child(job.id, "orchestrator", None, "cancelled")
    assert world.agent.running() == []
    assert world.jobs.job(job.id).state == "cancelled"
    world.runner._look()
    assert len(world.agent.launches()) == 1 and len(world.jobs.attempts(child.id)) == 1


def test_a_cut_off_merge_is_settled_when_retep_starts(world):
    point = ("retep.isolation:_not_written", "after")
    job = crash(world, "Fix it", point)
    parent = world.jobs.job(job.id)
    note = parent.git_dir / isolation.MOVE_NOTE
    wait_for_file(note)
    world.config.max_jobs = 1
    world.runner._heal_team(parent.id)
    assert not note.exists()
    assert git(parent.worktree, "status", "--porcelain") == ""


def ended_team(world):
    """Run a team until it has ended, and end that Retep. Return the parent."""
    world.runner.start()
    parent = world.wait(world.team("Fix it").id, seconds=60)
    world.runner.close()
    return parent


def let_go_on(world, parent, message: str | None):
    """Start another Retep, say the same again if the job still waits for that, and return its end."""
    world.restart()
    now = world.jobs.job(parent.id)
    if (now.state, now.ending) == (parent.state, parent.ending):
        world.runner._look()
        assert len(world.agent.launches()) == 3, "nobody starts in a team that waits for the person"
        if message is None:
            world.runner.approve(parent.id)
        else:
            world.runner.resume(parent.id, message)
    return world.wait(parent.id, seconds=60)


ANSWERS = [
    ("retep.jobstore:JobStore.set_to_work", "before"),
    # In the middle of the transaction: the agent is queued, and the team is not at work.
    ("retep.jobstore:JobStore._forget_clashes", "after"),
    ("retep.jobstore:JobStore.set_to_work", "after"),
    ("retep.jobstore:JobStore.add_attempt", "before"),
    ("retep.processes:start_supervisor", "after"),
]


@pytest.mark.parametrize("point", ANSWERS, ids=" ".join)
def test_a_crash_while_an_answer_is_given_launches_its_agent_once(world, point):
    world.agent.script("checker", checked("pass", "ask", question="Red?"), checked("pass", "approve"))
    parent = ended_team(world)
    assert parent.ending == "question"
    crash_doing(world, f"Then:{parent.id}:Yes", point)
    done = let_go_on(world, parent, "Yes")
    assert (done.state, done.ending) == ("succeeded", "done")
    assert world.launched() == [*FIXED[:3], ("checker", None, 0, None)]
    assert world.agent.launches()[-1]["prompt"].count("The person answers: Yes") == 1


@pytest.mark.parametrize("point", ANSWERS[:3], ids=" ".join)
def test_a_crash_while_an_approval_is_given_keeps_the_grant(world, point):
    network = {"word": "network", "files": {"a.txt": "a\n"}}
    world.agent.script("orchestrator", plan([], []))
    world.agent.script("worker 1", network, network)
    parent = ended_team(world)
    assert parent.ending == "approval"
    crash_doing(world, f"Then:{parent.id}:", point)
    done = let_go_on(world, parent, None)
    assert (done.state, done.ending) == ("succeeded", "done")
    asked = []
    for launch in world.agent.launches():
        if launch["job"] == world.child(parent.id, "worker", 1).id:
            asked.append(launch["profile"])
    assert asked == ["edit", "edit+network"]


@pytest.mark.parametrize(
    "point",
    [
        ("retep.waiting:set_start", "before"),
        ("retep.jobstore:JobStore.end_team", "before"),
        ("retep.jobstore:JobStore.end_team", "after"),
        ("retep.jobstore:JobStore.add_child", "before"),
        ("retep.jobstore:JobStore.add_child", "after", "orchestrator"),
        ("retep.jobstore:JobStore.add_child", "after", "worker"),
    ],
    ids=" ".join,
)
def test_a_crash_while_a_team_plans_again_makes_one_new_plan(world, point):
    world.config.max_jobs = 1
    world.agent.script("orchestrator", plan([], [], []))
    world.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    world.agent.script("worker 2", {"files": {"half.txt": "half\n"}, "report": {"outcome": "blocked"}})
    parent = ended_team(world)
    left = world.child(parent.id, "worker", 2)
    waiting = world.child(parent.id, "worker", 3)
    assert (parent.ending, waiting.state) == ("stuck", "queued")
    world.agent.script("orchestrator", plan([]))
    world.agent.script("worker 1", {"files": {"new.txt": "new\n"}})
    crash_doing(world, f"Then:{parent.id}:Do it differently", point)
    done = let_go_on(world, parent, "Do it differently")
    assert (done.state, done.ending, done.plan_number) == ("succeeded", "done", 2)
    assert done.next_message == "Do it differently"
    assert world.launched()[3:] == FIXED[:3]
    assert done.changed_files == ["new.txt", "one.txt"]
    assert "Work of an earlier plan was not combined." in done.report.eli5
    names = [entry["branch"] for entry in copies.not_combined(world.jobs, done, world.store.projects()[0])]
    assert names == [left.branch]
    assert world.jobs.job(waiting.id).state == "cancelled"
    check_merges(world, done, 2)


@pytest.mark.parametrize(
    "point",
    [
        ("retep.runner:Runner._note_limit", "before"),
        ("retep.runner:Runner._note_limit", "after"),
        ("retep.attemptfiles:ask_to_end", "after"),
        ("retep.runner:Runner._record_end", "before", "limit"),
        # Its work is saved by then.
        ("retep.runner:Runner._note_finish", "before", "It stopped at your limit."),
        ("retep.jobstore:JobStore.move", "before", "limit"),
        ("retep.jobstore:JobStore.move", "after", "limit"),
        ("retep.team.engine:Engine._end", "before"),
        ("retep.team.engine:Engine._end", "after"),
    ],
    ids=" ".join,
)
def test_a_crash_at_the_limit_still_ends_all_and_keeps_the_work(world, point):
    world.agent.script("orchestrator", plan([], [1], [1]))
    world.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    for piece in (2, 3):
        world.agent.script(f"worker {piece}", {"word": "edit-hang"})
    job = crash(world, "Fix it within 50 tokens", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending, parent.error) == ("failed", "limit", "It stopped at your limit.")
    assert world.agent.running() == []
    assert parent.changed_files == ["one.txt"]
    assert parent.report.eli5.startswith("This stopped at your limit.\n\nFinished: Part 1.\nNot finished: Part 2, Part 3.\n")
    assert sorted(world.launched(), key=str) == sorted(
        [FIXED[0], ("worker", 1, 0, None), ("worker", 2, 0, None), ("worker", 3, 0, None)], key=str
    )
    for piece in (2, 3):
        assert world.child(parent.id, "worker", piece).ending == "limit"


@pytest.mark.parametrize(
    "point",
    [
        ("retep.jobstore:JobStore.move", "before", "limit"),
        ("retep.jobstore:JobStore.move", "after", "limit"),
        ("retep.attemptfiles:ask_to_end", "after"),
    ],
    ids=" ".join,
)
def test_a_crash_at_the_limit_of_a_job_with_one_agent(world, point):
    job = crash_doing(world, "Fix it within 10 tokens fake:hang", point)
    world.runner.start()
    job = world.wait(job.id)
    assert (job.state, job.ending, job.error) == ("failed", "limit", "It stopped at your limit.")
    assert world.agent.running() == [] and len(world.agent.launches()) == 1


@pytest.mark.parametrize(
    "point",
    [
        ("retep.runner:Runner._again", "before"),
        ("retep.jobstore:JobStore.queue_child", "before"),
        ("retep.jobstore:JobStore.queue_child", "after"),
    ],
    ids=" ".join,
)
def test_a_crash_while_the_other_agent_takes_over_switches_once(world, point):
    world.add_other("worker")
    world.agent.script("worker", {"word": "used-up", "files": {"a.txt": "half\n"}}, {"shell": "echo whole >> a.txt"})
    job = crash(world, "Fix it with an other worker", point)
    world.runner.start()
    parent = world.wait(job.id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert world.attempts(parent.id, "worker", 1) == [("other", 0, None), ("fake", 0, "plan")]
    assert world.file(parent, "a.txt") == "half\nwhole"
    assert parent.report.eli5.count("so Fake went on in its place.") == 1


def asks_twice(world):
    """Leave a team waiting for approval, with two workers that both ask for the network."""
    network = {"word": "network", "files": {"a.txt": "a\n"}}
    world.agent.script("orchestrator", plan([], []))
    world.agent.script("worker 1", network, network)
    world.agent.script("worker 2", {"word": "network"}, {"word": "network", "files": {"b.txt": "b\n"}})
    parent = ended_team(world)
    assert parent.ending == "approval" and "Worker 1 asks for" in parent.report.eli5
    return parent


def granted(world, parent) -> list[int]:
    """Return the piece of each worker that was launched with more than its team may do."""
    pieces = []
    for launch in world.agent.launches():
        if launch["profile"] == "edit+network":
            pieces.append(world.jobs.job(launch["job"]).piece)
    return pieces


# After the agent is made ready, and before it is queued and its team set to work.
BETWEEN = ("retep.jobstore:JobStore.set_to_work", "before")


def test_a_permission_is_only_used_by_who_was_shown_asking_for_it(world):
    parent = asks_twice(world)
    crash_doing(world, f"Then:{parent.id}:", BETWEEN)
    world.restart()
    shown = world.jobs.job(parent.id)
    # The job still shows the first request, so that is what is approved.
    assert (shown.state, shown.ending, shown.report.eli5) == (parent.state, "approval", parent.report.eli5)
    assert world.child(parent.id, "worker", 1).state == "needs_approval"
    world.runner.approve(parent.id)
    shown = world.wait(parent.id, seconds=60)
    assert shown.ending == "approval" and "Worker 2 asks for" in shown.report.eli5
    assert granted(world, parent) == [1]
    world.runner.approve(parent.id)
    done = world.wait(parent.id, seconds=60)
    assert (done.ending, granted(world, parent)) == ("done", [1, 2])


def test_an_answer_after_a_crash_goes_to_who_was_shown_asking(world):
    parent = asks_twice(world)
    crash_doing(world, f"Then:{parent.id}:Go without", BETWEEN)
    world.restart()
    count = len(world.agent.launches())
    world.runner.resume(parent.id, "Go without it")
    world.wait(parent.id, seconds=60)
    launched = world.agent.launches()[count:]
    assert len(launched) == 1 and launched[0]["job"] == world.child(parent.id, "worker", 1).id
    assert granted(world, parent) == []


def test_a_refusal_after_a_crash_takes_back_what_was_granted(world):
    parent = asks_twice(world)
    crash_doing(world, f"Then:{parent.id}:", BETWEEN)
    world.restart()
    world.runner.refuse(parent.id)
    for child in world.jobs.children(parent.id):
        assert (child.next_profile, child.next_message) == (None, None)
        assert child.state != "queued"
    world.agent.script("worker 1", {"files": {"a.txt": "a\n"}})
    world.agent.script("worker 2", {"files": {"b.txt": "b\n"}})
    with pytest.raises(JobError, match="nothing left to go on with"):
        world.runner.resume(parent.id, None)
    world.runner.resume(parent.id, "Do it without the network")
    assert world.wait(parent.id, seconds=60).ending == "done"
    assert granted(world, parent) == []


@pytest.mark.parametrize("command", ["Refuse", "Stop", "Again"])
def test_a_permission_does_not_outlive_the_end_of_its_team(world, command):
    parent = asks_twice(world)
    # It is granted, and the agent has not started yet.
    world.runner.approve(parent.id)
    assert world.child(parent.id, "worker", 1).next_profile == "edit+network"
    if command == "Refuse":
        world.jobs.move(parent.id, ["running"], "needs_approval", ending="approval")
    elif command == "Again":
        world.jobs.move(parent.id, ["running"], "failed", ending="limit")
    if command == "Stop":
        world.runner.stop(parent.id)
    else:
        crash_doing(world, f"{command}:{parent.id}:Again", ("retep.jobstore:JobStore.end_team", "after"))
    for child in world.jobs.all_children(parent.id):
        assert (child.next_profile, child.next_message) == (None, None)
    world.restart()
    world.runner._look()
    if command == "Again":
        world.wait(parent.id, seconds=60)
    assert granted(world, parent) == []


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_crash_never_lets_a_waiting_team_go_on_without_the_message(world, moment):
    resets_at = time.time() + 3600
    world.agent.script("worker", {"word": "used-up", "resets_at": resets_at}, {"files": {"a.txt": "a\n"}})
    parent = ended_team(world)
    assert parent.ending == "plan_used_up"
    world.runner.resume(parent.id, None, None, after_reset=True)
    count = len(world.agent.launches())
    crash_doing(world, f"Again:{parent.id}:Do it differently", ("retep.jobstore:JobStore.end_team", moment))
    now = world.jobs.job(parent.id)
    assert now.plan_number == (1 if moment == "before" else 2)
    # Either way it still waits, and nobody starts.
    assert now.state == "queued" and waiting.waits_until(parent.id) is not None
    world.agent.script("worker", {"files": {"a.txt": "a\n"}})
    world.restart()
    world.runner._look()
    assert len(world.agent.launches()) == count
    if moment == "before":
        world.runner.resume(parent.id, "Do it differently")
    else:
        assert now.next_message == "Do it differently"
        world.runner.resume(parent.id, None)
    done = world.wait(parent.id, seconds=60)
    assert (done.ending, done.plan_number, done.next_message) == ("done", 2, "Do it differently")


def test_a_team_at_work_does_not_wait_any_more(world):
    """Retep is killed once the team is set to work, and before the time to wait for is forgotten."""
    world.agent.script("worker", {"word": "used-up", "resets_at": time.time() + 3600}, {"files": {"a.txt": "a\n"}})
    parent = ended_team(world)
    world.runner.resume(parent.id, None, None, after_reset=True)
    crash_doing(world, f"Again:{parent.id}:", ("retep.jobstore:JobStore.set_to_work", "after"))
    assert world.jobs.job(parent.id).state == "running"
    world.restart()
    assert world.wait(parent.id, seconds=60).ending == "done"
