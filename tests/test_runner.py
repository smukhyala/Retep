"""Tests of the runner, with real worktrees, supervisors and processes. Only the agent is fake."""

import json
import shutil
import threading
import time
from dataclasses import asdict
from pathlib import Path

import psutil
import pytest
from conftest import git
from fake_agent import FakeAgent
from job_world import World, kill_supervisor, wait_for_file

from retep import attemptfiles, isolation, jobinput, paths, processes, runner
from retep.agents import base as agents_base
from retep.models import JobRequest
from retep.runner import JobError

@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    yield made
    made.runner.close()


@pytest.fixture
def running(world):
    world.runner.start()
    return world


def test_job_succeeds_and_leaves_branch_diff_and_report(running):
    job = running.submit("Improve it\nin detail")
    assert job.base_commit == git(running.repo, "rev-parse", "HEAD")
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert done.error is None
    assert done.finished_at is not None
    assert done.report.summary == "Edited fake.txt."
    assert done.changed_files == ["fake.txt"]
    folder = paths.job_folder(job.id)
    assert "+fake work" in (folder / "diff.patch").read_text()
    assert json.loads((folder / "report.json").read_text()) == asdict(done.report)
    assert (folder / "prompt.md").read_text() == "Improve it\nin detail"
    title = git(running.repo, "log", "-1", "--format=%s", f"retep/{job.id}")
    assert title == f"Retep job {job.id}: Improve it"
    # The main folder is as it was.
    assert git(running.repo, "status", "--porcelain") == ""
    assert git(running.repo, "branch", "--show-current") == "main"

    launch = running.agent.launches()[0]
    assert Path(launch["folder"]).resolve() == done.worktree.resolve()
    assert "Improve it\nin detail" in launch["prompt"]
    assert "README.md" in launch["prompt"]
    attempt = running.jobs.attempts(job.id)[0]
    assert attempt.state == "finished"
    assert attempt.session_id == launch["session"]
    request = running.agent.requests[0]
    assert request.common_dir == done.common_dir
    assert json.loads(request.schema.read_text()) == agents_base.REPORT_SCHEMA


def test_events_are_numbered_and_end_with_the_state(running):
    job = running.submit("fake:edit")
    running.wait(job.id)
    events = running.runner.events(job.id)
    kinds = ["started", "message", "command", "file", "usage", "finished"]
    assert running.kinds(job.id) == kinds
    numbers = []
    for event in events:
        numbers.append(event.number)
    assert numbers == [1, 2, 3, 4, 5, 6]
    assert events[2].data == {"exit_code": 0, "output": "ok"}
    assert events[-1].data == {"state": "succeeded"}
    assert running.runner.events(job.id, after=4) == events[4:]
    running.runner.resume(job.id, "fake:nothing")
    end = running.wait(job.id)
    assert end.state == "succeeded"
    more = running.runner.events(job.id, after=6)
    assert more[0].number == 7
    assert more[0].attempt == 2
    with pytest.raises(ValueError):
        running.runner.events("nope")


def test_project_must_be_allowed(world):
    world.jobs.disallow(world.ids["app"])
    with pytest.raises(JobError, match="projects allow app"):
        world.submit("x")
    with pytest.raises(JobError, match="no project"):
        world.submit("x", project="other")
    assert world.jobs.jobs() == []


def test_profile_agent_and_ref_are_checked(world):
    with pytest.raises(JobError, match="no profile"):
        world.submit("x", profile="everything")
    with pytest.raises(ValueError, match="no agent"):
        world.submit("x", agent="other")
    world.agent.missing = "Fake is not installed."
    with pytest.raises(JobError, match="not installed"):
        world.submit("x")
    world.agent.missing = None
    assert world.jobs.jobs() == []
    with pytest.raises(JobError, match="nowhere"):
        world.submit("x", from_ref="nowhere")
    failed = world.jobs.jobs()[0]
    assert failed.state == "failed"
    assert "nowhere" in failed.error


def test_same_submission_makes_one_job(world):
    request = JobRequest(project="app", prompt="x", submission_id="s1")
    first, created = world.runner.submit(request)
    second, again = world.runner.submit(request)
    assert (created, again) == (True, False)
    assert first.id == second.id
    # It stays accepted, whatever has changed since.
    world.jobs.disallow(world.ids["app"])
    world.agent.missing = "Fake is not installed."
    repeated, created = world.runner.submit(request)
    assert (repeated.id, created) == (first.id, False)
    with pytest.raises(ValueError, match="already used"):
        world.runner.submit(JobRequest(project="app", prompt="y", submission_id="s1"))


def test_permission_withdrawn_while_waiting(world):
    job = world.submit("x")
    world.jobs.disallow(world.ids["app"])
    world.runner.start()
    failed = world.wait(job.id)
    assert failed.state == "failed"
    assert "may not run" in failed.error
    assert world.jobs.attempts(job.id) == []
    assert world.agent.launches() == []


def test_third_job_waits_for_a_slot(running):
    first = running.submit("fake:wait")
    second = running.submit("fake:wait")
    third = running.submit("fake:edit")
    running.agent.wait_for_launches(2)
    time.sleep(0.5)
    assert running.jobs.job(third.id).state == "queued"
    assert len(running.agent.launches()) == 2
    running.agent.release()
    for job in (first, second, third):
        assert running.wait(job.id).state == "succeeded"
    assert len(running.agent.launches()) == 3


def test_each_outcome_maps_to_its_state(running):
    cases = [
        ("edit", "succeeded", None),
        ("nothing", "succeeded", None),
        ("block", "failed", "The tests need a secret."),
        ("network", "needs_approval", None),
        ("person", "needs_approval", None),
        ("crash", "failed", "(exit code 3): fake crash"),
        ("no-report", "failed", "without a valid report"),
    ]
    submitted = []
    for word, state, error in cases:
        submitted.append((running.submit(f"fake:{word}"), state, error))
    for job, state, error in submitted:
        done = running.wait(job.id)
        assert done.state == state, job.prompt
        if error is None:
            assert done.error is None
        else:
            assert error in done.error
        assert running.jobs.attempts(job.id)[0].state == "finished"
        # Work is saved whatever the outcome.
        assert (paths.job_folder(job.id) / "diff.patch").exists()
        if job.prompt == "fake:crash":
            assert done.changed_files == ["fake.txt"]


def test_restart_while_running_follows_the_same_process(running):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.wait_for_event(job.id, "command")
    before = running.runner.events(job.id)
    running.restart()
    assert running.jobs.job(job.id).state == "running"
    running.agent.release()
    assert running.wait(job.id).state == "succeeded"
    assert len(running.agent.launches()) == 1
    # Nothing is told twice, and nothing is left out.
    assert running.runner.events(job.id)[: len(before)] == before
    kinds = ["started", "message", "command", "file", "usage", "finished"]
    assert running.kinds(job.id) == kinds


def test_finished_while_daemon_was_down_is_recorded(running):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.runner.close()
    running.agent.release()
    wait_for_file(running.folder(job.id) / "result.json")
    assert running.jobs.job(job.id).state == "running"
    running.restart()
    # start() settles it before it returns.
    done = running.jobs.job(job.id)
    assert done.state == "succeeded"
    assert done.changed_files == ["fake.txt"]
    assert len(running.agent.launches()) == 1


def test_crash_while_recording_the_end_is_repaired(running, monkeypatch):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    move = running.jobs.move

    def broken_move(job_id, from_states, to_state, **changes):
        if to_state == "succeeded":
            raise RuntimeError("the lights went out")
        return move(job_id, from_states, to_state, **changes)

    monkeypatch.setattr(running.jobs, "move", broken_move)
    running.agent.release()
    running.wait_for_event(job.id, "finished")
    running.runner.close()
    monkeypatch.setattr(running.jobs, "move", move)
    running.restart()
    assert running.jobs.job(job.id).state == "succeeded"
    assert running.kinds(job.id).count("finished") == 1


def test_crash_between_attempt_and_launch_is_interrupted_not_rerun(world):
    job = world.submit("fake:edit")
    world.jobs.add_attempt(job.id, "fake", "edit", "fake:edit", time.time())
    world.runner.start()
    lost = world.jobs.job(job.id)
    assert lost.state == "interrupted"
    assert world.jobs.attempts(job.id)[0].state == "finished"
    time.sleep(0.5)
    assert world.agent.launches() == []
    assert len(world.jobs.attempts(job.id)) == 1


def test_supervisor_that_starts_late_finds_nothing_to_run(world, monkeypatch):
    monkeypatch.setattr(attemptfiles, "LATE_SECONDS", 0.1)
    job = world.submit("fake:edit")
    world.jobs.add_attempt(job.id, "fake", "edit", "fake:edit", time.time())
    launch = world.folder(job.id) / "launch.json"
    launch.write_text(json.dumps({"setup": None, "agent": {}, "folder": "/"}))
    world.runner.start()
    assert world.jobs.job(job.id).state == "interrupted"
    assert not launch.exists()


def test_killed_supervisor_stops_agent_and_interrupts(running):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    (running.jobs.job(job.id).worktree / "partial.txt").write_text("half\n")
    kill_supervisor(running, job.id)
    lost = running.wait(job.id)
    assert lost.state == "interrupted"
    assert lost.error
    assert running.agent.running() == []
    assert lost.changed_files == ["partial.txt"]


def test_killed_supervisor_leaves_nothing_running_in_another_session(running):
    job = running.submit("fake:detach")
    descendants = running.folder(job.id) / "descendants.json"
    end = time.monotonic() + 10
    while not running.agent.children():
        assert time.monotonic() < end
        time.sleep(0.02)
    child = running.agent.children()[0]
    while f'"pid": {child},' not in descendants.read_text():
        assert time.monotonic() < end
        time.sleep(0.02)
    parent = psutil.Process(child).ppid()
    while psutil.pid_exists(parent) and parent != 1:
        assert time.monotonic() < end
        time.sleep(0.02)
    kill_supervisor(running, job.id)
    assert running.wait(job.id).state == "interrupted"
    assert running.agent.running() == []


def test_supervisor_killed_while_daemon_was_down(running):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.runner.close()
    kill_supervisor(running, job.id)
    running.restart()
    assert running.jobs.job(job.id).state == "interrupted"
    assert running.agent.running() == []
    assert len(running.agent.launches()) == 1


def test_attempt_ended_from_outside_is_interrupted(running):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    state = json.loads((running.folder(job.id) / "process.json").read_text())
    supervisor = psutil.Process(state["supervisor"]["pid"])
    assert processes.identify(supervisor.pid) == processes.ProcessRecord(**state["supervisor"])
    supervisor.terminate()
    assert running.wait(job.id).state == "interrupted"


def test_stop_queued_and_running(running):
    running.config.max_jobs = 1
    first = running.submit("fake:grandchild")
    second = running.submit("fake:edit")
    running.agent.wait_for_launches(1)
    end = time.monotonic() + 5
    while not running.agent.children() and time.monotonic() < end:
        time.sleep(0.02)
    assert running.runner.stop(second.id).state == "cancelled"
    stopped = running.runner.stop(first.id)
    assert stopped.state == "cancelled"
    assert stopped.finished_at is not None
    assert running.agent.running() == []
    assert running.runner.events(first.id)[-1].data == {"state": "cancelled"}
    time.sleep(0.4)
    assert len(running.agent.launches()) == 1
    with pytest.raises(JobError, match="cancelled"):
        running.runner.resume(first.id, None)


def test_stop_after_finish_changes_nothing(running):
    job = running.submit("fake:edit")
    before = running.wait(job.id)
    assert running.runner.stop(job.id) == before
    assert running.jobs.job(job.id) == before


def test_stop_just_after_the_agent_finished_keeps_its_result(running):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.runner.close()
    running.agent.release()
    wait_for_file(running.folder(job.id) / "result.json")
    assert running.runner.stop(job.id).state == "succeeded"


def test_approval_grants_one_attempt_only(running):
    job = running.submit("fake:network")
    asked = running.wait(job.id)
    assert asked.report.requested_profile == "edit+network"
    queued = running.runner.approve(job.id)
    assert queued.state in ("queued", "running")
    done = running.wait(job.id, "succeeded", "failed")
    # The message has no "fake:" word, and the session's prompt does not repeat the task.
    assert done.state == "succeeded"
    assert done.profile == "edit"
    with pytest.raises(JobError):
        running.runner.approve(job.id)
    running.runner.resume(job.id, "fake:nothing")
    running.wait(job.id)
    profiles = []
    for attempt in running.jobs.attempts(job.id):
        profiles.append(attempt.profile)
    assert profiles == ["edit", "edit+network", "edit"]
    used = []
    for launch in running.agent.launches():
        used.append(launch["profile"])
    assert used == profiles


def test_approval_survives_a_restart_before_launch(running):
    job = running.submit("fake:network")
    running.wait(job.id)
    running.runner.close()
    running.runner.approve(job.id)
    running.restart()
    running.wait(job.id, "succeeded")
    assert running.jobs.attempts(job.id)[1].profile == "edit+network"


def test_approval_without_profile_is_refused(running):
    job = running.submit("fake:person")
    running.wait(job.id)
    with pytest.raises(JobError, match="only you"):
        running.runner.approve(job.id)
    assert running.jobs.job(job.id).state == "needs_approval"


def test_approval_never_lets_a_folder_project_be_edited(running):
    job = running.submit("fake:network", project="notes", profile="read")
    running.wait(job.id, "needs_approval")
    with pytest.raises(JobError, match="only the profile read"):
        running.runner.approve(job.id)
    assert running.jobs.job(job.id).state == "needs_approval"


def test_refusing_ends_the_job_with_its_work_kept(running):
    job = running.submit("fake:network")
    running.wait(job.id)
    refused = running.runner.refuse(job.id)
    assert refused.state == "failed"
    assert refused.note == "approval refused"
    assert refused.worktree.is_dir()
    with pytest.raises(JobError):
        running.runner.refuse(job.id)


def test_resume_uses_session_or_says_it_started_fresh(running, tmp_path):
    other = FakeAgent(running.agent.control)
    other.name = "other"
    agents_base.register(other)
    job = running.submit("fake:edit the thing")
    running.wait(job.id)

    running.runner.resume(job.id, "fake:nothing more")
    done = running.wait(job.id)
    launches = running.agent.launches()
    assert launches[1]["session"] == launches[0]["session"]
    assert "fake:nothing more" in launches[1]["prompt"]
    assert "the thing" not in launches[1]["prompt"]
    assert done.note is None

    queued = running.runner.resume(job.id, "Look again", agent="other")
    assert "new one starts" in queued.note
    done = running.wait(job.id)
    fresh = running.agent.launches()[2]
    assert fresh["session"] != launches[0]["session"]
    assert "fake:edit the thing" in fresh["prompt"]
    assert "Nothing to change." in fresh["prompt"]
    assert "+fake work" in fresh["prompt"]
    assert "Look again" in fresh["prompt"]
    assert done.note == queued.note
    assert done.agent == "other"


def test_resume_needs_the_worktree(running):
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    shutil.rmtree(done.worktree)
    with pytest.raises(JobError, match="worktree"):
        running.runner.resume(job.id, None)
    assert running.jobs.job(job.id).state == "succeeded"


def test_setup_runs_once(running):
    count = running.agent.control / "setups"
    running.jobs.allow(running.ids["app"], f"echo ran >> '{count}'")
    job = running.submit("fake:edit")
    running.wait(job.id)
    running.runner.resume(job.id, None)
    running.wait(job.id)
    assert count.read_text() == "ran\n"
    events = running.runner.events(job.id)
    assert events[1].kind == "setup_started"
    assert events[2].kind == "setup"
    assert events[2].data == {"exit_code": 0}
    assert running.kinds(job.id).count("setup") == 1


def test_failed_setup_fails_the_job_before_the_agent(running):
    running.jobs.allow(running.ids["app"], "echo no such package; exit 7")
    job = running.submit("fake:edit")
    failed = running.wait(job.id)
    assert failed.state == "failed"
    assert failed.error == "The setup command failed (exit code 7): no such package"
    assert running.kinds(job.id) == ["started", "setup_started", "setup", "finished"]
    assert running.agent.launches() == []


def test_folder_project_denies_secret_files(running, monkeypatch):
    running.jobs.allow(running.ids["notes"], "touch setup-ran")
    (running.notes / ".env").write_text("A=1")
    (running.notes / "deep" / "secrets").mkdir(parents=True)
    (running.notes / "deep" / "server.pem").write_text("x")
    (running.notes / "deep" / "secrets" / "plain.txt").write_text("x")
    (running.notes / "deep" / "real.txt").write_text("x")
    (running.notes / "id_link").symlink_to(running.notes / "deep" / "real.txt")
    with pytest.raises(JobError, match="only the profile read"):
        running.submit("x", project="notes")
    with pytest.raises(JobError, match="no repository"):
        running.submit("x", project="notes", profile="read", from_ref="main")
    job = running.submit("fake:edit", project="notes", profile="read")
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert done.worktree is None
    request = running.agent.requests[0]
    assert request.workspace == running.notes
    assert request.common_dir is None
    denied = set()
    for path in request.denied:
        denied.add(str(path.resolve().relative_to(running.notes.resolve())))
    expected = {".env", "deep/server.pem", "deep/secrets/plain.txt", "deep/real.txt"}
    assert denied == expected
    assert running.notes / "id_link" in request.denied
    # Nothing is written into the person's own folder, not even by the setup command.
    assert not (running.notes / "setup-ran").exists()

    monkeypatch.setattr(jobinput, "MAX_SCANNED", 3)
    with pytest.raises(JobError, match="too many files"):
        running.submit("x", project="notes", profile="read")
    assert len(running.jobs.jobs()) == 1


def test_one_broken_job_does_not_stop_the_others(running, monkeypatch):
    class BrokenAgent(FakeAgent):
        name = "broken"

        def launch(self, request):
            raise RuntimeError("cannot launch")

    class ConfusedAgent(FakeAgent):
        name = "confused"

        def read_line(self, line):
            raise RuntimeError("cannot read")

        def report(self, output):
            raise RuntimeError("cannot report")

    agents_base.register(BrokenAgent(running.agent.control))
    agents_base.register(ConfusedAgent(running.agent.control))
    broken = running.submit("fake:edit", agent="broken")
    confused = running.submit("fake:edit", agent="confused")
    good = running.submit("fake:edit")
    assert running.wait(good.id).state == "succeeded"
    failed = running.wait(broken.id)
    assert failed.state == "failed"
    assert "cannot launch" in failed.error
    assert running.jobs.attempts(broken.id)[0].state == "finished"
    assert "valid report" in running.wait(confused.id).error


def test_job_that_cannot_be_followed_is_given_up(running, monkeypatch):
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.wait_for_event(job.id, "command")
    (running.folder(job.id) / "process.json").write_text("nonsense")
    good = running.submit("fake:edit")
    failed = running.wait(job.id)
    assert failed.state == "failed"
    assert "could not handle" in failed.error
    assert running.wait(good.id).state == "succeeded"


def test_work_of_a_job_that_is_given_up_is_kept(running, monkeypatch):
    monkeypatch.setattr(runner, "MAX_FAILURES", 2)
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.wait_for_event(job.id, "command")
    (running.jobs.job(job.id).worktree / "partial.txt").write_text("half\n")

    def broken_read(following, folder, ended):
        raise OSError("The disk is upset.")

    monkeypatch.setattr(running.runner, "_read_output", broken_read)
    failed = running.wait(job.id)
    assert failed.state == "failed"
    assert "The disk is upset." in failed.error
    assert failed.changed_files == ["partial.txt"]
    assert "+half" in (paths.job_folder(job.id) / "diff.patch").read_text()
    assert git(running.repo, "show", f"retep/{job.id}:partial.txt") == "half"
    assert running.kinds(job.id)[-1] == "finished"
    assert running.agent.running() == []


def test_work_that_cannot_be_committed_is_said(running, monkeypatch):
    def broken_commit(workspace, message):
        raise isolation.IsolationError("The branch is locked.")

    monkeypatch.setattr(isolation, "commit", broken_commit)
    job = running.submit("fake:edit")
    done = running.wait(job.id)
    assert done.state == "succeeded"
    assert "The branch is locked." in done.note


def test_unfinished_output_and_events_are_read_once(running):
    job = running.submit("fake:wait")
    running.agent.wait_for_launches(1)
    running.wait_for_event(job.id, "command")
    running.runner.close()
    folder = running.folder(job.id)
    # A write that was cut off, and a line the agent has not ended yet.
    with open(folder / "events.jsonl", "a") as handle:
        handle.write('{"number": 4, "att')
    assert len(running.runner.events(job.id)) == 3
    with open(folder / "output.jsonl", "a") as handle:
        handle.write('{"type": "message", ')
    size = (folder / "output.jsonl").stat().st_size
    running.restart()
    time.sleep(0.5)
    assert len(running.runner.events(job.id)) == 3
    with open(folder / "output.jsonl", "a") as handle:
        handle.write('"text": "late\\rline"}\n')
    assert (folder / "output.jsonl").stat().st_size > size
    end = time.monotonic() + 5
    while len(running.runner.events(job.id)) < 4 and time.monotonic() < end:
        time.sleep(0.02)
    assert running.runner.events(job.id)[3].text == "late\rline"
    running.runner.stop(job.id)


def test_requests_from_many_threads(running):
    made = []

    def submit():
        made.append(running.submit("fake:nothing"))

    threads = []
    for _ in range(4):
        threads.append(threading.Thread(target=submit))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(made) == 4
    for job in made:
        assert running.wait(job.id).state == "succeeded"
    assert len(running.agent.launches()) == 4


def test_each_attempt_has_an_empty_mark_before_its_command_is_made(world, monkeypatch):
    launch = world.agent.launch
    found = []

    def looking(request):
        found.append((request.mark, list(request.mark.iterdir())))
        return launch(request)

    monkeypatch.setattr(world.agent, "launch", looking)
    world.runner.start()
    job = world.submit("fake:edit")
    assert world.wait(job.id).state == "succeeded"
    world.runner.resume(job.id, "again")
    assert world.wait(job.id).state == "succeeded"
    marks = []
    for number in [1, 2]:
        # Where the supervisor looks for it.
        marks.append((world.folder(job.id, number) / processes.SANDBOX_MARK, []))
    assert found == marks


def test_a_model_reaches_the_agent_and_stays_for_the_next_attempt(running):
    job = running.wait(running.submit("fake:edit", model="opus[1m]").id)
    assert job.model == "opus[1m]" and running.agent.requests[-1].model == "opus[1m]"
    assert "fake (opus[1m])" in running.runner.events(job.id)[0].text
    running.runner.resume(job.id, "more")
    running.agent.wait_for_launches(2)
    running.wait(job.id)
    assert running.agent.requests[-1].model == "opus[1m]"
    assert running.wait(running.submit("fake:edit").id).model is None
    assert running.agent.requests[-1].model is None


def test_a_model_does_not_go_to_another_agent(running):
    other = FakeAgent(running.agent.control)
    other.name = "other"
    agents_base.register(other)
    job = running.wait(running.submit("fake:edit", model="opus").id)
    queued = running.runner.resume(job.id, "more", "other")
    assert queued.model is None and "model opus" in queued.note
    running.agent.wait_for_launches(2)
    running.wait(job.id)
    assert other.requests[-1].model is None


@pytest.mark.parametrize("model", ["", "--yolo", "-m", "a b", 'x"y', "a\nb", "x" * 101])
def test_what_cannot_be_a_model_is_refused_before_there_is_a_job(running, model):
    with pytest.raises(ValueError, match="not the name of a model"):
        running.submit("fake:edit", model=model)
    assert running.jobs.jobs() == []
