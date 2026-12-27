import secrets

import pytest
from fastapi.testclient import TestClient

from retep import daemon, paths, setup_commands
from retep.config import Config
from retep.isolation import IsolationError
from retep.models import Attempt, Checkout, FoundProject, JobEvent, Report
from retep.runner import JobError


class FakeRunner:
    """Records what it is asked, and answers from the job store."""

    def __init__(self, store, jobs):
        self.store = store
        self.jobs = jobs
        self.calls = []
        self.error = None
        self.found_events = []
        self.during_events = None

    def submit(self, request):
        self._record("submit", request)
        project = self.store.projects()[0]
        return self.jobs.submit(request, project, request.agent or "fake", 5.0)

    def stop(self, job_id):
        self._record("stop", job_id)
        return self.jobs.job(job_id)

    def resume(self, job_id, message, agent=None, after_reset=False):
        self._record("resume", job_id, message, agent)
        return self.jobs.job(job_id)

    def approve(self, job_id):
        self._record("approve", job_id)
        return self.jobs.job(job_id)

    def refuse(self, job_id):
        self._record("refuse", job_id)
        return self.jobs.job(job_id)

    def events(self, job_id, after=0):
        self._record("events", job_id, after)
        if self.during_events is not None:
            self.during_events()
        found = []
        for event in self.found_events:
            if event.number > after:
                found.append(event)
        return found

    def _record(self, *call):
        self.calls.append(call)
        if self.error is not None:
            raise self.error


@pytest.fixture
def app_folder(store, tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    checkout = Checkout(path=folder, is_main=True, last_active=1.0)
    store.sync_projects([FoundProject("key", "git", folder, None, [checkout])])
    return folder


@pytest.fixture
def runner(store, jobs):
    return FakeRunner(store, jobs)


@pytest.fixture
def client(store, jobs, runner, monkeypatch):
    monkeypatch.setattr(setup_commands, "propose", lambda folder: "uv sync")
    config = Config(roots=[], exclude=[])
    return TestClient(daemon.create_app(store, config, runner, jobs))


def submit(client, **fields):
    body = {"project": "app", "prompt": "Fix the tests"}
    body.update(fields)
    answer = client.post("/jobs", json=body)
    assert answer.status_code == 200
    return answer.json()


def refused(answer):
    assert answer.status_code == 400
    detail = answer.json()["detail"]
    assert detail
    assert "\n" not in detail
    return detail


def test_setup_allow_and_disallow(client, jobs, store, app_folder):
    project = store.projects()[0]
    before = client.get("/projects/setup", params={"name": "app"}).json()
    assert before == {
        "name": "app",
        "path": str(project.path),
        "kind": "git",
        "allowed": False,
        "setup_command": None,
        "proposed": "uv sync",
    }
    answer = client.post("/projects/allow", json={"name": "app", "setup_command": "make deps"})
    assert answer.json() == {
        "name": "app",
        "path": str(project.path),
        "allowed": True,
        "setup_command": "make deps",
    }
    assert jobs.permission(project.id) == (True, "make deps")
    after = client.get("/projects/setup", params={"name": "app"}).json()
    assert after["allowed"] is True
    assert after["setup_command"] == "make deps"
    assert after["proposed"] == "uv sync"
    answer = client.post("/projects/disallow", json={"name": "app"})
    assert answer.json() == {
        "name": "app",
        "path": str(project.path),
        "allowed": False,
        "setup_command": None,
    }
    assert jobs.permission(project.id) == (False, None)


@pytest.mark.parametrize("command", [None, "", "  \n"])
def test_allow_without_a_setup_command(client, jobs, store, app_folder, command):
    answer = client.post("/projects/allow", json={"name": "app", "setup_command": command})
    assert answer.json()["setup_command"] is None
    assert jobs.permission(store.projects()[0].id) == (True, None)


def test_unknown_project_is_refused(client):
    answers = [
        client.get("/projects/setup", params={"name": "nope"}),
        client.post("/projects/allow", json={"name": "nope", "setup_command": None}),
        client.post("/projects/disallow", json={"name": "nope"}),
    ]
    for answer in answers:
        assert refused(answer) == "There is no project named nope."


def test_missing_project_cannot_be_allowed_but_can_be_disallowed(
    client, jobs, store, app_folder
):
    project = store.projects()[0]
    jobs.allow(project.id, None)
    app_folder.rmdir()
    store.sync_projects([])
    refused(client.get("/projects/setup", params={"name": "app"}))
    refused(client.post("/projects/allow", json={"name": "app", "setup_command": None}))
    assert client.post("/projects/disallow", json={"name": "app"}).status_code == 200
    assert jobs.permission(project.id) == (False, None)


def test_submit_passes_the_request_and_says_whether_it_is_new(client, runner, app_folder):
    fields = {
        "profile": "read",
        "agent": "other",
        "from_ref": "dev",
        "origin": "api",
        "submission_id": "s1",
    }
    first = submit(client, **fields)
    request = runner.calls[0][1]
    assert request.project == "app"
    assert request.prompt == "Fix the tests"
    for name, value in fields.items():
        assert getattr(request, name) == value
    assert first["created"] is True
    assert first["job"]["state"] == "queued"
    assert first["job"]["report"] is None
    second = submit(client, **fields)
    assert second["created"] is False
    assert second["job"]["id"] == first["job"]["id"]


def test_submit_defaults(client, runner, app_folder):
    submit(client)
    request = runner.calls[0][1]
    assert request.profile == "edit"
    assert request.agent is None
    assert request.from_ref is None
    assert request.origin == "cli"
    assert request.submission_id is None


@pytest.mark.parametrize(
    "error",
    [
        JobError("Agents are not allowed in app."),
        ValueError("first\nsecond"),
        OSError("No space left on device"),
        IsolationError("The branch is locked."),
        RuntimeError("Something unforeseen"),
    ],
)
def test_a_refusal_is_400_with_one_line(client, runner, jobs, app_folder, error):
    job_id = submit(client)["job"]["id"]
    runner.error = error
    body = {"project": "app", "prompt": "again"}
    answers = [client.post("/jobs", json=body)]
    answers.append(client.get(f"/jobs/{job_id}/events"))
    answers.append(client.post(f"/jobs/{job_id}/resume", json={"message": None}))
    for action in ["stop", "approve", "refuse"]:
        answers.append(client.post(f"/jobs/{job_id}/{action}"))
    for answer in answers:
        refused(answer)


def test_bad_requests_are_refused(client, runner, app_folder):
    refused(client.post("/jobs", json={"project": "app"}))
    refused(client.post("/projects/allow", json={}))
    refused(client.get("/projects/setup"))
    refused(client.get("/jobs/abc/events", params={"after": "x"}))
    assert runner.calls == []


def test_list_is_newest_first_and_at_most_50(client, jobs, store, app_folder, runner):
    for number in range(52):
        submit(client, prompt=f"task {number}")
    listed = client.get("/jobs").json()["jobs"]
    assert len(listed) == 50
    assert listed[0]["prompt"] == "task 51"


def test_one_job_with_attempts_and_folder(client, jobs, app_folder, tmp_path):
    job_id = submit(client)["job"]["id"]
    jobs.add_attempt(job_id, "fake", "edit", "Fix the tests", 6.0)
    report = Report("done", "Fixed.", None, None)
    jobs.update_job(job_id, report=report, worktree=tmp_path / "tree", changed_files=["a.py"])
    answer = client.get(f"/jobs/{job_id[:4]}").json()
    assert answer["job"]["id"] == job_id
    assert answer["job"]["worktree"] == str(tmp_path / "tree")
    assert answer["job"]["common_dir"] is None
    assert answer["job"]["report"] == {
        "outcome": "done",
        "summary": "Fixed.",
        "requested_profile": None,
        "reason": None,
    }
    assert answer["job"]["changed_files"] == ["a.py"]
    attempt = Attempt(job_id, 1, "fake", "edit", "Fix the tests", None, "starting", 6.0, None)
    assert answer["attempts"] == [attempt.__dict__]
    assert answer["folder"] == str(paths.job_folder(job_id))


def test_events_after_a_number(client, runner, app_folder):
    job_id = submit(client)["job"]["id"]
    runner.found_events = [
        JobEvent(1, 1, 6.0, "started", "Started", {}),
        JobEvent(2, 1, 7.0, "command", "ls", {"exit_code": 0, "output": "a"}),
    ]
    answer = client.get(f"/jobs/{job_id[:4]}/events", params={"after": 1}).json()
    assert answer == {"events": [runner.found_events[1].__dict__], "state": "queued"}
    assert runner.calls[-1] == ("events", job_id, 1)
    assert len(client.get(f"/jobs/{job_id}/events").json()["events"]) == 2


def test_state_is_read_before_the_events(client, runner, jobs, app_folder):
    job_id = submit(client)["job"]["id"]
    # The job ends while its events are read, so the reader must ask once more.
    runner.during_events = lambda: jobs.move(job_id, ["queued"], "cancelled")
    assert client.get(f"/jobs/{job_id}/events").json()["state"] == "queued"


def test_diff(client, jobs, app_folder):
    job_id = submit(client)["job"]["id"]
    assert client.get(f"/jobs/{job_id}/diff").json() == {"diff": "", "files": []}
    (paths.job_folder(job_id) / "diff.patch").write_bytes(b"+caf\xe9\r\n")
    jobs.update_job(job_id, changed_files=["a.txt"])
    answer = client.get(f"/jobs/{job_id[:3]}/diff").json()
    assert answer == {"diff": "+caf\ufffd\r\n", "files": ["a.txt"]}


def test_actions_give_the_runner_the_whole_id(client, runner, app_folder):
    job_id = submit(client)["job"]["id"]
    for action in ["stop", "approve", "refuse"]:
        answer = client.post(f"/jobs/{job_id[:4]}/{action}")
        assert answer.json()["job"]["id"] == job_id
        assert runner.calls[-1] == (action, job_id)
    body = {"message": "try again", "agent": "other"}
    answer = client.post(f"/jobs/{job_id[:4]}/resume", json=body)
    assert answer.json()["job"]["id"] == job_id
    assert runner.calls[-1] == ("resume", job_id, "try again", "other")
    client.post(f"/jobs/{job_id}/resume", json={})
    assert runner.calls[-1] == ("resume", job_id, None, None)


def test_unknown_and_ambiguous_jobs_are_refused(client, runner, app_folder, monkeypatch):
    made = ["aa1111", "aa2222"]
    monkeypatch.setattr(secrets, "token_hex", lambda size: made.pop(0))
    submit(client)
    submit(client)
    runner.calls.clear()
    for job_id, message in [("zz", "There is no job zz."), ("aa", "2 jobs start with aa.")]:
        answers = [
            client.get(f"/jobs/{job_id}"),
            client.get(f"/jobs/{job_id}/events"),
            client.get(f"/jobs/{job_id}/diff"),
            client.post(f"/jobs/{job_id}/resume", json={}),
        ]
        for action in ["stop", "approve", "refuse"]:
            answers.append(client.post(f"/jobs/{job_id}/{action}"))
        for answer in answers:
            assert refused(answer).startswith(message)
    assert runner.calls == []


def test_a_refusal_is_redacted(client, runner, app_folder):
    runner.error = OSError("cannot use token=abc123xyz")
    detail = refused(client.post("/jobs", json={"project": "app", "prompt": "x"}))
    assert "[redacted]" in detail and "abc123xyz" not in detail


def test_hidden_project_cannot_be_allowed(client, jobs, store, app_folder):
    # Not found any more, though its folder is still there.
    store.sync_projects([])
    assert store.projects()[0].hidden
    detail = refused(client.post("/projects/allow", json={"name": "app", "setup_command": None}))
    assert detail == "There is no project named app."
    assert jobs.permission(store.projects()[0].id) == (False, None)


def test_jobs_of_one_project(client, app_folder):
    body = {"project": "app", "prompt": "x", "model": "opus"}
    made = client.post("/jobs", json=body).json()["job"]
    assert made["model"] == "opus"
    answer = client.get("/jobs", params={"project": "APP"}).json()
    assert answer["project"] == "app" and [one["id"] for one in answer["jobs"]] == [made["id"]]
    assert "no job or project nope" in refused(client.get("/jobs", params={"project": "nope"}))
