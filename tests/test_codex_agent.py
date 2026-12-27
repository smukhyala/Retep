"""The Codex job adapter. No test runs a real Codex."""

import json
import time
import tomllib
from pathlib import Path

import pytest

from retep import codex_cli
from retep.agents import base
from retep.agents.base import LaunchRequest, base_environment, build_prompt
from retep.models import Report

ALLOWED = ["PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "SHELL", "TERM"]


def make_folder(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


@pytest.fixture
def codex(monkeypatch) -> Path:
    releases = Path.home() / ".codex" / "packages" / "standalone" / "releases"
    program = releases / "0.173.0" / "bin" / "codex"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    monkeypatch.setattr(codex_cli, "find_codex", lambda: program.resolve())
    return program.resolve()


@pytest.fixture
def agent():
    return base.get_agent("codex")


@pytest.fixture
def request_for(tmp_path):
    def make(profile="edit", session_id=None, denied=None, common=True):
        common_dir = None
        if common:
            common_dir = make_folder(tmp_path / "project" / ".git")
        if denied is None:
            denied = []
        return LaunchRequest(
            workspace=make_folder(tmp_path / "workspace"),
            temporary=make_folder(tmp_path / "temporary"),
            common_dir=common_dir,
            profile=profile,
            schema=tmp_path / "schema.json",
            session_id=session_id,
            denied=denied,
            mark=make_folder(tmp_path / "attempt" / "sandbox-mark"),
        )

    return make


def settings(command: list[str]) -> dict:
    lines = []
    for index, part in enumerate(command):
        if part == "-c":
            lines.append(command[index + 1])
    return tomllib.loads("\n".join(lines))["permissions"]["retep"]


def test_limits_match_the_trial(codex, agent, request_for, tmp_path, monkeypatch):
    local = make_folder(tmp_path / "usr-local")
    bin_folder = make_folder(local / "bin")
    certificates = make_folder(local / "etc" / "ca-certificates")
    make_folder(local / "var")
    developer = make_folder(tmp_path / "CommandLineTools")
    python = make_folder(Path.home() / ".local" / "share" / "uv" / "python")
    monkeypatch.setattr(codex_cli, "PACKAGE_PREFIXES", [local, tmp_path / "no-homebrew"])
    monkeypatch.setattr(codex_cli, "DEVELOPER_TOOLS", developer)
    request = request_for()
    launch = agent.launch(request)
    standalone = (Path.home() / ".codex" / "packages" / "standalone").resolve()
    assert settings(launch.command)["filesystem"] == {
        ":minimal": "read",
        str(codex.parent.parent): "read",
        str(standalone): "read",
        str(python): "read",
        str(developer): "read",
        str(bin_folder): "read",
        str(certificates): "read",
        str(request.common_dir): "read",
        str(request.mark): "read",
        str(request.temporary): "write",
        "/tmp": "deny",
        "/private/tmp": "deny",
        ":workspace_roots": {".": "write"},
    }
    temporary = str(request.temporary)
    assert launch.environment["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert launch.environment["GIT_CONFIG_NOSYSTEM"] == "1"
    assert launch.environment["TMPDIR"] == temporary
    assert launch.environment["XDG_CONFIG_HOME"] == temporary + "/config"
    assert launch.environment["npm_config_cache"] == temporary + "/npm"


def test_job_command_is_the_strict_one(codex, agent, request_for):
    request = request_for()
    command = agent.launch(request).command
    assert command[0] == str(codex)
    assert command[1:3] == ["exec", "--ignore-user-config"]
    assert command[command.index("--output-schema") + 1] == str(request.schema)
    assert "--ephemeral" not in command and "resume" not in command
    assert command[-1] == "-"
    resumed = agent.launch(request_for(session_id="thread-7")).command
    assert resumed[-3:] == ["resume", "thread-7", "-"]


def test_without_a_repository_no_git_data_is_opened(codex, agent, request_for, tmp_path):
    table = settings(agent.launch(request_for("read", common=False)).command)["filesystem"]
    for key in table:
        assert not key.endswith(".git")


def test_shared_temporary_folder_is_denied(codex, agent, request_for):
    for profile in ["read", "edit", "edit+network"]:
        table = settings(agent.launch(request_for(profile)).command)["filesystem"]
        assert table["/tmp"] == "deny" and table["/private/tmp"] == "deny"


@pytest.mark.parametrize(
    "profile, enabled", [("read", False), ("edit", False), ("edit+network", True)]
)
def test_network_only_with_edit_network(codex, agent, request_for, profile, enabled):
    command = agent.launch(request_for(profile)).command
    assert settings(command)["network"] == {"enabled": enabled}


def test_read_profile_cannot_write_the_workspace(codex, agent, request_for):
    request = request_for("read")
    table = settings(agent.launch(request).command)["filesystem"]
    assert table[":workspace_roots"] == {".": "read"}
    writable = []
    for key, value in table.items():
        if value == "write":
            writable.append(key)
    assert writable == [str(request.temporary)]


def test_unknown_profile_is_refused(codex, agent, request_for):
    with pytest.raises(ValueError):
        agent.launch(request_for("full"))


def test_denied_files_are_listed(codex, agent, request_for, tmp_path):
    workspace = make_folder(tmp_path / "workspace")
    (workspace / "real.txt").write_text("x")
    (workspace / ".env").symlink_to(workspace / "real.txt")
    denied = [workspace / ".env", Path("keys/server.pem")]
    table = settings(agent.launch(request_for("read", denied=denied)).command)["filesystem"]
    assert table[str(workspace / ".env")] == "deny"
    assert table[str(workspace / "real.txt")] == "deny"
    assert table[str(workspace / "keys" / "server.pem")] == "deny"


@pytest.mark.parametrize("name", ["[slug]/.env", "a*.pem", "id_?"])
def test_denied_name_that_codex_could_take_for_a_pattern_is_refused(
    codex, agent, request_for, tmp_path, name
):
    """Codex might then leave the file open, so nothing is launched."""
    with pytest.raises(ValueError, match="cannot be closed") as caught:
        agent.launch(request_for("read", denied=[tmp_path / "workspace" / name]))
    assert name in str(caught.value) and "\n" not in str(caught.value)


def test_no_bypass_or_danger_flag_ever(codex, agent, request_for):
    for profile in ["read", "edit", "edit+network"]:
        for session_id in [None, "thread-7"]:
            command = agent.launch(request_for(profile, session_id)).command
            assert 'default_permissions="retep"' in command
            for part in command:
                # Flags and setting names. The paths in values name this test.
                if not part.startswith("/"):
                    word = part.split("=")[0]
                    assert "bypass" not in word and "danger" not in word
                assert part not in ["--sandbox", "-s", "--full-auto", "--yolo"]


def test_environment_leaves_out_other_variables(codex, agent, request_for, monkeypatch):
    for name in ALLOWED:
        monkeypatch.setenv(name, "value-" + name)
    monkeypatch.setenv("SECRET_TOKEN", "do-not-pass")
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-pass")
    expected = {}
    for name in ALLOWED:
        expected[name] = "value-" + name
    assert base_environment() == expected
    environment = agent.launch(request_for()).environment
    assert "do-not-pass" not in environment.values()
    monkeypatch.delenv("LC_ALL")
    assert "LC_ALL" not in base_environment()


def test_missing_codex_is_said_in_one_line(agent, request_for, monkeypatch):
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    assert agent.available() == "Codex is not installed."
    with pytest.raises(ValueError, match="not installed"):
        agent.launch(request_for())


def test_installed_codex_is_available(codex, agent):
    assert agent.available() is None


def line(kind: str, **values) -> str:
    return json.dumps({"type": kind, **values})


def item(kind: str, item_type: str, **values) -> str:
    return line(kind, item={"id": "item_1", "type": item_type, **values})


def report_text(**changes) -> str:
    values = {
        "outcome": "done",
        "summary": "Fixed the bug.",
        "requested_profile": None,
        "reason": None,
    }
    values.update(changes)
    return json.dumps(values)


RECORDED = [
    line("thread.started", thread_id="0199-abc"),
    line("turn.started"),
    item(
        "item.started",
        "command_execution",
        command="pytest -q",
        aggregated_output="",
        exit_code=None,
        status="in_progress",
    ),
    item(
        "item.completed",
        "command_execution",
        command="pytest -q",
        aggregated_output="1 passed\n",
        exit_code=0,
        status="completed",
    ),
    item(
        "item.completed",
        "file_change",
        changes=[{"path": "calc.py", "kind": "update"}, {"path": "new.py", "kind": "add"}],
        status="completed",
    ),
    item("item.completed", "agent_message", text=report_text()),
    line("turn.completed", usage={"input_tokens": 120, "output_tokens": 30}),
]


def events_of(agent, lines):
    result = []
    for one in lines:
        for event in agent.read_line(one):
            result.append((event.kind, event.text, event.data))
    return result


def test_events_from_recorded_output(agent):
    assert events_of(agent, RECORDED) == [
        ("command", "pytest -q", {"exit_code": 0, "output": "1 passed\n"}),
        ("file", "calc.py", {"change": "update"}),
        ("file", "new.py", {"change": "add"}),
        ("message", "Fixed the bug.", {}),
        ("usage", "120 tokens in, 30 out", {"input_tokens": 120, "output_tokens": 30}),
    ]
    sessions = []
    for one in RECORDED:
        if agent.session_id(one) is not None:
            sessions.append(agent.session_id(one))
    assert sessions == ["0199-abc"]


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "not json",
        "[1]",
        '"text"',
        "[" * 100000,
        '{"type": "other"}',
        '{"type": "item.completed"}',
        '{"type": "item.completed", "item": 3}',
        '{"type": "item.completed", "item": {"type": "reasoning", "text": "hm"}}',
        '{"type": "item.completed", "item": {"type": "agent_message", "text": 3}}',
        '{"type": "item.completed", "item": {"type": "command_execution"}}',
        '{"type": "item.completed", "item": {"type": "file_change", "changes": [1, {}]}}',
        '{"type": "item.completed", "item": {"type": "file_change", "changes": 1}}',
        '{"type": "turn.completed", "usage": {"input_tokens": "many"}}',
        '{"type": "thread.started"}',
        '{"type": "thread.started", "thread_id": "--last"}',
        '{"type": "thread.started", "thread_id": 4}',
    ],
)
def test_unknown_and_broken_lines_are_skipped(agent, broken):
    assert agent.read_line(broken) == []
    assert agent.session_id(broken) is None


def test_a_failed_file_change_is_not_an_event(agent):
    changes = [{"path": "calc.py", "kind": "update"}]
    failed = item("item.completed", "file_change", changes=changes, status="failed")
    assert agent.read_line(failed) == []


def test_report_is_the_last_agent_message(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    lines = [
        item("item.completed", "agent_message", text=report_text(summary="Early.")),
        "broken",
        item(
            "item.completed",
            "agent_message",
            text=report_text(
                outcome="needs_approval",
                summary="Needs the network. token=abc123",
                requested_profile="edit+network",
                reason="To install.",
            ),
        ),
        line("turn.completed", usage={}),
    ]
    output.write_text("\n".join(lines) + "\n")
    assert agent.report(output) == Report(
        "needs_approval", "Needs the network. token=[redacted]", "edit+network", "To install."
    )


@pytest.mark.parametrize(
    "text",
    [
        "I am done.",
        "[1]",
        '{"outcome": "done", "summary": "x"}',
        report_text(outcome="finished"),
        report_text(summary=None),
        report_text(requested_profile="full"),
        report_text(reason=4),
        report_text(extra="field"),
    ],
)
def test_missing_or_invalid_report_is_none(agent, tmp_path, text):
    output = tmp_path / "output.jsonl"
    valid = item("item.completed", "agent_message", text=report_text())
    last = item("item.completed", "agent_message", text=text)
    output.write_text(valid + "\n" + last + "\n")
    assert agent.report(output) is None


def test_output_without_a_message_or_without_a_file_has_no_report(agent, tmp_path):
    assert agent.report(tmp_path / "gone.jsonl") is None
    output = tmp_path / "output.jsonl"
    output.write_bytes(b"\xff\xfe not json\n")
    assert agent.report(output) is None


def test_event_text_is_redacted_and_bounded(agent):
    secret = "sk-" + "a1" * 20
    long = "x " * 3000
    lines = [
        item("item.completed", "agent_message", text=secret + " " + long),
        item(
            "item.completed",
            "command_execution",
            command="echo " + secret + " " + long,
            aggregated_output=long + " token=hunter2 the end",
            exit_code=1,
        ),
        item("item.completed", "file_change", changes=[{"path": "p/" + long, "kind": "delete"}]),
    ]
    events = events_of(agent, lines)
    assert len(events) == 3
    for kind, text, data in events:
        assert len(text) == 4000
        assert secret not in text
    assert events[0][1].startswith("[redacted] x")
    output = events[1][2]["output"]
    assert len(output) == 4000 and "hunter2" not in output
    # The end of a command's output says how it ended.
    assert output.endswith("the end")


def test_text_that_is_not_valid_unicode_can_still_be_stored(agent, tmp_path):
    """JSON can name half a character, which neither a file nor the database accepts."""
    half = "a \ud800 b"
    lines = [
        item("item.completed", "agent_message", text=half),
        item("item.completed", "command_execution", command=half, aggregated_output=half),
        item("item.completed", "file_change", changes=[{"path": half, "kind": "add"}]),
    ]
    events = events_of(agent, lines)
    assert len(events) == 3
    for kind, text, data in events:
        assert text == "a ? b"
    assert events[1][2]["output"] == "a ? b"
    output = tmp_path / "output.jsonl"
    report = report_text(outcome="blocked", summary=half, reason=half)
    output.write_text(item("item.completed", "agent_message", text=report) + "\n")
    assert agent.report(output) == Report("blocked", "a ? b", None, "a ? b")
    assert agent.session_id(line("thread.started", thread_id=half)) is None


def test_prompt_gives_the_task_and_the_rules(tmp_path):
    from conftest import make_project

    project = make_project(tmp_path / "app")
    prompt = build_prompt("Fix the tests", project, ["AGENTS.md", "README.md"])
    for part in [
        "Fix the tests",
        "unattended",
        "isolated copy",
        "Do not commit or push",
        "AGENTS.md",
        "README.md",
        "information",
        "widen your permissions",
        "needs_approval",
        "edit+network",
        "null",
    ]:
        assert part in prompt
    folder = make_project(tmp_path / "notes", kind="folder")
    prompt = build_prompt("Summarise", folder, [])
    assert "isolated copy" not in prompt
    assert "none" in prompt


def test_report_reads_as_words_in_the_log(agent):
    text = report_text(
        outcome="needs_approval",
        summary="Planned the install.",
        requested_profile="edit+network",
        reason="The package is online.",
    )
    events = events_of(agent, [item("item.completed", "agent_message", text=text)])
    assert events == [("message", "Planned the install.\nReason: The package is online.", {})]


def test_hostile_output_does_not_hold_up_the_reader(agent):
    one = item("item.completed", "command_execution", command="x", aggregated_output="-eyJ" * 250_000)
    started = time.monotonic()
    assert len(agent.read_line(one)) == 1
    assert time.monotonic() - started < 5


def test_a_failed_turn_says_why(agent, tmp_path):
    output = tmp_path / "output.jsonl"
    failed = line("turn.failed", error={"message": "You've hit your usage limit."})
    lines = [line("thread.started", thread_id="t1"), line("error", message="Reconnecting 1/5")]
    output.write_text("\n".join([*lines, line("turn.completed", usage={})]) + "\n")
    assert agent.failure(output) is None
    output.write_text("\n".join([*lines, failed]) + "\n")
    assert agent.failure(output) == "You've hit your usage limit."
    [event] = agent.read_line(failed)
    assert (event.kind, event.text) == ("message", "You've hit your usage limit.")
    assert agent.read_line(line("turn.failed", error="odd")) == []
    assert agent.failure(tmp_path / "missing") is None


def test_a_model_is_one_setting_and_never_an_option(codex, agent, request_for):
    for session_id in [None, "thread-7"]:
        request = request_for(session_id=session_id)
        assert "model=" not in " ".join(agent.launch(request).command)
        request.model = "gpt-5.2-codex"
        command = agent.launch(request).command
        place = command.index('model="gpt-5.2-codex"')
        assert command[place - 1] == "-c" and command[-1] == "-"
        assert session_id is None or place < command.index("resume")
        request.model = "--yolo"
        with pytest.raises(ValueError, match="not the name of a model"):
            agent.launch(request)
