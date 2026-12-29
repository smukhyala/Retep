"""Jobs that stop because a plan is used up, and go on after its reset if asked to."""

import io
import json
import os
import time
from datetime import datetime

import pytest
from fake_agent import FakeAgent
from fastapi import FastAPI
from fastapi.testclient import TestClient
from job_world import World
from rich.console import Console

from retep import client, jobcommands, jobrender, jobroutes, paths, planlimit, usage, waiting
from retep.agents import base as agents_base
from retep.agents.base import Launch
from retep.agents.claude import ClaudeAgent
from retep.agents.codex import CodexAgent
from retep.config import Config
from retep.jobinput import JobError
from retep.notifier import Notifier

HOUR = 3600


class LimitedAgent(FakeAgent):
    """The fake agent with a plan. While that is empty, a run opens its session and gives up."""

    name = "limited"

    def __init__(self, control):
        super().__init__(control)
        self.empty = True
        self.resets_at = time.time() + HOUR

    def launch(self, request):
        if not self.empty:
            return super().launch(request)
        self.requests.append(request)
        session = json.dumps({"type": "session", "id": "session-1"})
        return Launch(["/bin/sh", "-c", f"echo '{session}'; exit 1"], {})

    def used_up(self, output):
        if self.empty:
            return planlimit.UsedUp(self.resets_at)
        return None


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    agent = LimitedAgent(fake_agent.control)
    agents_base.register(agent)
    made = World(tmp_path, store, jobs, agent)
    made.runner.start()
    yield made
    made.runner.close()


@pytest.fixture
def stopped(world):
    """A job that stopped because the plan is used up."""
    return world.wait(world.submit("fake:edit", agent="limited").id)


def pass_reset(world, job_id):
    """Let the time that a job waits for go by."""
    file = paths.job_folder(job_id) / "plan.json"
    known = json.loads(file.read_text())
    known["continue_at"] = time.time() - 1
    file.write_text(json.dumps(known))
    world.agent.empty = False
    world.runner._wake.set()


def shown(renderable):
    output = io.StringIO()
    Console(file=output, width=100, color_system=None).print(renderable)
    return output.getvalue()


def as_sent(world, job_id):
    return jobroutes._job(world.jobs, world.jobs.job(job_id), Config(roots=[], exclude=[]))


def test_a_used_up_plan_is_said_and_nothing_goes_on_by_itself(world, stopped):
    assert stopped.state == "failed"
    assert stopped.error == f"The Limited plan is used up. It resets {usage._moment(world.agent.resets_at)}."
    assert world.runner.events(stopped.id)[-1].text == stopped.error
    text = shown(jobrender.render_job(as_sent(world, stopped.id), time.time()))
    assert "plan used up" in text
    assert f"retep resume {stopped.id} --after-reset" in text
    assert "plan used up" in shown(jobrender.render_jobs([as_sent(world, stopped.id)], time.time()))
    # Even after the reset, because nobody asked.
    world.agent.resets_at = time.time() - 1
    waiting.settle(stopped.id, "limited", planlimit.UsedUp(time.time() - 1))
    world.agent.empty = False
    world.restart()
    time.sleep(0.5)
    assert len(world.jobs.attempts(stopped.id)) == 1
    assert as_sent(world, stopped.id)["used_up"] is None


def test_a_job_goes_on_once_after_the_reset_also_after_a_restart(world, stopped):
    queued = world.runner.resume(stopped.id, "Mind the tests", None, after_reset=True)
    assert queued.state == "queued"
    sent = as_sent(world, stopped.id)
    assert sent["waits_until"] == pytest.approx(world.agent.resets_at + waiting.MARGIN)
    text = shown(jobrender.render_job(sent, time.time()))
    assert "waits until" in text and f"retep stop {stopped.id}" in text
    world.restart()
    time.sleep(0.5)
    assert world.jobs.job(stopped.id).state == "queued"
    # Others are not held up by it.
    world.agent.empty = False
    assert world.wait(world.submit("fake:nothing", agent="limited").id).state == "succeeded"
    pass_reset(world, stopped.id)
    assert world.wait(stopped.id).state == "succeeded"
    world.restart()
    time.sleep(0.5)
    attempts = world.jobs.attempts(stopped.id)
    assert len(attempts) == 2 and "Mind the tests" in attempts[1].prompt
    assert attempts[1].session_id == "session-1"
    assert not (paths.job_folder(stopped.id) / "plan.json").exists()


def test_a_waiting_job_does_not_keep_the_runner_busy(world, stopped):
    world.runner.resume(stopped.id, None, None, after_reset=True)
    assert world.runner._look() is False


def test_a_waiting_job_can_be_stopped(world, stopped):
    world.runner.resume(stopped.id, None, None, after_reset=True)
    assert world.runner.stop(stopped.id).state == "cancelled"
    pass_reset(world, stopped.id)
    time.sleep(0.5)
    assert world.jobs.job(stopped.id).state == "cancelled"
    assert len(world.jobs.attempts(stopped.id)) == 1


def test_a_waiting_job_can_start_at_once_and_keeps_its_message(world, stopped):
    world.runner.resume(stopped.id, "Mind the tests", None, after_reset=True)
    world.agent.empty = False
    world.runner.resume(stopped.id, None)
    assert world.wait(stopped.id).state == "succeeded"
    assert "Mind the tests" in world.jobs.attempts(stopped.id)[1].prompt


def test_what_was_asked_last_is_kept_when_the_plan_is_used_up(world):
    world.agent.empty = False
    job = world.wait(world.submit("fake:edit", agent="limited").id)
    world.agent.empty = True
    world.runner.resume(job.id, "Use a loop instead")
    assert world.wait(job.id).state == "failed"
    # Also when the plan is used up a second time, and after a restart.
    world.runner.resume(job.id, "Mind the tests")
    assert world.wait(job.id).state == "failed"
    world.restart()
    world.runner.resume(job.id, None, "fake")
    assert world.wait(job.id).state == "succeeded"
    prompt = world.jobs.attempts(job.id)[3].prompt
    assert "Use a loop instead\n\nMind the tests" in prompt
    # An attempt that worked has answered it.
    world.runner.resume(job.id, "Shorter names")
    assert world.wait(job.id).state == "succeeded"
    assert "Use a loop" not in world.jobs.attempts(job.id)[4].prompt


def test_what_was_asked_last_is_kept_until_after_the_reset(world, stopped):
    world.runner.resume(stopped.id, "Use a loop instead")
    assert world.wait(stopped.id).state == "failed"
    world.runner.resume(stopped.id, None, None, after_reset=True)
    pass_reset(world, stopped.id)
    assert world.wait(stopped.id).state == "succeeded"
    assert "Use a loop instead" in world.jobs.attempts(stopped.id)[2].prompt


def test_it_is_said_that_an_approval_does_not_last_until_after_the_reset(world):
    world.agent.empty = False
    job = world.wait(world.submit("fake:network", agent="limited").id)
    world.agent.empty = True
    world.runner.approve(job.id)
    assert world.wait(job.id).state == "failed"
    note = world.runner.resume(job.id, None, None, after_reset=True).note
    assert "You had approved edit+network for the last run only" in note
    pass_reset(world, job.id)
    assert world.wait(job.id).state == "succeeded"
    assert world.jobs.attempts(job.id)[2].profile == "edit"


def test_a_plan_that_is_empty_again_stops_the_job_again(world, stopped):
    world.runner.resume(stopped.id, None, None, after_reset=True)
    pass_reset(world, stopped.id)
    world.agent.empty = True
    world.agent.resets_at = time.time() + 5 * HOUR
    again = world.wait(stopped.id)
    assert again.state == "failed" and "used up" in again.error
    time.sleep(0.5)
    assert len(world.jobs.attempts(stopped.id)) == 2
    assert as_sent(world, stopped.id)["used_up"]["resets_at"] == world.agent.resets_at


def test_only_a_used_up_plan_can_be_waited_for(world, stopped):
    world.agent.empty = False
    done = world.wait(world.submit("fake:crash", agent="limited").id)
    with pytest.raises(JobError, match="did not stop because a plan is used up"):
        world.runner.resume(done.id, None, None, after_reset=True)
    with pytest.raises(JobError, match="leave it out"):
        world.runner.resume(stopped.id, None, "fake", after_reset=True)


class Reader(usage.PlanReader):
    agent = "limited"

    def __init__(self, *windows):
        self.windows = list(windows)

    def read(self):
        if not self.windows:
            raise usage.UsageProblem("It did not answer.")
        return usage.Plan("limited", windows=self.windows)


def test_an_unknown_reset_is_asked_for(world, monkeypatch):
    world.agent.resets_at = None
    job = world.wait(world.submit("fake:edit", agent="limited").id)
    assert job.error == "The Limited plan is used up."
    monkeypatch.setattr(usage, "READERS", [Reader()])
    with pytest.raises(JobError, match="cannot tell when .*It did not answer"):
        world.runner.resume(job.id, None, None, after_reset=True)
    monkeypatch.setattr(usage, "READERS", [Reader(usage.Window("Week", 60, 5.0, None))])
    with pytest.raises(JobError, match="something left again"):
        world.runner.resume(job.id, None, None, after_reset=True)
    assert world.jobs.job(job.id).state == "failed"
    week = time.time() + 30 * HOUR
    windows = [usage.Window("5 hours", 100, week - HOUR, None), usage.Window("Week", 100, week, None)]
    monkeypatch.setattr(usage, "READERS", [Reader(*windows)])
    world.runner.resume(job.id, None, None, after_reset=True)
    assert as_sent(world, job.id)["waits_until"] == pytest.approx(week + waiting.MARGIN)


def test_a_damaged_file_does_not_stop_the_other_jobs(world, stopped):
    world.runner.resume(stopped.id, None, None, after_reset=True)
    (paths.job_folder(stopped.id) / "plan.json").write_text("[")
    assert waiting.waits_until(stopped.id) is None


def test_the_route_and_the_notification(world, stopped, store, jobs):
    app = FastAPI()
    jobroutes.add_routes(app, world.runner, jobs, store, Config(roots=[], exclude=[]))
    answer = TestClient(app).post(f"/jobs/{stopped.id}/resume", json={"after_reset": True})
    assert answer.json()["job"]["waits_until"] > time.time()

    said = []
    notifier = Notifier(jobs, Config(roots=[], exclude=[]), show=lambda *words: said.append(words))
    notifier._tell_job(stopped)
    assert "plan is used up" in said[0][1] and "--after-reset" in said[0][1]


def test_the_command_says_when_it_goes_on(monkeypatch, capsys):
    posted = []

    class Daemon:
        def post(self, path, body):
            posted.append((path, body))
            job = {"id": "7f3a01", "agent": "codex", "state": "queued", "waits_until": time.time() + 200 * HOUR}
            return {"job": job}

    monkeypatch.setattr(client, "Client", Daemon)
    assert jobcommands.run_resume(["7f3a01", "--after-reset"], False) == 0
    assert posted == [("/jobs/7f3a01/resume", {"message": None, "agent": None, "after_reset": True})]
    said = capsys.readouterr().out
    assert "waits for the Codex plan" in said and "retep stop 7f3a01" in said


# What the agents say

NOW = datetime(2027, 1, 4, 13, 30, 40).timestamp()


def at(*parts):
    return datetime(*parts).timestamp()


@pytest.mark.parametrize(
    "words, resets_at",
    [
        ("You've hit your usage limit.", None),
        ("You've hit your usage limit. Upgrade to Pro or try again at 3:05 PM.", at(2027, 1, 4, 15, 5)),
        ("You've hit your usage limit. Try again at 1:30 PM.", at(2027, 1, 4, 13, 30)),
        ("You've hit your usage limit. Try again at 1:05 AM.", at(2027, 1, 5, 1, 5)),
        ("You've hit your usage limit. Try again at Jan 9th, 2027 3:05 PM.", at(2027, 1, 9, 15, 5)),
        ("You've hit your usage limit. Try again in 1 day 2 hours 5 minutes.", NOW + 86400 + 2 * HOUR + 300),
        ("You've hit your usage limit. Try again at Jan 9th, 2031 3:05 PM.", None),
    ],
)
def test_codex_says_when_its_plan_resets(tmp_path, words, resets_at):
    output = tmp_path / "output.jsonl"
    output.write_text(json.dumps({"type": "turn.failed", "error": {"message": words}}) + "\n")
    os.utime(output, (NOW, NOW))
    assert CodexAgent().used_up(output) == planlimit.UsedUp(resets_at)


def claude_output(folder, words, *events):
    lines = []
    for info in events:
        lines.append(json.dumps({"type": "rate_limit_event", "rate_limit_info": info}))
    lines.append(json.dumps({"type": "result", "is_error": True, "result": words}))
    output = folder / "output.jsonl"
    output.write_text("\n".join(lines) + "\n")
    os.utime(output, (NOW, NOW))
    return output


def test_claude_says_when_its_plan_resets(tmp_path):
    words = "You've hit your session limit · resets 11pm (UTC)"
    reset = ClaudeAgent().used_up(claude_output(tmp_path, words)).resets_at
    assert reset % 86400 == 23 * HOUR and NOW < reset < NOW + 86400
    refused = {"status": "rejected", "resetsAt": int(NOW) + 500}
    output = claude_output(tmp_path, words, {"status": "allowed", "resetsAt": 1}, refused)
    assert ClaudeAgent().used_up(output) == planlimit.UsedUp(int(NOW) + 500)
    assert ClaudeAgent().used_up(claude_output(tmp_path, "You've hit your limit")) == planlimit.UsedUp(None)


@pytest.mark.parametrize(
    "words",
    ["Not logged in", "You've hit your monthly spend limit", "You're out of usage credits.", "You've hit your fast limit"],
)
def test_other_trouble_is_no_used_up_plan(tmp_path, words):
    assert ClaudeAgent().used_up(claude_output(tmp_path, words)) is None


def test_a_waiting_job_never_starts_without_what_was_said_last(world, monkeypatch):
    """Retep ends before the message is stored, and the job still waits."""
    job = world.wait(world.submit("fix it", agent="limited").id)
    world.runner.resume(job.id, None, None, after_reset=True)
    until = waiting.waits_until(job.id)

    def end(*args, **changes):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(world.jobs, "move", end)
        with pytest.raises(KeyboardInterrupt):
            world.runner.resume(job.id, "Do it differently")
    assert until is not None and waiting.waits_until(job.id) == until
    world.agent.empty = False
    world.runner.resume(job.id, "Do it differently")
    assert world.wait(job.id).state == "succeeded"
