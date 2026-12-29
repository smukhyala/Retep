"""What the runner does when something is wrong: setup, sessions, disk, leftovers, links."""

import errno
import json
import time
from pathlib import Path

import pytest
from conftest import git, make_repo, someone_elses_branch
from fake_agent import FakeAgent
from job_world import World, kill_supervisor, wait_for_file

from retep import attemptfiles, isolation, jobinput, jobwork, paths, processes, runner
from retep.agents import base as agents_base
from retep.agents.base import Launch
from retep.models import RETEP, SETUP_FAILED, Checkout, FoundProject, Project, Report
from retep.runner import JobError

FULL = OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    yield made
    made.runner.close()


@pytest.fixture
def running(world):
    world.runner.start()
    return world


def wait_until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


# Setup


def test_the_agent_goes_on_after_a_failed_setup(running):
    running.jobs.allow(running.ids["app"], "echo 'error: no such package'; exit 4")
    job = running.wait(running.submit("fake:edit").id)
    assert job.state == "succeeded"
    assert "Setup failed: error: no such package." in job.note
    assert "a new job runs it again" in job.note
    prompt = running.agent.launches()[0]["prompt"]
    assert "The setup command failed" in prompt
    assert "error: no such package" in prompt
    assert "Do not say that something was tested if it could not be." in prompt
    setup = [event for event in running.runner.events(job.id) if event.kind == "setup"]
    assert setup[0].data == {"exit_code": 4}


def test_resume_after_a_failed_setup_does_not_run_it_again(running):
    running.jobs.allow(running.ids["app"], "echo broken; exit 7")
    job = running.submit("fake:edit")
    running.wait(job.id)
    # An agent has worked there, so setup stays outside its reach.
    running.jobs.allow(running.ids["app"], "touch installed")
    running.runner.resume(job.id, "fake:nothing")
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert not (done.worktree / "installed").exists()
    assert running.kinds(job.id).count("setup") == 1
    # The person is still told, once.
    assert done.note.count("Setup failed: broken.") == 1


NOTICE = "The setup command failed, so installed packages may be missing: broken\n"


@pytest.mark.parametrize("setup, told", [("echo broken; exit 7", 1), ("true", 0)])
def test_a_new_session_of_a_later_attempt_is_told_of_a_failed_setup(running, setup, told):
    other = FakeAgent(running.agent.control)
    other.name = "other"
    agents_base.register(other)
    running.jobs.allow(running.ids["app"], setup)
    job = running.submit("fake:edit")
    running.wait(job.id)
    running.runner.resume(job.id, "fake:nothing")
    running.wait(job.id)
    running.runner.resume(job.id, "fake:nothing", agent="other")
    running.wait(job.id)
    first, continued, fresh = running.agent.launches()
    assert first["prompt"].count(NOTICE) == told
    # A session that goes on has heard it.
    assert "The setup command failed" not in continued["prompt"]
    assert fresh["prompt"].count(NOTICE) == told


def test_the_session_after_a_lost_one_is_told_of_a_failed_setup(running):
    agents_base.register(ForgetfulAgent(running.agent.control))
    running.jobs.allow(running.ids["app"], "echo broken; exit 7")
    job = running.submit("fake:edit", agent="forgetful")
    running.wait(job.id)
    for _ in range(2):  # The first finds the session gone, and the second starts a new one.
        running.runner.resume(job.id, "fake:nothing")
        running.wait(job.id)
    assert running.agent.launches()[-1]["prompt"].count(NOTICE) == 1


def test_the_note_says_that_setup_failed_while_the_agent_works(running):
    other = FakeAgent(running.agent.control)
    other.name = "other"
    agents_base.register(other)
    running.jobs.allow(running.ids["app"], "echo broken; exit 7")
    job = running.submit("fake:wait")
    wait_until(lambda: SETUP_FAILED in (running.jobs.job(job.id).note or ""))
    assert running.jobs.job(job.id).state == "running"
    # As if Retep had ended after writing the note and before adding the event.
    running.runner.close()
    events = running.folder(job.id) / "events.jsonl"
    kept = []
    for line in events.read_text().splitlines(keepends=True):
        if json.loads(line)["kind"] != "setup":
            kept.append(line)
    events.write_text("".join(kept))
    running.restart()
    running.wait_for_event(job.id, "setup")
    running.agent.release()
    done = running.wait(job.id)
    assert done.note.count(SETUP_FAILED) == 1

    # A resume keeps it, next to what else there is to say.
    queued = running.runner.resume(job.id, "fake:hang", agent="other")
    assert "new one starts" in queued.note
    assert queued.note.count(SETUP_FAILED) == 1
    running.agent.wait_for_launches(2)
    assert running.jobs.job(job.id).note == queued.note
    running.runner.stop(job.id)
    assert running.wait(job.id).note.count(SETUP_FAILED) == 1


def test_a_stop_during_setup_starts_no_agent(running):
    running.jobs.allow(running.ids["app"], "sleep 60")
    job = running.submit("fake:edit")
    running.wait_for_event(job.id, "setup_started")
    running.runner.stop(job.id)
    stopped = running.wait(job.id)
    assert stopped.state == "cancelled"
    assert stopped.note is None
    assert running.agent.launches() == []


def test_resume_after_interrupted_setup_runs_it_again(running):
    flag = running.agent.control / "quick"
    running.jobs.allow(running.ids["app"], f"test -e '{flag}' || sleep 30; touch installed")
    job = running.submit("fake:edit")
    process = running.folder(job.id) / "process.json"
    wait_until(lambda: process.exists() and json.loads(process.read_text())["agent"] is not None)
    # Setup can be seen while it runs.
    assert running.kinds(job.id) == ["started", "setup_started"]
    kill_supervisor(running, job.id)
    assert running.wait(job.id).state == "interrupted"
    flag.touch()
    running.runner.resume(job.id, None)
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert (done.worktree / "installed").exists()


def test_resume_after_a_setup_that_was_ended_from_outside_runs_it_again(running):
    flag = running.agent.control / "quick"
    # The shell ends itself as a shutdown would end it.
    running.jobs.allow(running.ids["app"], f"test -e '{flag}' || kill -TERM $$; touch installed")
    job = running.submit("fake:edit")
    ended = running.wait(job.id)
    assert ended.state == "interrupted"
    assert ended.note is None
    assert running.agent.launches() == []
    flag.touch()
    running.runner.resume(job.id, None)
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert (done.worktree / "installed").exists()


def test_setup_of_an_earlier_jobs_code_needs_a_yes(running):
    first = running.submit("fake:edit")
    running.wait(first.id)
    assert running.submit("fake:nothing", from_ref=f"retep/{first.id}").note is None
    marker = running.agent.control / "setups"
    running.jobs.allow(running.ids["app"], f"echo ran >> '{marker}'")
    second = running.submit("fake:nothing", from_ref=f"retep/{first.id}")
    assert f"Setup was not run: this starts from the work of job {first.id}" in second.note
    assert running.wait(second.id).note == second.note
    assert not marker.exists()
    tip = git(running.repo, "rev-parse", f"retep/{first.id}")
    agreed = running.submit("fake:nothing", from_ref=f"retep/{first.id}", setup_commit=tip)
    assert agreed.note is None
    running.wait(agreed.id)
    assert marker.read_text() == "ran\n"
    assert running.submit("fake:nothing").note is None


@pytest.fixture
def setups(world):
    """The file that the project's setup command writes a line to whenever it runs."""
    marker = world.agent.control / "setups"
    world.jobs.allow(world.ids["app"], f"echo ran >> '{marker}'")
    return marker


LEFT_OUT = "The setup command was not run"


def test_setup_does_not_run_on_a_branch_of_somebody_else(running, setups):
    commit = someone_elses_branch(running.repo)
    job = running.submit("fake:edit", from_ref="origin/feature")
    assert job.note.count("Setup was not run") == 1
    assert f"commit {commit[:7]}, which is not on a branch of your own" in job.note
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert done.note == job.note
    assert SETUP_FAILED not in done.note
    assert "A new retep run in a terminal asks about it." in done.note
    assert not setups.exists()
    assert "setup" not in running.kinds(job.id) and "setup_started" not in running.kinds(job.id)
    assert running.agent.launches()[0]["prompt"].count(LEFT_OUT) == 1


def test_a_checked_out_commit_of_somebody_else_counts_the_same(running, setups):
    someone_elses_branch(running.repo)
    git(running.repo, "checkout", "--quiet", "--detach", "origin/feature")
    done = running.wait(running.submit("fake:nothing").id)
    assert done.state == "succeeded" and "Setup was not run" in done.note
    assert not setups.exists()


def test_it_runs_after_a_yes_to_that_commit(running, setups):
    commit = someone_elses_branch(running.repo)
    done = running.wait(running.submit("fake:nothing", from_ref="origin/feature", setup_commit=commit).id)
    assert done.state == "succeeded" and done.note is None
    assert setups.read_text() == "ran\n"
    assert LEFT_OUT not in running.agent.launches()[0]["prompt"]


def test_a_yes_does_not_cover_a_branch_that_moved(running, setups):
    old = someone_elses_branch(running.repo)
    new = git(running.repo, "commit-tree", "HEAD^{tree}", "-p", old, "-m", "Added after the yes")
    git(running.repo, "update-ref", "refs/remotes/origin/feature", new)
    done = running.wait(running.submit("fake:nothing", from_ref="origin/feature", setup_commit=old).id)
    assert done.base_commit == new
    assert "Setup was not run" in done.note
    for useless in [new[:12], "origin/feature", ""]:
        running.wait(running.submit("fake:nothing", from_ref="origin/feature", setup_commit=useless).id)
    assert not setups.exists()


def test_a_resume_is_no_way_around_it(running, setups):
    other = FakeAgent(running.agent.control)
    other.name = "other"
    agents_base.register(other)
    someone_elses_branch(running.repo)
    job = running.submit("fake:edit", from_ref="origin/feature")
    running.wait(job.id)
    running.runner.resume(job.id, "fake:nothing")
    running.wait(job.id)
    running.runner.resume(job.id, "fake:nothing", agent="other")
    done = running.wait(job.id)
    assert not setups.exists()
    assert done.note.count("Setup was not run") == 1
    first, continued, fresh = running.agent.launches()
    assert first["prompt"].count(LEFT_OUT) == 1
    # A session that goes on has heard it.
    assert LEFT_OUT not in continued["prompt"]
    assert fresh["prompt"].count(LEFT_OUT) == 1


def test_an_attempt_that_reached_no_agent_is_checked_again(world, setups):
    someone_elses_branch(world.repo)
    job = world.submit("fake:nothing", from_ref="origin/feature")
    # As if Retep had been lost before the agent began.
    world.jobs.add_attempt(job.id, "fake", "edit", "x", time.time())
    world.jobs.update_attempt(job.id, 1, state="finished", finished_at=time.time())
    world.jobs.move(job.id, ["running"], "interrupted")
    world.runner.start()
    world.runner.resume(job.id, None)
    done = world.wait(job.id)
    assert done.state == "succeeded"
    assert done.note.count("Setup was not run") == 1
    assert not setups.exists()


def test_what_a_waiting_job_starts_from_is_judged_when_it_starts(world):
    someone_elses_branch(world.repo)
    later = world.submit("fake:nothing", from_ref="origin/feature")
    assert later.note is None
    marker = world.agent.control / "setups"
    world.jobs.allow(world.ids["app"], f"echo ran >> '{marker}'")
    merged = world.submit("fake:nothing", from_ref="origin/feature")
    assert "Setup was not run" in merged.note
    world.runner.start()
    assert "Setup was not run" in world.wait(later.id).note
    world.wait(merged.id)
    world.runner.close()
    assert not marker.exists()

    world.runner = runner.Runner(world.store, world.jobs, world.config)
    merged = world.submit("fake:nothing", from_ref="origin/feature")
    git(world.repo, "merge", "--quiet", "origin/feature")
    world.runner.start()
    done = world.wait(merged.id)
    assert done.note is None
    assert marker.read_text() == "ran\n"


def test_a_check_that_fails_runs_no_setup(running, setups, monkeypatch):
    commit = someone_elses_branch(running.repo)

    def broken(main, commit):
        raise isolation.IsolationError("git rev-list timed out")

    monkeypatch.setattr(isolation, "is_own", broken)
    for from_ref in [None, "origin/feature"]:
        done = running.wait(running.submit("fake:nothing", from_ref=from_ref, setup_commit=commit).id)
        assert done.state == "succeeded"
        assert "Setup was not run: Retep could not check" in done.note
        assert LEFT_OUT in running.agent.launches()[-1]["prompt"]
    assert not setups.exists()


@pytest.mark.parametrize("origin", ["icloud", "todo"])
def test_jobs_nobody_watches_are_refused(running, setups, origin):
    commit = someone_elses_branch(running.repo)
    # Nobody could have been asked, so a yes counts for nothing.
    for agreed in [None, commit]:
        with pytest.raises(JobError, match="not on a branch of your own"):
            running.submit("fake:nothing", from_ref="origin/feature", origin=origin, setup_commit=agreed)
    refused = running.jobs.jobs()[0]
    assert refused.state == "failed" and refused.note is None
    running.runner.resume(refused.id, None)
    assert running.wait(refused.id).state == "failed"
    assert running.agent.launches() == []
    assert not setups.exists()
    # Without a setup command there is nothing to refuse.
    running.jobs.allow(running.ids["app"], None)
    assert running.wait(running.submit("fake:nothing", from_ref="origin/feature", origin=origin).id).state == "succeeded"


def test_phone_job_gets_no_setup_on_unreviewed_work(running):
    first = running.submit("fake:edit")
    running.wait(first.id)
    marker = running.agent.control / "setups"
    running.jobs.allow(running.ids["app"], f"echo ran >> '{marker}'")
    with pytest.raises(JobError, match=f"the work of job {first.id}"):
        running.submit("fake:nothing", from_ref=f"retep/{first.id}", origin="icloud")
    # The person may have it checked out to look at it.
    git(running.repo, "checkout", "--quiet", "--detach", f"retep/{first.id}")
    with pytest.raises(JobError, match=f"the work of job {first.id}"):
        running.submit("fake:nothing", origin="icloud")
    refused = running.jobs.jobs()[0]
    assert refused.state == "failed"
    assert refused.note is None
    # A resume is no way around it.
    running.runner.resume(refused.id, None)
    assert running.wait(refused.id).state == "failed"
    assert not marker.exists()

    # Once it is on a branch of the person's own, it counts as reviewed.
    git(running.repo, "checkout", "--quiet", "main")
    git(running.repo, "merge", "--quiet", f"retep/{first.id}")
    assert running.wait(running.submit("fake:nothing", origin="icloud").id).state == "succeeded"
    assert marker.read_text() == "ran\n"


def test_setup_command_set_while_a_phone_job_waits_is_checked_too(world):
    world.runner.start()
    first = world.submit("fake:edit")
    world.wait(first.id)
    world.runner.close()
    waiting = world.submit("fake:nothing", from_ref=f"retep/{first.id}", origin="icloud")
    assert waiting.state == "queued"
    marker = world.agent.control / "setups"
    world.jobs.allow(world.ids["app"], f"touch '{marker}'")
    world.restart()
    ended = world.wait(waiting.id)
    assert ended.state == "failed"
    assert f"the work of job {first.id}" in ended.error
    assert not marker.exists()


def test_phone_job_gets_no_setup_when_its_start_cannot_be_checked(running, monkeypatch):
    marker = running.agent.control / "setups"
    running.jobs.allow(running.ids["app"], f"touch '{marker}'")

    def broken(main, commit):
        raise isolation.IsolationError("The copy could not be read: timed out")

    monkeypatch.setattr(isolation, "is_own", broken)
    with pytest.raises(JobError, match="could not be read"):
        running.submit("fake:nothing", origin="icloud")
    assert not marker.exists()


def test_committed_secrets_are_warned_about(world):
    for name in [".env", ".env.example", "tokenizer.py"]:
        (world.repo / name).write_text("x")
    git(world.repo, "add", "-f", ".")
    git(world.repo, "commit", "--quiet", "-m", "Add files")
    note = world.submit("x").note
    assert "committed: .env." in note


# Sessions


class ForgetfulAgent(FakeAgent):
    """Cannot open any session it had."""

    name = "forgetful"

    def launch(self, request):
        if request.session_id is None:
            return super().launch(request)
        return Launch(["/bin/sh", "-c", "echo no rollout found >&2; exit 1"], {})


def test_session_that_cannot_be_continued_is_given_up_for_a_new_one(running):
    agents_base.register(ForgetfulAgent(running.agent.control))
    job = running.submit("fake:edit", agent="forgetful")
    running.wait(job.id)
    running.runner.resume(job.id, "fake:nothing")
    failed = running.wait(job.id)
    assert failed.state == "failed" and "no rollout found" in failed.error
    queued = running.runner.resume(job.id, "fake:nothing")
    assert "new one starts" in queued.note
    assert running.wait(job.id).state == "succeeded"
    first, second = running.agent.launches()
    assert first["session"] != second["session"]
    assert "+fake work" in second["prompt"]
    # The new session can be continued as any other.
    attempts = running.jobs.attempts(job.id)
    assert jobinput.session_to_continue(attempts, "forgetful") == second["session"]


def test_session_survives_an_attempt_that_was_stopped_or_lost(running):
    job = running.submit("fake:edit")
    running.wait(job.id)
    session = running.jobs.attempts(job.id)[0].session_id
    lost = running.jobs
    lost.move(job.id, ["succeeded"], "queued")
    running.wait(job.id, "succeeded")
    attempt = running.jobs.attempts(job.id)[1]
    folder = running.folder(job.id, 2)
    (folder / "output.jsonl").write_text("")
    result = json.loads((folder / "result.json").read_text())
    assert attemptfiles.lost_session(attempt, folder)
    (folder / "result.json").write_text(json.dumps({**result, "stopped": True}))
    assert jobinput.session_to_continue([attempt], "fake") == session


# A full disk


def test_stop_works_while_the_disk_is_full(running, monkeypatch):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.wait_for_event(job.id, "command")
    touch = Path.touch
    is_full = [True]

    def full_touch(path, *args, **kwargs):
        if path.name == attemptfiles.STOP_MARK:
            raise FULL
        touch(path, *args, **kwargs)

    note_finish = running.runner._note_finish

    def full_note(*args):
        if is_full:
            raise FULL
        note_finish(*args)

    monkeypatch.setattr(Path, "touch", full_touch)
    monkeypatch.setattr(running.runner, "_note_finish", full_note)
    with pytest.raises(JobError, match="cannot be recorded yet"):
        running.runner.stop(job.id)
    assert running.agent.running() == []
    is_full.clear()
    assert running.wait(job.id).state == "cancelled"


def test_full_disk_is_waited_for_and_the_result_kept(running, monkeypatch):
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    note_finish = running.runner._note_finish
    left = [1, 2, 3, 4]

    def full_note(*args):
        if left:
            left.pop()
            raise FULL
        note_finish(*args)

    monkeypatch.setattr(running.runner, "_note_finish", full_note)
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    assert (done.state, done.error) == ("succeeded", None)
    assert left == []


def test_report_file_that_cannot_be_written_costs_nothing(running, monkeypatch):
    write_text = Path.write_text

    def refuse_report(path, *args, **kwargs):
        if path.name == "report.json":
            raise PermissionError(errno.EACCES, "Permission denied")
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", refuse_report)
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    assert (done.state, done.report.summary) == ("succeeded", "Edited fake.txt.")


# Failures in Retep itself


def test_only_failures_in_a_row_count(world, monkeypatch):
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    job = world.submit("fake:edit")

    def fail(job_id):
        raise RuntimeError("no")

    for action in [fail, lambda job_id: None, fail]:
        world.runner._attend(job.id, action)
    assert world.jobs.job(job.id).state == "queued"
    world.runner._attend(job.id, fail)
    failed = world.jobs.job(job.id)
    assert failed.state == "failed" and "could not handle" in failed.error


def test_supervisor_that_had_started_after_all_is_followed(running, monkeypatch):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.runner.close()
    answers = []

    def started(folder):
        answers.append(folder)
        return True

    monkeypatch.setattr(attemptfiles, "prevent_late_start", started)
    is_followed = attemptfiles.is_followed

    def unseen_once(folder, supervisor):
        return bool(answers) and is_followed(folder, supervisor)

    monkeypatch.setattr(attemptfiles, "is_followed", unseen_once)
    running.restart()
    assert len(answers) == 1
    assert running.jobs.job(job.id).state == "running"
    running.agent.release()
    assert running.wait(job.id).state == "succeeded"


# What is left running


def test_agent_is_ended_when_its_job_is_given_up_without_process_json(running, monkeypatch):
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    pid = running.agent.launches()[0]["pid"]
    noted = running.folder(job.id) / processes.DESCENDANTS_FILE
    wait_until(lambda: noted.exists() and f'"pid": {pid},' in noted.read_text())
    running.runner.close()
    (running.folder(job.id) / "process.json").write_text("")
    running.restart()
    assert running.wait(job.id).state == "failed"
    assert running.agent.running() == []


def test_resume_first_ends_what_an_earlier_attempt_left(running, monkeypatch):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.runner.close()
    running.jobs.move(job.id, ["running"], "failed")
    running.restart()
    with monkeypatch.context() as patch:
        patch.setattr(attemptfiles, "end_processes", lambda folder, supervisor: False)
        with pytest.raises(JobError, match="still running"):
            running.runner.resume(job.id, "fake:wait")
    assert running.jobs.job(job.id).state == "failed"
    running.runner.resume(job.id, "fake:wait")
    running.agent.wait_for_launches(2)
    assert running.agent.running() == [running.agent.launches()[1]["pid"]]
    running.runner.stop(job.id)


def test_note_says_when_something_could_not_be_stopped(running, monkeypatch):
    first = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.runner.close()
    running.agent.release()
    file = running.folder(first.id) / "result.json"
    wait_for_file(file)
    sentence = "Not everything the agent command started could be stopped."
    file.write_text(json.dumps({**json.loads(file.read_text()), "error": sentence}))
    running.restart()
    done = running.wait(first.id)
    assert (done.state, done.note) == ("succeeded", sentence)

    second = running.submit("fake:hang")
    running.agent.wait_for_launches(2)
    monkeypatch.setattr(processes, "stop_leftovers", lambda folder: False)
    stopped = running.runner.stop(second.id)
    assert (stopped.state, stopped.note) == ("cancelled", runner.LEFT_RUNNING)


def test_interrupted_job_can_be_dropped(running):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    kill_supervisor(running, job.id)
    lost = running.wait(job.id)
    assert lost.state == "interrupted"
    dropped = running.runner.stop(job.id)
    assert dropped.state == "cancelled"
    assert dropped.worktree.is_dir()


# Files closed to a job


def test_projects_inside_a_folder_project_are_denied(running):
    inner = make_repo(running.notes / "private-client")
    aside = running.notes / "worktree"
    git(inner, "worktree", "add", "--quiet", str(aside), "-b", "aside")
    found = []
    for project in running.store.projects():
        found.append(
            FoundProject(str(project.path), project.kind, project.path, None, project.checkouts)
        )
    checkouts = [Checkout(inner, True, 1.0), Checkout(aside, False, 1.0)]
    found.append(FoundProject(str(inner), "git", inner, None, checkouts))
    running.store.sync_projects(found)
    job = running.submit("fake:edit", project="notes", profile="read")
    assert running.wait(job.id).state == "succeeded"
    denied = set()
    for path in running.agent.requests[0].denied:
        denied.add(path.resolve())
    assert denied == {inner.resolve(), aside.resolve()}


def test_link_in_the_place_of_a_worktree_is_refused(running, tmp_path):
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    done.worktree.rename(tmp_path / "moved")
    done.worktree.symlink_to(running.notes)
    with pytest.raises(JobError, match="is now a link"):
        running.runner.resume(job.id, None)
    # Nor is anything there taken for the job's work.
    files, note = jobwork.keep(done)
    assert files == ["fake.txt"] and "is now a link" in note


def test_hidden_project_takes_no_jobs(world):
    world.store.sync_projects([])
    assert world.store.projects()[0].hidden
    with pytest.raises(JobError, match="not among the projects"):
        world.submit("x")


# What is said


def test_secrets_are_masked_in_setup_errors_and_prompts(running, monkeypatch):
    secret = "abc123xyz"
    running.jobs.allow(running.ids["app"], f"echo token={secret}; exit 1")
    job = running.submit("fake:edit")
    failed = running.wait(job.id)
    assert "[redacted]" in failed.note and secret not in failed.note
    told = running.agent.launches()[0]["prompt"]
    assert "[redacted]" in told and secret not in told
    shown = []
    for event in running.runner.events(job.id):
        if event.kind.startswith("setup"):
            shown.append(event.text)
    assert len(shown) == 2
    for text in shown:
        assert "[redacted]" in text and secret not in text

    (paths.job_folder(job.id) / "diff.patch").write_text(f"+token={secret}\n")
    project = running.store.projects()[0]
    attempts = running.jobs.attempts(job.id)
    prompt = jobinput.build_prompt(failed, project, failed.worktree, attempts, None)
    assert "+token=[redacted]" in prompt and secret not in prompt


def test_the_end_is_a_sentence(running):
    job = running.submit("fake:network")
    running.wait(job.id)
    assert running.runner.events(job.id)[-1].text == "The job needs your approval."


def test_new_and_resumed_jobs_wake_an_idle_runner(running, monkeypatch):
    monkeypatch.setattr(runner, "IDLE_SECONDS", 60)
    running.restart()
    time.sleep(0.5)
    job = running.submit("fake:nothing")
    running.wait(job.id, seconds=10)
    time.sleep(0.5)
    running.runner.resume(job.id, "fake:nothing")
    running.wait(job.id, "succeeded", seconds=10)
    assert len(running.agent.launches()) == 2


@pytest.mark.parametrize(
    "stopped, has_report, state",
    [(False, True, "succeeded"), (False, False, "cancelled"), (True, True, "cancelled")],
)
def test_agent_that_finished_before_the_stop_keeps_its_report(tmp_path, stopped, has_report, state):
    (tmp_path / attemptfiles.STOP_MARK).touch()
    result = {"stage": "agent", "exit_code": 0, "stopped": stopped, "error": None}
    report = Report("done", "Done.", None, None) if has_report else None
    assert attemptfiles.outcome(tmp_path, result, report)[:2] == (state, None)


# What the agent said, names, and projects that move


class LimitedAgent(FakeAgent):
    """Ends as Codex does when the allowance is used up: its error output says nothing of it."""

    name = "limited"

    def launch(self, request):
        return Launch(["/bin/sh", "-c", "echo Reading the prompt >&2; exit 1"], {})

    def failure(self, output):
        return "You've hit your usage limit."


def test_failed_job_gives_the_reason_the_agent_gave(running):
    agents_base.register(LimitedAgent(running.agent.control))
    failed = running.wait(running.submit("x", agent="limited").id)
    assert failed.state == "failed"
    assert failed.error.endswith("(exit code 1): You've hit your usage limit.")


def _named(project_id, name):
    return Project(project_id, name, "git", Path("/x"), None, [], False)


def test_project_names_need_no_capitals(running):
    job = running.submit("fake:nothing", project="APP")
    assert job.project_name == "app"
    names = [_named("1", "Tool"), _named("2", "tool")]
    assert jobinput.project_named(names, "tool").id == "2"
    assert jobinput.project_named(names, "TOOL") is None


def test_cancelled_job_says_how_to_go_on_from_its_work(running):
    job = running.submit("fake:edit")
    running.wait(job.id)
    running.jobs.move(job.id, ["succeeded"], "cancelled")
    with pytest.raises(JobError, match=f"retep run app <task> --from retep/{job.id}"):
        running.runner.resume(job.id, None)


def move_app(world, tmp_path):
    """Move the repository and tell Retep, as `projects relink` and `projects allow` do."""
    moved = tmp_path / "moved"
    world.repo.rename(moved)
    checkouts = [Checkout(path=moved, is_main=True, last_active=time.time())]
    world.store.sync_projects([FoundProject(str(moved), "git", moved, None, checkouts)])
    world.jobs.allow(world.store.relink("app", moved).id, None)
    return moved


@pytest.mark.parametrize("action", ["resume", "discard"])
def test_job_of_a_moved_project_goes_on(running, tmp_path, action):
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    moved = move_app(running, tmp_path)
    if action == "discard":
        running.runner.discard(job.id)
        assert not done.worktree.exists()
        assert git(moved, "branch", "--list", f"retep/{job.id}") == ""
        return
    running.runner.resume(job.id, "fake:edit")
    done = running.wait(job.id)
    assert done.state == "succeeded" and done.note is None
    assert done.common_dir == (moved / ".git").resolve()
    # Both Retep's git and the agent's own find the branch.
    assert git(moved, "show", f"retep/{job.id}:fake.txt").count("fake work") == 2
    assert git(done.worktree, "status", "--porcelain") == ""


def test_project_that_moves_while_its_job_runs(running, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "SAVE_SECONDS", 0.01)
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.repo.rename(tmp_path / "moved")
    running.agent.release()
    done = running.wait(job.id)
    assert "not saved" in done.note and "retep projects relink app" in done.note
    running.store.sync_projects([])
    with pytest.raises(JobError, match="retep projects relink app <new folder>"):
        running.runner.resume(job.id, None)


@pytest.mark.parametrize("queued", [False, True])
def test_a_copy_with_a_replaced_git_file_gets_no_agent_after_a_move(running, tmp_path, monkeypatch, queued):
    """Its own git would work on whatever the link leads to."""
    job = running.submit("fake:edit")
    link = running.wait(job.id).worktree / ".git"
    target = tmp_path / "other"
    target.write_text("mine")
    link.unlink()
    link.symlink_to(target)
    moved = move_app(running, tmp_path)
    launches = len(running.agent.launches())
    if queued:
        # As if the project moved, or the file was replaced, while the job waited for its turn.
        with monkeypatch.context() as patch:
            patch.setattr(running.runner, "_find_copy", lambda found: found)
            running.jobs.move(job.id, ["succeeded"], "queued")
        running.runner.start()
        failed = running.wait(job.id)
        assert failed.state == "failed"
        said = failed.error
    else:
        with pytest.raises(isolation.IsolationError) as caught:
            running.runner.resume(job.id, "fake:edit")
        said = str(caught.value)
        assert running.jobs.job(job.id).state == "succeeded", "it is as it was"
    assert "is not the file that git made. It was left alone" in said and "No agent was started" in said
    assert f"retep run moved <task> --from retep/{job.id}" in said and "\n" not in said
    assert len(running.agent.launches()) == launches
    assert link.readlink() == target and target.read_text() == "mine"
    assert "fake work" in git(moved, "show", f"retep/{job.id}:fake.txt"), "the way out that it names works"


# Who wrote a job's error


def test_an_error_says_who_wrote_it(running, monkeypatch):
    blocked = running.wait(running.submit("fake:block").id)
    assert (blocked.state, blocked.error_by) == ("failed", "fake")
    lost = running.wait(running.submit("fake:no-report").id)
    assert (lost.state, lost.error_by) == ("failed", RETEP)
    done = running.wait(running.submit("fake:edit").id)
    assert (done.error, done.error_by) == (None, None)

    def fail(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(running.runner, "_check_allowed", fail)
    again = running.jobs.update_job(blocked.id, next_message=None)
    running.jobs.move(again.id, ["failed"], "queued", error=None, error_by=None, finished_at=None)
    running.runner._wake.set()
    refused = running.wait(blocked.id)
    # Though an agent has worked on it before.
    assert (refused.error, refused.error_by) == ("no", RETEP)


def test_who_wrote_an_error_is_forgotten_with_it(world):
    job = world.submit("fake:edit")
    world.jobs.move(job.id, ["queued"], "failed", error="Blocked.", error_by="fake")
    queued = world.runner.resume(job.id, None)
    assert (queued.error, queued.error_by) == (None, None)


def test_a_job_given_up_or_not_started_has_an_error_of_reteps(world, monkeypatch):
    given_up = world.submit("fake:edit")
    world.runner._give_up(given_up.id, RuntimeError("no"))
    assert world.jobs.job(given_up.id).error_by == RETEP
    not_started = world.submit("fake:edit")

    def fail(folder):
        raise OSError("no such program")

    monkeypatch.setattr(processes, "start_supervisor", fail)
    world.runner._launch(not_started.id)
    failed = world.jobs.job(not_started.id)
    assert "could not be started" in failed.error and failed.error_by == RETEP


# Saving the work


def failing_saves(monkeypatch, times, passes=False):
    """Have the work refused so many times. Return the list of what was asked to be saved."""
    monkeypatch.setattr(runner, "SAVE_SECONDS", 0.01)
    real = isolation.commit
    calls = []

    def refuse(workspace, *args):
        calls.append(workspace.path)
        if len(calls) <= times:
            error = isolation.IsolationError("The branch is locked.")
            error.passes = passes
            raise error
        return real(workspace, *args)

    monkeypatch.setattr(isolation, "commit", refuse)
    return calls


@pytest.mark.parametrize("passes", [False, True])
def test_work_that_is_saved_at_the_second_try_is_like_any(running, monkeypatch, passes):
    monkeypatch.setattr(runner, "LATER_SECONDS", 0.01)
    calls = failing_saves(monkeypatch, 1, passes)
    done = running.wait(running.submit("fake:edit").id)
    assert (done.state, done.error, done.note, done.changed_files) == ("succeeded", None, None, ["fake.txt"])
    assert len(calls) == 2 and running.kinds(done.id).count("finished") == 1
    assert git(running.repo, "show", f"{done.branch}:fake.txt") == "fake work"


def test_work_that_is_never_saved_does_not_pass_for_none(running, monkeypatch):
    calls = failing_saves(monkeypatch, 1000)
    done = running.wait(running.submit("fake:edit").id)
    assert (done.state, done.error_by, len(calls)) == ("failed", RETEP, runner.MOST_TRIES)
    for text in (done.error, done.note):
        assert "not saved: The branch is locked." in text and str(done.worktree) in text
    assert done.report.summary == "Edited fake.txt."
    assert (done.worktree / "fake.txt").exists()
    assert running.kinds(done.id).count("finished") == 1


def test_going_on_after_that_saves_all_of_it(running, monkeypatch):
    failing_saves(monkeypatch, runner.MOST_TRIES)
    job = running.wait(running.submit("fake:edit").id)
    running.runner.resume(job.id, "fake:nothing")
    done = running.wait(job.id)
    assert (done.state, done.changed_files) == ("succeeded", ["fake.txt"])


def test_an_agent_that_only_read_has_nothing_to_lose(running, monkeypatch):
    failing_saves(monkeypatch, 1000)
    done = running.wait(running.submit("fake:nothing", profile="read").id)
    assert done.state == "succeeded" and "not saved" in done.note


def test_others_go_on_while_work_waits_to_be_saved(running, monkeypatch):
    """Its agent has ended, so it takes no slot either."""
    running.config.max_jobs = 1
    calls = failing_saves(monkeypatch, 1)
    monkeypatch.setattr(runner, "SAVE_SECONDS", 600)
    first = running.submit("fake:edit")
    wait_until(lambda: calls)
    assert running.wait(running.submit("fake:edit").id).state == "succeeded"
    for _ in range(3):
        running.runner._look()
    assert calls.count(first.worktree) == 1
    assert running.jobs.job(first.id).state == "running"
    # A stop does not wait: it is tried once more now.
    assert running.runner.stop(first.id).state == "succeeded"


def test_a_stop_says_that_the_work_is_not_saved_yet(running, monkeypatch):
    failing_saves(monkeypatch, 2)
    monkeypatch.setattr(runner, "SAVE_SECONDS", 600)
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    with pytest.raises(JobError, match="cannot be recorded yet: its work could not be saved"):
        running.runner.stop(job.id)
    assert running.agent.running() == [] and running.jobs.job(job.id).state == "running"
    with pytest.raises(JobError):
        running.runner.stop(job.id)
    assert running.runner.stop(job.id).state == "cancelled"
