"""The Codex job adapter. No test runs a real Codex."""

import json
import time
import tomllib
from datetime import date, timedelta
from pathlib import Path

import pytest

from retep import codex_cli
from retep.agents import base
from retep.agents import codex as codex_agent
from retep.agents.base import LaunchRequest, base_environment, build_prompt
from retep.models import Report
from retep.tokens import Tokens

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


SESSION = "0199-abc"


def usage(read: int, cached: int, output: int) -> dict:
    return {
        "input_tokens": read,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": 0,
        "output_tokens": output,
        "reasoning_output_tokens": 0,
    }


def counted(read: int, cached: int, output: int) -> str:
    """A line of a session file, in the form that Codex 0.173 writes."""
    total = dict(usage(read, cached, output), total_tokens=read + output)
    info = {"total_token_usage": total, "last_token_usage": total}
    return line("event_msg", payload={"type": "token_count", "info": info, "rate_limits": None})


def session_file(*lines: str, home: Path | None = None, days_ago: int = 0) -> Path:
    day = date.today() - timedelta(days=days_ago)
    folder = (home or Path.home() / ".codex") / "sessions" / day.strftime("%Y/%m/%d")
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"rollout-{day}T09-38-45-{SESSION}.jsonl"
    file.write_text("".join(one + "\n" for one in lines))
    return file


def append(file: Path, text: str) -> None:
    with open(file, "a") as handle:
        handle.write(text)


@pytest.fixture
def output(tmp_path) -> Path:
    """The output of an attempt whose turn has completed."""
    file = tmp_path / "output.jsonl"
    file.write_text(line("turn.completed", usage=usage(99070, 75877, 627)) + "\n")
    return file


def test_codex_reads_the_latest_count_while_it_runs(agent, output):
    file = session_file(
        line("session_meta", payload={"id": SESSION}),
        counted(16033, 0, 113),
        line("response_item", payload={"type": "message", "text": "about token_count"}),
        counted(34086, 16030, 207),
        line("event_msg", payload={"type": "token_count", "info": None}),
    )
    assert agent.tokens(output, SESSION, False) == Tokens(34086 - 16030 + 207, 16030)
    # A line that is still being written waits for the next look.
    later = counted(54109, 34080, 323) + "\n"
    append(file, later[:80])
    assert agent.tokens(output, SESSION, False) == Tokens(18263, 16030)
    append(file, later[80:])
    assert agent.tokens(output, SESSION, False) == Tokens(54109 - 34080 + 323, 34080)


def test_a_session_file_is_looked_up_once_and_read_only_where_it_grew(agent, output, monkeypatch):
    file = session_file(counted(100, 0, 1))
    looked = []
    find = codex_agent._session_file

    def finding(session, days):
        looked.append(session)
        return find(session, days)

    monkeypatch.setattr(codex_agent, "_session_file", finding)
    agent.tokens(output, SESSION, False)
    # What was read before is no longer looked at.
    file.write_text("x" * (file.stat().st_size - 1) + "\n" + counted(200, 0, 2) + "\n")
    assert agent.tokens(output, SESSION, False) == Tokens(202, 0)
    assert looked == [SESSION]


def test_without_a_session_file_codex_counts_at_the_end(agent, output):
    assert agent.tokens(output, SESSION, False) is None
    assert agent.tokens(output, None, False) is None
    assert agent.tokens(output, SESSION, True) == Tokens(23820, 75877)
    assert agent.tokens(output, None, True) == Tokens(23820, 75877)
    assert agent.tokens(output.with_name("gone"), SESSION, True) is None


def test_a_codex_that_was_stopped_is_counted_from_its_session_file(agent, output):
    output.write_text(line("turn.started") + "\n")
    session_file(counted(100, 60, 5))
    assert agent.tokens(output, SESSION, True) == Tokens(45, 60)


def test_a_session_file_can_come_later_move_and_be_gone(agent, output):
    assert agent.tokens(output, SESSION, False) is None
    file = session_file(counted(100, 60, 5))
    assert agent.tokens(output, SESSION, False) == Tokens(45, 60)
    file.unlink()
    assert agent.tokens(output, SESSION, False) == Tokens(45, 60)
    session_file(counted(100, 60, 5), counted(300, 200, 9), days_ago=1)
    assert agent.tokens(output, SESSION, False) == Tokens(109, 200)


def test_the_folder_that_the_person_set_for_codex_is_searched_too(agent, output, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "elsewhere"))
    session_file(counted(100, 60, 5))
    # Jobs do not get CODEX_HOME, so theirs are in the usual folder.
    assert agent.tokens(output, SESSION, False) == Tokens(45, 60)
    session_file(counted(300, 200, 9), home=tmp_path / "elsewhere")
    assert agent.tokens(output.with_name("other"), SESSION, False) == Tokens(109, 200)


@pytest.mark.parametrize(
    "changes",
    [
        {"input_tokens": "many"},
        {"cached_input_tokens": None},
        {"output_tokens": 1.5},
        {"cached_input_tokens": 1000},
    ],
)
def test_a_count_in_a_new_form_is_never_guessed_at(agent, output, changes):
    odd = json.loads(counted(200, 100, 9))
    odd["payload"]["info"]["total_token_usage"].update(changes)
    file = session_file(counted(100, 60, 5), json.dumps(odd))
    for _ in range(2):
        with pytest.raises(ValueError, match="form"):
            agent.tokens(output, SESSION, False)
    append(file, counted(300, 200, 9) + "\n")
    assert agent.tokens(output, SESSION, False) == Tokens(109, 200)


@pytest.fixture
def searches(monkeypatch) -> tuple[list[float], list[float]]:
    """The times of the searches of all days, and the clock, which stands still until a test moves it."""
    made = []
    find = codex_agent._session_file

    def finding(session, days):
        if days is None:
            made.append(clock[0])
        return find(session, days)

    clock = [1000.0]
    monkeypatch.setattr(codex_agent, "_session_file", finding)
    monkeypatch.setattr(codex_agent.time, "monotonic", lambda: clock[0])
    return made, clock


def test_a_missing_session_file_is_searched_for_only_a_few_times(agent, output, searches):
    made, clock = searches
    output.write_text("")
    for _ in range(2000):
        assert agent.tokens(output, SESSION, False) is None
        clock[0] += 3
    assert len(made) == 1 + len(codex_agent.SEARCH_PAUSES)
    pauses = []
    for before, after in zip(made, made[1:]):
        pauses.append(after - before)
    assert pauses == sorted(pauses) and pauses[0] < pauses[-1]
    # The last read tries once more, and nothing is kept of the attempt.
    assert agent.tokens(output, SESSION, True) is None
    assert len(made) == 2 + len(codex_agent.SEARCH_PAUSES)
    assert output not in agent._sessions


def test_a_session_file_that_comes_late_is_found(agent, output, searches):
    made, clock = searches
    for _ in range(2000):
        agent.tokens(output, SESSION, False)
        clock[0] += 3
    count = len(made)
    file = session_file(counted(100, 60, 5))
    assert agent.tokens(output, SESSION, False) == Tokens(45, 60)
    assert len(made) == count
    # One elsewhere is found at the end, if not before.
    file.unlink()
    output.write_text("")
    session_file(counted(300, 200, 9), days_ago=40)
    assert agent.tokens(output.with_name("gone"), SESSION, True) == Tokens(109, 200)


def test_a_session_that_began_long_ago_is_found_at_once(agent, tmp_path, searches):
    session_file(counted(100, 60, 5), days_ago=400)
    # As before a launch, when there is no output yet.
    assert agent.tokens(tmp_path / "none", SESSION, False) == Tokens(45, 60)
    assert len(searches[0]) == 1


def test_a_session_of_these_days_needs_no_search(agent, output, searches):
    for days_ago in (-1, 0, 1):
        file = session_file(counted(100, 60, 5), days_ago=days_ago)
        assert agent.tokens(output.with_name(f"output{days_ago}"), SESSION, False) == Tokens(45, 60)
        file.unlink()
    assert searches[0] == []


@pytest.mark.parametrize("days_ago", [0, 40])
def test_a_link_is_not_read_as_a_session_file(agent, output, tmp_path, days_ago):
    file = session_file(counted(100, 60, 5), days_ago=days_ago)
    secret = tmp_path / "elsewhere" / file.name
    secret.parent.mkdir()
    file.rename(secret)
    file.symlink_to(secret)
    assert agent.tokens(output, SESSION, False) is None
    # Nor is one in a folder that leads elsewhere.
    file.unlink()
    file.parent.rmdir()
    file.parent.symlink_to(secret.parent)
    assert agent.tokens(output.with_name("other"), SESSION, False) is None


def test_the_folder_of_codex_itself_may_be_a_link(agent, output, tmp_path):
    session_file(counted(100, 60, 5))
    home = Path.home() / ".codex"
    home.rename(tmp_path / "dotfiles")
    home.symlink_to(tmp_path / "dotfiles")
    assert agent.tokens(output, SESSION, False) == Tokens(45, 60)


def test_nothing_is_kept_of_an_attempt_that_is_over(agent, output):
    agent.tokens(output, SESSION, False)
    assert output in agent._sessions
    agent.forget(output)
    agent.forget(output)
    assert output not in agent._sessions


def test_a_count_that_no_agent_can_reach_is_an_unknown_form(agent, output):
    session_file(counted(100, 60, 5), counted(10**30, 60, 5))
    with pytest.raises(ValueError, match="form"):
        agent.tokens(output, SESSION, False)
