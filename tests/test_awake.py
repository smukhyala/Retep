"""Staying awake, with stand-ins for caffeinate and the power source.

The real caffeinate is never started here.
"""

import os
import time
from subprocess import TimeoutExpired

import pytest
from conftest import make_project

from retep import awake
from retep.awake import KeepAwake
from retep.config import Config
from retep.models import JobRequest


class Helper:
    """Stands in for the caffeinate process. A stubborn one ends only when killed."""

    def __init__(self, stubborn: bool = False):
        self.stubborn = stubborn
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.stubborn:
            self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            raise TimeoutExpired("caffeinate", timeout)
        return self.returncode


class Mac:
    """The power source and the helpers that were started."""

    def __init__(self):
        self.plugged = True
        self.failure = None
        self.stubborn = False
        self.helpers = []

    def on_power(self) -> bool:
        return self.plugged

    def start(self) -> Helper:
        if self.failure is not None:
            raise self.failure
        helper = Helper(self.stubborn)
        self.helpers.append(helper)
        return helper

    def alive(self) -> list:
        result = []
        for helper in self.helpers:
            if helper.poll() is None:
                result.append(helper)
        return result


@pytest.fixture
def mac():
    return Mac()


@pytest.fixture
def config():
    return Config(roots=[], exclude=[], keep_awake=True)


@pytest.fixture
def keeper(jobs, config, mac):
    made = KeepAwake(jobs, config, mac.on_power, mac.start)
    yield made
    made.close()


def run_a_job(jobs, tmp_path) -> str:
    """Record a job that is running now, and return its ID."""
    project = make_project(tmp_path / "app")
    job, _ = jobs.submit(JobRequest(project="app", prompt="Fix"), project, "fake", time.time())
    assert jobs.move(job.id, ["queued"], "running")
    return job.id


def test_off_holds_nothing(keeper, config, mac):
    config.keep_awake = False
    keeper.wake()
    assert mac.helpers == []
    assert keeper.state() == {"on": False, "holding": False, "error": None}


def test_on_power_holds(keeper, mac):
    keeper.wake()
    keeper.wake()
    assert len(mac.helpers) == 1
    assert keeper.state() == {"on": True, "holding": True, "error": None}


def test_on_battery_holds_only_while_a_job_runs(keeper, jobs, mac, tmp_path):
    mac.plugged = False
    keeper.wake()
    assert mac.helpers == []
    assert keeper.state() == {"on": True, "holding": False, "error": None}

    job_id = run_a_job(jobs, tmp_path)
    keeper.wake()
    assert len(mac.alive()) == 1
    assert keeper.state()["holding"]

    assert jobs.move(job_id, ["running"], "succeeded")
    keeper.wake()
    assert mac.alive() == []
    assert not keeper.state()["holding"]


def test_turning_off_ends_it(keeper, config, mac):
    keeper.wake()
    config.keep_awake = False
    keeper.wake()
    assert mac.alive() == []
    assert keeper.state() == {"on": False, "holding": False, "error": None}


def test_helper_that_died_is_replaced(keeper, mac):
    keeper.wake()
    mac.helpers[0].returncode = 1
    assert not keeper.state()["holding"]
    keeper.wake()
    assert len(mac.helpers) == 2
    state = keeper.state()
    assert state["holding"]
    assert "code 1" in state["error"]
    # The new one lasts.
    keeper.wake()
    assert keeper.state() == {"on": True, "holding": True, "error": None}


def test_unknown_power_source_does_not_matter_while_a_job_runs(jobs, config, mac, tmp_path):
    def unknown():
        raise RuntimeError("no answer")

    keeper = KeepAwake(jobs, config, unknown, mac.start)
    try:
        keeper.wake()
        assert "no answer" in keeper.state()["error"]
        run_a_job(jobs, tmp_path)
        keeper.wake()
        assert keeper.state() == {"on": True, "holding": True, "error": None}
    finally:
        keeper.close()


def test_close_goes_on_when_the_helper_cannot_be_ended(keeper, mac):
    keeper.start()
    keeper.wake()
    helper = mac.helpers[0]

    def broken():
        raise OSError("not allowed")

    helper.terminate = broken
    keeper.close()
    assert not keeper._thread.is_alive()
    del helper.terminate


def test_close_ends_it(keeper, mac):
    keeper.start()
    keeper.wake()
    keeper.close()
    keeper.wake()
    assert len(mac.helpers) == 1
    assert mac.alive() == []
    assert not keeper.state()["holding"]


def test_helper_that_ignores_the_request_is_killed(keeper, mac):
    mac.stubborn = True
    keeper.wake()
    keeper.close()
    assert mac.helpers[0].terminated
    assert mac.helpers[0].killed


def test_failure_to_start_is_reported_and_tried_again(keeper, mac):
    mac.failure = OSError("no such file")
    keeper.wake()
    state = keeper.state()
    assert not state["holding"]
    assert "no such file" in state["error"]

    mac.failure = None
    keeper.wake()
    assert keeper.state() == {"on": True, "holding": True, "error": None}


def test_looks_again_by_itself_after_an_error(keeper, mac, monkeypatch):
    monkeypatch.setattr(awake, "LOOK_SECONDS", 0.01)
    mac.failure = RuntimeError("broken")
    keeper.start()
    wait_for(lambda: keeper.state()["error"] is not None)
    mac.failure = None
    wait_for(lambda: keeper.state()["holding"])


def test_a_mac_without_a_battery_is_on_power(monkeypatch):
    monkeypatch.setattr(awake.psutil, "sensors_battery", lambda: None)
    assert awake.is_on_power()


@pytest.mark.parametrize("plugged", [True, False])
def test_a_battery_says_whether_it_is_plugged_in(monkeypatch, plugged):
    class Battery:
        power_plugged = plugged

    monkeypatch.setattr(awake.psutil, "sensors_battery", Battery)
    assert awake.is_on_power() is plugged


def test_caffeinate_ends_with_this_process(monkeypatch):
    commands = []
    monkeypatch.setattr(awake, "Popen", lambda command, **options: commands.append(command))
    awake.start_caffeinate()
    assert commands == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]


def wait_for(condition) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)
