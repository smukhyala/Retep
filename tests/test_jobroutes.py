import json
import secrets
import shutil
import threading
from dataclasses import asdict

import pytest
from conftest import git, make_repo, someone_elses_branch
from fastapi.testclient import TestClient

from retep import attemptfiles, daemon, isolation, paths, refresh, refresher, setup_commands, setupcheck, waiting
from retep.config import Config
from retep.gitio import GitError
from retep.isolation import IsolationError
from retep.models import Attempt, Checkout, FoundProject, JobEvent, JobRequest, Report
from retep.planlimit import UsedUp
from retep.runner import JobError, Runner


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

    def agent_problem(self, project, name):
        return None if name is None else f"{name} takes no jobs in {project.name}."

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

    def last_events(self, job_id, number):
        self._record("last_events", job_id, number)
        found = []
        for event in self.found_events:
            if event.attempt == number:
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
def app_repo(store, tmp_path):
    repo = make_repo(tmp_path / "app")
    checkout = Checkout(path=repo, is_main=True, last_active=1.0)
    store.sync_projects([FoundProject("key", "git", repo, None, [checkout])])
    return repo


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


def test_where_a_job_would_start(client, jobs, store, app_repo):
    main = git(app_repo, "rev-parse", "HEAD")
    feature = someone_elses_branch(app_repo)
    start = client.get("/projects/start", params={"name": "app"}).json()
    assert start == {"commit": main, "is_own": True, "setup_command": None}
    jobs.allow(store.projects()[0].id, "npm ci")
    start = client.get("/projects/start", params={"name": "app", "from": "origin/feature"}).json()
    assert start == {"commit": feature, "is_own": False, "setup_command": "npm ci"}
    for wrong in [{"name": "app", "from": "gone"}, {"name": "app", "from": "--all"}, {"name": "nope"}]:
        refused(client.get("/projects/start", params=wrong))


def test_a_folder_starts_from_no_commit(client, store, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    checkout = Checkout(path=folder, is_main=True, last_active=1.0)
    store.sync_projects([FoundProject("key", "folder", folder, None, [checkout])])
    start = client.get("/projects/start", params={"name": "notes"}).json()
    assert start == {"commit": None, "is_own": True, "setup_command": None}


def test_a_yes_to_setup_is_passed_on(client, app_folder):
    assert submit(client, setup_commit="a" * 40)["job"]["setup_commit"] == "a" * 40
    assert submit(client)["job"]["setup_commit"] is None


def test_setup_says_whether_there_is_a_commit(client, app_repo):
    assert client.get("/projects/setup", params={"name": "app"}).json()["has_commit"] is True
    git(app_repo, "checkout", "--quiet", "--orphan", "new")
    assert client.get("/projects/setup", params={"name": "app"}).json()["has_commit"] is False


@pytest.mark.parametrize("trouble", ["every git fails", "HEAD is damaged"])
def test_trouble_with_git_is_not_taken_for_no_commit(client, app_repo, monkeypatch, trouble):
    if trouble == "HEAD is damaged":
        (app_repo / ".git" / "HEAD").write_text("a" * 40 + "\n")
    else:

        def fail(*args, **kwargs):
            raise GitError("git rev-parse timed out after 10 s")

        monkeypatch.setattr(isolation, "run_git", fail)
    assert client.get("/projects/setup", params={"name": "app"}).json()["has_commit"] is True


def test_a_folder_has_no_commit(client, store, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    store.sync_projects([FoundProject("key", "folder", folder, None, [Checkout(folder, True, 1.0)])])
    assert client.get("/projects/setup", params={"name": "notes"}).json()["has_commit"] is False


def test_setup_allow_and_disallow(client, jobs, store, app_folder, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    project = store.projects()[0]
    before = client.get("/projects/setup", params={"name": "app"}).json()
    assert before == {
        "name": "app",
        "path": str(project.path),
        "kind": "git",
        "allowed": False,
        "setup_command": None,
        "proposed": "uv sync",
        "agent_problem": None,
        "has_commit": True,
        "missing_program": "uv",
    }
    asked = client.get("/projects/setup", params={"name": "app", "agent": "claude"}).json()
    assert asked == {**before, "agent_problem": "claude takes no jobs in app."}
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


def test_allow_only_where_the_project_was_shown(client, jobs, store, app_folder):
    project = store.projects()[0]
    body = {"name": "app", "setup_command": "make deps", "path": "/another/app"}
    assert "is now in" in refused(client.post("/projects/allow", json=body))
    assert jobs.permission(project.id) == (False, None)
    body["path"] = str(project.path)
    assert client.post("/projects/allow", json=body).json()["allowed"] is True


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


@pytest.mark.parametrize("way", ["setup", "start", "allow"])
def test_a_new_project_is_looked_for_before_it_is_refused(client, store, tmp_path, monkeypatch, way):
    folder = tmp_path / "fresh"
    folder.mkdir()
    looks = []

    def find_projects(config, store, session_dirs):
        looks.append(1)
        return store.sync_projects([FoundProject("key", "folder", folder, None, [Checkout(folder, True, 1.0)])])

    monkeypatch.setattr(refresh, "find_projects", find_projects)
    for _ in range(2):
        if way == "allow":
            answer = client.post("/projects/allow", json={"name": "fresh", "setup_command": None})
        else:
            answer = client.get(f"/projects/{way}", params={"name": "fresh"})
        assert answer.status_code == 200
    assert looks == [1]
    assert refused(client.get("/projects/setup", params={"name": "nope"})) == "There is no project named nope."


def test_while_retep_still_looks_it_says_so(client, monkeypatch):
    goes_on = threading.Event()
    monkeypatch.setattr(refresher, "LOOK_SECONDS", 0.01)
    monkeypatch.setattr(refresh, "find_projects", lambda config, store, session_dirs: goes_on.wait(10))
    detail = refused(client.get("/projects/setup", params={"name": "nope"}))
    goes_on.set()
    assert detail == "Retep is still looking for your projects, and knows none named nope yet."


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
        "did": "",
        "eli5": "",
        "decisions": [],
        "result": None,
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
    assert answer == {"events": [runner.found_events[1].__dict__], "state": "queued", "ending": None, "is_team": False}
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


def check(client, **fields):
    body = {"name": "app"}
    body.update(fields)
    return client.post("/projects/check", json=body)


def test_setup_is_tried_in_an_allowed_project(client, jobs, store, app_repo):
    assert "retep projects allow app" in refused(check(client))
    jobs.allow(store.projects()[0].id, None)
    assert refused(check(client)) == "app has no setup command."
    jobs.allow(store.projects()[0].id, "echo 'error: broken'; exit 2")
    answer = check(client)
    assert answer.status_code == 200
    body = answer.json()
    log = paths.home() / "setup-checks" / store.projects()[0].id / "setup.log"
    assert body.pop("seconds") >= 0
    assert body == {
        "name": "app",
        "setup_command": "echo 'error: broken'; exit 2",
        "ok": False,
        "exit_code": 2,
        "cause": "error: broken",
        "log": str(log),
        "left": None,
    }


def test_a_folder_has_no_setup_to_check(client, store, tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    checkout = Checkout(path=folder, is_main=True, last_active=1.0)
    store.sync_projects([FoundProject("key", "folder", folder, None, [checkout])])
    assert refused(check(client)) == "app has no repository, so it has no setup to check."


def test_setup_on_somebody_elses_code_is_tried_only_after_a_yes_to_that_commit(
    client, jobs, store, app_repo, tmp_path
):
    ran = tmp_path / "ran"
    jobs.allow(store.projects()[0].id, f"git rev-parse HEAD > {ran}")
    feature = someone_elses_branch(app_repo)
    git(app_repo, "checkout", "--quiet", "--detach", feature)
    for wrong in [{}, {"setup_commit": "a" * 40}]:
        assert "not on a branch of your own" in refused(check(client, **wrong))
        assert not ran.exists()
    assert check(client, setup_commit=feature).json()["ok"]
    assert ran.read_text().strip() == feature


def test_a_daemon_that_stops_ends_its_checks(store, jobs, runner, app_folder, monkeypatch):
    stopped = []
    started = []
    monkeypatch.setattr(setupcheck, "start", started.append)
    monkeypatch.setattr(setupcheck, "stop_all", lambda: stopped.append(True))
    with TestClient(daemon.create_app(store, Config(roots=[], exclude=[]), runner, jobs)):
        assert stopped == []
        assert [project.name for project in started[0]] == ["app"]
    assert stopped == [True]


@pytest.mark.parametrize("simple", [True, False])
def test_every_job_says_whether_to_show_it_simply(store, jobs, runner, app_folder, simple):
    settings = Config(roots=[], exclude=[], eli5=simple)
    client = TestClient(daemon.create_app(store, settings, runner, jobs))

    job_id = submit(client)["job"]["id"]

    assert client.get("/jobs").json()["jobs"][0]["simple"] is simple
    assert client.get(f"/jobs/{job_id}").json()["job"]["simple"] is simple
    assert client.post(f"/jobs/{job_id}/stop").json()["job"]["simple"] is simple
    assert client.get("/status").json()["jobs"][0]["simple"] is simple
    # The setting now, not the one the job was made under.
    settings.eli5 = not simple
    assert client.get("/jobs").json()["jobs"][0]["simple"] is not simple


def test_the_route_answers_for_the_start_of_an_id(client, jobs, app_folder):
    job_id = submit(client)["job"]["id"]
    answer = client.get(f"/jobs/{job_id[:3]}/watch")
    assert answer.status_code == 200
    seen = answer.json()
    assert seen["id"] == job_id
    assert seen["headline"] == "app · waiting to start"
    assert seen["recap"] == "It waits to start."
    assert seen["agents"][0]["name"] == "Agent"
    assert seen["next"] is None


def test_watching_no_such_job_is_refused(client, app_folder):
    assert refused(client.get("/jobs/ffffff/watch")) == refused(client.get("/jobs/ffffff"))


def test_a_watched_job_says_what_its_agent_did_last(client, jobs, runner, app_folder):
    job_id = submit(client)["job"]["id"]
    jobs.add_attempt(job_id, "codex", "edit", "Fix the tests", 1.0)
    runner.found_events = [
        JobEvent(1, 1, 1.0, "message", "I look around.", {}),
        JobEvent(2, 1, 2.0, "command", "npm test\nsecond line", {"exit_code": 0, "output": ""}),
        JobEvent(3, 1, 3.0, "usage", "10 tokens", {}),
    ]
    seen = client.get(f"/jobs/{job_id}/watch").json()
    assert seen["recap"] == "The agent is working on it. Last: ran npm test"
    assert seen["recap_parts"][-1] == {"text": "ran npm test", "by": "codex"}
    runner.found_events.append(JobEvent(4, 1, 4.0, "file", "a.py", {"change": "update"}))
    assert client.get(f"/jobs/{job_id}/watch").json()["recap"].endswith("Last: changed a.py")
    runner.found_events.append(JobEvent(5, 1, 5.0, "message", "\nAlmost there.\nMore.", {}))
    assert client.get(f"/jobs/{job_id}/watch").json()["recap"].endswith("Last: Almost there.")


def test_watching_reads_only_the_end_of_the_latest_attempt(client, jobs, runner, app_folder):
    job_id = submit(client)["job"]["id"]
    jobs.add_attempt(job_id, "codex", "edit", "Fix the tests", 1.0)
    runner.found_events = [JobEvent(1, 1, 1.0, "command", "x" * 5000, {"exit_code": 0, "output": ""})]
    runner.calls.clear()
    last = client.get(f"/jobs/{job_id}/watch").json()["recap_parts"][-1]["text"]
    assert runner.calls == [("last_events", job_id, 1)]
    assert last.startswith("ran xxx") and last.endswith("…") and len(last) <= 210


def test_the_last_events_come_from_the_end_of_the_file(tmp_path):
    lines = []
    for number in range(1, 201):
        lines.append(json.dumps({"number": number, "text": "é" * 100}) + "\n")
    file = tmp_path / "events.jsonl"
    file.write_text("".join(lines) + '{"number": 201, "te', encoding="utf-8")
    numbers = []
    for record in attemptfiles.read_last_events(tmp_path, 3000):
        numbers.append(record["number"])
    assert numbers == list(range(201 - len(numbers), 201))
    assert 1 < len(numbers) < 20
    assert len(attemptfiles.read_last_events(tmp_path)) == 200
    # Where the cut falls between two lines, neither is lost.
    file.write_text('{"number": 1}\n{"number": 2}\n')
    assert attemptfiles.read_last_events(tmp_path, 14) == [{"number": 2}]
    assert attemptfiles.read_last_events(tmp_path / "none") == []


def test_the_runner_reads_the_last_events_of_one_attempt(store, jobs):
    for number, text in [(1, "earlier"), (2, "later")]:
        event = JobEvent(number, number, 1.0, "message", text, {})
        line = json.dumps({**asdict(event), "position": 7}) + "\n"
        (paths.attempt_folder("7f3a01", number) / "events.jsonl").write_text(line)
    found = Runner(store, jobs, Config(roots=[], exclude=[])).last_events("7f3a01", 2)
    assert found == [JobEvent(2, 2, 1.0, "message", "later", {})]


def test_jobs_say_how_many_new_tokens_they_used(client, jobs, app_folder):
    first = submit(client)["job"]
    second = submit(client)["job"]
    assert first["new_tokens"] is None
    jobs.add_attempt(first["id"], "codex", "edit", "Fix the tests", 1.0)
    jobs.update_attempt(first["id"], 1, new_tokens=100)
    jobs.move(first["id"], ["running"], "queued")
    jobs.add_attempt(first["id"], "codex", "edit", "Go on", 2.0)
    assert client.get(f"/jobs/{first['id']}").json()["job"]["new_tokens"] == 100
    jobs.update_attempt(first["id"], 2, new_tokens=20)
    found = {}
    for job in client.get("/jobs").json()["jobs"]:
        found[job["id"]] = job["new_tokens"]
    assert found == {first["id"]: 120, second["id"]: None}


def test_a_watched_job_that_waits_for_a_reset_says_so(client, jobs, app_folder, monkeypatch):
    job_id = submit(client)["job"]["id"]
    monkeypatch.setattr(waiting, "waits_until", lambda job_id: 4_000_000_000.0)
    seen = client.get(f"/jobs/{job_id}/watch").json()
    assert seen["recap"].startswith("It waits to start. It starts by itself after the plan resets")
    assert seen["next"] == {"words": "Start it now instead", "command": f"resume {job_id}"}


def test_an_agent_of_a_team_is_shown_only_by_its_id(client, jobs, store, app_folder):
    project = store.projects()[0]
    parent, _ = jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", 1.0)
    child, _ = jobs.add_child(parent, "worker", 1, "fake", "edit", "Do your part", 2.0)
    for listed in (client.get("/jobs"), client.get("/jobs", params={"project": "app"})):
        [job] = listed.json()["jobs"]
        assert (job["id"], job["is_team"]) == (parent.id, True)
    found = client.get(f"/jobs/{child.id}").json()["job"]
    assert (found["id"], found["parent_id"], found["role"], found["piece"]) == (child.id, parent.id, "worker", 1)
    assert client.get(f"/jobs/{child.id}/events").status_code == 200


def test_every_job_says_whether_its_report_is_of_an_earlier_run(client, jobs, app_folder):
    job_id = submit(client)["job"]["id"]

    def told():
        return client.get(f"/jobs/{job_id}").json()["job"]["report_is_earlier"]

    assert told() is False
    jobs.add_attempt(job_id, "codex", "edit", "Fix the tests", 1.0)
    jobs.update_attempt(job_id, 1, state="finished", finished_at=9.0)
    said = Report("done", "Fixed it.", None, None)
    jobs.move(job_id, ["running"], "succeeded", report=said, finished_at=9.0)
    assert told() is False
    assert client.get("/jobs").json()["jobs"][0]["report_is_earlier"] is False
    jobs.move(job_id, ["succeeded"], "queued", finished_at=None)
    assert told() is True
    jobs.move(job_id, ["queued"], "failed", error="app is missing.", finished_at=12.0)
    assert told() is True
    assert client.get("/jobs").json()["jobs"][0]["report_is_earlier"] is True


def test_a_watched_job_with_a_used_up_plan_says_so(client, jobs, app_folder):
    job_id = submit(client)["job"]["id"]
    jobs.add_attempt(job_id, "codex", "edit", "Fix the tests", 1.0)
    jobs.update_attempt(job_id, 1, state="finished", finished_at=61.0)
    waiting.settle(job_id, "codex", UsedUp(4_000_000_000.0))
    work = {"changed_files": ["a.py"], "base_commit": "a" * 40, "branch": "b"}
    jobs.move(job_id, ["running"], "failed", finished_at=61.0, **work)
    seen = client.get(f"/jobs/{job_id}/watch").json()
    assert seen["headline"] == "app · plan used up after 1 minute"
    assert seen["agents"][0]["word"] == "plan used up"
    assert seen["next"]["command"] == f"resume {job_id} --after-reset"


def test_a_team_and_its_limit_are_submitted(client, jobs, app_folder):
    made = submit(client, team=True, token_limit=300_000)["job"]
    assert (made["is_team"], made["token_limit"]) == (True, 300_000)
    alone = submit(client)["job"]
    assert (alone["is_team"], alone["token_limit"]) == (False, None)
    for wrong in (0, -5):
        said = refused(client.post("/jobs", json={"project": "app", "prompt": "x", "token_limit": wrong}))
        assert "above 0" in said
    assert len(jobs.jobs()) == 2


def test_watching_a_team_shows_all_its_agents(client, jobs, store, runner, app_folder):
    made = submit(client, team=True)["job"]
    piece = {"title": "the export", "task": "t", "doing": "fixing the export", "eli5": "e", "files": [], "after": []}
    parent = jobs.update_job(made["id"], plan={"size": "small", "done_when": [], "pieces": [piece]})
    jobs.move(parent.id, ["queued"], "running")
    first, _ = jobs.add_child(parent, "orchestrator", None, "fake", "read", "Plan", 2.0)
    jobs.add_attempt(first.id, "claude", "read", "Plan", 2.0)
    jobs.update_attempt(first.id, 1, new_tokens=100, state="finished", finished_at=3.0)
    jobs.move(first.id, ["running"], "succeeded", finished_at=3.0)
    worker, _ = jobs.add_child(parent, "worker", 1, "fake", "edit", "Do it", 4.0)
    jobs.add_attempt(worker.id, "codex", "edit", "Do it", 4.0)
    runner.found_events = [JobEvent(1, 1, 1.0, "command", "npm test", {"exit_code": 0, "output": ""})]

    seen = client.get(f"/jobs/{parent.id}/watch").json()

    names = [(agent["name"], agent["state"], agent["activity"]) for agent in seen["agents"]]
    assert names == [("Orchestrator", "done", ""), ("Worker", "working", "ran npm test"), ("Checker", "waiting", "")]
    assert seen["agents"][2]["agent"] == "claude"
    assert seen["recap"] == "Worker is fixing the export. Next: Checker."
    assert seen["tokens"]["limit"] == 1_000_000

    # The person asked for something else, and it is planned again.
    jobs.move(parent.id, ["running"], "queued", plan_number=2)
    seen = client.get(f"/jobs/{parent.id}/watch").json()
    assert [agent["name"] for agent in seen["agents"]] == ["Orchestrator"]
    tokens = seen["tokens"]
    assert (tokens["new"], tokens["limit"], tokens["counted"], tokens["complete"]) == (100, 1_000_000, 0, True)


def test_the_limit_of_a_job_is_shown(client, jobs, app_folder):
    for fields, limit in [({}, 1_000_000), ({"token_limit": 5000}, 5000)]:
        job_id = submit(client, **fields)["job"]["id"]
        assert client.get(f"/jobs/{job_id}/watch").json()["tokens"]["limit"] == limit
