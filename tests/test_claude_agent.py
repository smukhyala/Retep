"""The Claude Code job adapter. No test runs a real Claude Code."""

import json
from pathlib import Path

import pytest

from retep import claude_cli, codex_cli, tokens
from retep.agents import base
from retep.agents import claude as adapter
from retep.agents.base import LaunchRequest
from retep.models import Report
from retep.tokens import Tokens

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


@pytest.mark.parametrize("profile", ["read", "edit", "edit+network"])
def test_only_the_jobs_own_short_folder_is_open(program, agent, request_for, profile):
    request = request_for(profile)
    # The true place, so that the rules are those for the real path. Nothing is made there.
    request.temporary = Path("/private/tmp/r4294967295/1aff2a")
    files = settings(agent.launch(request).command)["sandbox"]["filesystem"]
    assert files["denyRead"] == ["/"]
    assert files["allowWrite"] == [str(request.temporary)]
    opened = []
    for text in files["allowRead"]:
        path = Path(text)
        assert not Path("/private/tmp").is_relative_to(path), "it would open all of the shared folder"
        assert not Path("/tmp").is_relative_to(path)
        if path.is_relative_to("/private/tmp") or path.is_relative_to("/tmp"):
            opened.append(path)
    assert opened == [request.temporary]
    for text in files["denyWrite"]:
        assert not request.temporary.is_relative_to(text)


def test_only_claude_needs_a_short_folder():
    assert base.get_agent("claude").longest_temporary == 33
    assert base.get_agent("codex").longest_temporary is None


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


def test_developer_tools_are_named_so_that_make_can_start(program, agent, request_for, monkeypatch, tmp_path):
    # In the sandbox, the programs in /usr/bin that only start them cannot look for them.
    tools = tmp_path / "tools"
    monkeypatch.setattr(codex_cli, "DEVELOPER_TOOLS", tools)
    assert "DEVELOPER_DIR" not in agent.launch(request_for()).environment
    # What is left of a removed one would keep them from looking elsewhere.
    (tools / "usr" / "lib").mkdir(parents=True)
    assert "DEVELOPER_DIR" not in agent.launch(request_for()).environment
    (tools / "usr" / "lib" / "libxcrun.dylib").touch()
    launch = agent.launch(request_for())
    assert launch.environment["DEVELOPER_DIR"] == str(tools)
    open_paths = settings(launch.command)["sandbox"]["filesystem"]["allowRead"]
    assert str(tools) in open_paths
    # /var is a link to /private/var, where every program keeps its data.
    for path in ["/var", "/private/var", "/private"]:
        assert path not in open_paths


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
        '{"type": "user", "message": 3}',
        '{"type": "user", "message": {"content": "text"}}',
        '{"type": "user", "message": {"content": [1, null]}}',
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


def step(message_id: str, new: int, written: int, read: int, output: int, parent=None) -> str:
    """One line of a message. Claude Code prints one for each block, all with the same usage."""
    usage = {
        "input_tokens": new,
        "cache_creation_input_tokens": written,
        "cache_read_input_tokens": read,
        "output_tokens": output,
    }
    message = {"id": message_id, "content": [], "usage": usage}
    return line("assistant", message=message, parent_tool_use_id=parent)


def write(output, *lines: str) -> None:
    output.write_text("".join(one + "\n" for one in lines))


def test_claude_counts_each_message_once(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    assert agent.tokens(output, "s", False) is None
    write(output, line("system", subtype="init"))
    assert agent.tokens(output, "s", False) is None
    write(output, line("system", subtype="init"), *[step("m1", 2, 56733, 20701, 565)] * 3)
    assert agent.tokens(output, "s", False) == Tokens(57300, 20701)
    # The same message goes on after the last look, and another one follows.
    with open(output, "a") as handle:
        handle.write(step("m1", 2, 56733, 20701, 570) + "\n")
        handle.write(step("m2", 3, 100, 77434, 7) + "\n")
    assert agent.tokens(output, "s", False) == Tokens(57305 + 110, 20701 + 77434)
    # As a restarted Retep reads it, and one that was stopped without a result.
    assert agent.tokens(output, "s", True) == Tokens(57415, 98135)
    assert agent.tokens(output, "s", True) == Tokens(57415, 98135)


def test_claudes_final_result_replaces_the_running_count(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    # Until the result, only a placeholder is known of what a message put out.
    write(output, step("m1", 10, 15, 20, 1), step("m2", 10, 15, 30, 1))
    assert agent.tokens(output, "s", False) == Tokens(52, 50)
    # The last line may lack its newline.
    output.write_text(output.read_text() + result())
    assert agent.tokens(output, "s", True) == Tokens(57, 50)


def test_a_result_covers_its_own_turn_and_no_subagent(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    lines = [step("m1", 1, 1, 1, 1), step("sub", 4, 5, 6, 1, parent="toolu_1"), result()]
    write(output, *lines)
    assert agent.tokens(output, "s", True) == Tokens(57 + 10, 50 + 6)
    write(output, *lines, step("m3", 2, 3, 4, 1))
    assert agent.tokens(output, "s", True) == Tokens(67 + 6, 56 + 4)
    write(output, *lines, step("m3", 2, 3, 4, 1), result())
    assert agent.tokens(output, "s", True) == Tokens(67 + 57, 56 + 50)


def test_an_empty_result_after_a_crash_does_not_replace_the_count(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    empty = {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": 0,
    }
    write(output, step("m1", 10, 15, 20, 1), result(is_error=True, usage=empty))
    assert agent.tokens(output, "s", True) == Tokens(26, 20)


def test_claudes_usage_in_a_new_form_is_never_guessed_at(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    odd = json.loads(step("m1", 10, 15, 20, 1))
    odd["message"]["usage"]["input_tokens"] = "many"
    nameless = json.loads(step("m1", 10, 15, 20, 1))
    del nameless["message"]["id"]
    for one in (json.dumps(odd), json.dumps(nameless), line("assistant", message=3), result(usage=3)):
        write(output, step("m0", 1, 1, 1, 1), one)
        with pytest.raises(ValueError, match="form"):
            agent.tokens(output, "s", True)
    # What a result covers need not be known message by message.
    write(output, json.dumps(odd), result())
    assert agent.tokens(output, "s", True) == Tokens(57, 50)


def usage_of(new: int, written: int, read: int, output: int) -> dict:
    return {
        "input_tokens": new,
        "cache_creation_input_tokens": written,
        "cache_read_input_tokens": read,
        "output_tokens": output,
    }


def partial(event: dict, parent=None, session="0199-abc") -> str:
    """A line that --include-partial-messages adds, in the form of Claude Code 2.1.358."""
    values = {"type": "stream_event", "event": event, "session_id": session}
    return json.dumps({**values, "parent_tool_use_id": parent}, separators=(",", ":"))


def begun(message_id: str, *usage: int, **stream) -> str:
    message = {"id": message_id, "content": [], "usage": usage_of(*usage)}
    return partial({"type": "message_start", "message": message}, **stream)


def ended(*usage: int, **stream) -> str:
    delta = {"stop_reason": "tool_use"}
    return partial({"type": "message_delta", "delta": delta, "usage": usage_of(*usage)}, **stream)


def written(text: str) -> str:
    delta = {"type": "text_delta", "text": text}
    return partial({"type": "content_block_delta", "index": 0, "delta": delta})


# A real run of two messages. Its result has 4, 329, 40012 and 414.
STREAMED = [
    line("system", subtype="init"),
    begun("m1", 2, 0, 20006, 20),
    written("a"),
    step("m1", 2, 0, 20006, 20),
    step("m1", 2, 0, 20006, 20),
    ended(2, 0, 20006, 161),
    partial({"type": "message_stop"}),
    begun("m2", 2, 329, 20006, 2),
    step("m2", 2, 329, 20006, 2),
    written("b"),
    step("m2", 2, 329, 20006, 2),
    ended(2, 329, 20006, 253),
    partial({"type": "message_stop"}),
]


def test_what_a_message_put_out_is_counted_when_it_ends(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    found = []
    text = ""
    for one in STREAMED:
        # Each line comes in two halves, with a look after each.
        for part in (one[:40], one[40:] + "\n"):
            text += part
            output.write_text(text)
            count = agent.tokens(output, "s", False)
            if count is not None and (not found or found[-1] != count):
                found.append(count)
    assert found == [
        Tokens(22, 20006),
        Tokens(163, 20006),
        Tokens(163 + 333, 40012),
        Tokens(163 + 584, 40012),
    ]
    # The same after a restart, and by the vendor's own sum.
    assert agent.tokens(output, "s", True) == Tokens(4 + 329 + 414, 40012)
    output.write_text(text + result(usage=usage_of(4, 329, 40012, 414)))
    assert agent.tokens(output, "s", True) == Tokens(4 + 329 + 414, 40012)


def test_the_end_of_a_message_counts_whatever_the_placeholder_was(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    write(output, begun("m1", 2, 0, 9, 20), ended(2, 0, 9, 5), step("m1", 2, 0, 9, 20))
    assert agent.tokens(output, "s", True) == Tokens(7, 9)


def test_the_end_of_a_message_belongs_to_the_last_one_of_its_stream(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    write(
        output,
        begun("m1", 1, 0, 10, 1),
        begun("sub", 2, 0, 20, 1, parent="toolu_1"),
        begun("other", 3, 0, 30, 1, parent="toolu_2"),
        step("silent", 4, 0, 40, 1, parent="toolu_3"),
        ended(1, 0, 10, 100),
        ended(2, 0, 20, 200, parent="toolu_1"),
        # Of a stream that nothing is known of.
        ended(9, 9, 9, 9, session="0199-def"),
    )
    assert agent.tokens(output, "s", False) == Tokens(101 + 202 + 4 + 5, 100)
    with output.open("a") as handle:
        handle.write(result(usage=usage_of(1, 0, 10, 100)) + "\n")
    assert agent.tokens(output, "s", False) == Tokens(101 + 202 + 4 + 5, 100)


def test_an_end_that_gives_only_the_output_leaves_the_input(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    usage = {"output_tokens": 50, "input_tokens": None}
    write(output, begun("m1", 2, 3, 9, 1), partial({"type": "message_delta", "usage": usage}))
    assert agent.tokens(output, "s", False) == Tokens(55, 9)


@pytest.mark.parametrize("usage", [{"output_tokens": "many"}, {"output_tokens": 10**30}, None, 3])
def test_an_odd_end_of_a_message_is_ignored_and_noted_once(agent, tmp_path, caplog, usage):
    output = tmp_path / "output.jsonl"
    odd = partial({"type": "message_delta", "usage": usage})
    write(output, begun("m1", 2, 3, 9, 1), odd, step("m1", 2, 3, 9, 4), begun("m2", 1, 1, 1, 1), odd)
    assert agent.tokens(output, "s", False) == Tokens(9 + 3, 10)
    with output.open("a") as handle:
        handle.write(ended(1, 1, 1, 50) + "\n" + begun("m3", 1, 1, 1, 1) + "\n" + odd + "\n")
    assert agent.tokens(output, "s", False) == Tokens(9 + 52 + 3, 11)
    assert len(caplog.records) == 1 and "many" not in caplog.text


def test_nothing_is_kept_of_a_run_that_is_over(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    agent.tokens(output, "s", False)
    assert output in agent._runs
    agent.forget(output)
    agent.forget(output)
    assert output not in agent._runs


def test_a_sum_that_no_agent_can_reach_is_an_unknown_form(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    write(output, step("m1", tokens.LIMIT, 0, 0, 0), step("m2", 1, 0, 0, 0))
    with pytest.raises(ValueError, match="form"):
        agent.tokens(output, "s", True)


def test_partial_lines_are_nothing_to_all_other_readers(agent, tmp_path, monkeypatch):
    output = tmp_path / "output.jsonl"
    refused = line("rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": 1e9})
    words = "You've hit your usage limit"
    streamed = [one for one in STREAMED if one.startswith('{"type":"stream_event"')]
    streamed.append(written(words))
    parsed = []
    parse = adapter.parse_object
    monkeypatch.setattr(adapter, "parse_object", lambda text: parsed.append(text) or parse(text))
    for one in streamed:
        assert agent.read_line(one) == [] and agent.session_id(one) is None
    write(output, *streamed)
    assert agent.report(output) is None and agent.failure(output) is None
    assert agent.used_up(output) is None
    write(output, *streamed, refused, result(), *streamed)
    assert agent.report(output) is not None and agent.failure(output) is None
    for text in parsed:
        assert not text.startswith('{"type":"stream_event"'), "too many to parse them each time"


def test_a_job_asks_for_the_usage_of_each_message(program, agent, request_for):
    for session_id in (None, "0199-abc"):
        command = agent.launch(request_for(session_id=session_id)).command
        assert command.count("--include-partial-messages") == 1


def tool_ended(block: dict, use="absent") -> str:
    values = {"message": {"content": [{"type": "tool_result", "tool_use_id": "t1", **block}]}}
    if use != "absent":
        values["tool_use_result"] = use
    return line("user", **values)


RAN = {"stdout": "", "stderr": "", "interrupted": False}


@pytest.mark.parametrize(
    "block, use, code",
    [
        ({"is_error": False, "content": "ok"}, "absent", 0),
        ({"is_error": False, "content": "ok"}, RAN, 0),
        ({"is_error": True, "content": "Exit code 2\nno tests"}, "Error: Exit code 2\nno tests", 2),
        ({"is_error": True, "content": [{"type": "text", "text": "Exit code 2\nx"}]}, "absent", 2),
        ({"is_error": True, "content": "It was blocked."}, "Error: It was blocked.", 1),
        ({"is_error": True, "content": "Exit code 0"}, "absent", 1),
        ({"is_error": True}, "absent", 1),
        # These did not end by themselves, or not in a way that can be told.
        ({"is_error": True, "content": "Exit code 143\nCommand timed out after 2m 0s"}, "absent", None),
        ({"is_error": False, "content": ""}, {**RAN, "interrupted": True}, None),
        ({"is_error": False, "content": ""}, {**RAN, "backgroundTaskId": "b1"}, None),
        ({"is_error": False, "content": "Command running in background with ID: b1"}, "absent", None),
        (
            {"is_error": False, "content": "Command was moved to the background (ID: b1) after 9s."},
            "absent",
            None,
        ),
        # Claude Code takes an exit code 1 of grep for no error, also after "pytest &&".
        (
            {"is_error": False, "content": ""},
            {**RAN, "returnCodeInterpretation": "No matches found"},
            None,
        ),
    ],
)
def test_claude_says_how_a_command_ended(agent, block, use, code):
    asked = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make test"}}
    [command] = agent.read_line(said(asked))
    assert command.data == {"exit_code": None, "output": "", "id": "t1"}
    [end] = agent.read_line(tool_ended(block, use))
    assert (end.kind, end.text, end.data) == ("command_end", "", {"id": "t1", "exit_code": code})


@pytest.mark.parametrize(
    "block, use",
    [
        ({"content": "ok"}, "absent"),
        ({"is_error": None, "content": "ok"}, "absent"),
        ({"is_error": False, "tool_use_id": 3}, "absent"),
        ({"is_error": False, "type": "text"}, "absent"),
        # Another tool, which ran no command.
        ({"is_error": False, "content": "x"}, {"type": "text", "file": {"filePath": "/w/a.py"}}),
    ],
)
def test_what_tells_no_end_of_a_command(agent, block, use):
    assert agent.read_line(tool_ended(block, use)) == []


def test_a_changed_file_is_still_told(agent):
    use = {"type": "create", "filePath": "/w/new.py", "content": "x"}
    [event] = agent.read_line(tool_ended({"is_error": False, "content": "x"}, use))
    assert (event.kind, event.text) == ("file", "/w/new.py")
