"""The inbox with a real JobStore, a channel in memory and a stand-in for the runner."""

import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from job_world import World
from memory_channel import MemoryChannel

from retep import inbox as inboxes
from retep import inboxfile
from retep.channel.base import ChannelError
from retep.channel.folder import FolderChannel
from retep.config import Config
from retep.inbox import Inbox
from retep.inboxfile import Submit
from retep.models import Checkout, FoundProject, JobRequest, Report

FOLDER = Path("/phone")
SECRET = "sk-" + "a1B2" * 8


class StandInRunner:
    """Queues jobs as Runner does, and never runs them."""

    def __init__(self, store, jobs):
        self.store = store
        self.jobs = jobs
        self.stopped = []
        self.submits = 0
        self.trouble: Exception | None = None  # raised by the next calls

    def submit(self, request):
        self.submits += 1
        if self.trouble is not None:
            raise self.trouble
        for project in self.store.projects():
            if project.name == request.project:
                if not self.jobs.permission(project.id)[0]:
                    raise ValueError(f"Agents may not run in {project.name} yet.")
                return self.jobs.submit(request, project, request.agent or "fake", time.time())
        raise ValueError(f"There is no project named {request.project}.")

    def stop(self, job_id):
        if self.trouble is not None:
            raise self.trouble
        self.stopped.append(job_id)
        self.jobs.move(job_id, ["queued", "running", "interrupted"], "cancelled")
        return self.jobs.job(job_id)


class Phone:
    """An inbox on a machine with the allowed project "app" and the closed one "private"."""

    def __init__(self, folder: Path, store, jobs, agent):
        agent.confined = True
        self.store = store
        self.jobs = jobs
        self.agent = agent
        self.channel = MemoryChannel()
        self.runner = StandInRunner(store, jobs)
        self.config = Config(roots=[], exclude=[], default_agent="fake", inbox=FOLDER)
        found = []
        for name in ["app", "private"]:
            path = folder / name
            path.mkdir()
            checkouts = [Checkout(path=path, is_main=True, last_active=time.time())]
            found.append(FoundProject(str(path), "git", path, None, checkouts))
        store.sync_projects(found)
        self.ids = {}
        for project in store.projects():
            self.ids[project.name] = project.id
        jobs.allow(self.ids["app"], None)
        self.opened = []
        self.inboxes = []
        self.inbox = self.make()

    def make(self) -> Inbox:
        inbox = Inbox(self.runner, self.jobs, self.store, self.config, self.open)
        self.inboxes.append(inbox)
        return inbox

    def open(self, folder: Path):
        self.opened.append(folder)
        return self.channel

    def restart(self) -> None:
        self.inbox.close()
        self.inbox = self.make()
        self.inbox.start()

    def all_jobs(self) -> list:
        return self.jobs.jobs_from("icloud")

    def look(self) -> None:
        """Wait until a look that began after this call has ended."""
        channel = self.channel
        marks = []
        original = channel.messages

        def messages():
            marks.append(None)
            return original()

        channel.messages = messages
        self.inbox.wake()
        # The second call begins only after the first look has ended.
        until(lambda: len(marks) >= 2)
        channel.messages = original


@pytest.fixture
def phone(tmp_path, store, jobs, fake_agent, monkeypatch):
    monkeypatch.setattr(inboxes, "LOOK_SECONDS", 0.02)
    monkeypatch.setattr(inboxes, "RETRY_SECONDS", [0.02])
    made = Phone(tmp_path, store, jobs, fake_agent)
    yield made
    made.channel.release()
    for inbox in made.inboxes:
        inbox.close()


def until(condition, seconds: float = 5) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.005)


def submit_text(file_id: str = "submit-0001", **fields) -> str:
    data = {
        "version": 1,
        "id": file_id,
        "action": "submit",
        "project": "app",
        "prompt": "Fix the tests",
    }
    data.update(fields)
    return json.dumps(data)


def cancel_text(target: str, file_id: str = "cancel-0001") -> str:
    return json.dumps({"version": 1, "id": file_id, "action": "cancel", "job": target})


def unreadable_name(name: str) -> str:
    return f"unreadable-{hashlib.sha256(name.encode()).hexdigest()[:8]}.md"


def test_job_file_runs_once_and_is_removed(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    assert job.prompt == "Fix the tests"
    assert phone.runner.submits == 1
    assert phone.channel.files == {}
    assert "queued" in phone.channel.results[f"{job.id}.md"]


def test_same_file_back_does_nothing(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    published = list(phone.channel.published)
    phone.restart()
    phone.channel.put("a.json", submit_text())
    phone.look()
    assert len(phone.all_jobs()) == 1
    assert phone.channel.files == {}
    assert phone.channel.published == published


def test_file_back_does_nothing_though_its_job_would_be_refused_now(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    phone.jobs.disallow(phone.ids["app"])
    phone.agent.confined = False
    phone.channel.put("a.json", submit_text())
    phone.look()
    assert phone.channel.files == {}
    assert len(phone.channel.results) == 1


def test_renamed_copy_does_nothing(phone):
    phone.channel.put("a.json", submit_text())
    phone.channel.put("a 2.json", submit_text())
    phone.inbox.start()
    phone.look()
    assert len(phone.all_jobs()) == 1
    assert phone.channel.files == {}
    assert len(phone.channel.results) == 1


def test_same_id_other_content_is_reported_and_first_job_kept(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    phone.channel.put("b.json", submit_text(prompt="Something else"))
    phone.look()
    [job] = phone.all_jobs()
    assert job.prompt == "Fix the tests"
    assert job.state == "queued"
    assert phone.channel.files == {}
    assert job.id in phone.channel.results["refused-submit-0001.md"]


def test_cancel_before_job(phone):
    phone.channel.put("c.json", cancel_text("submit-0001"))
    phone.inbox.start()
    phone.look()
    assert phone.channel.files == {}
    phone.restart()
    phone.channel.put("a.json", submit_text())
    phone.look()
    assert phone.all_jobs() == []
    assert phone.channel.files == {}
    assert "cancelled" in phone.channel.results["refused-submit-0001.md"]


def test_cancel_that_arrives_together_with_its_job_comes_first(phone):
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", cancel_text("submit-0001"))
    phone.inbox.start()
    phone.look()
    assert phone.all_jobs() == []
    assert phone.channel.files == {}


def test_job_waits_while_its_cancel_fails(phone, monkeypatch):
    cancel = phone.jobs.cancel_submission
    failures = []

    def locked_once(*values):
        if not failures:
            failures.append(None)
            raise sqlite3.OperationalError("database is locked")
        return cancel(*values)

    monkeypatch.setattr(phone.jobs, "cancel_submission", locked_once)
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.channel.put("c.json", cancel_text("submit-0001"))
    session = inboxes._Session(FOLDER, phone.channel)
    phone.inbox._visit(session)
    assert set(phone.channel.files) == {"a.json", "c.json"}
    phone.inbox._visit(session)
    assert phone.channel.files == {}
    [job] = phone.all_jobs()
    assert phone.jobs.job_of("icloud:submit-0002").id == job.id


def test_further_jobs_stay_in_the_inbox_while_too_many_wait(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "MOST_WAITING", 2)
    for number in range(1, 4):
        phone.channel.put(f"{number}.json", submit_text(f"submit-000{number}"))
    phone.inbox.start()
    phone.look()
    assert len(phone.all_jobs()) == 2
    assert list(phone.channel.files) == ["3.json"]
    assert "2 phone jobs are queued or running." in phone.inbox.state()["error"]

    # A cancel still gets through, and makes room.
    phone.channel.put("c.json", cancel_text("submit-0001"))
    phone.look()
    phone.look()
    assert phone.channel.files == {}
    assert len(phone.all_jobs()) == 3
    assert phone.inbox.state()["error"] is None


def test_same_file_again_is_not_held_back_while_too_many_wait(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "MOST_WAITING", 1)
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    phone.channel.put("a 2.json", submit_text())
    phone.look()
    assert phone.channel.files == {}
    assert len(phone.all_jobs()) == 1


def test_the_agents_of_a_team_are_not_jobs_from_the_phone(phone, monkeypatch):
    """In a held team they stay queued, which would close the inbox until somebody lets it go on."""
    monkeypatch.setattr(inboxes, "MOST_WAITING", 1)
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [parent] = phone.all_jobs()
    parent = phone.jobs.update_job(parent.id, is_team=True)
    phone.jobs.add_child(parent, "worker", 1, "fake", "edit", "Do it", 1.0)
    phone.jobs.move(parent.id, ["queued"], "failed")
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.look()
    assert phone.channel.files == {}


@pytest.mark.parametrize("by", ["submission", "job"])
def test_cancel_running_job(phone, by):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    phone.jobs.move(job.id, ["queued"], "running")
    phone.look()
    target = "submit-0001" if by == "submission" else job.id
    phone.channel.put("c.json", cancel_text(target))
    phone.look()
    assert phone.runner.stopped == [job.id]
    assert phone.channel.files == {}
    assert "cancelled" in phone.channel.results[f"{job.id}.md"]


def test_cancel_that_comes_back_does_not_stop_a_resumed_job(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    phone.channel.put("c.json", cancel_text(job.id))
    phone.look()
    phone.jobs.move(job.id, ["cancelled"], "running")
    phone.channel.put("c.json", cancel_text(job.id))
    phone.look()
    assert phone.jobs.job(job.id).state == "running"
    assert phone.channel.files == {}
    assert list(phone.channel.results) == [f"{job.id}.md"]


def test_cancel_id_used_again_for_another_job_is_reported(phone):
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.inbox.start()
    phone.look()
    first, second = phone.all_jobs()
    phone.channel.put("c.json", cancel_text("submit-0001"))
    phone.look()
    assert "refused-cancel-0001.md" not in phone.channel.results
    phone.channel.put("d.json", cancel_text("submit-0002"))
    phone.look()
    assert phone.jobs.job(first.id).state == "cancelled"
    assert phone.jobs.job(second.id).state == "queued"
    assert phone.channel.files == {}
    text = phone.channel.results["refused-cancel-0001.md"]
    assert "already used to cancel submit-0001" in text


def test_cancel_with_the_id_of_a_job_is_reported(phone):
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.inbox.start()
    phone.look()
    first, second = phone.all_jobs()
    phone.channel.put("c.json", cancel_text("submit-0002", "submit-0001"))
    phone.look()
    assert phone.runner.stopped == []
    assert phone.jobs.job(second.id).state == "queued"
    assert phone.channel.files == {}
    assert first.id in phone.channel.results["refused-submit-0001.md"]


def test_cancel_that_fails_is_tried_again(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    phone.runner.trouble = ValueError("its end cannot be recorded yet")
    phone.channel.put("c.json", cancel_text(job.id))
    phone.look()
    assert "c.json" in phone.channel.files
    phone.runner.trouble = None
    phone.look()
    assert phone.jobs.job(job.id).state == "cancelled"
    assert phone.channel.files == {}


def test_cancel_cannot_reach_a_cli_job(phone):
    request = JobRequest(project="app", prompt="Mine", submission_id="icloud:from-the-cli")
    job, _ = phone.runner.submit(request)
    phone.channel.put("c.json", cancel_text(job.id, "cancel-0001"))
    phone.channel.put("d.json", cancel_text("from-the-cli", "cancel-0002"))
    phone.channel.put("e.json", cancel_text(job.id[:4], "cancel-0003"))
    phone.inbox.start()
    phone.look()
    assert phone.runner.stopped == []
    assert phone.jobs.job(job.id).state == "queued"
    assert phone.channel.files == {}
    for number in [1, 2, 3]:
        assert "There is no job" in phone.channel.results[f"refused-cancel-000{number}.md"]
    assert f"{job.id}.md" not in phone.channel.results


def test_half_synced_file_is_tried_again(phone):
    whole = submit_text()
    phone.channel.put("a.json", whole[:30])
    phone.channel.put("b.json", None, "It cannot be read.")
    phone.inbox.start()
    phone.look()
    assert set(phone.channel.files) == {"a.json", "b.json"}
    assert phone.channel.results == {}
    phone.channel.put("a.json", whole)
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.look()
    assert len(phone.all_jobs()) == 2
    assert phone.channel.files == {}
    assert phone.channel.aside == {}


def test_unreadable_file_is_set_aside_after_ten_minutes(phone, monkeypatch):
    assert inboxes.UNREADABLE_SECONDS == 600
    phone.channel.put("a.json", "{")
    phone.channel.put("b.json", submit_text())
    phone.inbox.start()
    phone.look()
    assert "a.json" in phone.channel.files
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0)
    phone.look()
    assert phone.channel.files == {}
    assert list(phone.channel.aside) == ["a.json"]
    assert "a.json" in phone.channel.results[unreadable_name("a.json")]
    assert len(phone.all_jobs()) == 1


def test_another_broken_file_of_the_same_name_is_reported_again(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0)
    phone.channel.put("a.json", "{")
    phone.inbox.start()
    phone.look()
    phone.channel.results.clear()
    phone.channel.put("a.json", "{")
    phone.look()
    assert phone.channel.results == {}
    phone.channel.put("a.json", "{bad")
    phone.look()
    assert list(phone.channel.results) == [unreadable_name("a.json")]


def test_a_file_does_not_inherit_the_age_of_one_it_replaced(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0.3)
    session = inboxes._Session(FOLDER, phone.channel)
    phone.channel.put("a.json", "{bad")
    phone.inbox._visit(session)
    time.sleep(0.35)
    phone.channel.put("a.json", submit_text()[:20])
    phone.inbox._visit(session)
    assert phone.channel.aside == {}
    # What is wrong with it may change from look to look. It is still the same file.
    phone.channel.put("b.json", None, "It cannot be read: one")
    phone.inbox._visit(session)
    time.sleep(0.35)
    phone.channel.put("b.json", None, "It cannot be read: two")
    phone.inbox._visit(session)
    assert set(phone.channel.aside) == {"a.json", "b.json"}


def test_link_and_huge_file_are_not_read(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0)
    phone.channel.put("a.json", None, "It is a link.")
    phone.channel.put("b.json", None, "It is larger than 64 KB.")
    phone.channel.put("c.json", submit_text())
    phone.inbox.start()
    phone.look()
    assert set(phone.channel.aside) == {"a.json", "b.json"}
    assert "It is a link." in phone.channel.results[unreadable_name("a.json")]
    assert "64 KB" in phone.channel.results[unreadable_name("b.json")]
    assert len(phone.all_jobs()) == 1


def test_parser_that_breaks_on_one_file_does_not_stop_the_next(phone, monkeypatch):
    parse = inboxfile.parse

    def fragile(text):
        if text == "deep":
            raise RecursionError("too deep")
        return parse(text)

    monkeypatch.setattr(inboxfile, "parse", fragile)
    phone.channel.put("a.json", "deep")
    phone.channel.put("b.json", submit_text())
    phone.inbox.start()
    phone.look()
    assert len(phone.all_jobs()) == 1


def test_network_profile_is_refused(phone, monkeypatch):
    phone.channel.put("a.json", submit_text(profile="edit+network"))
    phone.inbox.start()
    phone.look()
    assert "profile" in phone.channel.results["refused-submit-0001.md"]

    # The inbox does not rely on the parser for this.
    def lenient(text):
        request = JobRequest("app", "x", "edit+network", None, None, "icloud", "icloud:submit-0002")
        return Submit("submit-0002", request)

    monkeypatch.setattr(inboxfile, "parse", lenient)
    phone.channel.put("b.json", "anything")
    phone.look()
    assert "edit+network" in phone.channel.results["refused-submit-0002.md"]
    assert phone.all_jobs() == []
    assert phone.runner.submits == 0
    assert phone.channel.files == {}


def test_agent_that_is_not_confined_is_refused(phone):
    phone.agent.confined = False
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002", agent="nobody"))
    phone.inbox.start()
    phone.look()
    assert "outside its project" in phone.channel.results["refused-submit-0001.md"]
    assert "nobody" in phone.channel.results["refused-submit-0002.md"]
    assert phone.runner.submits == 0


def test_project_not_allowed_is_refused_with_result(phone):
    phone.channel.put("a.json", submit_text(project="private"))
    phone.channel.put("b.json", submit_text("submit-0002", project="nowhere"))
    phone.inbox.start()
    phone.look()
    assert "private" in phone.channel.results["refused-submit-0001.md"]
    assert "nowhere" in phone.channel.results["refused-submit-0002.md"]
    assert phone.channel.files == {}
    # Allowing the project later does not wake the old file.
    phone.jobs.allow(phone.ids["private"], None)
    phone.channel.put("a.json", submit_text(project="private"))
    phone.look()
    assert phone.all_jobs() == []
    assert phone.channel.files == {}


def test_file_with_an_id_but_wrong_content_is_refused_at_once(phone):
    phone.channel.put("a.json", submit_text(prompt=""))
    phone.inbox.start()
    phone.look()
    assert "prompt" in phone.channel.results["refused-submit-0001.md"]
    assert phone.channel.files == {}
    phone.channel.put("a.json", submit_text())
    phone.look()
    assert phone.all_jobs() == []


def test_other_errors_leave_the_file_for_the_next_look(phone, caplog):
    phone.runner.trouble = OSError("disk full")
    phone.channel.put("a.json", submit_text())
    with caplog.at_level(logging.ERROR, logger="retep.inbox"):
        phone.inbox.start()
        phone.look()
        phone.look()
    assert "a.json" in phone.channel.files
    assert phone.channel.results == {}
    assert len(caplog.records) == 1
    phone.runner.trouble = None
    phone.look()
    assert len(phone.all_jobs()) == 1
    assert phone.channel.files == {}


def test_job_that_fails_at_once_tells_its_own_story(phone, monkeypatch):
    submit = phone.runner.submit

    def failing(request):
        job, _ = submit(request)
        phone.jobs.move(job.id, ["queued"], "failed", error="No copy could be made.")
        raise ValueError("No copy could be made.")

    monkeypatch.setattr(phone.runner, "submit", failing)
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    assert list(phone.channel.results) == [f"{job.id}.md"]
    assert "No copy could be made." in phone.channel.results[f"{job.id}.md"]
    assert phone.channel.files == {}


class PowerLoss(BaseException):
    """Ends the inbox's thread at once, as if the Mac had lost its power there."""


# Each is a step that follows another one, for the file that is given.
CRASHES = [
    ("submit", "channel", "remove"),
    ("submit", "runner", "submit"),
    ("submit", "jobs", "note_published"),
    ("refused", "channel", "publish"),
    ("refused", "channel", "remove"),
    ("refused", "jobs", "refuse_submission"),
    ("refused", "jobs", "note_published"),
    ("cancel", "runner", "stop"),
    ("cancel", "jobs", "refuse_submission"),
    ("cancel", "channel", "remove"),
    ("unreadable", "channel", "set_aside"),
    ("unreadable", "channel", "publish"),
]


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("kind, owner, step", CRASHES)
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_crash_at_any_step_is_made_good(phone, monkeypatch, kind, owner, step, moment):
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0)
    if kind == "cancel":
        phone.channel.put("a.json", submit_text())
        phone.inbox.start()
        phone.look()
        phone.inbox.close()
        phone.inbox = phone.make()
    texts = {
        "submit": submit_text(),
        "refused": submit_text(project="private"),
        "cancel": cancel_text("submit-0001"),
        "unreadable": "{",
    }
    phone.channel.put("x.json", texts[kind])
    target = getattr(phone, owner)
    original = getattr(target, step)
    crashed = threading.Event()

    def crash(*values):
        if moment == "after":
            original(*values)
        crashed.set()
        raise PowerLoss

    setattr(target, step, crash)
    phone.inbox.start()
    assert crashed.wait(5)
    phone.inbox.close()
    setattr(target, step, original)

    phone.restart()
    phone.look()
    assert phone.channel.files == {}
    jobs = phone.all_jobs()
    if kind == "submit":
        assert [jobs[0].state, len(jobs)] == ["queued", 1]
        assert list(phone.channel.results) == [f"{jobs[0].id}.md"]
    elif kind == "refused":
        assert jobs == []
        assert list(phone.channel.results) == ["refused-submit-0001.md"]
    elif kind == "cancel":
        assert [jobs[0].state, len(jobs)] == ["cancelled", 1]
        assert "cancelled" in phone.channel.results[f"{jobs[0].id}.md"]
    else:
        assert list(phone.channel.aside) == ["x.json"]
        assert list(phone.channel.results) == [unreadable_name("x.json")]


def test_crash_before_remove_makes_no_second_job(phone):
    """The job is on record from an earlier life of Retep, and its file is still there."""
    request = inboxfile.parse(submit_text()).request
    job, _ = phone.runner.submit(request)
    phone.jobs.move(job.id, ["queued"], "succeeded")
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [only] = phone.all_jobs()
    assert only.id == job.id
    assert only.state == "succeeded"
    assert phone.channel.files == {}


def test_deleted_result_is_not_written_again(phone):
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002", project="private"))
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    phone.channel.results.clear()
    phone.look()
    phone.restart()
    phone.channel.put("b.json", submit_text("submit-0002", project="private"))
    phone.look()
    assert phone.channel.results == {}
    phone.jobs.move(job.id, ["queued"], "running")
    phone.look()
    assert list(phone.channel.results) == [f"{job.id}.md"]


def test_deleted_result_stays_deleted_in_another_time_zone(phone, monkeypatch):
    try:
        monkeypatch.setenv("TZ", "UTC")
        time.tzset()
        phone.channel.put("a.json", submit_text())
        phone.inbox.start()
        phone.look()
        assert len(phone.channel.results) == 1
        phone.inbox.close()
        phone.channel.results.clear()
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        phone.restart()
        phone.look()
        assert phone.channel.results == {}
    finally:
        monkeypatch.undo()
        time.tzset()


def test_result_changes_with_state(phone):
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    name = f"{job.id}.md"
    assert "queued" in phone.channel.results[name]
    phone.jobs.move(job.id, ["queued"], "running")
    phone.look()
    assert "running" in phone.channel.results[name]
    report = Report("done", "All tests pass.", None, None)
    phone.jobs.move(job.id, ["running"], "succeeded", report=report, finished_at=time.time())
    phone.look()
    assert "All tests pass." in phone.channel.results[name]
    assert phone.channel.published == [name, name, name]


def hang_next(monkeypatch, channel, method):
    """Make the next call of this method hang before it does anything.

    Returns the events that it hangs, that it may go on, and that it has returned.
    """
    original = getattr(channel, method)
    hanging = threading.Event()
    go_on = threading.Event()
    returned = threading.Event()

    def late(*values):
        if hanging.is_set():
            return original(*values)
        hanging.set()
        go_on.wait(10)
        original(*values)
        returned.set()

    monkeypatch.setattr(channel, method, late)
    return hanging, go_on, returned


def test_result_written_late_by_a_channel_left_behind_is_made_good(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "CLOSE_SECONDS", 0.05)
    phone.channel.put("a.json", submit_text())
    phone.inbox.start()
    phone.look()
    [job] = phone.all_jobs()
    name = f"{job.id}.md"
    hanging, go_on, returned = hang_next(monkeypatch, phone.channel, "publish")
    phone.jobs.move(job.id, ["queued"], "running")
    assert hanging.wait(5)
    phone.inbox.use(FOLDER)
    phone.jobs.move(job.id, ["running"], "succeeded")
    until(lambda: ": done" in phone.channel.results[name])
    go_on.set()
    assert returned.wait(5)
    until(lambda: ": done" in phone.channel.results[name])
    phone.look()
    assert ": done" in phone.channel.results[name]


def test_projects_written_late_by_a_channel_left_behind_are_made_good(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "CLOSE_SECONDS", 0.05)
    phone.inbox.start()
    phone.look()
    hanging, go_on, returned = hang_next(monkeypatch, phone.channel, "publish_projects")
    phone.jobs.allow(phone.ids["private"], None)
    assert hanging.wait(5)
    phone.inbox.use(FOLDER)
    phone.jobs.disallow(phone.ids["app"])
    until(lambda: phone.channel.projects == ["private"])
    go_on.set()
    assert returned.wait(5)
    until(lambda: phone.channel.projects == ["private"])


def test_only_phone_jobs_have_results(phone):
    phone.runner.submit(JobRequest(project="app", prompt="Mine"))
    phone.inbox.start()
    phone.look()
    assert phone.channel.results == {}


def test_result_hides_secrets(phone):
    phone.channel.put("a.json", submit_text(prompt=f"Use {SECRET}"))
    phone.channel.put("b.json", submit_text("submit-0002", project=SECRET))
    phone.inbox.start()
    phone.look()
    assert len(phone.channel.results) == 2
    for text in phone.channel.results.values():
        assert SECRET not in text
        assert "[redacted]" in text


def test_projects_list_follows_permissions(phone):
    phone.inbox.start()
    phone.look()
    assert phone.channel.projects == ["app"]
    phone.jobs.allow(phone.ids["private"], None)
    phone.look()
    assert phone.channel.projects == ["app", "private"]
    phone.jobs.disallow(phone.ids["app"])
    phone.look()
    assert phone.channel.projects == ["private"]


def test_unreachable_folder_does_not_stop_jobs(phone, caplog):
    phone.channel.error = "iCloud is away."
    phone.channel.put("a.json", submit_text())
    with caplog.at_level(logging.INFO, logger="retep.inbox"):
        phone.inbox.start()
        until(lambda: phone.inbox.state()["error"] is not None)
        time.sleep(0.1)
        assert phone.inbox.state() == {
            "on": True,
            "folder": str(FOLDER),
            "error": "iCloud is away.",
        }
        assert len(caplog.records) == 1
        phone.runner.submit(JobRequest(project="app", prompt="Mine"))
        phone.channel.error = None
        phone.look()
    assert phone.inbox.state()["error"] is None
    assert len(phone.all_jobs()) == 1
    assert phone.channel.projects == ["app"]


def test_retries_come_after_5_10_20_and_60_seconds(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "RETRY_SECONDS", [5.0, 10.0, 20.0, 60.0])
    session = inboxes._Session(FOLDER, phone.channel)
    phone.channel.error = "away"
    waits = []
    for _ in range(5):
        waits.append(phone.inbox._visit(session))
    assert waits == [5, 10, 20, 60, 60]
    phone.channel.error = None
    assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
    phone.channel.error = "away"
    assert phone.inbox._visit(session) == 5


def test_look_that_fails_inside_retep_is_shown(phone, monkeypatch):
    session = inboxes._Session(FOLDER, phone.channel)

    def broken(origin):
        raise OSError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(phone.jobs, "jobs_from", broken)
        assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
        assert "disk I/O error" in session.error
    assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
    assert session.error is None


def test_order_that_fails_inside_retep_is_shown(phone):
    session = inboxes._Session(FOLDER, phone.channel)
    phone.channel.put("a.json", submit_text())
    phone.runner.trouble = OSError("disk full")
    phone.inbox._visit(session)
    assert "disk full" in session.error
    phone.runner.trouble = None
    phone.inbox._visit(session)
    assert session.error is None


@pytest.mark.parametrize("method", ["remove", "set_aside"])
def test_locked_file_does_not_slow_down_the_others(phone, monkeypatch, method):
    monkeypatch.setattr(inboxes, "RETRY_SECONDS", [60.0])
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0)
    session = inboxes._Session(FOLDER, phone.channel)

    def locked(message):
        raise ChannelError("a.json is locked.")

    monkeypatch.setattr(phone.channel, method, locked)
    phone.channel.put("a.json", submit_text() if method == "remove" else "{")
    for _ in range(3):
        assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
        assert session.error == "a.json is locked."


def test_refusal_that_cannot_be_published_counts_as_unreachable(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "RETRY_SECONDS", [60.0])
    session = inboxes._Session(FOLDER, phone.channel)

    def full(name, text):
        raise ChannelError("iCloud is full.")

    monkeypatch.setattr(phone.channel, "publish", full)
    phone.channel.put("a.json", submit_text(project="private"))
    assert phone.inbox._visit(session) == 60
    assert "a.json" in phone.channel.files


def test_result_whose_name_is_taken_does_not_stop_the_others(phone, tmp_path, monkeypatch):
    monkeypatch.setattr(inboxes, "RETRY_SECONDS", [60.0])
    folder = tmp_path / "Retep"
    channel = FolderChannel(folder)
    channel.prepare()
    results = folder / "results"
    (folder / "projects.txt").mkdir()
    (results / "refused-submit-0003.md").mkdir()
    session = inboxes._Session(folder, channel)
    inbox = folder / "inbox"
    (inbox / "a.json").write_text(submit_text())
    assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
    [first] = phone.all_jobs()
    taken = results / f"{first.id}.md"
    assert "queued" in taken.read_text()
    taken.unlink()
    taken.mkdir()
    phone.jobs.move(first.id, ["queued"], "running")
    (inbox / "b.json").write_text(submit_text("submit-0002"))
    (inbox / "c.json").write_text(submit_text("submit-0003", project="private"))
    assert phone.inbox._visit(session) == inboxes.LOOK_SECONDS
    second = phone.all_jobs()[1]
    assert "queued" in (results / f"{second.id}.md").read_text()
    assert "refused-submit-0003.md" in session.error

    for path in [taken, results / "refused-submit-0003.md", folder / "projects.txt"]:
        path.rmdir()
    phone.inbox._visit(session)
    assert session.error is None
    assert "running" in taken.read_text()
    assert (results / "refused-submit-0003.md").exists()
    assert (folder / "projects.txt").read_text() == "app"


def test_folder_that_cannot_be_opened_is_tried_again(phone, monkeypatch):
    def broken(folder):
        raise OSError("no such volume")

    monkeypatch.setattr(phone.inbox, "_open_channel", broken)
    phone.inbox.start()
    until(lambda: phone.inbox.state()["error"] == "no such volume")
    monkeypatch.setattr(phone.inbox, "_open_channel", phone.open)
    phone.look()
    assert phone.inbox.state()["error"] is None
    assert phone.channel.prepared == 1


def test_file_that_cannot_be_removed_does_not_stop_the_others(phone, monkeypatch):
    remove = phone.channel.remove

    def stubborn(message):
        if message.name == "a.json":
            raise ChannelError("a.json is locked.")
        remove(message)

    monkeypatch.setattr(phone.channel, "remove", stubborn)
    phone.channel.put("a.json", submit_text())
    phone.channel.put("b.json", submit_text("submit-0002"))
    phone.inbox.start()
    phone.look()
    assert list(phone.channel.files) == ["a.json"]
    assert len(phone.all_jobs()) == 2
    assert len(phone.channel.results) == 2
    assert phone.inbox.state()["error"] == "a.json is locked."


def test_close_returns_while_reading_hangs(phone):
    phone.inbox.start()
    phone.look()
    phone.channel.hold()
    phone.channel.put("a.json", submit_text())
    assert phone.channel.held.wait(5)
    began = time.monotonic()
    phone.inbox.close()
    assert time.monotonic() - began < 5
    # Whatever the thread was doing, it does nothing more once its call returns.
    phone.channel.release()
    time.sleep(0.1)
    assert phone.all_jobs() == []
    assert "a.json" in phone.channel.files


def test_hanging_folder_is_shown_and_can_be_left(phone, monkeypatch):
    monkeypatch.setattr(inboxes, "SLOW_SECONDS", 0.05)
    monkeypatch.setattr(inboxes, "CLOSE_SECONDS", 0.05)
    hanging = phone.channel
    hanging.hold()
    phone.inbox.start()
    until(lambda: phone.inbox.state()["error"] is not None)
    assert phone.inbox.state()["error"] == "/phone does not answer."
    phone.channel = MemoryChannel()
    phone.channel.put("a.json", submit_text())
    phone.inbox.use(Path("/other"))
    phone.look()
    assert phone.inbox.state() == {"on": True, "folder": "/other", "error": None}
    assert len(phone.all_jobs()) == 1
    hanging.put("b.json", submit_text("submit-0002"))
    hanging.release()
    time.sleep(0.1)
    assert len(phone.all_jobs()) == 1


def test_off_without_a_folder(phone):
    phone.config.inbox = None
    phone.inbox.start()
    phone.inbox.wake()
    assert phone.inbox.state() == {"on": False, "folder": None, "error": None}
    assert phone.opened == []


def test_use_turns_on_and_off(phone):
    phone.config.inbox = None
    phone.inbox.start()
    phone.inbox.use(FOLDER)
    phone.channel.put("a.json", submit_text())
    phone.look()
    assert len(phone.all_jobs()) == 1
    phone.inbox.use(None)
    assert phone.inbox.state()["on"] is False
    phone.channel.put("b.json", submit_text("submit-0002"))
    time.sleep(0.1)
    assert "b.json" in phone.channel.files
    assert phone.config.inbox is None


def test_projects_are_written_again_when_a_folder_was_made_anew(phone):
    phone.inbox.start()
    phone.look()
    phone.inbox.use(None)
    phone.channel = MemoryChannel()
    phone.inbox.use(FOLDER)
    phone.look()
    assert phone.channel.projects == ["app"]


def test_use_keeps_what_it_had_when_the_folder_fails_or_hangs(phone, monkeypatch):
    phone.inbox.start()
    phone.look()
    first = phone.channel
    phone.channel = MemoryChannel()
    phone.channel.error = "It is a link."
    with pytest.raises(ChannelError, match="It is a link."):
        phone.inbox.use(Path("/other"))
    phone.channel = MemoryChannel()
    phone.channel.hold()
    monkeypatch.setattr(inboxes, "PREPARE_SECONDS", 0.05)
    with pytest.raises(ChannelError, match="did not answer"):
        phone.inbox.use(Path("/other"))
    phone.channel.release()
    phone.channel = first
    first.put("a.json", submit_text())
    phone.look()
    assert phone.inbox.state()["folder"] == str(FOLDER)
    assert len(phone.all_jobs()) == 1


def test_close_ends_a_use_that_waits(phone):
    phone.inbox.start()
    phone.look()
    phone.channel = MemoryChannel()
    phone.channel.hold()
    errors = []

    def use():
        try:
            phone.inbox.use(Path("/other"))
        except ChannelError as error:
            errors.append(str(error))

    thread = threading.Thread(target=use, daemon=True)
    thread.start()
    assert phone.channel.held.wait(5)
    phone.inbox.close()
    thread.join(5)
    assert errors == ["Retep is closing."]
    assert phone.inbox.state()["on"] is False


def test_with_the_real_runner(tmp_path, store, jobs, fake_agent, phone):
    """A phone job runs to its end, and another one is cancelled while it runs."""
    phone.inbox.close()
    (tmp_path / "real").mkdir()
    world = World(tmp_path / "real", store, jobs, fake_agent)
    # The name "app" belongs to the phone's own project.
    for project in store.projects():
        if project.path == world.repo:
            name = project.name
    phone.runner = world.runner
    phone.inbox = phone.make()
    world.runner.start()
    try:
        phone.channel.put("a.json", submit_text(project=name, prompt="fake:edit"))
        hang = submit_text("submit-0002", project=name, prompt="fake:hang")
        phone.channel.put("b.json", hang)
        phone.inbox.start()
        until(lambda: len(phone.all_jobs()) == 2, 10)
        first, second = phone.all_jobs()
        world.wait(first.id, "succeeded")
        world.wait(second.id, "running")
        phone.channel.put("c.json", cancel_text("submit-0002"))
        world.wait(second.id, "cancelled")
        phone.look()
        assert "fake.txt" in phone.channel.results[f"{first.id}.md"]
        assert "cancelled" in phone.channel.results[f"{second.id}.md"]
        assert phone.channel.files == {}
    finally:
        phone.inbox.close()
        world.runner.close()
