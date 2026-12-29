"""The parts of a job working together: worktree, setup, Codex command, supervisor, commit.

Only Codex itself is replaced, by a small program that prints what a real one printed.
"""

import json
import sys
import time
import tomllib
from dataclasses import asdict
from pathlib import Path

import pytest
from conftest import git, make_project, make_repo

from retep import attemptfiles, eli5, isolation, paths, processes, setup_commands
from retep.agents import base
from retep.models import Report

# Runs under this Python. It leaves its command line, prompt and environment in its private
# temporary folder, and refuses to work where the setup command did not run.
STAND_IN = '''#!%s
import json, os, sys, time
from pathlib import Path

seen = {"arguments": sys.argv[1:], "prompt": sys.stdin.read(), "environment": dict(os.environ)}
(Path(os.environ["TMPDIR"]) / "seen.json").write_text(json.dumps(seen))


def say(**values):
    print(json.dumps(values), flush=True)


def item(**values):
    say(type="item.completed", item=values)


say(type="thread.started", thread_id="thread-1")
Path("calc.py").write_text("fixed = True\\n")
item(type="file_change", changes=[{"path": "calc.py", "kind": "add"}], status="completed")
if "never end" in seen["prompt"]:
    time.sleep(60)
item(
    type="command_execution",
    command="git status",
    aggregated_output=os.popen("git status --porcelain").read(),
    exit_code=0,
)
report = {"outcome": "done", "summary": "Fixed.", "requested_profile": None, "reason": None}
report.update(did="Fixed the sum", eli5="It adds up now.", decisions=[])
item(type="agent_message", text=json.dumps(report))
say(type="turn.completed", usage={"input_tokens": 7, "output_tokens": 3})
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A repository with a lockfile and a .env, and stand-ins for codex and npm on PATH."""
    release = Path.home() / ".codex" / "packages" / "standalone" / "releases" / "0.173.0"
    npm = "#!/bin/sh\necho installing \"$@\"\nmkdir node_modules\ntouch node_modules/installed\n"
    programs = tmp_path / "programs"
    for program, text in [
        (release / "bin" / "codex", STAND_IN % sys.executable),
        (programs / "npm", npm),
    ]:
        program.parent.mkdir(parents=True)
        program.write_text(text)
        program.chmod(0o755)
    (programs / "codex").symlink_to(release / "bin" / "codex")
    monkeypatch.setenv("PATH", f"{programs}:/usr/bin:/bin")
    monkeypatch.setenv("SECRET_TOKEN", "do-not-pass")
    repo = make_repo(tmp_path / "app")
    (repo / "package-lock.json").write_text("{}\n")
    (repo / ".gitignore").write_text("node_modules\n.env\n")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", "Add a lockfile")
    (repo / ".env").write_text("KEY=1\n")
    return make_project(repo)


def start(project, workspace, number, task, session=None):
    """Do what the runner does for one attempt. Return its folder and supervisor."""
    folder = paths.attempt_folder("7f3a01", number)
    schema = folder / "schema.json"
    schema.write_text(json.dumps(base.REPORT_SCHEMA))
    agent = base.get_agent("codex")
    assert agent.available() is None
    request = base.LaunchRequest(
        workspace=workspace.path,
        temporary=paths.temporary_folder("7f3a01"),
        common_dir=workspace.common_dir,
        profile="edit",
        schema=schema,
        session_id=session,
        denied=[],
        mark=schema.parent,
    )
    setup = None
    if number == 1:
        command = setup_commands.propose(project.path)
        setup = asdict(base.Launch(["/bin/sh", "-c", command], base.base_environment(workspace.path)))
    launch = asdict(agent.launch(request))
    contents = {"setup": setup, "agent": launch, "folder": str(workspace.path)}
    (folder / "launch.json").write_text(json.dumps(contents))
    (folder / "prompt.txt").write_text(base.build_prompt(task, project, ["README.md"]))
    return folder, processes.start_supervisor(folder)


def wait_for(condition):
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


def result_of(folder):
    wait_for((folder / "result.json").exists)
    return json.loads((folder / "result.json").read_text())


def test_a_job_from_worktree_to_commit_and_resume(project, tmp_path):
    before = git(project.path, "rev-parse", "HEAD")
    workspace = isolation.create(project, "7f3a01", None)
    folder, _ = start(project, workspace, 1, "Fix calc")
    result = result_of(folder)
    problems = (folder / "errors.log").read_text()
    assert (result["stage"], result["exit_code"], result["error"]) == ("agent", 0, None), problems
    assert (folder / "setup.log").read_text() == "installing ci\n"
    assert (workspace.path / "node_modules" / "installed").exists()

    agent = base.get_agent("codex")
    output = folder / "output.jsonl"
    kinds = []
    session = None
    for line in output.read_text().splitlines():
        session = session or agent.session_id(line)
        for event in agent.read_line(line):
            kinds.append(event.kind)
            if event.kind == "command":
                # git works in the worktree with the job's environment.
                assert event.data == {"exit_code": 0, "output": "?? calc.py\n"}
    assert kinds == ["file", "command", "message", "usage"]
    assert session == "thread-1"
    assert agent.report(output) == Report(
        "done", "Fixed.", None, None, "Fixed the sum", "It adds up now."
    )

    seen = json.loads((paths.temporary_folder("7f3a01") / "seen.json").read_text())
    assert "Fix calc" in seen["prompt"]
    assert eli5.RULES in seen["prompt"]
    assert json.loads((folder / "schema.json").read_text()) == base.report_schema()
    assert "Fix calc" not in " ".join(seen["arguments"])
    assert "SECRET_TOKEN" not in seen["environment"]
    overrides = []
    for index, argument in enumerate(seen["arguments"]):
        if argument == "-c":
            overrides.append(seen["arguments"][index + 1])
    limits = tomllib.loads("\n".join(overrides))["permissions"]["retep"]
    assert limits["filesystem"][str(workspace.common_dir)] == "read"
    # The worktree's own git data is covered by that rule.
    assert workspace.git_dir.is_relative_to(workspace.common_dir)

    diff = tmp_path / "changes.diff"
    assert isolation.write_diff(workspace, diff) == ["calc.py"]
    assert "+fixed = True" in diff.read_text()
    first = isolation.commit(workspace, "Retep job 7f3a01: Fix calc")
    assert git(project.path, "rev-parse", "retep/7f3a01") == first

    folder, _ = start(project, workspace, 2, "Again", session)
    assert result_of(folder)["exit_code"] == 0
    seen = json.loads((paths.temporary_folder("7f3a01") / "seen.json").read_text())
    assert seen["arguments"][-3:] == ["resume", "thread-1", "-"]
    assert not (folder / "setup.log").exists()
    assert isolation.commit(workspace, "Retep job 7f3a01: Fix calc") is None
    assert git(project.path, "rev-parse", "HEAD") == before
    assert git(project.path, "status", "--porcelain") == ""


def test_work_of_a_stopped_attempt_is_kept(project, tmp_path):
    workspace = isolation.create(project, "7f3a01", None)
    folder, supervisor = start(project, workspace, 1, "never end")
    try:
        wait_for((workspace.path / "calc.py").exists)
        wait_for(lambda: "file_change" in (folder / "output.jsonl").read_text())
    finally:
        processes.stop_tree(supervisor, attemptfiles.STOP_SECONDS)
    assert result_of(folder)["stopped"] is True
    assert base.get_agent("codex").report(folder / "output.jsonl") is None
    assert not processes.is_alive(supervisor)
    assert isolation.commit(workspace, "Retep job 7f3a01: never end") is not None
    assert isolation.write_diff(workspace, tmp_path / "changes.diff") == ["calc.py"]


BUILD_LOG = """      File "<string>", line 168, in _find_simlib
      RuntimeError: SIMLIB_PATH environment variable is not set

      hint: This usually indicates a problem with the package or the build
      environment.
  help: `simlib` (v3.13.0) was included because `sim-eval-engine` (v0.1.0)
        depends on `simlib`
"""


def test_the_cause_is_the_last_line_that_states_an_error(tmp_path):
    log = tmp_path / "setup.log"
    log.write_text(BUILD_LOG)
    assert attemptfiles.cause(log) == "RuntimeError: SIMLIB_PATH environment variable is not set"


def test_advice_is_not_taken_for_the_error(tmp_path):
    log = tmp_path / "setup.log"
    log.write_text("npm ERR! not found\nhint: the error is explained above\nhelp: it failed\ndone\n")
    assert attemptfiles.cause(log) == "npm ERR! not found"


def test_without_such_a_line_the_cause_is_the_last_one(tmp_path):
    log = tmp_path / "setup.log"
    log.write_text("one\ntwo\n\n")
    assert attemptfiles.cause(log) == "two"


def test_an_empty_or_missing_log_has_no_cause(tmp_path):
    log = tmp_path / "setup.log"
    assert attemptfiles.cause(log) is None
    log.write_text("\n  \n")
    assert attemptfiles.cause(log) is None


def test_a_password_in_the_cause_is_redacted(tmp_path):
    log = tmp_path / "setup.log"
    log.write_text("error: cannot reach https://me:hunter2@example.com/simple " + "x" * 400 + "\n")
    cause = attemptfiles.cause(log)
    assert cause.startswith("error: cannot reach https://me:[redacted]@example.com/simple")
    assert "hunter2" not in cause
    assert len(cause) == attemptfiles.MAX_LINE


def test_setup_failure_says_what_is_known(tmp_path):
    # An attempt without setup, or from before setup.json was written.
    assert attemptfiles.setup_failure(tmp_path) is None
    file = tmp_path / "setup.json"
    file.write_text(json.dumps({"exit_code": 0, "error": None}))
    assert attemptfiles.setup_failure(tmp_path) is None
    file.write_text(json.dumps({"exit_code": 3, "error": None}))
    assert attemptfiles.setup_failure(tmp_path) == "it ended with exit code 3 and no output"
    (tmp_path / "setup.log").write_text("error: broken\nbye\n")
    assert attemptfiles.setup_failure(tmp_path) == "error: broken"
    file.write_text(json.dumps({"exit_code": None, "error": "token=abc123xyz\nmore"}))
    assert attemptfiles.setup_failure(tmp_path) == "token=[redacted]"


@pytest.mark.parametrize(
    "exit_code, from_outside, cause",
    [
        (0, False, None), (4, False, "error: broken"), (-9, False, "error: broken"), (137, False, "error: broken"),
        (-15, True, None), (-2, True, None), (-1, True, None), (143, True, None), (130, True, None), (129, True, None),
    ],
)
def test_how_setup_ended(tmp_path, exit_code, from_outside, cause):
    log = tmp_path / "setup.log"
    log.write_text("error: broken\n")
    assert attemptfiles.setup_end(exit_code, log) == (from_outside, cause)


def test_a_job_that_ends_in_setup_names_the_cause_not_the_last_line(tmp_path):
    (tmp_path / "setup.log").write_text(BUILD_LOG)
    result = {"stage": "setup", "exit_code": 1, "stopped": False, "error": None}
    state, error, is_own = attemptfiles.outcome(tmp_path, result, None)
    assert is_own is True
    assert state == "failed"
    assert error == (
        "The setup command failed (exit code 1): RuntimeError: SIMLIB_PATH environment variable"
        " is not set"
    )


NPM_ERESOLVE = """npm warn deprecated inflight@1.0.6: This module is not supported
npm error code ERESOLVE
npm error ERESOLVE could not resolve
npm error
npm error While resolving: app@1.0.0
npm error Found: react@18.2.0
npm error node_modules/react
npm error   react@"^18.2.0" from the root project
npm error
npm error Could not resolve dependency:
npm error peer react@"^17.0.0" from old-lib@1.0.0
npm error node_modules/old-lib
npm error   old-lib@"1.0.0" from the root project
npm error
npm error Fix the upstream dependency conflict, or retry
npm error this command with --force or --legacy-peer-deps
npm error to accept an incorrect (and potentially broken) dependency resolution.
npm error
npm error
npm error For a full report see:
npm error /Users/me/.npm/_logs/2026-12-28-eresolve-report.txt
npm error A complete log of this run can be found in: /Users/me/.npm/_logs/2026-12-28-debug-0.log
"""
NPM_E404 = """npm error code E404
npm error 404 Not Found - GET https://registry.npmjs.org/no-such-lib - Not found
npm error 404
npm error 404  'no-such-lib@^1.0.0' is not in this registry.
npm error 404
npm error 404 Note that you can also install from a
npm error 404 tarball, folder, http url, or git url.
npm error A complete log of this run can be found in: /Users/me/.npm/_logs/2026-12-28-debug-0.log
"""
UV_SYNC = (
    """Using CPython 3.12.8
Creating virtual environment at: .venv
Resolved 214 packages in 3ms
  × Failed to build `simlib==3.13.0`
  ├─▶ The build backend returned an error
  ╰─▶ Call to `setuptools.build_meta.build_wheel` failed (exit status: 1)

      [stderr]
      Traceback (most recent call last):
"""
    + BUILD_LOG
)
PIP = """Collecting nothing-here==1.0
ERROR: Could not find a version that satisfies the requirement nothing-here==1.0 (from versions: none)
ERROR: No matching distribution found for nothing-here==1.0

[notice] A new release of pip is available: 24.0 -> 25.0
[notice] To update, run: pip install --upgrade pip
"""
MAKE = """cc -c -o main.o main.c
main.c:3:10: fatal error: 'missing.h' file not found
#include "missing.h"
         ^~~~~~~~~~~
1 error generated.
make[1]: *** [main.o] Error 1
make: *** [Makefile:2: all] Error 2
"""


@pytest.mark.parametrize(
    "content, line",
    [
        (NPM_ERESOLVE, "npm error ERESOLVE could not resolve"),
        (NPM_E404, "npm error 404 Not Found - GET https://registry.npmjs.org/no-such-lib - Not found"),
        (UV_SYNC, "RuntimeError: SIMLIB_PATH environment variable is not set"),
        (PIP, "ERROR: No matching distribution found for nothing-here==1.0"),
        (MAKE, "main.c:3:10: fatal error: 'missing.h' file not found"),
    ],
    ids=["npm-eresolve", "npm-e404", "uv", "pip", "make"],
)
def test_the_cause_in_a_whole_log(tmp_path, content, line):
    log = tmp_path / "setup.log"
    log.write_text(content)
    assert attemptfiles.cause(log) == line


@pytest.mark.parametrize(
    "content, line",
    [
        ("requests.exceptions.ConnectionError: refused\nbye\n", "requests.exceptions.ConnectionError: refused"),
        ("it failed\nHint: an error like this\nHELP: it failed\n", "it failed"),
        ("building\nmake: *** [all] Error 2\n", "building"),
        # Better than nothing.
        ("make: *** [all] Error 2\n", "make: *** [all] Error 2"),
    ],
)
def test_lines_that_name_no_cause(tmp_path, content, line):
    log = tmp_path / "setup.log"
    log.write_text(content)
    assert attemptfiles.cause(log) == line


@pytest.mark.parametrize(
    ("stage", "error", "said", "logged", "is_own"),
    [
        ("agent", None, None, "", True),
        ("agent", None, None, "All is well.", False),
        ("agent", None, "Overloaded", "", False),
        ("agent", "The agent command could not start: no such file", "Overloaded", "All is well.", True),
        ("setup", None, None, "", True),
    ],
)
def test_an_outcome_says_whether_its_error_is_reteps_own(tmp_path, stage, error, said, logged, is_own):
    (tmp_path / "errors.log").write_text(logged)
    result = {"stage": stage, "exit_code": 1, "stopped": False, "error": error}
    state, text, own = attemptfiles.outcome(tmp_path, result, None, said=said)
    assert (state, own) == ("failed", is_own)
    if logged and error is None:
        assert logged in text


def test_what_a_report_says_is_not_reteps(tmp_path):
    result = {"stage": "agent", "exit_code": 0, "stopped": False, "error": None}
    blocked = Report("blocked", "The server is down.", None, None)
    assert attemptfiles.outcome(tmp_path, result, blocked) == ("failed", "The server is down.", False)
    assert attemptfiles.outcome(tmp_path, None, None) == ("interrupted", attemptfiles.LOST, True)
    assert attemptfiles.outcome(tmp_path, {**result, "stopped": True}, None)[2] is True
