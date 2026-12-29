"""Job commands, layout, status, the daemon's /status and the job store, together.

Nothing here is faked but the socket, and the job routes, which are not part of this group:
a small client answers in their shape from the real job store.
"""

import json
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from retep import cli, client, daemon, jobcommands, paths
from retep.config import Config
from retep.jobstore import PATH_FIELDS
from retep.livestate import news
from retep.models import Checkout, FoundProject, JobRequest, Report

HOSTILE = "[red]Fix\x1b[2J it"


class StoreClient:
    def __init__(self, store, jobs):
        self.jobs = jobs
        config = Config(roots=[], exclude=[])
        self.app = TestClient(daemon.create_app(store, config, jobs=jobs))
        self.posted = []

    def get(self, path):
        if path == "/status":
            return self.app.get(path).json()
        if path == "/jobs":
            listed = []
            for job in self.jobs.jobs():
                listed.append(self.as_answer(job))
            return {"jobs": listed}
        words = path.split("/")
        job = self.jobs.job(words[2])
        if len(words) == 4:
            event = {"number": 1, "attempt": 1, "at": 1.0, "kind": "message", "data": {}}
            return {"events": [{**event, "text": HOSTILE}], "state": job.state}
        attempts = []
        for attempt in self.jobs.attempts(job.id):
            attempts.append(asdict(attempt))
        folder = str(paths.job_folder(job.id))
        return {"job": self.as_answer(job), "attempts": attempts, "folder": folder}

    def post(self, path, body=None, timeout=120):
        self.posted.append(path)
        job_id = path.split("/")[2]
        self.jobs.move(job_id, ["needs_approval"], "queued")
        return {"job": self.as_answer(self.jobs.job(job_id))}

    def as_answer(self, job):
        values = asdict(job)
        for name in PATH_FIELDS:
            if values[name] is not None:
                values[name] = str(values[name])
        return json.loads(json.dumps(values))


@pytest.fixture
def daemon_client(store, jobs, monkeypatch):
    stand_in = StoreClient(store, jobs)
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    monkeypatch.setenv("COLUMNS", "200")
    return stand_in


@pytest.fixture
def project(store, tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    checkout = Checkout(path=folder, is_main=True, last_active=1.0)
    store.sync_projects([FoundProject("key", "git", folder, None, [checkout])])
    return store.projects()[0]


def submit(jobs, project, prompt, now):
    return jobs.submit(JobRequest(project=project.name, prompt=prompt), project, "codex", now)[0]


def start(jobs, job):
    jobs.add_attempt(job.id, "codex", "edit", job.prompt, 10.0)


def waiting_job(jobs, project):
    job = submit(jobs, project, HOSTILE, 1.0)
    start(jobs, job)
    report = Report("needs_approval", "Half done", "edit+network", "A package is missing")
    fields = {
        "report": report,
        "worktree": paths.home() / "worktrees" / job.id,
        "branch": "retep/" + job.id,
        "base_commit": "abc1234def",
        "changed_files": ["src/a.py"],
    }
    assert jobs.move(job.id, ["running"], "needs_approval", **fields)
    return job


def shell(*words, typed=None):
    result = CliRunner().invoke(cli.app, list(words), input=typed)
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    return result.output


def test_status_shows_jobs_from_the_job_store(daemon_client, jobs, project):
    queued = submit(jobs, project, "Wait here", 3.0)
    running = submit(jobs, project, "Work here", 2.0)
    start(jobs, running)
    asks = waiting_job(jobs, project)

    output = shell("status")

    places = []
    for text in ["NEEDS YOU", asks.id, "RUNNING", running.id, queued.id]:
        places.append(output.index(text))
    assert places == sorted(places)
    assert "wants network access: A package is missing" in output
    answer = json.loads(shell("status", "--json"))
    assert answer["job_attempts"] == {running.id: {"agent": "codex", "started_at": 10.0}}
    listed = []
    for job in answer["jobs"]:
        listed.append(job["id"])
    assert listed == [asks.id, running.id, queued.id]


def test_daemon_status_without_a_job_store_has_no_jobs(store):
    answer = TestClient(daemon.create_app(store, Config(roots=[], exclude=[]))).get("/status")
    assert answer.json()["jobs"] == []


def test_a_waiting_job_is_listed_shown_and_approved(daemon_client, jobs, project):
    job = waiting_job(jobs, project)

    assert job.id in shell("jobs") and "needs you" in shell("jobs")
    one = shell("jobs", job.id[:3])
    for text in ["Half done", "src/a.py", "retep/" + job.id, "retep approve " + job.id]:
        assert text in one
    assert "[red]Fix[2J it" in one
    assert "[red]Fix[2J it" in shell("logs", job.id)
    followed = shell("logs", job.id, "--follow")
    assert "[red]Fix[2J it" in followed and f"Job {job.id}: needs you" in followed

    answer = shell("approve", job.id[:3], typed="approve\n")

    assert daemon_client.posted == [f"/jobs/{job.id}/approve"]
    assert f"Job {job.id}: queued" in answer
    assert "· queued" in shell("jobs", job.id)


def test_raw_logs_come_from_the_folder_of_each_attempt(daemon_client, jobs, project):
    job = waiting_job(jobs, project)
    (paths.attempt_folder(job.id, 1) / "output.jsonl").write_text('{"type":"x"}\n')
    assert shell("logs", job.id, "--raw") == '{"type":"x"}\n'


def test_the_line_for_an_ended_job_says_what_was_done():
    ended = {"id": "7f3a01", "project_name": "app", "prompt": "Make the export work\nPlease.", "state": "succeeded",
             "created_at": 1.0, "finished_at": 2.0, "report": {"did": "Fixed the export"}}
    before = [{**ended, "state": "running", "finished_at": None, "report": None}]

    assert news(before, [ended]) == ["Job 7f3a01 done · app · Fixed the export   /review 7f3a01"]

    # A job from before reports said it, one without a report, and words that show as nothing.
    for report in [{}, None, {"did": ""}, {"did": " \x1b "}]:
        line = news(before, [{**ended, "report": report}])
        assert line == ["Job 7f3a01 done · app · Make the export work   /review 7f3a01"]

    long = news(before, [{**ended, "report": {"did": "Fixed\x1b[2J " + "x" * 500}}])[0]
    assert "\x1b" not in long and len(long) < 110 and long.endswith("…   /review 7f3a01")


@pytest.mark.parametrize("state, command", [("failed", "jobs"), ("needs_approval", "approve"), ("interrupted", "resume")])
def test_the_line_for_a_job_in_trouble_gives_the_task_and_not_what_was_done(state, command):
    ended = {"id": "7f3a01", "project_name": "app", "prompt": "Make the export work", "state": state,
             "created_at": 1.0, "finished_at": 2.0, "report": {"did": "Fixed the export"}}
    before = [{**ended, "state": "running", "finished_at": None, "report": None}]

    line = news(before, [ended])[0]

    assert "Fixed the export" not in line
    assert line.endswith(f" · app · Make the export work   /{command} 7f3a01")
