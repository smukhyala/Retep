"""The Claude Code job adapter. No test runs a real Claude Code."""

import json
from pathlib import Path

import pytest

from retep import claude_cli
from retep.agents import base
from retep.agents import claude as adapter
from retep.agents.base import LaunchRequest
from retep.models import Report

REPORT = {
    "outcome": "done",
    "summary": "Fixed the bug.",
    "requested_profile": None,
    "reason": None,
}


@pytest.fixture
def program(tmp_path, monkeypatch) -> Path:
    """An installed Claude Code that only says its version."""
    file = tmp_path / "claude"
    file.write_text("#!/bin/sh\necho '2.1.355 (Claude Code)'\n")
    file.chmod(0o755)
    monkeypatch.setattr(claude_cli, "find_claude", lambda: file)
    monkeypatch.setattr(adapter, "LONGEST_TEMPORARY", 1000)
    return file


@pytest.fixture
def agent():
    return base.get_agent("claude")


@pytest.fixture
def request_for(tmp_path):
    def make(profile="edit", session_id=None, denied=None, common=True, workspace="workspace"):
        folders = {}
        for name in [workspace, "temporary", "mark", "git"]:
            folders[name] = (tmp_path / name).resolve()
            folders[name].mkdir(exist_ok=True)
        schema = tmp_path / "schema.json"
        schema.write_text('{"type": "object"}')
        return LaunchRequest(
            workspace=folders[workspace],
            temporary=folders["temporary"],
            common_dir=folders["git"] if common else None,
            profile=profile,
            schema=schema,
            session_id=session_id,
            denied=denied or [],
            mark=folders["mark"],
        )

    return make


def value(command: list[str], flag: str) -> str:
    return command[command.index(flag) + 1]


def settings(command: list[str]) -> dict:
    return json.loads(value(command, "--settings"))


@pytest.mark.parametrize("profile", ["read", "edit", "edit+network"])
def test_every_profile_keeps_to_the_limits(program, agent, request_for, profile):
    request = request_for(profile)
    command = agent.launch(request).command
    assert command[0] == str(program)
    # Nothing of the person's or the project's own: hooks and servers have no sandbox.
    assert value(command, "--setting-sources") == ""
    assert "--strict-mcp-config" in command
    assert value(command, "--permission-prompts") == "none"
    assert value(command, "--json-schema") == '{"type": "object"}'
    for part in command:
        assert "dangerously" not in part and part != "--add-dir"
    made = settings(command)
    sandbox = made["sandbox"]
    assert sandbox["enabled"] and sandbox["failIfUnavailable"]
    assert sandbox["allowUnsandboxedCommands"] is False
    assert "excludedCommands" not in sandbox
    assert sandbox["filesystem"]["denyRead"][0] == "/"
    assert sandbox["filesystem"]["allowWrite"] == [str(request.temporary)]
    for place in [request.common_dir, request.workspace / ".git"]:
        assert str(place) in sandbox["filesystem"]["denyWrite"]
        assert f"Edit(/{place}/**)" in made["permissions"]["deny"]
    assert str(request.mark) in sandbox["filesystem"]["allowRead"]
    assert str(request.mark.parent) not in sandbox["filesystem"]["allowRead"]
    assert str(Path.home()) not in sandbox["filesystem"]["allowRead"]
    assert sandbox["network"]["strictAllowlist"] is True
    assert made["permissions"]["blockReadsOutsideWorkingDirectories"] is True
    assert made["permissions"]["blockWritesOutsideWorkingDirectories"] is True


def test_what_each_profile_adds(program, agent, request_for):
    request = request_for("read")
    made = {}
    tools = {}
    for profile in ["read", "edit", "edit+network"]:
        command = agent.launch(request_for(profile)).command
        made[profile] = settings(command)
        tools[profile] = value(command, "--tools")
    assert tools["read"] == "Bash,Read,Glob,Grep"
    assert tools["edit"] == tools["edit+network"] == "Bash,Read,Glob,Grep,Edit,Write"
    workspace = str(request.workspace)
    assert workspace in made["read"]["sandbox"]["filesystem"]["denyWrite"]
    assert workspace not in made["edit"]["sandbox"]["filesystem"]["denyWrite"]
    assert made["read"]["permissions"]["allow"] == []
    assert made["read"]["sandbox"]["network"]["allowedDomains"] == []
    assert made["edit"]["sandbox"]["network"]["allowedDomains"] == []
    assert made["edit+network"]["sandbox"]["network"]["allowedDomains"] == ["*"]


def test_denied_files_are_closed_to_commands_and_to_tools(program, agent, request_for, tmp_path):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    (workspace / "real.txt").write_text("x")
    (workspace / ".env").symlink_to(workspace / "real.txt")
    denied = [workspace / ".env", Path("(auth)/.env")]
    made = settings(agent.launch(request_for(denied=denied)).command)
    for name in [".env", "real.txt", "(auth)/.env"]:
        assert f"{workspace}/{name}" in made["sandbox"]["filesystem"]["denyRead"]
        assert f"Read(/{workspace}/{name})" in made["permissions"]["deny"]


@pytest.mark.parametrize("name", ["[slug]/.env", "a*.pem", "id_?", "a\\b.key", "!x.pem"])
def test_denied_name_that_could_be_a_pattern_is_refused(program, agent, request_for, name):
    with pytest.raises(ValueError, match="cannot be closed"):
        agent.launch(request_for(denied=[Path(name)]))


def test_what_it_cannot_do_safely_is_refused(program, agent, request_for, monkeypatch):
    with pytest.raises(ValueError, match="without a git repository"):
        agent.launch(request_for("read", common=False))
    with pytest.raises(ValueError, match="no profile named full"):
        agent.launch(request_for("full"))
    with pytest.raises(ValueError, match="not a session ID"):
        agent.launch(request_for(session_id="--continue"))
    monkeypatch.setattr(adapter, "LONGEST_TEMPORARY", 10)
    with pytest.raises(ValueError, match="too long a path"):
        agent.launch(request_for())
    # Not until the person decides so.
    assert agent.confined is False


def test_usual_home_folder_is_short_enough():
    assert len("/Users/twelve-chars/.retep/tmp/1aff2a") > adapter.LONGEST_TEMPORARY
    assert len("/Users/person/.retep/tmp/1aff2a") <= adapter.LONGEST_TEMPORARY


def test_resume_names_the_session(program, agent, request_for):
    assert value(agent.launch(request_for(session_id="0199-abc")).command, "--resume") == "0199-abc"
    assert "--resume" not in agent.launch(request_for()).command


def test_environment_holds_no_secrets(program, agent, request_for, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "do-not-pass")
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "do-not-pass")
    request = request_for()
    launch = agent.launch(request)
    assert "do-not-pass" not in launch.environment.values()
    assert launch.environment["CLAUDE_CODE_TMPDIR"] == str(request.temporary)
    assert launch.environment["DISABLE_AUTOUPDATER"] == "1"
    assert launch.environment["GIT_CONFIG_GLOBAL"] == "/dev/null"
    hidden = settings(launch.command)["sandbox"]["credentials"]["envVars"]
    assert hidden == [
        {"name": "CLAUDE_CODE_MESSAGING_TOKEN", "mode": "deny"},
        {"name": "CLAUDE_CODE_MESSAGING_SOCKET", "mode": "deny"},
    ]
    assert launch.environment["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"


@pytest.mark.parametrize(
    "answer, problem",
    [
        ("2.1.355 (Claude Code)", None),
        ("3.0.0 (Claude Code)", None),
        ("2.1.354 (Claude Code)", "Claude Code 2.1.354 is too old. Retep needs 2.1.355 or newer."),
        ("hello", "Claude Code does not say its version."),
    ],
)
def test_version_is_checked(program, agent, request_for, answer, problem):
    program.write_text(f"#!/bin/sh\necho '{answer}'\n")
    assert agent.available() == problem
    if problem is not None:
        with pytest.raises(ValueError):
            agent.launch(request_for())


def test_missing_program_is_said_in_one_line(agent, monkeypatch):
    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)
    assert agent.available() == "Claude Code is not installed."


def line(kind: str, **values) -> str:
    return json.dumps({"type": kind, "session_id": "0199-abc", **values})


def said(*blocks: dict) -> str:
    return line("assistant", message={"content": list(blocks)})


def result(**changes) -> str:
    values = {
        "subtype": "success",
        "is_error": False,
        "result": json.dumps(REPORT),
        "structured_output": REPORT,
        "usage": {
            "input_tokens": 20,
            "cache_creation_input_tokens": 30,
            "cache_read_input_tokens": 50,
            "output_tokens": 7,
        },
    }
    values.update(changes)
    return line("result", **values)


# The shapes that Claude Code 2.1.355 printed for a real job.
RECORDED = [
    line("system", subtype="init", tools=["Bash"]),
    said({"type": "tool_use", "name": "Bash", "input": {"command": "python3 -m unittest"}}),
    line("rate_limit_event", rate_limit_info={"status": "allowed"}),
    line("user", tool_use_result="Error: Exit code 1\nno tests"),
    said({"type": "thinking", "thinking": ""}, {"type": "text", "text": "I see it."}),
    line("user", tool_use_result={"type": "text", "file": {"filePath": "/w/calc.py"}}),
    said({"type": "tool_use", "name": "Edit", "input": {"file_path": "/w/calc.py"}}),
    line("user", tool_use_result={"filePath": "/w/calc.py", "oldString": "-", "newString": "+"}),
    line("user", tool_use_result={"type": "create", "filePath": "/w/new.py", "content": "x"}),
    line("user", tool_use_result={"stdout": "OK", "stderr": "", "interrupted": False}),
    line("user", tool_use_result="Structured output provided successfully"),
    result(),
]


def test_events_from_recorded_output(agent):
    events = []
    sessions = []
    for one in RECORDED:
        for event in agent.read_line(one):
            events.append((event.kind, event.text, event.data))
        if agent.session_id(one) is not None:
            sessions.append(agent.session_id(one))
    assert events == [
        ("command", "python3 -m unittest", {"exit_code": None, "output": ""}),
        ("message", "I see it.", {}),
        ("file", "/w/calc.py", {"change": "update"}),
        ("file", "/w/new.py", {"change": "add"}),
        ("usage", "100 tokens in, 7 out", {"input_tokens": 100, "output_tokens": 7}),
    ]
    assert sessions == ["0199-abc"]


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "not json",
        "[1]",
        '{"type": "assistant"}',
        '{"type": "assistant", "message": {"content": "text"}}',
        '{"type": "assistant", "message": {"content": [1]}}',
        '{"type": "assistant", "message": {"content": [{"type": "text", "text": 3}]}}',
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}}',
        '{"type": "user"}',
        '{"type": "user", "tool_use_result": [1]}',
        '{"type": "user", "tool_use_result": {"type": "create"}}',
        '{"type": "user", "tool_use_result": {"type": "create", "filePath": 4}}',
        '{"type": "result"}',
        '{"type": "result", "is_error": false, "usage": 3}',
        '{"type": "result", "is_error": true, "result": 3}',
        '{"type": "system", "subtype": "init", "session_id": "--continue"}',
        '{"type": "system", "subtype": "init", "session_id": 4}',
        '{"type": "system", "subtype": "other", "session_id": "0199"}',
    ],
)
def test_unknown_and_broken_lines_are_skipped(agent, broken):
    assert agent.read_line(broken) == []
    assert agent.session_id(broken) is None


def test_failure_of_the_run_is_said(agent):
    [message, usage] = agent.read_line(result(is_error=True, result="You are not signed in."))
    assert (message.kind, message.text) == ("message", "You are not signed in.")
    assert usage.kind == "usage"


def test_failure_without_a_text_is_said(agent):
    data = json.loads(result(is_error=True, subtype="error_max_turns", errors=["Too many turns."]))
    del data["result"]
    [message, usage] = agent.read_line(json.dumps(data))
    assert message.text == "Too many turns." and usage.kind == "usage"
    del data["errors"]
    [message, usage] = agent.read_line(json.dumps(data))
    assert message.text == "Claude Code ended with error_max_turns."


def test_secrets_are_removed_from_events(agent):
    secret = "sk-" + "a1B2" * 8
    [event] = agent.read_line(said({"type": "text", "text": f"The key is {secret}"}))
    assert secret not in event.text


def test_report_is_that_of_the_last_result(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    later = dict(REPORT, outcome="needs_approval", requested_profile="edit+network", reason="Pip.")
    output.write_text("\n".join([result(), "broken", result(structured_output=later)]))
    assert agent.report(output) == Report(
        "needs_approval", "Fixed the bug.", "edit+network", "Pip."
    )


def test_later_done_does_not_replace_a_report(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    trivial = result(structured_output=dict(REPORT, summary="ok"))
    output.write_text(result() + "\n" + trivial)
    assert agent.report(output).summary == "Fixed the bug."
    blocked = result(structured_output=dict(REPORT, outcome="blocked", reason="No access."))
    output.write_text(blocked + "\n" + trivial)
    assert agent.report(output).outcome == "blocked"


@pytest.mark.parametrize(
    "changes",
    [
        {"is_error": True},
        {"is_error": None},
        {"structured_output": None},
        {"structured_output": "done"},
        {"structured_output": {"outcome": "done"}},
        {"structured_output": dict(REPORT, outcome="great")},
        {"structured_output": dict(REPORT, requested_profile="full")},
    ],
)
def test_no_report_without_a_valid_one(agent, tmp_path, changes):
    output = tmp_path / "output.jsonl"
    output.write_text(result() + "\n" + result(**changes))
    assert agent.report(output) is None
    assert agent.report(tmp_path / "missing") is None


def test_a_failed_run_says_why(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    output.write_text(result(is_error=True, result="You are not signed in.") + "\n")
    assert agent.failure(output) == "You are not signed in."
    output.write_text(result() + "\n")
    assert agent.failure(output) is None


def test_a_model_is_the_value_of_its_option(program, agent, request_for):
    request = request_for(session_id="s-1")
    assert "--model" not in agent.launch(request).command
    request.model = "opus[1m]"
    command = agent.launch(request).command
    assert value(command, "--model") == "opus[1m]" and value(command, "--resume") == "s-1"
    request.model = "--settings"
    with pytest.raises(ValueError, match="not the name of a model"):
        agent.launch(request)
