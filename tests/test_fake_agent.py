"""The fake agent does what its description says, because other tests rest on it."""

import subprocess
import time

import psutil
import pytest

from retep.agents.base import LaunchRequest
from retep.models import Report


@pytest.fixture
def start(fake_agent, tmp_path):
    """Start the fake agent in tmp_path. Its output goes to output.jsonl there."""
    started = []

    def run(prompt, profile="edit", session_id=None):
        request = LaunchRequest(
            tmp_path, tmp_path, None, profile, tmp_path / "schema.json", session_id, [], tmp_path
        )
        launch = fake_agent.launch(request)
        with (tmp_path / "output.jsonl").open("wb") as output:
            process = subprocess.Popen(
                launch.command,
                cwd=tmp_path,
                env=launch.environment,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.DEVNULL,
            )
        started.append(process)
        process.stdin.write(prompt.encode())
        process.stdin.close()
        return process

    yield run
    for process in started:
        if process.poll() is None:
            process.kill()
        process.wait(10)


@pytest.mark.parametrize(
    "word, code, outcome, profile, is_edited",
    [
        ("edit", 0, "done", None, True),
        ("nothing", 0, "done", None, False),
        ("block", 0, "blocked", None, False),
        ("network", 0, "needs_approval", "edit+network", False),
        ("person", 0, "needs_approval", None, False),
        ("crash", 3, None, None, True),
        ("no-report", 0, None, None, True),
    ],
)
def test_behaviors_that_end(fake_agent, start, tmp_path, word, code, outcome, profile, is_edited):
    process = start(f"Please do this. fake:{word}")
    assert process.wait(10) == code
    report = fake_agent.report(tmp_path / "output.jsonl")
    if outcome is None:
        assert report is None
    else:
        assert (report.outcome, report.requested_profile) == (outcome, profile)
    assert (tmp_path / "fake.txt").exists() is is_edited


def test_it_can_report_in_the_old_form(fake_agent, start, tmp_path):
    assert start("fake:old-report").wait(10) == 0
    report = fake_agent.report(tmp_path / "output.jsonl")
    assert report == Report("done", "Edited fake.txt.", None, None)
    assert (tmp_path / "fake.txt").exists()
    assert '"did"' not in (tmp_path / "output.jsonl").read_text()


def test_output_becomes_events(fake_agent, start, tmp_path):
    start("no word at all").wait(10)
    events = []
    sessions = []
    for line in (tmp_path / "output.jsonl").read_text().splitlines():
        events.extend(fake_agent.read_line(line))
        if fake_agent.session_id(line):
            sessions.append(fake_agent.session_id(line))
    result = []
    for event in events:
        result.append((event.kind, event.text, event.data))
    assert result == [
        ("message", "Working: edit", {}),
        ("command", "make test", {"exit_code": 0, "output": "ok"}),
        ("file", "fake.txt", {"change": "add"}),
        ("usage", "10 tokens in, 5 out", {"input_tokens": 10, "output_tokens": 5}),
    ]
    assert sessions == [fake_agent.launches()[0]["session"]]
    assert fake_agent.report(tmp_path / "output.jsonl") == Report(
        "done",
        "Edited fake.txt.",
        None,
        None,
        "Did the fake work",
        "I wrote one line in a file.",
        [{"what": "Wrote one line", "why": "A test needs a change."}],
    )
    assert fake_agent.read_line("not json") == []
    assert fake_agent.read_line("[1]") == []


def test_launches_are_counted_with_what_they_were_given(fake_agent, start, tmp_path):
    start("first fake:edit").wait(10)
    start("fake:hang, then fake:network", "edit+network", "session-7").wait(10)
    start("fake:edit", "read").wait(10)
    launches = fake_agent.launches()
    assert len(launches) == 3 and len(fake_agent.requests) == 3
    assert launches[0]["prompt"] == "first fake:edit"
    assert launches[0]["session"].startswith("session-")
    assert (launches[1]["session"], launches[1]["profile"]) == ("session-7", "edit+network")
    assert launches[1]["folder"] == str(tmp_path.resolve())
    # The network was already granted, and the read profile changes nothing.
    assert (tmp_path / "fake.txt").read_text() == "fake work\n" * 2


def test_waiting_agent_goes_on_when_released(fake_agent, start, tmp_path):
    process = start("fake:wait")
    launches = fake_agent.wait_for_launches(1)
    assert process.poll() is None and fake_agent.running() == [launches[0]["pid"]]
    fake_agent.release()
    assert process.wait(10) == 0
    assert (tmp_path / "fake.txt").exists()


def test_hanging_agent_ends_on_terminate_unless_told_to_ignore_it(fake_agent, start):
    polite = start("fake:hang")
    stubborn = start("fake:ignore-term")
    fake_agent.wait_for_launches(2)
    polite.terminate()
    stubborn.terminate()
    assert polite.wait(10) != 0
    time.sleep(0.2)
    assert stubborn.poll() is None


@pytest.mark.parametrize("word, is_left", [("grandchild", True), ("leave-child", False)])
def test_child_runs_on_until_everything_is_ended(fake_agent, start, word, is_left):
    process = start(f"fake:{word}")
    end = time.monotonic() + 10
    while not fake_agent.children() and time.monotonic() < end:
        time.sleep(0.02)
    child = fake_agent.children()[0]
    if is_left:
        assert process.poll() is None
        process.kill()
    process.wait(10)
    assert fake_agent.running() == [child]
    fake_agent.kill_all()
    assert fake_agent.running() == [] and not psutil.pid_exists(child)


def test_missing_agent_says_so(fake_agent):
    assert fake_agent.available() is None
    fake_agent.missing = "The fake agent is not installed."
    assert fake_agent.available() == "The fake agent is not installed."
