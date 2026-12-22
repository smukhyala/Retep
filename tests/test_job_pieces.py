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

from retep import attemptfiles, isolation, paths, processes, setup_commands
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
        setup = asdict(base.Launch(["/bin/sh", "-c", command], base.base_environment()))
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
    assert agent.report(output) == Report("done", "Fixed.", None, None)

    seen = json.loads((paths.temporary_folder("7f3a01") / "seen.json").read_text())
    assert "Fix calc" in seen["prompt"]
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
