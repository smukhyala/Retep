import io
import json
import time

import pytest
from rich.text import Text
from typer.testing import CliRunner

from retep import cli, client, gitio, jobcommands, jobrender, repl, runner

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
    assert "retep logs 7f3a01 --follow" in output and "Warning: look out." in output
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
    assert "has ended already: needs approval" in output and "retep approve 7f3a01" in output


def test_resume_and_approve_say_how_to_watch(fake, terminal):
    fake.answers["/jobs/7f/resume"] = {"job": job(note="A new session starts.")}
    output = shell("resume", "7f").output
    assert "retep logs 7f3a01 --follow" in output and "A new session starts." in output
    approving(fake, asking())
    assert "retep logs 7f3a01 --follow" in shell("approve", "7f", typed="approve\n").output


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
