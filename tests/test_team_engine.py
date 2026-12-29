"""Teams that run from the first agent to the last. The copies are real, and only the agent is fake."""

import logging
import threading
import time

import pytest
from conftest import git
from fake_agent import FakeAgent
from job_world import TeamWorld, checked, kill_supervisor, plan, problem, reviewed, tried

from retep import attemptfiles, isolation, jobinput, jobwork, notifier, paths
from retep.agents import base as agents_base
from retep.gitio import GitError
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.models import RETEP
from retep.team import engine


@pytest.fixture
def team(tmp_path, store, jobs, fake_agent):
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


def finish(team, task="Fix it", **fields):
    """Run a team to its end and return the parent."""
    return team.wait(team.team(task, **fields).id, seconds=60)


def two(team, first=None, second=None):
    """Let a team of two workers write a file each, or do what is given instead."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", *(first or [{"files": {"one.txt": "one\n"}}]))
    team.agent.script("worker 2", *(second or [{"files": {"two.txt": "two\n"}}]))


def small(team, *looks, files=("answer.txt",)):
    """Let a worker write another version in each round, and a checker say what is given."""
    versions = []
    for number in range(1, 4):
        versions.append({"files": {files[0]: f"version {number}\n"}})
    team.agent.script("worker", *versions)
    team.agent.script("checker", *looks)


def test_a_small_job(team):
    team.agent.script("worker", {"files": {"answer.txt": "42\n"}})
    team.agent.script("checker", checked("pass", "approve", recap="The answer is there now."))
    parent = finish(team)
    assert (parent.state, parent.ending, parent.error) == ("succeeded", "done", None)
    assert team.launched() == [("orchestrator", None, 0, None), ("worker", 1, 0, None), ("checker", None, 0, None)]
    assert team.file(parent, "answer.txt") == "42"
    assert parent.changed_files == ["answer.txt"]
    assert "+42" in (paths.job_folder(parent.id) / "diff.patch").read_text()
    assert parent.report.eli5 == "The answer is there now."
    assert parent.report.result == {"ending": "done", "commands": [{"command": "make test", "ended": "well"}]}
    assert parent.plan["pieces"][0]["title"] == "The work"
    assert parent.finished_at > parent.created_at
    assert team.jobs.attempts(parent.id) == []
    assert git(team.repo, "status", "--porcelain") == ""
    assert git(team.repo, "rev-parse", "main") == parent.base_commit


def test_a_team_of_two(team):
    two(team)
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    roles = []
    for role, piece, _, _ in team.launched():
        roles.append((role, piece))
    assert roles[0] == ("orchestrator", None)
    assert sorted(roles[1:3]) == [("worker", 1), ("worker", 2)]
    assert roles[3:] == [("tester", None), ("reviewer", None)]
    assert parent.branch == f"retep/{parent.id}"
    assert (team.file(parent, "one.txt"), team.file(parent, "two.txt")) == ("one", "two")
    assert parent.changed_files == ["one.txt", "two.txt"]
    assert not (team.repo / "one.txt").exists()
    assert git(team.repo, "rev-parse", "main") == parent.base_commit
    subjects = git(team.repo, "log", "--first-parent", "--format=%s", f"main..{parent.branch}").splitlines()
    assert sorted(subjects) == [f"Retep job {parent.id}: Part 1", f"Retep job {parent.id}: Part 2"]


def test_what_each_agent_is_told_and_may_do(team):
    two(team, first=[{"files": {"one.txt": "one\n"}, "report": {"summary": "I wrote one."}}])
    parent = finish(team, "Fix it\n\nBoth parts.")
    told = {}
    for launch in team.agent.launches():
        job = team.jobs.job(launch["job"])
        told[job.role, job.piece] = (launch, job)
    for (role, _), (launch, job) in told.items():
        prompt = launch["prompt"]
        # The rules for reports come first, and then what the role itself is asked for.
        assert prompt.index("as if they were five years old") < prompt.index("The task:\nFix it\n\nYou ")
        assert "Fix it\n\nBoth parts." in prompt
        assert launch["profile"] == ("read" if role in ("orchestrator", "reviewer") else "edit")
        schema = (team.folder(job.id) / "schema.json").read_text()
        assert ('"result"' in schema) is (role != "worker")
    worker = told["worker", 1][0]["prompt"]
    assert '"your_piece"' in worker and "Do part 1." in worker
    for role in ("tester", "reviewer"):
        prompt = told[role, None][0]["prompt"]
        assert "I wrote one." in prompt and "+one" in prompt and "+two" in prompt
    assert '"verdict": "pass"' in told["reviewer", None][0]["prompt"]
    assert parent.state == "succeeded"


def test_a_piece_begins_with_the_work_it_waits_for(team):
    team.agent.script("orchestrator", plan([], [1]))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", {"shell": "cp one.txt two.txt"})
    parent = finish(team)
    assert team.file(parent, "two.txt") == "one"
    second = team.agent.launches()[2]["prompt"]
    assert "+one" in second and "work that is in this copy already" in second


def test_a_fix_goes_to_the_same_session(team):
    small(team, checked("fail", "fix", problem(1, "It adds wrongly")), checked("pass", "approve"))
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    expected = [
        ("orchestrator", None, 0, None),
        ("worker", 1, 0, None),
        ("checker", None, 0, None),
        ("worker", 1, 1, "fix"),
        ("checker", None, 1, "fix"),
    ]
    assert team.launched() == expected
    launches = team.agent.launches()
    first, fix = launches[1], launches[3]
    assert fix["session"] == f"session-{first['pid']}" and fix["folder"] == first["folder"]
    assert "It adds wrongly" in fix["prompt"] and "This is round 1 of fixes" in fix["prompt"]
    assert "It adds wrongly" in launches[4]["prompt"]
    assert team.file(parent, "answer.txt") == "version 2"


def test_only_the_piece_with_the_problem_is_fixed_and_sees_what_the_other_did(team):
    two(team, second=[{"files": {"two.txt": "two\n"}}, {"files": {"two.txt": "better\n"}}])
    team.agent.script("tester", tried("fail", problem(2, "Two is wrong")), tried("pass"))
    parent = finish(team)
    assert team.launched()[4:] == [
        ("worker", 2, 1, "fix"),
        ("tester", None, 1, "fix"),
        ("reviewer", None, 1, None),
    ]
    fix = team.agent.launches()[4]["prompt"]
    assert "+one" in fix and "+two" not in fix, "it knows its own work"
    assert (team.file(parent, "one.txt"), team.file(parent, "two.txt")) == ("one", "better")


def test_two_failed_fixes_end_as_stuck(team):
    wrong = checked("fail", "fix", problem(1, "It adds wrongly"))
    small(team, wrong, wrong, wrong)
    parent = finish(team)
    assert (parent.state, parent.ending, parent.error_by) == ("failed", "stuck", RETEP)
    assert team.launched()[-1] == ("checker", None, 2, "fix")
    assert len(team.launched()) == 7
    assert parent.report.eli5.startswith("This is stuck: Simply: It adds wrongly.")
    assert parent.report.summary.startswith("This is stuck: It adds wrongly.")
    assert "Simply" not in parent.report.summary
    for text in (parent.report.eli5, parent.report.summary):
        assert "in 2 rounds" in text and "tried this last" in text
        assert "retep resume" not in text
    assert team.file(parent, "answer.txt") == "version 3"
    assert "tried" in team.agent.launches()[5]["prompt"]


def test_the_testers_changes_are_dropped(team):
    two(team)
    team.agent.script("tester", {"files": {"scratch.txt": "x\n", "one.txt": "spoilt\n"}})
    parent = finish(team)
    assert team.files(parent) == ["README.md", "one.txt", "two.txt"]
    assert team.file(parent, "one.txt") == "one"
    assert "spoilt" not in team.agent.launches()[-1]["prompt"]


def test_agents_at_once(team):
    team.agent.script("orchestrator", plan([], [], [], []))
    waits = {"word": "wait", "files": {}}
    team.agent.script("worker", waits)
    parent = team.team()
    team.agent.wait_for_launches(3)
    most = 0
    for _ in range(10):
        most = max(most, len(team.jobs.own_jobs_in(["running"])))
        running = []
        for job in team.jobs.jobs_in(["running"]):
            if not job.is_team:
                running.append(job.id)
        assert len(running) == 2
        team.runner._look()
    assert most == 1
    assert len(team.jobs.children(parent.id)) == 5
    team.agent.release()
    assert team.wait(parent.id, seconds=60).state == "succeeded"


def test_two_teams_do_not_block_each_other(team):
    first = team.team("First\nfake:edit")
    second = team.team("Second\nfake:edit")
    alone = team.submit("fake:edit")
    assert team.wait(alone.id, seconds=60).state == "succeeded"
    for parent in (first, second):
        done = team.wait(parent.id, seconds=60)
        assert (done.state, done.ending, done.changed_files) == ("succeeded", "done", ["fake.txt"])


def test_a_parent_takes_no_slot(team):
    team.config.max_jobs = 1
    others = [team.team("One"), team.team("Two")]
    for parent in others:
        assert team.wait(parent.id, seconds=60).state == "succeeded"
        assert team.jobs.attempts(parent.id) == []


def test_stop_ends_every_agent(team):
    team.config.max_jobs = 1
    two(team, first=[{"word": "hang"}], second=[{"word": "hang"}])
    parent = team.team()
    team.agent.wait_for_launches(2)
    team.wait_for_child(parent.id, "worker", 2, "queued")
    stopped = team.runner.stop(parent.id)
    assert (stopped.state, stopped.ending, stopped.error) == ("cancelled", None, None)
    states = []
    for job in team.jobs.children(parent.id):
        states.append((job.role, job.state))
    assert states == [("orchestrator", "succeeded"), ("worker", "cancelled"), ("worker", "cancelled")]
    assert team.agent.running() == []
    team.runner._look()
    assert len(team.agent.launches()) == 2 and team.jobs.job(parent.id).state == "cancelled"


def test_an_agent_whose_team_is_over_is_ended(team):
    """As after a stop that was cut off, or a team that Retep itself had to give up."""
    team.agent.script("worker", {"word": "hang"})
    parent = team.team()
    team.agent.wait_for_launches(2)
    team.jobs.move(parent.id, ["running"], "failed")
    team.wait_for_child(parent.id, "worker", 1, "cancelled")
    assert team.agent.running() == []


def test_stopping_a_child_names_the_parent(team):
    parent = team.team("fake:hang")
    child = team.wait_for_child(parent.id, "orchestrator", None, "running")
    with pytest.raises(JobError, match=f"retep stop {parent.id}"):
        team.runner.stop(child.id)
    assert team.jobs.job(child.id).state == "running"
    team.runner.stop(parent.id)


def test_submissions_of_teams_cannot_be_forged(team):
    with pytest.raises(JobError, match="team:"):
        team.submit("x", submission_id="team:abc:1:worker:1")
    with pytest.raises(JobError, match="one agent"):
        team.team(profile="read")
    assert team.jobs.jobs() == []


# What an agent does wrong


def test_a_crashed_worker_goes_on_in_its_copy(team):
    team.agent.script("worker", {"word": "crash", "files": {"half.txt": "half\n"}}, {"files": {"rest.txt": "rest\n"}})
    parent = finish(team)
    assert parent.state == "succeeded"
    assert team.launched()[1:3] == [("worker", 1, 0, None), ("worker", 1, 0, "crash")]
    assert parent.changed_files == ["half.txt", "rest.txt"]
    assert "did not count" in team.agent.launches()[2]["prompt"]


def test_an_unusable_plan_twice_gives_the_task_to_one_worker(team):
    team.agent.script("orchestrator", {"result": {"size": "huge"}}, {"result": {"size": "huge"}})
    parent = finish(team)
    assert (parent.state, parent.plan) == ("succeeded", None)
    assert team.launched() == [
        ("orchestrator", None, 0, None),
        ("orchestrator", None, 0, "crash"),
        ("worker", 1, 0, None),
        ("checker", None, 0, None),
    ]


def test_a_blocked_worker_ends_the_job_and_the_others_work_is_kept(team):
    blocked = {"files": {"two.txt": "half\n"}, "report": {"outcome": "blocked", "reason": "It needs a secret."}}
    two(team, second=[blocked])
    parent = finish(team)
    assert (parent.state, parent.ending) == ("failed", "stuck")
    second = team.child(parent.id, "worker", 2)
    assert parent.report.eli5.startswith("This is stuck: Worker 2 could not finish: It needs a secret.")
    assert "The work of worker 2 is not in the result." in parent.report.eli5
    assert second.branch not in parent.report.eli5 and second.worktree.is_dir()
    assert team.files(parent) == ["README.md", "one.txt"]
    assert parent.error == "The team is stuck."


def test_a_tester_that_fails_twice_leaves_it_to_the_reviewer(team):
    two(team)
    team.agent.script("tester", {"word": "no-report"}, {"word": "no-report"})
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "not_tested")
    assert parent.report.eli5.startswith("Nobody could test this: the tester was asked, but")


def test_without_a_reviewer_the_job_fails(team):
    two(team)
    team.agent.script("reviewer", {"word": "no-report"}, {"word": "no-report"})
    parent = finish(team)
    assert (parent.state, parent.ending, parent.error) == ("failed", "not_reviewed", "Nobody reviewed the work.")
    assert parent.report.eli5.startswith("Nobody reviewed this")
    assert parent.changed_files == ["one.txt", "two.txt"]


@pytest.mark.parametrize("ended", [[["make test", 1]], []])
def test_a_pass_that_retep_did_not_see_is_none_before_anybody_reads_it(team, ended):
    two(team)
    team.agent.script("tester", {"commands": ended})
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "not_tested")
    review = team.agent.launches()[-1]["prompt"]
    assert '"verdict": "could_not_test"' in review and '"verdict": "pass"' not in review
    assert "said to pass, but Retep cannot confirm that." in review and "`make test`" in review
    how = "`make test` did not end well" if ended else "Retep did not see how `make test` ended"
    assert parent.report.eli5.startswith(f"Nobody could test this: {how}.\n\n")


def test_what_was_seen_to_pass_is_told_beside_what_was_not(team):
    two(team)
    ran = [["make test", 1], ["pytest -q", 0], ["grep -q one one.txt", 0]]
    named = tried("pass", commands=("make test", "pytest -q", "grep -q one one.txt"))
    team.agent.script("tester", {**named, "commands": ran})
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "not_tested")
    review = team.agent.launches()[-1]["prompt"]
    assert "Did not end well: `make test`. Ended well: `pytest -q`." in review
    opening = "Not everything was tested: `make test` did not end well.\n\nThis ended well: `pytest -q`.\n\n"
    assert parent.report.eli5.startswith(opening) and "grep" not in parent.report.summary


def test_an_agent_that_asks_makes_the_job_ask(team):
    team.agent.script("worker", {"word": "network"})
    parent = finish(team)
    assert (parent.state, parent.ending, parent.error) == ("needs_approval", "approval", None)
    assert (parent.report.outcome, parent.report.requested_profile) == ("needs_approval", "edit+network")
    assert parent.report.eli5.startswith("The worker asks for the profile edit+network: To install a package.")
    # The team can go on with it, so it keeps its copy.
    assert team.child(parent.id, "worker", 1).worktree.is_dir()


def test_a_question_of_the_reviewer_reaches_the_person(team):
    small(team, checked("pass", "ask", question="Red or blue?"))
    parent = finish(team)
    assert (parent.state, parent.ending, parent.report.reason) == ("needs_approval", "question", "Red or blue?")
    assert parent.report.eli5.startswith("This needs your answer: Red or blue?")


def test_an_agent_ended_from_outside_interrupts_the_job(team):
    team.agent.script("worker", {"word": "hang"})
    parent = team.team()
    launch = team.agent.wait_for_launches(2)[1]
    worker = team.child(parent.id, "worker", 1)

    kill_supervisor(team, worker.id)
    done = team.wait(parent.id)
    assert (done.state, done.ending, done.error) == ("interrupted", "interrupted", attemptfiles.LOST)
    assert launch["pid"] not in team.agent.running()


# Clashes


def test_a_clash_is_worked_out_by_the_later_worker(team):
    two(
        team,
        first=[{"files": {"same.txt": "one\n"}}],
        second=[{"files": {"same.txt": "two\n"}}, {"files": {"same.txt": "one\ntwo\n"}}],
    )
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert ("worker", 2, 0, "clash") in team.launched() and len(team.launched()) == 6
    assert team.file(parent, "same.txt") == "one\ntwo"
    again = team.agent.launches()[3]["prompt"]
    assert "+one" in again and "clashed with those of others" in again
    # Counted anew, now that all was combined.
    assert team.child(parent.id, "worker", 2).clashes == 0


def test_a_second_clash_ends_the_job(team):
    team.agent.script("orchestrator", plan([], [], []))
    team.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    team.agent.script("worker 2", {"files": {"same.txt": "two\n"}}, {"files": {"same.txt": "again\n"}})
    team.agent.script("worker 3", {"word": "wait", "files": {"other.txt": "three\n"}})
    real = isolation.merge
    parent = team.team()
    team.wait_for_child(parent.id, "worker", 3, "running")

    def clash(workspace, commit, message):
        if message.endswith("Part 2"):
            return ["same.txt"]
        return real(workspace, commit, message)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(isolation, "merge", clash)
        team.agent.release()
        done = team.wait(parent.id, seconds=60)
    assert (done.state, done.ending) == ("failed", "stuck")
    assert "Worker 2 changed the same places as others" in done.report.eli5
    second = team.child(parent.id, "worker", 2)
    assert done.report.eli5.count("The work of worker 2 is not in the result") == 1
    assert "clashed with that of others in: same.txt" in second.note
    assert team.file(done, "other.txt") == "three", "what does not clash is combined"


# What git or Retep itself cannot do


@pytest.mark.parametrize("broken", ["merge", "bring_on"])
def test_a_copy_that_git_refuses_ends_the_job_and_names_it(team, monkeypatch, broken):
    small(team, checked("fail", "fix", problem(1)), checked("pass", "approve"))
    calls = []

    def refuse(*args):
        calls.append(args)
        raise IsolationError("Something is in the way.")

    monkeypatch.setattr(isolation, broken, refuse)
    parent = finish(team)
    copy = parent.worktree if broken == "merge" else team.child(parent.id, "worker", 1).worktree
    assert (parent.state, parent.ending, parent.error_by) == ("failed", "stuck", RETEP)
    assert parent.error == f"In the copy at {copy}: Something is in the way."
    assert parent.report.eli5.startswith(f"This is stuck: In the copy at {copy}")
    assert len(calls) == 1
    if broken == "merge":
        assert "The work of the worker is not in the result" in parent.report.eli5


def test_trouble_lets_running_agents_finish_and_starts_none(team, monkeypatch):
    team.agent.script("orchestrator", plan([], [], []))
    team.agent.script("worker 2", {"word": "wait", "files": {"two.txt": "two\n"}})
    team.agent.script("worker 3", {"word": "wait"})
    merging = []

    def refuse(*args):
        merging.append(args)
        raise IsolationError("Something is in the way.")

    parent = team.team()
    team.config.max_jobs = 2
    monkeypatch.setattr(isolation, "merge", refuse)
    second = team.wait_for_child(parent.id, "worker", 2, "running")
    end = time.monotonic() + 20
    while not merging:
        assert time.monotonic() < end
        time.sleep(0.02)
    assert team.jobs.job(parent.id).state == "running"
    team.agent.release()
    done = team.wait(parent.id, seconds=60)
    assert (done.state, done.ending, len(merging)) == ("failed", "stuck", 1)
    assert team.jobs.job(second.id).state == "succeeded"
    assert 3 not in launched_workers(team)
    assert "The work of worker 2 is not in the result." in done.report.eli5


def test_a_launch_that_keeps_failing_ends(team):
    """In a later round nothing else would count the tries."""
    small(team, checked("fail", "fix", problem(1)))
    real = team.agent.available
    team.agent.available = lambda: "The fake agent is gone." if len(team.agent.launches()) >= 3 else real()
    parent = finish(team)
    assert (parent.state, parent.ending) == ("failed", "stuck")
    assert "The fake agent is gone." in parent.report.eli5


def test_a_launch_that_fails_is_an_attempt_with_its_round(team, monkeypatch):
    small(team, checked("fail", "fix", problem(1)))
    real = jobinput.build_prompt

    def fail(job, *args):
        if job.next_round == 1:
            raise JobError("No prompt today.")
        return real(job, *args)

    monkeypatch.setattr(jobinput, "build_prompt", fail)
    parent = finish(team)
    worker = team.child(parent.id, "worker", 1)
    tries = []
    for attempt in team.jobs.attempts(worker.id):
        tries.append((attempt.round, attempt.reason, attempt.state))
    assert tries == [(0, None, "finished"), (1, "fix", "finished"), (1, "crash", "finished")]
    assert parent.report.eli5.startswith("This is stuck: The worker could not finish: No prompt today.")
    assert team.file(parent, "answer.txt") == "version 1"


def failing_saves(monkeypatch, name, times):
    """Have a copy with this file refused so many times. Return the list of the tries."""
    monkeypatch.setattr("retep.runner.SAVE_SECONDS", 0.01)
    real = isolation.commit
    refused = []

    def refuse(workspace, *args):
        if (workspace.path / name).exists() and len(refused) < times:
            refused.append(workspace.path)
            raise IsolationError("The disk is odd.")
        return real(workspace, *args)

    monkeypatch.setattr(isolation, "commit", refuse)
    return refused


def test_work_that_is_saved_at_the_second_try_needs_no_other_run(team, monkeypatch):
    team.agent.script("worker", {"files": {"answer.txt": "42\n"}})
    refused = failing_saves(monkeypatch, "answer.txt", 1)
    parent = finish(team)
    assert (parent.state, parent.changed_files, len(refused)) == ("succeeded", ["answer.txt"], 1)
    assert len(team.launched()) == 3


def test_work_that_cannot_be_saved_is_no_work_without_changes(team, monkeypatch):
    team.agent.script("worker", {"files": {"answer.txt": "42\n"}}, {"files": {"more.txt": "more\n"}})
    failing_saves(monkeypatch, "answer.txt", 5)
    parent = finish(team)
    assert team.launched()[2] == ("worker", 1, 0, "crash")
    assert "not saved: The disk is odd." in team.agent.launches()[2]["prompt"]
    assert (parent.state, parent.changed_files) == ("succeeded", ["answer.txt", "more.txt"])


def test_work_that_is_never_saved_ends_the_job_as_stuck(team, monkeypatch):
    team.agent.script("worker", {"files": {"answer.txt": "42\n"}})
    failing_saves(monkeypatch, "answer.txt", 1000)
    parent = finish(team)
    assert (parent.state, parent.ending) == ("failed", "stuck")
    worker = team.child(parent.id, "worker", 1)
    assert "not saved: The disk is odd." in parent.report.eli5 and str(worker.worktree) in parent.report.eli5
    assert (worker.worktree / "answer.txt").exists()


def test_a_team_whose_changes_cannot_be_listed_is_not_done(team, monkeypatch):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 0.01)
    real = isolation.write_diff
    refused = []

    def refuse(workspace, target, made=None):
        parent = team.jobs.jobs()[0]
        if workspace.path == parent.worktree:
            refused.append(target)
            if len(refused) <= times:
                raise IsolationError("The disk is odd.")
        return real(workspace, target, made)

    monkeypatch.setattr(isolation, "write_diff", refuse)
    times = 2
    parent = finish(team)
    assert (parent.state, parent.changed_files, len(refused)) == ("succeeded", ["fake.txt"], 3)
    refused.clear()
    times = 1000
    parent = finish(team, "Another")
    assert (parent.state, parent.ending) == ("failed", "stuck")
    assert "The disk is odd." in parent.error and "not saved" in parent.note


def test_what_a_worker_commits_itself_is_its_work_and_no_more(team):
    commits = "echo a > a.txt; git add a.txt; git commit --quiet -m Mine; echo b > b.txt; git add b.txt; echo c > c.txt"
    team.agent.script("worker", {"shell": commits})
    parent = finish(team)
    assert parent.state == "succeeded"
    assert parent.changed_files == ["a.txt", "b.txt", "c.txt"]


def test_a_worker_that_leaves_its_branch_does_not_lose_its_work_unseen(team):
    leaves = {"shell": "git switch --quiet -c elsewhere; echo a > a.txt; git add a.txt; git commit --quiet -m Mine"}
    team.agent.script("worker", leaves, {"files": {"b.txt": "b\n"}})
    parent = finish(team)
    assert (parent.state, parent.ending) == ("failed", "stuck")
    assert "no longer on branch" in parent.report.eli5
    assert team.files(parent) == ["README.md"]
    assert team.child(parent.id, "worker", 1).worktree.is_dir()


def test_an_error_in_one_team_ends_only_that_and_leaks_nothing(team, monkeypatch, caplog):
    monkeypatch.setattr("retep.runner.MAX_FAILURES", 3)
    real = team.runner._engine.look
    said = "words of an agent"

    def fail(parent):
        if "Bad" in parent.prompt:
            raise RuntimeError(said)
        real(parent)

    monkeypatch.setattr(team.runner._engine, "look", fail)
    with caplog.at_level(logging.DEBUG):
        bad = team.team("Bad")
        good = team.team("Good")
        ended = team.wait(bad.id)
        assert team.wait(good.id, seconds=60).state == "succeeded"
    assert (ended.state, ended.error) == ("failed", "Retep could not handle this job: RuntimeError")
    assert "RuntimeError" in caplog.text and said not in caplog.text


def test_trouble_that_was_noted_ends_the_job_also_after_a_restart(team):
    team.runner.close()
    parent = team.team()
    team.jobs.move(parent.id, ["queued"], "running", error="In the copy at /x: No.", error_by=RETEP)
    team.restart()
    done = team.wait(parent.id)
    assert (done.state, done.ending, done.error) == ("failed", "stuck", "In the copy at /x: No.")
    assert team.agent.launches() == []


def test_nobody_starts_before_the_team_has_its_copy(team):
    """While another copy of the project is deleted, git can make none."""
    common_dir = isolation._common_dir(team.store.projects()[0])
    taken = threading.Event()
    release = threading.Event()

    def hold():
        with isolation._worktrees_of(common_dir):
            taken.set()
            release.wait(60)

    holding = threading.Thread(target=hold)
    holding.start()
    try:
        assert taken.wait(5)
        parent = team.team()
        # As with one that knows already where it starts.
        team.jobs.update_job(parent.id, base_commit=git(team.repo, "rev-parse", "HEAD"))
        team.runner._look()
        waiting = team.jobs.job(parent.id)
        assert (waiting.state, waiting.worktree) == ("queued", None)
        assert team.jobs.children(parent.id) == []
    finally:
        release.set()
        holding.join()
    assert team.wait(parent.id, seconds=60).state == "succeeded"


# Around the job


def test_one_notification_per_job(team):
    told = []
    team.config.notify = True
    teller = notifier.Notifier(
        team.jobs, team.config, lambda *words: told.append(words), sessions=lambda: None, plans=list
    )
    parent = team.team("Fix the export")
    for _ in range(3):
        teller.look(time.time())
    team.wait(parent.id, seconds=60)
    for _ in range(3):
        teller.look(time.time())
    assert told == [("Retep · app", f"Fix the export: is finished. Look at it: retep review {parent.id}")]


@pytest.mark.parametrize(
    "state, ending, words",
    [
        ("succeeded", "done", "is finished. Look"),
        ("succeeded", "not_tested", "counts as not tested"),
        ("failed", "stuck", "is stuck"),
        ("failed", "limit", "stopped at your limit"),
        ("failed", "not_reviewed", "nobody reviewed it"),
        ("failed", "plan_used_up", "plan is used up"),
        ("needs_approval", "question", "has a question for you"),
        ("needs_approval", "approval", "needs your approval"),
        ("interrupted", "interrupted", "was interrupted"),
    ],
)
def test_the_notification_names_the_ending(team, state, ending, words):
    told = []
    team.config.notify = True
    team.runner.close()
    teller = notifier.Notifier(
        team.jobs, team.config, lambda *said: told.append(said), sessions=lambda: None, plans=list
    )
    parent = team.team("Fix the export")
    team.jobs.move(parent.id, ["queued"], state, ending=ending, error="words of an agent", finished_at=1.0)
    teller.look(time.time())
    ((_, text),) = told
    assert text.startswith("Fix the export: ") and words in text and parent.id in text
    assert "words of an agent" not in text


def wait_until_put_away(team, parent_id):
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    return team.jobs.children(parent_id)


def test_the_copies_of_the_agents_are_put_away_and_not_the_parents(team):
    two(team)
    parent = finish(team)
    children = wait_until_put_away(team, parent.id)
    assert len(children) == 5
    for job in children:
        assert job.worktree is None and "The folder is now" in job.note
        moved = paths.set_aside_root().resolve() / job.id
        assert moved.is_dir() and str(moved) in job.note
        assert git(team.repo, "rev-parse", "--verify", job.branch)
    assert team.jobs.job(parent.id).worktree.is_dir()


def test_a_copy_with_unsaved_work_stays(team, monkeypatch):
    team.agent.script("worker", {"word": "hang", "files": {"a.txt": "a\n"}})
    parent = team.team()
    team.agent.wait_for_launches(2)
    worker = team.wait_for_child(parent.id, "worker", 1, "running")
    (worker.worktree / "a.txt").write_text("a\n")

    def refuse(workspace, message, made=None):
        raise IsolationError("The disk is odd.")

    monkeypatch.setattr(isolation, "commit", refuse)
    monkeypatch.setattr("retep.runner.SAVE_SECONDS", 0.01)
    with pytest.raises(JobError, match="its work could not be saved"):
        team.runner.stop(parent.id)
    assert team.jobs.job(parent.id).state == "cancelled" and team.agent.running() == []
    end = time.monotonic() + 20
    while worker.id not in team.runner._put_away:
        assert time.monotonic() < end
        time.sleep(0.02)
    team.runner.close()
    kept = team.jobs.job(worker.id)
    assert kept.worktree.is_dir() and (kept.worktree / "a.txt").exists()
    assert "not saved" in kept.note


def test_a_failed_setup_is_told_first(team):
    team.jobs.allow(team.ids["app"], "echo no network; exit 3")
    parent = finish(team)
    assert parent.state == "succeeded"
    first = "Setup failed: no network. The agents went on without it.\n\n"
    assert parent.report.eli5 == first + "It is better now."
    for launch in team.agent.launches():
        role = team.jobs.job(launch["job"]).role
        assert launch["prompt"].count("The setup command failed") == (0 if role == "orchestrator" else 1)


def test_the_agent_of_each_role_is_a_setting_unless_one_was_chosen(team):
    settings = {**team.config.team, "reviewer": "claude"}
    team.config.team = settings
    left = {"claude": None, "fake": None}
    assert engine.agent_for("reviewer", None, team.config, left) == ("claude", None)
    assert engine.agent_for("reviewer", "fake", team.config, left) == ("fake", None)


def test_a_cut_off_move_is_settled_before_an_agent_starts(team):
    """The note says that files were being moved, though the branch had not followed yet."""
    team.agent.script("worker", {"word": "crash", "files": {"a.txt": "a\n"}}, {"files": {"b.txt": "b\n"}})
    team.config.max_jobs = 1
    parent = team.team()
    healed = []
    real = isolation.heal

    def heal(workspace):
        if (workspace.git_dir / isolation.MOVE_NOTE).exists():
            healed.append(workspace.path)
        real(workspace)

    real_again = team.runner._engine._again

    def again(child_id, *args):
        job = team.jobs.job(child_id)
        (job.git_dir / isolation.MOVE_NOTE).write_text(f"{job.base_commit} {isolation.tip(jobwork.workspace_of(job))}\n")
        real_again(child_id, *args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(isolation, "heal", heal)
        patch.setattr(team.runner._engine, "_again", again)
        done = team.wait(parent.id, seconds=60)
    worker = team.child(parent.id, "worker", 1)
    assert done.state == "succeeded" and len(healed) == 1 and worker.id in str(healed[0])
    assert done.changed_files == ["a.txt", "b.txt"]
    assert not (worker.git_dir / isolation.MOVE_NOTE).exists()


def busy():
    """Return the error for a git that outlived Retep and is still at work in a copy."""
    error = IsolationError("git merge (process 123) is still working on it. Try again.")
    error.passes = True
    return error


def busy_for(monkeypatch, name, times):
    """Have a function of isolation refuse so many times. Return the list of its calls."""
    real = getattr(isolation, name)
    calls = []

    def refuse(*args):
        calls.append(args)
        if len(calls) <= times:
            raise busy()
        return real(*args)

    monkeypatch.setattr(isolation, name, refuse)
    return calls


@pytest.mark.parametrize("name", ["merge", "bring_on", "bring_back"])
def test_what_passes_by_itself_is_tried_again(team, monkeypatch, name):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 0.01)
    small(team, checked("fail", "fix", problem(1)), checked("pass", "approve"))
    calls = busy_for(monkeypatch, name, 2)
    parent = finish(team)
    assert (parent.state, parent.ending, parent.error) == ("succeeded", "done", None)
    assert len(calls) == {"merge": 4, "bring_on": 3, "bring_back": 3}[name]
    assert len(team.launched()) == 5


def test_what_does_not_pass_after_a_few_tries_ends_as_stuck(team, monkeypatch):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 0.01)
    calls = busy_for(monkeypatch, "merge", 1000)
    parent = finish(team)
    assert (parent.state, parent.ending, len(calls)) == ("failed", "stuck", 5)
    assert parent.error.startswith(f"In the copy at {parent.worktree}: git merge (process 123)")


def test_the_tries_are_not_made_at_every_look(team, monkeypatch):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 600)
    calls = busy_for(monkeypatch, "merge", 1000)
    parent = team.team()
    end = time.monotonic() + 30
    while not calls:
        assert time.monotonic() < end
        time.sleep(0.02)
    for _ in range(5):
        team.runner._look()
    assert len(calls) == 1 and team.jobs.job(parent.id).state == "running"
    # Others go on meanwhile, and it can be stopped.
    assert team.wait(team.submit("fake:edit").id).state == "succeeded"
    assert team.runner.stop(parent.id).state == "cancelled"


def test_an_agent_waits_while_its_copy_is_busy(team, monkeypatch):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 0.01)
    team.agent.script("worker", {"word": "crash"})
    real = isolation.heal
    refused = []

    def refuse(workspace):
        found = [job for job in team.jobs.jobs_in(["queued"]) if job.worktree == workspace.path]
        if found and found[0].role == "worker" and len(refused) < 3:
            refused.append(workspace.path)
            raise busy()
        real(workspace)

    monkeypatch.setattr(isolation, "heal", refuse)
    parent = finish(team)
    assert parent.state == "succeeded" and len(refused) == 3
    assert team.launched()[1:3] == [("worker", 1, 0, None), ("worker", 1, 0, "crash")]
    assert len(team.jobs.attempts(team.child(parent.id, "worker", 1).id)) == 2


def test_a_file_that_setup_made_does_not_make_a_worker_fail(team):
    """Its note then says what is left out, though all its work is saved."""
    team.jobs.allow(team.ids["app"], "echo made > made.txt")
    parent = finish(team)
    assert parent.state == "succeeded" and len(team.launched()) == 3
    assert "Not part of its work" in team.child(parent.id, "worker", 1).note
    for job in wait_until_put_away(team, parent.id):
        assert job.worktree is None


# A team that is held


def launched_workers(team):
    """Return the piece of each worker that was started."""
    pieces = []
    for role, piece, _, _ in team.launched():
        if role == "worker":
            pieces.append(piece)
    return pieces


def four(team, first):
    """Give a team four pieces that wait for nothing, of which only one can run at a time."""
    team.config.max_jobs = 1
    team.agent.script("orchestrator", plan([], [], [], []))
    team.agent.script("worker 1", *first)
    for piece in (2, 3, 4):
        team.agent.script(f"worker {piece}", {"files": {f"{piece}.txt": "x\n"}})


@pytest.mark.parametrize(
    "held, state, ending",
    [
        ("blocked", "failed", "stuck"),
        ("merge", "failed", "stuck"),
        ("interrupted", "interrupted", "interrupted"),
    ],
)
def test_nobody_starts_once_a_team_is_held(team, monkeypatch, held, state, ending):
    first = {
        "blocked": {"report": {"outcome": "blocked", "reason": "It needs a secret."}},
        "merge": {"files": {"1.txt": "x\n"}},
        "interrupted": {"word": "hang"},
    }[held]
    four(team, [first])
    if held == "merge":

        def refuse(*args):
            raise IsolationError("Something is in the way.")

        monkeypatch.setattr(isolation, "merge", refuse)
    parent = team.team()
    if held == "interrupted":
        team.agent.wait_for_launches(2)
        kill_supervisor(team, team.child(parent.id, "worker", 1).id)
    done = team.wait(parent.id, seconds=60)
    assert (done.state, done.ending) == (state, ending)
    team.runner.close()
    # They wait for the person to go on, and nobody has to look at them again and again.
    assert team.runner._look() is False
    assert launched_workers(team) == [1]
    for piece in (2, 3, 4):
        assert team.child(parent.id, "worker", piece).state == "queued"


def test_while_one_waits_for_approval_the_independent_pieces_go_on(team):
    """Those that were queued before it asked are launched, but not one that waits for its work."""
    four(team, [{"word": "network"}])
    team.agent.script("orchestrator", plan([], [], [], [1]))
    parent = team.wait(team.team().id, seconds=60)
    assert (parent.state, parent.ending) == ("needs_approval", "approval")
    assert launched_workers(team) == [1, 2, 3]
    assert parent.changed_files == ["2.txt", "3.txt"]
    pieces = []
    for job in team.jobs.children(parent.id):
        if job.role == "worker":
            pieces.append((job.piece, job.state))
    assert pieces == [(1, "needs_approval"), (2, "succeeded"), (3, "succeeded")]


def test_the_waiting_ones_go_on_with_the_team(team):
    four(team, [{"word": "hang"}, {"files": {"1.txt": "x\n"}}])
    parent = team.team()
    team.agent.wait_for_launches(2)
    first = team.child(parent.id, "worker", 1)
    kill_supervisor(team, first.id)
    team.wait(parent.id, "interrupted")
    go_on(team, parent.id, first.id)
    done = team.wait(parent.id, seconds=60)
    assert (done.state, done.changed_files) == ("succeeded", ["1.txt", "2.txt", "3.txt", "4.txt"])
    assert launched_workers(team) == [1, 1, 2, 3, 4]


def go_on(team, parent_id, child_id):
    """Do what a resume will do for a team: queue its agent, then set the team to work."""
    with team.runner._lock_of(parent_id):
        with team.runner._lock_of(child_id):
            child = team.jobs.job(child_id)
            team.runner._queue_again(child, [child.state], None, None, None)
        parent = team.jobs.job(parent_id)
        team.jobs.move(parent_id, [parent.state], "running", error=None, error_by=None, ending=None, finished_at=None)


def test_stopping_a_held_team_ends_those_that_wait(team):
    four(team, [{"word": "hang"}])
    parent = team.team()
    team.agent.wait_for_launches(2)
    team.runner.stop(parent.id)
    for piece in (1, 2, 3, 4):
        assert team.child(parent.id, "worker", piece).state == "cancelled"


# What testers leave behind

CLEAN = {"shell": 'test "$(cat one.txt)" = one && test ! -e scratch.txt && test -z "$(git status --porcelain)"'}
LEFT = {
    "files": {"shell": "echo spoilt > one.txt; echo x > scratch.txt"},
    "commit": {"shell": "echo spoilt > one.txt; echo x > scratch.txt; git add .; git commit --quiet -m Mine"},
    "branch": {"shell": "git switch --quiet -c other; echo spoilt > one.txt; echo x > scratch.txt; git add .; git commit --quiet -m Mine"},
    "detached": {"shell": "git checkout --quiet --detach; echo spoilt > one.txt; echo x > scratch.txt"},
}


@pytest.mark.parametrize("left", LEFT)
@pytest.mark.parametrize("ended", ["crash", "no-report"])
def test_a_tester_that_is_asked_again_does_not_test_its_own_changes(team, monkeypatch, left, ended):
    monkeypatch.setattr("retep.runner.SAVE_SECONDS", 0.01)
    two(team)
    team.agent.script("tester", {**LEFT[left], "word": ended}, CLEAN)
    parent = finish(team)
    tester = team.child(parent.id, "tester")
    assert [attempt.reason for attempt in team.jobs.attempts(tester.id)] == [None, "crash"]
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert "already in this folder" not in team.agent.launches()[4]["prompt"]
    assert team.files(parent) == ["README.md", "one.txt", "two.txt"]


@pytest.mark.parametrize("role", ["checker", "reviewer"])
def test_the_same_holds_for_the_others_whose_changes_are_dropped(team, role):
    if role == "reviewer":
        two(team)
    else:
        team.agent.script("worker", {"files": {"one.txt": "one\n"}})
    team.agent.script(role, {**LEFT["files"], "word": "crash"}, CLEAN)
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")


def test_what_could_not_even_be_saved_is_dropped_too(team, monkeypatch):
    two(team)
    team.agent.script("tester", {**LEFT["files"], "word": "crash"}, CLEAN)
    failing_saves(monkeypatch, "scratch.txt", 5)
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")


def test_what_setup_made_stays_for_the_next_tester(team):
    team.jobs.allow(team.ids["app"], "echo made > made.txt")
    two(team)
    looks = 'test "$(cat made.txt)" = made && test "$(cat one.txt)" = one && test ! -e scratch.txt'
    team.agent.script("tester", {**LEFT["files"], "word": "crash"}, {"shell": looks})
    assert finish(team).ending == "done"


# A piece whose work was taken out after a clash


def clash(team, *after):
    """Let the second worker clash with the first one, and then do what is given."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    team.agent.script("worker 2", {"shell": "sleep 1; echo two > same.txt"}, *after)


NOTHING = {"shell": "true"}


@pytest.mark.parametrize("trouble", ["crash", "launch"])
def test_after_a_clash_each_attempt_knows_that_the_work_was_taken_out(team, monkeypatch, trouble):
    after = [{"word": "crash", **NOTHING}, {"files": {"same.txt": "both\n"}}]
    clash(team, *after)
    if trouble == "launch":
        real = jobinput.build_prompt

        def fail(job, *args):
            if job.next_reason == "clash":
                raise JobError("No prompt today.")
            return real(job, *args)

        monkeypatch.setattr(jobinput, "build_prompt", fail)
    parent = finish(team)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    worker = team.child(parent.id, "worker", 2)
    third = team.jobs.attempts(worker.id)[2]
    assert (third.round, third.reason) == (0, "crash")
    (kept,) = git(team.repo, "for-each-ref", "--format=%(objectname)", f"refs/retep/kept/{worker.id}").split()
    assert f"git diff {parent.base_commit} {kept}" in third.prompt and "taken out" in third.prompt
    assert "already in this folder" not in third.prompt
    assert team.file(parent, "same.txt") == "both"
    # Later work is in the result now, and only somebody who compares can tell whether it is all.
    assert worker.taken_out == [{"base": parent.base_commit, "commit": kept, "is_older": True}]
    last = team.agent.launches()[-1]["prompt"]
    assert "Earlier changes of piece 2 clashed" in last and "is not in this copy" not in last
    assert "not in the result" not in parent.report.eli5
    assert "Earlier changes of worker 2 clashed" in parent.report.eli5
    assert not parent.report.eli5.startswith("Earlier changes")


def test_a_piece_that_is_not_done_again_is_told_to_the_reviewer_and_the_person(team):
    clash(team, {"word": "crash", **NOTHING}, NOTHING)
    parent = finish(team)
    worker = team.child(parent.id, "worker", 2)
    assert (parent.state, parent.ending) == ("succeeded", "done"), "the reviewer knew and approved"
    (taken_out,) = worker.taken_out
    for text in (parent.report.eli5, parent.report.summary):
        assert text.startswith("The work of worker 2 is not in the result, or not its last changes: ")
    assert f"git diff {taken_out['base']} {taken_out['commit']}." in parent.report.summary
    assert taken_out["commit"] not in parent.report.eli5
    assert git(team.repo, "show", f"{taken_out['commit']}:same.txt") == "two"
    for launch in team.agent.launches()[-2:]:
        assert "The work of piece 2 is not in this copy" in launch["prompt"]
        assert taken_out["commit"] in launch["prompt"]


def test_the_reviewer_can_have_it_done_after_all(team):
    clash(team, NOTHING, {"files": {"same.txt": "both\n"}})
    team.agent.script("reviewer", reviewed("fix", problem(2, "Its work is missing")))
    parent = finish(team)
    worker = team.child(parent.id, "worker", 2)
    fix = team.jobs.attempts(worker.id)[2]
    assert fix.reason == "fix" and "taken out" in fix.prompt
    assert team.file(parent, "same.txt") == "both"
    assert "not in the result" not in parent.report.eli5


def test_a_small_fix_does_not_hide_that_the_work_before_it_is_missing(team):
    """Worker 2 clashed, changed nothing when it was asked again, and then fixed something else."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    first = {"shell": "sleep 1; echo two > same.txt; echo 2 > only2.txt"}
    team.agent.script("worker 2", first, NOTHING, {"files": {"tiny.txt": "tiny\n"}})
    team.agent.script("reviewer", reviewed("fix", problem(2, "A tiny thing")))
    parent = finish(team)
    assert parent.ending == "done" and team.files(parent) == ["README.md", "same.txt", "tiny.txt"]
    (taken_out,) = team.child(parent.id, "worker", 2).taken_out
    compare = f"git diff {taken_out['base']} {taken_out['commit']}"
    assert "only2.txt" in git(team.repo, *compare.split()[1:], "--name-only")
    for text in (team.agent.launches()[-1]["prompt"], parent.report.summary):
        assert "Earlier changes of" in text and compare in text


def test_a_second_clash_does_not_hide_the_first(team):
    two(
        team,
        first=[{"files": {"same.txt": "one\n"}}, {"files": {"more.txt": "one\n"}}],
        second=[
            {"shell": "sleep 1; echo two > same.txt"},
            NOTHING,
            {"shell": "sleep 1; echo two > more.txt"},
            NOTHING,
        ],
    )
    team.agent.script("tester", tried("fail", problem(1), problem(2)))
    parent = finish(team)
    worker = team.child(parent.id, "worker", 2)
    assert len(worker.taken_out) == 2
    for taken_out in worker.taken_out:
        assert f"git diff {taken_out['base']} {taken_out['commit']}" in parent.report.summary


def test_who_tests_again_is_told_of_ignored_files(team):
    two(team)
    team.agent.script("tester", {"word": "crash"})
    finish(team)
    prompts = {}
    for (role, _, _, _), launch in zip(team.launched(), team.agent.launches(), strict=True):
        prompts.setdefault(role, []).append(launch["prompt"])
    first, second = prompts["tester"]
    told = "Files that git ignores"
    assert told not in first and second.count(told) == 1
    assert told not in prompts["reviewer"][0] and told not in prompts["worker"][0]


def test_a_fix_that_clashes_and_then_crashes_is_not_lost_either(team):
    two(
        team,
        first=[{"files": {"one.txt": "one\n"}}, {"files": {"same.txt": "one\n"}}],
        second=[
            {"files": {"two.txt": "two\n"}},
            {"shell": "sleep 1; echo two > same.txt"},
            {"word": "crash", **NOTHING},
            {"files": {"same.txt": "both\n"}},
        ],
    )
    team.agent.script("tester", tried("fail", problem(1), problem(2)))
    parent = finish(team)
    assert parent.state == "succeeded" and team.file(parent, "same.txt") == "both"
    last = team.jobs.attempts(team.child(parent.id, "worker", 2).id)[-1]
    assert (last.round, last.reason) == (1, "crash") and "taken out" in last.prompt


# What Retep itself gives up, says and discards


def test_a_team_that_is_given_up_keeps_its_work_in_sight(team, monkeypatch):
    monkeypatch.setattr("retep.runner.MAX_FAILURES", 3)
    two(team)
    real = team.runner._engine.look

    def fail(parent):
        if len(parent.merged) == 2:
            raise RuntimeError("words of an agent")
        real(parent)

    monkeypatch.setattr(team.runner._engine, "look", fail)
    parent = finish(team)
    assert (parent.state, parent.ending, parent.changed_files) == ("failed", "stuck", ["one.txt", "two.txt"])
    assert f"on the branch {parent.branch}" in parent.note
    assert "+one" in (paths.job_folder(parent.id) / "diff.patch").read_text()


@pytest.mark.parametrize("is_team", [True, False])
def test_names_that_agents_chose_stay_out_of_the_log(team, monkeypatch, caplog, is_team):
    monkeypatch.setattr("retep.runner.LATER_SECONDS", 0.01)
    monkeypatch.setattr("retep.runner.SAVE_SECONDS", 0.01)

    def refuse(workspace, message, made=None):
        raise IsolationError("These files could not be written: Zanzibar.txt.")

    monkeypatch.setattr(isolation, "commit", refuse)
    with caplog.at_level(logging.DEBUG):
        done = team.wait(team.submit("fake:edit", team=is_team).id, seconds=60)
        team.runner.stop(done.id)
    assert done.state == "failed"
    assert "Zanzibar" not in caplog.text
    assert "IsolationError" in caplog.text and "in refuse" in caplog.text


class OtherAgent(FakeAgent):
    """Is there for its first run only."""

    name = "other"

    def available(self):
        return "The other agent is not installed." if self.launches() else None


@pytest.mark.parametrize("role, ending", [("tester", "not_tested"), ("reviewer", "not_reviewed")])
def test_one_who_cannot_be_asked_again_is_no_trouble_of_the_team(team, tmp_path, role, ending):
    folder = tmp_path / "other-agent"
    folder.mkdir()
    other = OtherAgent(folder)
    agents_base.register(other)
    team.config.team[role] = "other"
    two(team, second=[{"files": {"two.txt": "two\n"}}, {"files": {"two.txt": "better\n"}}])
    if role == "tester":
        other.script("tester", tried("fail", problem(2)))
    else:
        other.script("reviewer", reviewed("fix", problem(2)))
    parent = finish(team)
    assert parent.ending == ending
    assert "The other agent is not installed." in parent.report.eli5
    tries = []
    for attempt in team.jobs.attempts(team.child(parent.id, role).id):
        tries.append((attempt.round, attempt.reason))
    assert tries == [(0, None), (1, "fix"), (1, "crash")]


def test_an_agent_of_a_team_that_can_go_on_is_not_discarded_alone(team):
    two(team, second=[{"report": {"outcome": "blocked", "reason": "No."}}])
    parent = finish(team)
    child = team.child(parent.id, "worker", 1)
    with pytest.raises(JobError, match=f"part of job {parent.id}.*retep review {parent.id}"):
        team.runner.discard(child.id)
    assert team.jobs.job(child.id) == child


@pytest.mark.parametrize("is_done", [True, False])
def test_discarding_a_team_takes_all_its_copies_and_branches(team, is_done):
    two(team, second=None if is_done else [{"report": {"outcome": "blocked", "reason": "No."}}])
    parent = finish(team)
    if is_done:
        wait_until_put_away(team, parent.id)
    done = team.runner.discard(parent.id)
    assert (done.state, done.worktree, done.branch) == ("cancelled", None, None)
    assert "The copies and branches of its agents went with it." in done.note
    for job in team.jobs.children(parent.id):
        assert (job.worktree, job.branch) == (None, None)
        assert (paths.set_aside_root() / job.id).is_dir()
    left = git(team.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/retep").split()
    assert left and all(name.startswith("retep/set-aside/") for name in left)


def test_discarding_a_team_says_what_is_left(team, monkeypatch):
    two(team, second=[{"report": {"outcome": "blocked", "reason": "No."}}])
    parent = finish(team)
    child = team.child(parent.id, "worker", 1)
    real = isolation.set_aside

    def refuse(workspace, main):
        if workspace.path == child.worktree:
            raise IsolationError("somebody locked it")
        return real(workspace, main)

    monkeypatch.setattr(isolation, "set_aside", refuse)
    done = team.runner.discard(parent.id)
    assert done.state == "cancelled" and f"Left of its agents: job {child.id}" in done.note
    assert "somebody locked it" in done.note and child.worktree.is_dir()


def test_branches_that_stay_when_a_team_is_discarded_are_named(team, tmp_path, monkeypatch):
    two(team)
    parent = finish(team)
    wait_until_put_away(team, parent.id)
    child = team.child(parent.id, "worker", 1)
    real = isolation.retire_branch

    def refuse(common_dir, main, branch):
        # As in a project that was moved since the copy was set aside.
        if branch == child.branch:
            raise GitError("not a git repository")
        return real(common_dir, main, branch)

    monkeypatch.setattr(isolation, "retire_branch", refuse)
    done = team.runner.discard(parent.id)
    assert "went with it" not in done.note
    assert f"Left of its agents: the branch {child.branch} of job {child.id}." in done.note
    assert git(team.repo, "for-each-ref", f"refs/heads/{child.branch}")
