import io
import json
import time

import pytest
from rich.text import Text
from typer.testing import CliRunner

from retep import cli, client, jobcommands, jobrender, repl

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

    def get(self, path):
        return self._answer("GET", path, None)

    def post(self, path, body=None, timeout=120):
        return self._answer("POST", path, body)

    def _answer(self, method, path, body):
        self.requests.append((method, path, body))
        answer = self.answers[path]
        if type(answer) is list:
            answer = answer.pop(0)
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
    monkeypatch.setattr(jobrender, "render_jobs", lambda jobs, now: Text("TABLE"))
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
    }
    values.update(fields)
    return values


def allowing(fake, **fields):
    fake.answers["/projects/setup?name=app"] = setup_answer(**fields)
    fake.answers["/projects/allow"] = {"name": "app", "path": "/p/app", "allowed": True}


def test_allow_asks_and_can_be_declined(fake):
    allowing(fake)
    for typed in ["n\n", "\n", ""]:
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
        "origin": "cli",
        "submission_id": None,
    }
    assert fake.posts() == [("/jobs", body)]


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
    assert shell("jobs").output.strip() == "TABLE"
    assert "No jobs yet." in shell("jobs").output
    assert shell("jobs", "7f").output.strip() == "ONE 7f3a01"


@pytest.mark.parametrize("job_id", ["..", "a/diff", "a?x=1", ""])
def test_an_id_cannot_name_another_route(fake, job_id):
    for command in ["jobs", "stop", "logs", "approve", "resume"]:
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
        "Job 7f: succeeded",
    ]
    assert len(fake.requests) == 3


def test_logs_without_follow_reads_once(fake):
    fake.answers["/jobs/7f/events?after=0"] = {"events": [event(1, "one")], "state": "running"}
    assert shell("logs", "7f").output.strip() == "EVENT one"
    assert json.loads(shell("logs", "7f", "--json").output)["state"] == "running"
    assert len(fake.requests) == 2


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
    question = result.output.index("Type approve or refuse")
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
        ["jobs", "a", "b"],
        ["logs"],
        ["logs", "a", "--follow=1"],
        ["stop"],
        ["resume"],
        ["approve"],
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
    allowing(fake)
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
