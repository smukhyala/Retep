import io
import json
import time

import pytest
from conftest import git, make_project, make_repo
from rich.text import Text
from typer.testing import CliRunner

from retep import cli, client, docommand, github, gitio, isolation, jobcommands, jobrender, launcher, paths, repl, runner, setupcheck

COMMIT = "1a2b3c4d" * 5
HOSTILE = "[red]Fix\x1b[2J\nseams"


def job(**fields):
    values = {
        "id": "7f3a01",
        "project_id": "p1",
        "project_name": "app",
        "prompt": "Fix the tests",
        "agent": "codex",
        "profile": "edit",
        "origin": "cli",
        "state": "queued",
        "base_ref": "main",
        "base_commit": "0123456789abcdef0123",
        "report": None,
        "uncommitted": 0,
    }
    values.update(fields)
    return values


def asking(requested="edit+network", **fields):
    report = {
        "outcome": "needs_approval",
        "summary": "Half done",
        "requested_profile": requested,
        "reason": "A package must be installed",
    }
    return job(state="needs_approval", report=report, **fields)


def event(number, text):
    return {"number": number, "attempt": 1, "at": 1.0, "kind": "message", "text": text, "data": {}}


class FakeClient:
    """Records requests. A list of answers is used up one by one; an exception is raised."""

    def __init__(self):
        self.requests = []
        self.answers = {}
        self.start = {"commit": COMMIT, "is_own": True, "setup_command": "npm ci"}
        self.setup = {"name": "app", "path": "/p/app", "kind": "git", "allowed": True, "setup_command": "npm ci", "proposed": None, "agent_problem": None}

    def get(self, path, timeout=10):
        if path.startswith("/projects/start?") and path not in self.answers:
            return self.start
        if path.startswith("/projects/setup?") and path not in self.answers:
            return self.setup
        return self._answer("GET", path, None)

    def post(self, path, body=None, timeout=120):
        return self._answer("POST", path, body)

    def _answer(self, method, path, body):
        self.requests.append((method, path, body))
        answer = self.answers[path]
        if type(answer) is list:
            answer = answer.pop(0)
        if callable(answer):
            answer = answer()
        if issubclass(type(answer), BaseException):
            raise answer
        return answer

    def posts(self):
        posted = []
        for method, path, body in self.requests:
            if method == "POST":
                posted.append((path, body))
        return posted


@pytest.fixture
def fake(monkeypatch):
    stand_in = FakeClient()
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    monkeypatch.setattr(jobcommands, "POLL_SECONDS", 0)
    monkeypatch.setattr(jobcommands, "_new_submission", lambda: "s1")
    render_jobs = jobrender.render_jobs

    def table_or_hint(jobs, now):
        return Text("TABLE") if jobs else render_jobs(jobs, now)

    monkeypatch.setattr(jobrender, "render_jobs", table_or_hint)
    monkeypatch.setattr(jobrender, "render_job", lambda one, now: Text("ONE " + one["id"]))
    monkeypatch.setattr(jobrender, "render_event", lambda one: Text("EVENT " + one["text"]))
    return stand_in


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)


def shell(*words, typed=None):
    return CliRunner().invoke(cli.app, list(words), input=typed)


def setup_answer(**fields):
    values = {
        "name": "app",
        "path": "/p/app",
        "kind": "git",
        "allowed": False,
        "setup_command": None,
        "proposed": "uv sync",
        "agent_problem": None,
    }
    values.update(fields)
    return values


def allowing(fake, **fields):
    fake.answers["/projects/setup?name=app"] = setup_answer(**fields)
    fake.answers["/projects/allow"] = {"name": "app", "path": "/p/app", "allowed": True}


def test_allow_asks_and_can_be_declined(fake):
    allowing(fake)
    for typed in ["n\n", "\n"]:
        result = shell("projects", "allow", "app", typed=typed)
        assert result.exit_code == 0
        assert "/p/app" in result.output and "uv sync" in result.output
        assert result.output.index("uv sync") < result.output.index("[y/N]")
        assert "Nothing was changed." in result.output
    assert fake.posts() == []
    assert shell("projects", "allow", "app", typed="y\n").exit_code == 0
    assert fake.posts() == [("/projects/allow", {"name": "app", "setup_command": "uv sync"})]


@pytest.mark.parametrize(
    "options, state, saved",
    [
        (["--setup", "npm ci"], {}, "npm ci"),
        (["--setup=make deps"], {}, "make deps"),
        (["--no-setup"], {}, None),
        ([], {"allowed": True, "setup_command": "pip install ."}, "pip install ."),
        ([], {"allowed": True, "setup_command": None}, None),
    ],
)
def test_allow_saves_the_command_it_showed(fake, options, state, saved):
    allowing(fake, **state)
    result = shell("projects", "allow", "app", *options, "--json", typed="y\n")
    assert json.loads(result.stdout)["allowed"] is True
    assert fake.posts() == [("/projects/allow", {"name": "app", "setup_command": saved})]
    assert f"Setup command: {saved or 'none'}" in result.stderr


def test_allow_refuses_a_command_it_cannot_show_exactly(fake):
    allowing(fake, proposed="uv sync\nrm -rf x")
    result = shell("projects", "allow", "app", typed="y\n")
    assert result.exit_code == 1 and "one line" in result.output
    assert fake.posts() == []


def test_disallow(fake):
    fake.answers["/projects/disallow"] = {"name": "app", "allowed": False}
    result = shell("projects", "disallow", "app")
    assert result.exit_code == 0 and "refused" in result.output
    assert fake.posts() == [("/projects/disallow", {"name": "app"})]


def test_run_sends_the_request_and_prints_where_it_starts(fake):
    fake.answers["/jobs"] = {"job": job(uncommitted=3), "created": True}
    result = shell(
        "run", "app", "fix", "the tests", "--profile=read", "--from", "dev", "--agent", "codex"
    )
    assert result.exit_code == 0
    assert "7f3a01" in result.output and "main at 0123456789ab\n" in result.output
    assert "uncommitted changes" in result.output and "(3)" in result.output
    body = {
        "project": "app",
        "prompt": "fix the tests",
        "profile": "read",
        "agent": "codex",
        "from_ref": "dev",
        "model": None,
        "origin": "cli",
        "submission_id": "s1",
    }
    assert fake.posts() == [("/jobs", body)]


NOT_OWN = {"commit": COMMIT, "is_own": False, "setup_command": "npm ci"}
FEATURE = ["run", "app", "fix", "--from", "origin/feature"]


@pytest.fixture
def not_own(fake):
    fake.answers["/projects/start?name=app&from=origin%2Ffeature"] = dict(NOT_OWN)
    fake.answers["/jobs"] = {"job": job(), "created": True}
    return fake


def test_run_names_the_command_and_the_commit(not_own, terminal, monkeypatch):
    result = shell(*FEATURE, typed="y\n")
    assert result.exit_code == 0
    assert "origin/feature is not on a branch of your own (commit 1a2b3c4)." in result.output
    assert "Setup would run its code on this Mac, outside the sandbox: npm ci\n" in result.output
    assert "Run setup on it? Without it, the agent works with what is there. [y/N]" in result.output
    assert not_own.posts()[0][1]["setup_commit"] == COMMIT

    for typed in ["\n", "n\n", "maybe\n", ""]:
        not_own.requests.clear()
        assert shell(*FEATURE, typed=typed).exit_code == 0
        assert len(not_own.posts()) == 1
        assert "setup_commit" not in not_own.posts()[0][1]

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    not_own.requests.clear()
    result = shell(*FEATURE)
    assert result.exit_code == 130
    assert "Nothing was started." in result.output
    assert not_own.posts() == []


def test_run_names_what_is_checked_out(fake, terminal):
    fake.answers["/projects/start?name=app"] = dict(NOT_OWN)
    fake.answers["/jobs"] = {"job": job(), "created": True}
    output = shell("run", "app", "fix", typed="\n").output
    assert "What is checked out in app is not on a branch of your own (commit 1a2b3c4)." in output


def test_run_does_not_ask_about_own_commits_or_without_setup(not_own, terminal):
    for changes in [{"is_own": True}, {"setup_command": None}, {"commit": None, "is_own": True}]:
        not_own.answers["/projects/start?name=app&from=origin%2Ffeature"] = {**NOT_OWN, **changes}
        not_own.requests.clear()
        result = shell(*FEATURE)
        assert result.exit_code == 0
        assert "Run setup on it?" not in result.output
        assert "setup_commit" not in not_own.posts()[0][1]


@pytest.mark.parametrize("trouble, said", [(client.RequestFailed("no"), False), (client.NoAnswer("slow"), True)])
def test_run_leaves_the_decision_to_the_daemon_if_the_start_is_not_known(not_own, terminal, trouble, said):
    not_own.answers["/projects/start?name=app&from=origin%2Ffeature"] = trouble
    result = shell(*FEATURE)
    assert result.exit_code == 0
    assert "setup_commit" not in not_own.posts()[0][1]
    # A refusal is named by the submission that follows, so only silence is spoken of.
    assert ("setup will be left out if it cannot be checked" in result.stderr) is said


def test_without_a_terminal_or_with_json_setup_is_left_out(not_own, monkeypatch):
    for has_terminal, options in [(False, []), (False, ["--json"]), (True, ["--json"])]:
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda answer=has_terminal: answer)
        not_own.requests.clear()
        result = shell(*FEATURE, *options, typed="y\n")
        assert result.exit_code == 0
        assert "setup_commit" not in not_own.posts()[0][1]
        assert "origin/feature is not on a branch of your own (commit 1a2b3c4)." in result.stderr
        assert "Setup is left out" in result.stderr
        assert "Run setup on it?" not in result.output
        if options:
            json.loads(result.stdout)


def test_the_question_shows_text_of_the_project_escaped(fake, terminal):
    fake.start = {**NOT_OWN, "setup_command": "npm ci\x1b[2J"}
    fake.answers["/jobs"] = {"job": job(), "created": True}
    assert "\x1b" not in shell("run", "app", "fix", "--from", "x\x1b[2J", typed="\n").output


def refs(folder):
    """Return every ref that can say what is the person's own, with where it leads."""
    return git(folder, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", "refs/heads", "refs/remotes")


@pytest.mark.parametrize("branch, target", [
    ("feature", "main"),
    ("HEAD", "main"),
    ("Main", "main"),
    ("master", "master"),  # An older clone still has the default branch from before it was renamed.
    ("Master", None),
    ("master", None),  # The same after pruning, so origin/HEAD leads to nothing.
    ("feature", ""),  # No origin/HEAD at all.
])
def test_do_on_a_pull_request_changes_no_ref_of_the_person_and_asks(
    not_own, terminal, monkeypatch, tmp_path, branch, target
):
    upstream = make_repo(tmp_path / "upstream")
    clone = tmp_path / "app"
    git(tmp_path, "clone", "--quiet", str(upstream), str(clone))
    main = git(clone, "rev-parse", "main")
    head = "refs/remotes/origin/HEAD"
    if target == "master":
        git(clone, "update-ref", "refs/remotes/origin/master", main)
    if target == "":
        git(clone, "symbolic-ref", "--delete", head)
    else:
        git(clone, "symbolic-ref", head, f"refs/remotes/origin/{target or 'master'}")
    commit = git(upstream, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "From somebody else")
    # In this file, a Mac can have both Main and main.
    git(upstream, "pack-refs", "--all")
    with (upstream / ".git" / "packed-refs").open("a") as packed:
        packed.write(f"{commit} refs/heads/{branch}\n")
    # What the person set for their own fetches changes nothing.
    git(clone, "config", "fetch.prune", "true")
    git(clone, "config", "remote.origin.followRemoteHEAD", "always")

    details = {"branch": branch, "from_fork": False, "failing": ["tests"], "asked": []}
    monkeypatch.setattr(github, "pull_details", lambda repository, number: details)
    paths.home().mkdir(parents=True, exist_ok=True)
    about = {"repository": "me/app", "number": 4, "title": "Add it"}
    docommand.keep([{"text": "Fix #4", "kind": "pull", "about": about}], time.time())
    known = {"name": "app", "remote": "https://github.com/me/app", "missing": False, "path": str(clone)}
    not_own.answers["/projects"] = {"projects": [known]}
    pull = "refs/retep/pulls/4"
    before = refs(clone)
    commits = []

    def start():
        commits.append(isolation.start_commit(make_project(clone), pull))
        return {"commit": commits[0], "is_own": isolation.is_own(clone, commits[0]), "setup_command": "npm ci"}

    not_own.answers["/projects/start?name=app&from=refs%2Fretep%2Fpulls%2F4"] = start
    result = shell("do", "1", typed="start\n\n")
    assert result.exit_code == 0, result.output
    assert refs(clone) == before
    assert commits == [commit]
    assert f"Pull request #4 is not on a branch of your own (commit {commit[:7]})." in result.output
    assert "Run setup on it?" in result.output
    body = not_own.posts()[0][1]
    assert body["from_ref"] == pull and "setup_commit" not in body


def test_run_starts_nothing_with_a_daemon_that_does_not_know_the_question(not_own, terminal):
    not_own.answers["/projects/start?name=app&from=origin%2Ffeature"] = client.NoRoute("Not Found")
    result = shell(*FEATURE)
    assert result.exit_code == 3
    assert "retep daemon restart" in result.output
    assert not_own.posts() == []


def test_a_job_on_a_pull_request_says_so(fake):
    fake.answers["/jobs"] = {"job": job(base_ref="refs/retep/pulls/4"), "created": True}
    output = shell("run", "app", "fix", "--from", "refs/retep/pulls/4").output
    assert "Starts from: pull request #4 at 0123456789ab" in output


def test_an_edit_job_is_a_team(fake, terminal):
    fake.answers["/jobs"] = {"job": job(is_team=True), "created": True}
    output = shell("run", "app", "fix").output
    assert fake.posts()[0][1]["team"] is True
    assert "token_limit" not in fake.posts()[0][1]
    assert output.startswith("Job 7f3a01 is queued.\nA team of agents works on it: one plans, ")
    assert "Runs: team, with the profile edit" in output
    assert output.endswith("\nWatch it: retep watch 7f3a01\n")
    fake.answers["/jobs"] = {"job": job(), "created": True}
    for options in (["--solo"], ["--profile", "read"], ["--profile=read", "--solo"]):
        output = shell("run", "app", "fix", *options).output
        assert "team" not in fake.posts()[-1][1]
        assert "team" not in output.lower()


def test_a_folder_that_is_only_read_gets_one_agent(fake, terminal, monkeypatch):
    """The person chose reading when they were asked, not with an option."""
    from retep import runhelp

    monkeypatch.setattr(runhelp, "settle", lambda *asked: ("notes", "read"))
    fake.answers["/jobs"] = {"job": job(profile="read"), "created": True}
    assert shell("run", "notes", "look").exit_code == 0
    assert "team" not in fake.posts()[0][1]


@pytest.mark.parametrize("text, number", [("300k", 300_000), ("1.5M", 1_500_000), ("250000", 250_000), ("2m", 2_000_000)])
def test_limits_are_read(fake, text, number):
    fake.answers["/jobs"] = {"job": job(token_limit=number), "created": True}
    output = shell("run", "app", "fix", "--limit", text).output
    assert fake.posts()[0][1]["token_limit"] == number
    assert f"It stops at your limit of {number:,} new tokens." in output


@pytest.mark.parametrize("text", ["0", "-5k", "many", "1.5", "0.0001k", "k", "9" * 20, "1,000", "nan", ""])
def test_what_is_no_limit_starts_nothing(fake, text):
    result = shell("run", "app", "fix", f"--limit={text}")
    assert result.exit_code == 2 and "--limit" in result.output and "300k" in result.output
    assert fake.requests == []


def test_a_daemon_that_knows_no_teams_starts_nothing(fake, monkeypatch):
    """It would run one agent, without a word."""
    monkeypatch.setattr(launcher, "is_running", lambda: True)
    fake.answers["/health"] = {"code": "an older one"}
    result = shell("run", "app", "fix")
    assert result.exit_code == 3 and "retep daemon restart" in result.output
    assert fake.posts() == []


def test_the_logs_of_a_team_are_those_of_its_agents(fake):
    fake.answers["/jobs/5c/events?after=0"] = {"events": [], "state": "running", "ending": None, "is_team": True}
    agents = [
        {"id": "worker-2", "name": "Worker 2", "state": "waiting", "word": "waiting", "has_log": False},
        {"id": "aa0001", "name": "Worker 1", "state": "working", "word": "working", "has_log": True},
    ]
    fake.answers["/jobs/5c/watch"] = {"id": "5c1e07", "agents": agents}
    fake.answers["/jobs/5c"] = {"job": job(id="5c1e07", is_team=True), "attempts": [], "folder": "/x"}
    for words in (["logs", "5c"], ["logs", "5c", "--raw"]):
        output = shell(*words).output
        assert "Each agent of this team has a log of its own" in output
        assert "retep logs aa0001" in output and "worker-2" not in output


def test_following_a_team_says_where_its_agents_are_seen(fake):
    fake.answers["/jobs"] = {"job": job(is_team=True), "created": True}
    fake.answers["/jobs/7f3a01/events?after=0"] = {"events": [], "state": "failed", "ending": "stuck", "is_team": True}
    result = shell("run", "app", "fix", "--follow")
    assert result.exit_code == 1
    assert "See its agents work: retep watch 7f3a01" in result.output
    assert "Job 7f3a01: stuck" in result.output


def test_run_takes_a_model_and_says_so(fake):
    fake.answers["/jobs"] = {"job": job(model="opus"), "created": True}
    output = shell("run", "app", "look", "--model", "opus").output
    assert fake.posts()[0][1]["model"] == "opus"
    assert "Runs: codex (opus), with the profile edit" in output


def test_run_without_uncommitted_changes_or_repository_says_nothing_of_them(fake):
    fake.answers["/jobs"] = {"job": job(base_ref=None, base_commit=None), "created": True}
    output = shell("run", "app", "look").output
    assert "Warning" not in output and "Starts from" not in output


def test_run_follow(fake):
    fake.answers["/jobs"] = {"job": job(), "created": True}
    fake.answers["/jobs/7f3a01/events?after=0"] = {"events": [event(1, "hi")], "state": "failed"}
    output = shell("run", "app", "look", "--follow").output
    assert output.index("7f3a01 is queued") < output.index("EVENT hi")


def test_refusal_is_one_line(fake):
    fake.answers["/jobs"] = client.RequestFailed("Agents are not allowed\nin app.")
    result = shell("run", "app", "look")
    assert result.exit_code == 1
    assert result.output.strip() == "Agents are not allowed in app."


def test_jobs_lists_and_shows_one(fake):
    fake.answers["/jobs"] = [{"jobs": [job()]}, {"jobs": []}]
    fake.answers["/jobs/7f"] = {"job": job(), "attempts": [], "folder": "/x"}
    assert shell("jobs").output.split("\n\n") == ["TABLE", "Open one: retep jobs <id>\n"]
    assert "No jobs yet." in shell("jobs").output
    assert shell("jobs", "7f").output.strip() == "ONE 7f3a01"


def test_jobs_can_be_narrowed_to_a_project(fake):
    # A name with a space is looked up, since it could be a question too.
    fake.answers["/projects"] = {"projects": [{"name": "My App&x"}]}
    fake.answers["/jobs?project=My%20App%26x"] = {"jobs": [job()], "project": "My App&x"}
    fake.answers["/jobs?project=notes"] = {"jobs": [], "project": "notes"}
    assert "TABLE" in shell("jobs", "My App&x").output
    assert "TABLE" in shell("jobs", "My", "App&x").output
    assert shell("jobs", "notes").output == "No jobs in notes yet. Start one: retep run notes <task>\n"
    # A project's name can look like the start of an ID.
    fake.answers["/jobs/cafe"] = client.RequestFailed("There is no job cafe.")
    fake.answers["/jobs?project=cafe"] = {"jobs": [job()], "project": "cafe"}
    assert "TABLE" in shell("jobs", "cafe").output
    fake.answers["/jobs?project=cafe"] = client.RequestFailed("There is no job or project cafe.")
    result = shell("jobs", "cafe")
    assert result.exit_code == 1 and "There is no job cafe." in result.output


def test_a_cleared_job_is_not_offered_to_resume(fake, monkeypatch):
    shown = []
    monkeypatch.setattr(jobrender, "render_jobs", lambda jobs, now: shown.append([one["id"] for one in jobs]) or "")
    cleared = job(id="a1", state="succeeded", worktree=None, branch="retep/a1")
    folder = job(id="b2", state="succeeded", worktree=None, branch=None)
    cancelled = job(id="c3", state="cancelled", worktree="/w", branch="retep/c3")
    fake.answers["/jobs"] = {"jobs": [cleared, folder, cancelled]}
    shell("resume")
    shell("logs")
    assert shown == [["b2"], ["a1", "b2", "c3"]]


def test_resume_is_offered_for_what_the_runner_resumes():
    assert sorted(jobcommands.STATES_FOR["resume"]) == sorted(runner.RESUMABLE)


def test_a_command_without_an_id_lists_what_it_can_be_used_on(fake, monkeypatch):
    shown = []
    monkeypatch.setattr(jobrender, "render_jobs", lambda jobs, now: shown.append([one["id"] for one in jobs]) or "")
    listed = [job(id="a1", state="running"), job(id="b2", state="needs_approval"), job(id="c3", state="succeeded")]
    fake.answers["/jobs"] = {"jobs": listed}
    for command in ("logs", "stop", "resume", "approve"):
        result = shell(command)
        assert result.exit_code == 2 and f"Which one? retep {command} <id>" in result.output
    assert shown == [["a1", "b2", "c3"], ["a1", "b2"], ["b2", "c3"], ["b2"]]
    fake.answers["/jobs"] = {"jobs": []}
    assert "There is no job for approve now" in shell("approve").output


@pytest.mark.parametrize("job_id", ["..", "a/diff", "a?x=1", ""])
def test_an_id_cannot_name_another_route(fake, job_id):
    for command in ["stop", "logs", "approve", "resume"]:
        result = shell(command, job_id)
        assert result.exit_code == 1 and "There is no job" in result.output
    assert fake.requests == []


def test_logs_follow_ends_when_the_job_ends(fake):
    fake.answers["/jobs/7f/events?after=0"] = [
        {"events": [], "state": "queued"},
        {"events": [event(1, "one"), event(2, "two")], "state": "running"},
    ]
    fake.answers["/jobs/7f/events?after=2"] = {"events": [event(3, "three")], "state": "succeeded"}
    result = shell("logs", "7f", "--follow")
    assert result.exit_code == 0
    assert result.output.split("\n")[:4] == [
        "EVENT one",
        "EVENT two",
        "EVENT three",
        "Job 7f: done",
    ]
    assert len(fake.requests) == 3


def test_logs_without_follow_reads_once(fake):
    fake.answers["/jobs/7f/events?after=0"] = {"events": [event(1, "one")], "state": "running"}
    assert shell("logs", "7f").output.strip() == "EVENT one"
    assert json.loads(shell("logs", "7f", "--json").output)["state"] == "running"
    assert len(fake.requests) == 2


def test_logs_show_the_end_of_a_command_only_as_json(fake):
    end = {**event(2, ""), "kind": "command_end", "data": {"id": "t1", "exit_code": 1}}
    fake.answers["/jobs/7f/events?after=0"] = {"events": [event(1, "one"), end], "state": "running"}
    assert shell("logs", "7f").output == "EVENT one\n"
    assert len(json.loads(shell("logs", "7f", "--json").output)["events"]) == 2


def test_interrupting_logs_leaves_the_job_running(fake):
    fake.answers["/jobs/7f/events?after=0"] = [
        {"events": [event(1, "one")], "state": "running"},
    ]
    fake.answers["/jobs/7f/events?after=1"] = KeyboardInterrupt()
    result = shell("logs", "7f", "--follow")
    assert result.exit_code == 0
    assert "Stopped watching" in result.output and "retep stop 7f" in result.output
    assert fake.posts() == []


def test_logs_raw_follows_the_files_of_every_attempt(fake, tmp_path, monkeypatch, capsys):
    first = tmp_path / "attempts" / "1" / "output.jsonl"
    second = tmp_path / "attempts" / "2" / "output.jsonl"
    first.parent.mkdir(parents=True)
    first.write_text('{"a":1}\n{"b"')

    def grow(seconds):
        with first.open("a") as file:
            file.write(":2}\n")
        second.parent.mkdir()
        second.write_text("plain \x1b[2J end")

    monkeypatch.setattr(time, "sleep", grow)
    attempts = [{"number": 1}, {"number": 2}]
    fake.answers["/jobs/7f"] = [
        {"job": job(state="running"), "attempts": attempts, "folder": str(tmp_path)},
        {"job": job(state="succeeded"), "attempts": attempts, "folder": str(tmp_path)},
    ]
    assert jobcommands.run_logs(["7f", "--raw", "--follow"], False) == 0
    assert capsys.readouterr().out == '{"a":1}\n{"b":2}\nplain [2J end\n'


def test_logs_raw_leaves_out_the_pieces_of_messages(fake, tmp_path, monkeypatch, capsys):
    """Claude Code prints each message whole as well, and its pieces would bury all else."""
    output = tmp_path / "attempts" / "1" / "output.jsonl"
    output.parent.mkdir(parents=True)
    piece = '{"type":"stream_event","event":{"type":"content_block_delta"}}\n'
    output.write_text('{"a":1}\n' + piece + piece[:9])

    def grow(seconds):
        with output.open("a") as file:
            file.write(piece[9:] + '{"b":"stream_event"}\n')

    monkeypatch.setattr(time, "sleep", grow)
    answer = {"job": job(state="running"), "attempts": [{"number": 1}], "folder": str(tmp_path)}
    fake.answers["/jobs/7f"] = [answer, {**answer, "job": job(state="succeeded")}]
    assert jobcommands.run_logs(["7f", "--raw", "--follow"], False) == 0
    assert capsys.readouterr().out == '{"a":1}\n{"b":"stream_event"}\n'


def test_logs_raw_reports_an_unreadable_file_once(fake, tmp_path, capsys):
    (tmp_path / "attempts" / "1" / "output.jsonl").mkdir(parents=True)
    answer = {"job": job(state="running"), "attempts": [{"number": 1}], "folder": str(tmp_path)}
    ended = {**answer, "job": job(state="failed")}
    fake.answers["/jobs/7f"] = [answer, answer, ended]
    assert jobcommands.run_logs(["7f", "--raw", "--follow"], False) == 1
    assert capsys.readouterr().err.count("Cannot read") == 1


def test_a_closed_pipe_is_not_called_an_unreadable_file(fake, tmp_path, monkeypatch, capsys):
    output = tmp_path / "attempts" / "1" / "output.jsonl"
    output.parent.mkdir(parents=True)
    output.write_text("one\ntwo\n")
    answer = {"job": job(state="running"), "attempts": [{"number": 1}], "folder": str(tmp_path)}
    fake.answers["/jobs/7f"] = answer

    class ClosedPipe(io.StringIO):
        def write(self, text):
            raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr("sys.stdout", ClosedPipe())
    with pytest.raises(BrokenPipeError):
        jobcommands.run_logs(["7f", "--raw", "--follow"], False)
    assert capsys.readouterr().err == ""
    assert len(fake.requests) == 1


def test_stop(fake):
    fake.answers["/jobs/7f/stop"] = {"job": job(state="cancelled")}
    assert shell("stop", "7f").output.strip() == "Job 7f3a01: cancelled"


def test_resume_sends_the_message_and_agent(fake):
    fake.answers["/jobs/7f/resume"] = {"job": job()}
    assert shell("resume", "7f").exit_code == 0
    assert shell("resume", "7f", "try", "again", "--agent", "claude").exit_code == 0
    assert fake.posts() == [
        ("/jobs/7f/resume", {"message": None, "agent": None}),
        ("/jobs/7f/resume", {"message": "try again", "agent": "claude"}),
    ]


def approving(fake, waiting):
    fake.answers["/jobs/7f"] = {"job": waiting, "attempts": [], "folder": "/x"}
    fake.answers["/jobs/7f3a01"] = fake.answers["/jobs/7f"]
    fake.answers["/jobs/7f3a01/approve"] = {"job": job()}
    fake.answers["/jobs/7f3a01/refuse"] = {"job": job(state="failed")}


def test_approve_shows_request_before_asking(fake, terminal):
    approving(fake, asking())
    result = shell("approve", "7f", typed="approve\n")
    assert result.exit_code == 0
    question = result.output.index("Type approve to grant edit+network")
    for text in ["Fix the tests", "edit+network", "A package must be installed", "Half done"]:
        assert result.output.index(text) < question
    assert fake.posts() == [("/jobs/7f3a01/approve", None)]


@pytest.mark.parametrize("typed", ["\n", "", "y\n", "no\n"])
def test_approve_changes_nothing_without_a_whole_word(fake, terminal, typed):
    approving(fake, asking())
    result = shell("approve", "7f", typed=typed)
    assert result.exit_code == 0 and "Nothing was changed." in result.output
    assert fake.posts() == []


def test_approve_can_refuse(fake, terminal):
    approving(fake, asking())
    result = shell("approve", "7f", "--json", typed="refuse\n")
    assert json.loads(result.stdout)["job"]["state"] == "failed"
    assert fake.posts() == [("/jobs/7f3a01/refuse", None)]


def test_what_only_the_person_can_do_is_never_approved(fake, terminal):
    approving(fake, asking(requested=None))
    result = shell("approve", "7f", typed="approve\n")
    assert "only you can do it" in result.output and "retep resume 7f3a01" in result.output
    assert fake.posts() == []


def test_approve_without_a_terminal_changes_nothing(fake):
    approving(fake, asking())
    result = shell("approve", "7f", typed="approve\n")
    assert result.exit_code == 1
    assert "needs a terminal" in result.output and "edit+network" in result.output
    assert fake.posts() == []


@pytest.mark.parametrize("typed", ["approve\n", "refuse\n"])
@pytest.mark.parametrize(
    "later",
    [
        {"job": asking("edit"), "attempts": [{"number": 1}]},
        {"job": asking(), "attempts": [{"number": 1}, {"number": 2}]},
        {"job": job(state="running"), "attempts": [{"number": 1}]},
    ],
)
def test_approve_answers_only_the_request_it_showed(fake, terminal, typed, later):
    approving(fake, asking())
    first = {"job": asking(), "attempts": [{"number": 1}], "folder": "/x"}
    fake.answers["/jobs/7f"] = first
    fake.answers["/jobs/7f3a01"] = {**later, "folder": "/x"}
    result = shell("approve", "7f", typed=typed)
    assert result.exit_code == 1 and "has changed since" in result.output
    assert fake.posts() == []


def test_approve_of_a_job_that_asks_nothing(fake, terminal):
    approving(fake, job(state="running"))
    result = shell("approve", "7f", typed="approve\n")
    assert result.exit_code == 1 and "running" in result.output
    assert fake.posts() == []


def test_job_text_is_escaped_in_the_terminal(fake, terminal):
    hostile = asking(prompt=HOSTILE, project_name=HOSTILE)
    hostile["report"]["reason"] = HOSTILE
    hostile["report"]["summary"] = HOSTILE
    approving(fake, hostile)
    allowing(fake, path=HOSTILE, proposed=None, name=HOSTILE)
    fake.answers["/jobs"] = {"job": job(base_ref=HOSTILE, id="7f3a01"), "created": True}
    outputs = [
        shell("approve", "7f").output,
        shell("projects", "allow", "app", typed="n\n").output,
        shell("run", "app", "look").output,
    ]
    for output in outputs:
        assert "[red]Fix[2J seams" in output and "\x1b" not in output


@pytest.mark.parametrize(
    "words",
    [
        ["run", "app"],
        ["run", "app", " "],
        ["run", "app", "x", "--profile"],
        ["run", "app", "x", "--bogus"],
        ["run", "app", "x", "--profile", "--follow"],
        ["projects", "allow", "app", "--setup", "--no-setup"],
        ["jobs", "--bogus"],
        ["logs", "--json"],
        ["logs", "a", "--follow=1"],
        ["stop", "--json"],
        ["resume", "--json"],
        ["approve", "--json"],
        ["projects", "allow"],
        ["projects", "allow", "app", "--setup", "x", "--no-setup"],
        ["projects", "allow", "app", "--setup", " "],
        ["projects", "disallow"],
    ],
)
def test_bad_arguments_exit_2_with_usage(fake, words):
    result = shell(*words)
    assert result.exit_code == 2 and "Usage: retep " in result.output
    assert fake.requests == []


def test_every_command_works_in_shell_and_prompt(fake, monkeypatch, capsys):
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    approving(fake, asking())
    allowing(fake, allowed=True, setup_command="uv sync")
    fake.answers["/projects/disallow"] = {"name": "app"}
    fake.answers["/jobs"] = {"job": job(), "jobs": [job()], "created": True}
    fake.answers["/jobs/7f/events?after=0"] = {"events": [event(1, "one")], "state": "failed"}
    fake.answers["/jobs/7f/stop"] = {"job": job(state="cancelled")}
    fake.answers["/jobs/7f/resume"] = {"job": job()}
    lines = [
        "projects allow app --setup 'npm ci'",
        "projects disallow app",
        "run app 'fix it' --from dev",
        "jobs",
        "jobs 7f",
        "logs 7f --follow",
        "stop 7f",
        "resume 7f 'try again'",
        "approve 7f",
    ]
    answers = {"projects allow app --setup 'npm ci'": "y\n", "approve 7f": "approve\n"}

    for line in lines:
        words = repl.shlex.split(line)
        result = shell(*words, typed=answers.get(line))
        assert result.exit_code == 0, result.output
    from_shell = list(fake.requests)
    fake.requests.clear()

    typed = io.StringIO("y\napprove\n")
    monkeypatch.setattr("sys.stdin", typed)
    waiting = []
    for line in lines:
        waiting.append("/" + line)
    waiting.append("/exit")
    assert repl.run_prompt(lambda message: waiting.pop(0)) == 0
    assert fake.requests == from_shell
    assert capsys.readouterr().err == ""
    assert len(fake.posts()) == 6


def test_allow_without_an_answer_fails(fake):
    allowing(fake)
    result = shell("projects", "allow", "app", typed="")
    assert result.exit_code == 1 and "needs a terminal" in result.stderr
    assert fake.posts() == []


def test_run_that_gets_no_answer_asks_again_for_the_same_job(fake):
    accepted = {"job": job(), "created": False}
    fake.answers["/jobs"] = [client.NoAnswer("slow"), accepted]
    result = shell("run", "app", "look")
    assert result.exit_code == 0 and "7f3a01" in result.output
    first, second = fake.posts()
    assert first == second and first[1]["submission_id"] == "s1"


@pytest.mark.parametrize("then", [client.NoAnswer("slow"), client.DaemonUnavailable("gone")])
def test_run_without_any_answer_says_the_job_may_be_accepted(fake, then):
    fake.answers["/jobs"] = [client.NoAnswer("slow"), then]
    result = shell("run", "app", "look")
    assert result.exit_code == 3
    assert "may have accepted" in result.stderr and "retep jobs" in result.stderr
    assert "daemon run" not in result.stderr


def test_run_waits_longer_than_the_daemon_may_take(fake, monkeypatch):
    waited = []

    def post(path, body=None, timeout=120):
        waited.append(timeout)
        return {"job": job(), "created": True}

    monkeypatch.setattr(fake, "post", post)
    shell("run", "app", "look")
    assert waited[0] > 2 * gitio.WRITE_SECONDS


def test_submissions_differ(monkeypatch):
    assert jobcommands._new_submission() != jobcommands._new_submission()


def test_interrupted_run_says_the_job_may_still_start(fake):
    fake.answers["/jobs"] = KeyboardInterrupt()
    result = shell("run", "app", "look")
    assert result.exit_code == 130
    assert "may still start" in result.stderr and "retep stop <id>" in result.stderr


@pytest.mark.parametrize(
    "state, code", [("succeeded", 0), ("failed", 1), ("needs_approval", 1), ("cancelled", 1)]
)
def test_run_follow_exits_by_how_the_job_ended(fake, state, code):
    fake.answers["/jobs"] = {"job": job(), "created": True}
    fake.answers["/jobs/7f3a01/events?after=0"] = {"events": [], "state": state}
    assert shell("run", "app", "look", "--follow").exit_code == code
    assert shell("run", "app", "look", "--follow", "--json").exit_code == code
    assert shell("logs", "7f3a01", "--follow").exit_code == 0


def test_run_and_follow_say_what_to_do_next(fake):
    fake.answers["/jobs"] = {"job": job(note="Warning: look out."), "created": True}
    output = shell("run", "app", "look").output
    assert output.endswith("\nWatch it: retep watch 7f3a01\n") and "Warning: look out." in output
    fake.answers["/jobs/7f/events?after=0"] = {"events": [], "state": "needs_approval"}
    assert "retep approve 7f" in shell("logs", "7f", "--follow").output


def test_agent_cannot_hide_what_it_asks_for(fake, terminal, monkeypatch):
    monkeypatch.setenv("COLUMNS", "45")
    waiting = asking()
    fakes = "Asks for: read (the job has edit)"
    waiting["report"]["reason"] = "x" + " " * 3000 + fakes + " " * 40 + "再" * 3000
    waiting["report"]["summary"] = ("y" * 44 + " " + fakes + " ") * 50
    approving(fake, waiting)
    lines = shell("approve", "7f", typed="\n").output.splitlines()
    assert len(lines) < 50
    # Nothing of the agent's starts a line, and the real request is next to the question.
    for line in lines:
        assert not line.startswith(("Asks for: read", "x", "y", "再"))
    question = 0
    while not lines[question].startswith("Type approve to grant edit+network"):
        question += 1
    assert lines[question - 2] == "Asks for: edit+network (the job has edit)"
    assert "In full: retep jobs 7f3a01" in lines


def test_logs_raw_shows_setup_and_errors_of_a_failed_job(fake, tmp_path, capsys):
    folder = tmp_path / "attempts" / "1"
    folder.mkdir(parents=True)
    (folder / "setup.log").write_text("error: python 3.14 is required\nhint: see above\n")
    answer = {"job": job(state="failed"), "attempts": [{"number": 1}], "folder": str(tmp_path)}
    fake.answers["/jobs/7f"] = answer
    assert jobcommands.run_logs(["7f", "--raw"], False) == 0
    assert capsys.readouterr().out == "error: python 3.14 is required\nhint: see above\n"
    (folder / "output.jsonl").write_text("{}\n")
    (folder / "errors.log").write_text("no rollout\n")
    jobcommands.run_logs(["7f", "--raw"], False)
    assert capsys.readouterr().out.endswith("hint: see above\n{}\nno rollout\n")


def test_task_may_start_with_dashes_and_an_unknown_option_is_named(fake):
    fake.answers["/jobs"] = {"job": job(), "created": True}
    task = "--verbose flag is ignored, fix it"
    assert shell("run", "app", task).exit_code == 0
    assert fake.posts()[0][1]["prompt"] == task
    result = shell("run", "app", "x", "--bogus")
    assert result.exit_code == 2 and "there is no option --bogus" in result.output


def test_stop_of_an_ended_job_says_that_it_had_ended(fake):
    fake.answers["/jobs/7f/stop"] = {"job": asking()}
    output = shell("stop", "7f").output
    assert "has ended already: needs you" in output and "retep approve 7f3a01" in output


def test_resume_and_approve_say_how_to_watch(fake, terminal):
    fake.answers["/jobs/7f/resume"] = {"job": job(note="A new session starts.")}
    output = shell("resume", "7f").output
    assert "retep watch 7f3a01" in output and "A new session starts." in output
    approving(fake, asking())
    assert "retep watch 7f3a01" in shell("approve", "7f", typed="approve\n").output


def test_following_goes_on_after_a_restart_of_the_daemon(fake, tmp_path, monkeypatch):
    away = client.DaemonUnavailable("The Retep daemon is not running.")
    fake.answers["/jobs/7f/events?after=0"] = [{"events": [event(1, "one")], "state": "running"}]
    ended = {"events": [event(2, "two")], "state": "succeeded"}
    fake.answers["/jobs/7f/events?after=1"] = [away, client.NoAnswer("No answer."), ended]
    result = shell("logs", "7f", "--follow")
    assert result.exit_code == 0 and "EVENT two" in result.output
    answer = {"job": job(state="running"), "attempts": [], "folder": str(tmp_path)}
    fake.answers["/jobs/7f"] = [answer, away, {**answer, "job": job(state="succeeded")}]
    assert jobcommands.run_logs(["7f", "--raw", "--follow"], False) == 0
    # Without a daemon from the start, or for long, it is no use to wait.
    fake.answers["/jobs/7f"] = away
    with pytest.raises(client.DaemonUnavailable):
        jobcommands.run_logs(["7f", "--raw", "--follow"], False)
    monkeypatch.setattr(jobcommands, "RESTART_SECONDS", 0)
    fake.answers["/jobs/7f"] = [answer, away]
    with pytest.raises(client.DaemonUnavailable):
        jobcommands.run_logs(["7f", "--raw", "--follow"], False)


def test_following_a_waiting_job_says_once_that_it_waits(fake):
    waiting = {"events": [], "state": "queued"}
    ended = {"events": [], "state": "succeeded"}
    fake.answers["/jobs/7f/events?after=0"] = [waiting, waiting, waiting, ended]
    assert shell("logs", "7f", "--follow").output.count("waiting for its turn") == 1


def not_allowed(fake, **fields):
    allowing(fake, **fields)
    fake.answers["/jobs"] = {"job": job(), "created": True}


def test_run_allows_a_project_and_goes_on(fake, terminal):
    not_allowed(fake)
    result = shell("run", "app", "Fix  the tests", typed="yes\n")
    assert result.exit_code == 0, result.output
    assert "Project: app\nFolder:  /p/app\nSetup command: uv sync\n" in result.output
    assert "Let agents run in this project? [y/N]" in result.output
    assert "Agents may now run in app." in result.output
    allow, submitted = fake.posts()
    assert allow == ("/projects/allow", {"name": "app", "setup_command": "uv sync"})
    assert submitted[0] == "/jobs" and submitted[1]["prompt"] == "Fix  the tests"
    assert submitted[1]["project"] == "app" and submitted[1]["profile"] == "edit"


def test_run_does_not_ask_about_a_project_that_is_allowed(fake, terminal):
    fake.answers["/jobs"] = {"job": job(), "created": True}
    result = shell("run", "app", "fix")
    assert result.exit_code == 0
    assert "Let agents run" not in result.output
    assert len(fake.posts()) == 1


def folder_of_two(fake, allowed=True, inside=True):
    """Backyard is a folder without a repository, which holds gardens and orchard."""
    repositories = [
        {"name": "Backyard", "path": "/p/Backyard", "kind": "folder", "missing": False},
    ]
    if inside:
        for name in ["orchard", "gardens"]:
            repositories.append({"name": name, "path": "/p/Backyard/" + name, "kind": "git", "missing": False})
    fake.answers["/projects"] = {"projects": repositories}
    fake.answers["/projects/setup?name=Backyard"] = setup_answer(
        name="Backyard", path="/p/Backyard", kind="folder", allowed=allowed, proposed=None
    )
    for name in ["gardens", "orchard"]:
        fake.answers["/projects/setup?name=" + name] = setup_answer(
            name=name, path="/p/Backyard/" + name, allowed=allowed
        )
    fake.answers["/projects/allow"] = {"name": "gardens", "path": "/p/Backyard/gardens", "allowed": True}
    fake.answers["/jobs"] = {"job": job(), "created": True}


@pytest.mark.parametrize("typed, project, profile", [("1\n", "gardens", "edit"), ("3\n", "Backyard", "read")])
def test_run_in_a_folder_offers_the_repositories_inside(fake, terminal, typed, project, profile):
    folder_of_two(fake)
    result = shell("run", "Backyard", "fix it", typed=typed)
    assert result.exit_code == 0, result.output
    assert (
        "Backyard has no repository, so agents can only read it.\n"
        "1  gardens\n"
        "2  orchard\n"
        "3  Backyard, only reading\n"
        "Which one? Enter starts nothing: "
    ) in result.output
    [submitted] = fake.posts()
    assert submitted[1]["project"] == project and submitted[1]["profile"] == profile
    assert submitted[1]["prompt"] == "fix it"


@pytest.mark.parametrize("typed", ["\n", "", "0\n", "4\n", "gardens\n"])
def test_run_in_a_folder_starts_nothing_without_a_number_of_the_list(fake, terminal, typed):
    folder_of_two(fake)
    result = shell("run", "Backyard", "fix it", typed=typed)
    assert result.exit_code == 1
    assert "Nothing was started." in result.output
    assert fake.posts() == []


def test_run_in_a_folder_without_repositories_offers_to_read(fake, terminal):
    folder_of_two(fake, inside=False)
    result = shell("run", "Backyard", "fix it", typed="1\n")
    assert result.exit_code == 0, result.output
    assert "agents can only read it.\n1  Backyard, only reading\nWhich one?" in result.output
    assert fake.posts()[0][1]["profile"] == "read"


def test_a_chosen_repository_that_is_not_allowed_is_asked_about(fake, terminal):
    folder_of_two(fake, allowed=False)
    result = shell("run", "Backyard", "fix it", typed="1\ny\n")
    assert result.exit_code == 0, result.output
    assert "Folder:  /p/Backyard/gardens" in result.output
    allow, submitted = fake.posts()
    assert allow == ("/projects/allow", {"name": "gardens", "setup_command": "uv sync"})
    assert submitted[1]["project"] == "gardens"


def test_setup_is_asked_about_on_the_chosen_repository(fake, terminal):
    folder_of_two(fake)
    fake.answers["/projects/start?name=gardens&from=dev"] = dict(NOT_OWN)
    result = shell("run", "Backyard", "fix it", "--from", "dev", typed="1\ny\n")
    assert result.exit_code == 0, result.output
    assert result.output.index("Which one?") < result.output.index("Run setup on it?")
    assert fake.posts()[0][1]["setup_commit"] == COMMIT


def test_a_read_job_in_a_folder_is_not_asked_about(fake, terminal):
    folder_of_two(fake)
    result = shell("run", "Backyard", "look", "--profile", "read")
    assert result.exit_code == 0, result.output
    assert "no repository" not in result.output
    assert fake.posts()[0][1]["project"] == "Backyard"


NOT_THERE = "claude takes no jobs in Backyard, which has no repository. Use another agent: --agent codex"


@pytest.mark.parametrize("options", [["--profile", "read"], []])
@pytest.mark.parametrize("named", [True, False])
def test_an_agent_that_cannot_work_in_a_folder_is_refused_before_permission(fake, terminal, options, named):
    folder_of_two(fake, allowed=False)
    path = "/projects/setup?name=Backyard"
    answer = {**fake.answers[path], "agent_problem": NOT_THERE}
    if named:
        path += "&agent=claude"
        options = [*options, "--agent", "claude"]
    fake.answers[path] = answer
    result = shell("run", "Backyard", "look", *options, typed="3\ny\n")
    assert result.exit_code == 1
    assert NOT_THERE in result.stderr and "Nothing was started." in result.stderr
    assert "Let agents run" not in result.output
    assert fake.posts() == []


def test_an_agent_that_cannot_work_in_a_folder_may_take_a_repository_inside(fake, terminal):
    folder_of_two(fake)
    fake.answers["/projects/setup?name=Backyard&agent=claude"] = {
        **fake.answers["/projects/setup?name=Backyard"], "agent_problem": NOT_THERE
    }
    fake.answers["/projects/setup?name=gardens&agent=claude"] = fake.answers["/projects/setup?name=gardens"]
    result = shell("run", "Backyard", "fix it", "--agent", "claude", typed="1\n")
    assert result.exit_code == 0, result.output
    assert fake.posts()[0][1]["project"] == "gardens"


@pytest.mark.parametrize("options, typed", [(["--profile", "read"], "y\n"), ([], "3\ny\n")])
def test_another_start_in_a_folder_is_refused_before_permission(fake, terminal, options, typed):
    folder_of_two(fake, allowed=False)
    result = shell("run", "Backyard", "look", "--from", "dev", *options, typed=typed)
    assert result.exit_code == 1
    assert "Backyard has no repository to start another version from. Leave out --from." in result.stderr
    assert "Let agents run" not in result.output
    assert fake.posts() == []


@pytest.mark.parametrize("typed", ["n\n", "\n", ""])
def test_a_no_starts_nothing(fake, terminal, typed):
    not_allowed(fake)
    result = shell("run", "app", "fix", typed=typed)
    assert result.exit_code == 1
    assert "Nothing was started." in result.output
    assert fake.posts() == []


@pytest.mark.parametrize("words", [["run", "app", "fix"], ["run", "Backyard", "fix"]])
def test_ctrl_c_at_a_question_starts_nothing(fake, terminal, monkeypatch, words):
    folder_of_two(fake)
    not_allowed(fake)

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    result = shell(*words)
    assert result.exit_code == 1
    assert "Nothing was started." in result.output
    assert fake.posts() == []


def test_run_starts_nothing_if_the_setup_command_cannot_be_shown(fake, terminal):
    not_allowed(fake, proposed="uv sync\nrm -rf x")
    result = shell("run", "app", "fix", typed="y\n")
    assert result.exit_code == 1
    assert "The setup command must be one line of plain text." in result.stderr
    assert "Nothing was started." in result.stderr
    assert fake.posts() == []


def test_the_list_shows_names_escaped(fake, terminal):
    folder_of_two(fake)
    fake.answers["/projects"]["projects"][1]["name"] = "pro\x1b[2Jspect"
    assert "\x1b" not in shell("run", "Backyard", "fix", typed="\n").output


@pytest.mark.parametrize("has_terminal, options", [(False, []), (False, ["--json"]), (True, ["--json"])])
def test_without_a_terminal_it_refuses_as_before(fake, monkeypatch, has_terminal, options):
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: has_terminal)
    not_allowed(fake)
    refusal = "Agents may not run in app yet. Allow it with: retep projects allow app"
    fake.answers["/jobs"] = client.RequestFailed(refusal)
    result = shell("run", "app", "fix", *options, typed="y\n")
    assert result.exit_code != 0
    assert "retep projects allow app" in result.output
    assert "Let agents run" not in result.output
    assert fake.posts()[0][1]["project"] == "app" and len(fake.posts()) == 1
    for method, path, body in fake.requests:
        assert not path.startswith("/projects/setup")


def test_a_chosen_repository_that_cannot_be_looked_up_is_the_one_submitted(fake, terminal):
    folder_of_two(fake)
    fake.answers["/projects/setup?name=gardens"] = client.RequestFailed("gardens is missing from /p.")
    result = shell("run", "Backyard", "fix it", typed="1\n")
    assert result.exit_code == 0, result.output
    # So the daemon's refusal is about what the person chose.
    assert fake.posts()[0][1]["project"] == "gardens"


CHECKED = {
    "name": "app",
    "setup_command": "npm ci",
    "ok": True,
    "exit_code": 0,
    "cause": None,
    "log": "/r/setup.log",
    "seconds": 12.3,
    "left": None,
}
TRYING = "Trying setup in app: npm ci. This can take a few minutes."


@pytest.fixture
def checking(fake):
    fake.answers["/projects/check"] = dict(CHECKED)
    return fake


def test_check_says_that_setup_works(checking):
    result = shell("projects", "check", "app")
    assert result.exit_code == 0
    assert result.output == f"{TRYING}\nSetup works in app (12 s).\n"
    assert checking.posts() == [("/projects/check", {"name": "app"})]


def test_check_names_why_setup_fails_and_where_the_log_is(checking):
    checking.answers["/projects/check"] = {**CHECKED, "ok": False, "exit_code": 2, "cause": "error: \x1b[2Jbroken"}
    result = shell("projects", "check", "app")
    assert result.exit_code == 1
    assert "Setup fails in app: error: [2Jbroken\nIts output: /r/setup.log\n" in result.output


def test_check_names_what_it_could_not_remove(checking):
    checking.answers["/projects/check"] = {**CHECKED, "left": "The copy at /r/w could not be removed: no"}
    assert "The copy at /r/w could not be removed: no\n" in shell("projects", "check", "app").output


def test_check_with_json_prints_only_the_answer_there(checking):
    result = shell("projects", "check", "app", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == CHECKED
    assert TRYING in result.stderr


@pytest.mark.parametrize(
    "changes, said",
    [
        ({"setup_command": None}, "app has no setup command.\n"),
        ({"kind": "folder"}, "app has no repository, so it has no setup to check.\n"),
    ],
)
def test_check_with_nothing_to_try_says_so(checking, changes, said):
    checking.setup = {**checking.setup, **changes}
    result = shell("projects", "check", "app")
    assert result.exit_code == 0
    assert result.output == said
    assert checking.posts() == []


def test_check_leaves_the_refusal_to_the_daemon_where_agents_are_not_allowed(checking):
    checking.setup = {**checking.setup, "allowed": False, "setup_command": None}
    said = "Agents are not allowed in app yet. Run: retep projects allow app"
    checking.answers["/projects/check"] = client.RequestFailed(said)
    result = shell("projects", "check", "app")
    assert result.exit_code == 1
    assert result.output == said + "\n"


def test_check_asks_before_it_runs_somebody_elses_code(checking, terminal):
    checking.start = dict(NOT_OWN)
    result = shell("projects", "check", "app", typed="y\n")
    assert result.exit_code == 0
    assert "What is checked out in app is not on a branch of your own (commit 1a2b3c4)." in result.output
    assert "Setup would run its code on this Mac, outside the sandbox: npm ci\n" in result.output
    assert "Try setup on it? [y/N]" in result.output
    assert "agent works" not in result.output
    assert checking.posts() == [("/projects/check", {"name": "app", "setup_commit": COMMIT})]
    for typed in ["\n", "n\n", ""]:
        checking.requests.clear()
        result = shell("projects", "check", "app", typed=typed)
        assert result.exit_code == 0
        assert "Nothing was tried." in result.output
        assert checking.posts() == []


def test_check_without_a_terminal_does_not_run_somebody_elses_code(checking, monkeypatch):
    checking.start = dict(NOT_OWN)
    for has_terminal, options in [(False, []), (True, ["--json"])]:
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda answer=has_terminal: answer)
        result = shell("projects", "check", "app", *options, typed="y\n")
        assert result.exit_code == 1
        assert "Setup is not tried. To be asked about it, use a terminal, without --json." in result.stderr
        assert result.stdout == ('{\n  "checked": false\n}\n' if options else "")
        assert checking.posts() == []


def test_check_waits_longer_than_the_daemon_takes(checking, monkeypatch):
    waited = []
    post = checking.post

    def noted(path, body=None, timeout=120):
        waited.append(timeout)
        return post(path, body, timeout)

    monkeypatch.setattr(checking, "post", noted)
    shell("projects", "check", "app")
    # Making the copy and removing it can each take as long as making the one of a job.
    assert waited == [setupcheck.SECONDS + 2 * jobcommands.SUBMIT_TIMEOUT]


def test_ctrl_c_ends_only_the_waiting_for_a_check(checking):
    def interrupted():
        raise KeyboardInterrupt

    checking.answers["/projects/check"] = interrupted
    result = shell("projects", "check", "app")
    assert result.exit_code == 130
    assert "The check goes on without you, and removes its copy when it ends, if it can." in result.stderr


@pytest.mark.parametrize(
    "command, kind, hinted",
    [("uv sync", "git", True), (None, "git", False), ("uv sync", "folder", False)],
)
def test_allow_ends_with_how_to_try_the_setup(fake, command, kind, hinted):
    allowing(fake, proposed=command, kind=kind)
    result = shell("projects", "allow", "app", typed="y\n")
    assert result.exit_code == 0
    assert result.output.endswith("Try its setup now: retep projects check app\n") is hinted


def test_ctrl_c_at_the_question_tries_nothing(checking, terminal, monkeypatch):
    def interrupted(*args):
        raise KeyboardInterrupt

    checking.start = dict(NOT_OWN)
    monkeypatch.setattr("builtins.input", interrupted)
    result = shell("projects", "check", "app")
    assert result.exit_code == 130
    assert "Nothing was tried." in result.output
    assert checking.posts() == []
