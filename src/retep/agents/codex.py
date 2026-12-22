"""Runs jobs with the Codex CLI."""

import json
from pathlib import Path

from retep import codex_cli
from retep.agents.base import (
    Agent,
    Launch,
    LaunchRequest,
    ParsedEvent,
    base_environment,
    register,
)
from retep.models import PROFILES, Report
from retep.redact import redact

NOT_INSTALLED = "Codex is not installed."
TEXT_LIMIT = 4000
OUTCOMES = ["done", "blocked", "needs_approval"]
REPORT_FIELDS = {"outcome", "summary", "requested_profile", "reason"}
# In a path these may make Codex read it as a pattern, which then does not match the file.
PATTERN_CHARACTERS = "*?[]"
CHANGES = ["add", "update", "delete"]


class CodexAgent(Agent):
    """Runs Codex under a strict permission profile, without the personal configuration."""

    name = "codex"
    confined = True

    def available(self) -> str | None:
        """Return None, or one line saying that Codex is not installed."""
        if codex_cli.find_codex() is None:
            return NOT_INSTALLED
        return None

    def launch(self, request: LaunchRequest) -> Launch:
        """Return the Codex command and environment for one attempt."""
        program = codex_cli.find_codex()
        if program is None:
            raise ValueError(NOT_INSTALLED)
        if request.profile not in PROFILES:
            raise ValueError(f"There is no profile named {request.profile}.")
        if request.profile == "read":
            access = "read"
        else:
            access = "write"
        temporary = request.temporary.resolve()
        readable = codex_cli.tool_folders()
        readable.append(request.mark.resolve())
        if request.common_dir is not None:
            readable.append(request.common_dir.resolve())
        denied = []
        for path in request.denied:
            # A link is closed together with the file it points to.
            path = request.workspace / path
            for closed in [path, path.resolve()]:
                _refuse_pattern(closed)
                denied.append(closed)
        command = codex_cli.build_command(
            program,
            access,
            request.profile == "edit+network",
            request.schema,
            resume_id=request.session_id,
            readable=readable,
            writable=[temporary],
            denied=denied,
        )
        environment = base_environment()
        # The person's git and tool settings are unreadable in the sandbox, and git fails
        # if it tries to read them.
        environment["GIT_CONFIG_GLOBAL"] = "/dev/null"
        environment["GIT_CONFIG_NOSYSTEM"] = "1"
        environment["TMPDIR"] = str(temporary)
        environment["XDG_CONFIG_HOME"] = str(temporary / "config")
        environment["npm_config_cache"] = str(temporary / "npm")
        return Launch(command, environment)

    def read_line(self, line: str) -> list[ParsedEvent]:
        """Return the events in one line of Codex's JSON output."""
        data = _parse_object(line)
        try:
            if data["type"] == "turn.completed":
                return _usage_events(data["usage"])
            # A started item is reported again when it completes.
            if data["type"] != "item.completed":
                return []
            item = data["item"]
            if item["type"] == "agent_message":
                return [ParsedEvent("message", _message(item["text"]), {})]
            if item["type"] == "command_execution":
                return _command_events(item)
            if item["type"] == "file_change":
                return _file_events(item)
        except (KeyError, TypeError):
            return []
        return []

    def session_id(self, line: str) -> str | None:
        """Return the thread ID if this line starts the thread."""
        data = _parse_object(line)
        if data.get("type") != "thread.started":
            return None
        thread = data.get("thread_id")
        # It goes back on a command line, where a dash would make it an option.
        if type(thread) is not str or thread == "" or thread.startswith("-"):
            return None
        if not thread.isprintable():
            return None
        return thread

    def report(self, output: Path) -> Report | None:
        """Return the report in Codex's last message, or None without a valid one."""
        message = None
        try:
            with output.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    data = _parse_object(line)
                    try:
                        if data["type"] != "item.completed":
                            continue
                        if data["item"]["type"] == "agent_message":
                            message = data["item"]["text"]
                    except (KeyError, TypeError):
                        continue
        except OSError:
            return None
        if type(message) is not str:
            return None
        return _parse_report(message)


def _parse_object(text: str) -> dict:
    """Return the JSON object in a text, or an empty one."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    if type(data) is not dict:
        return {}
    return data


def _parse_report(message: str) -> Report | None:
    data = _parse_object(message)
    if set(data) != REPORT_FIELDS:
        return None
    if data["outcome"] not in OUTCOMES or type(data["summary"]) is not str:
        return None
    if data["requested_profile"] is not None and data["requested_profile"] not in PROFILES:
        return None
    reason = data["reason"]
    if reason is not None:
        if type(reason) is not str:
            return None
        reason = _clean(reason)
    return Report(data["outcome"], _clean(data["summary"]), data["requested_profile"], reason)


def _refuse_pattern(path: Path) -> None:
    for character in PATTERN_CHARACTERS:
        if character in str(path):
            message = f"{path} cannot be closed to the agent, because its path contains"
            raise ValueError(f'{message} "{character}".')


def _clean(text: str) -> str:
    """Return a text redacted. A text that is not a string raises TypeError."""
    # JSON can name half a character, which neither a file nor the database accepts.
    return redact(text).encode("utf-8", "replace").decode("utf-8")


def _bounded(text: str) -> str:
    """Return the start of a text, cleaned. A text that is not a string raises TypeError."""
    # Clean first: cutting could leave part of a secret that no longer looks like one.
    return _clean(text)[:TEXT_LIMIT]


def _message(text: str) -> str:
    """Return what the agent said. Its report is JSON, so only the words in it are kept."""
    if type(text) is str:
        report = _parse_report(text)
        if report is not None:
            text = report.summary
            if report.reason:
                text = f"{text}\nReason: {report.reason}"
    return _bounded(text)


def _command_events(item: dict) -> list[ParsedEvent]:
    exit_code = item.get("exit_code")
    if type(exit_code) is not int:
        exit_code = None
    # The end of the output says how the command ended.
    output = _clean(item.get("aggregated_output") or "")[-TEXT_LIMIT:]
    data = {"exit_code": exit_code, "output": output}
    return [ParsedEvent("command", _bounded(item["command"]), data)]


def _file_events(item: dict) -> list[ParsedEvent]:
    if item.get("status") == "failed":
        return []
    events = []
    for change in item["changes"]:
        kind = change["kind"]
        if kind not in CHANGES:
            kind = "update"
        events.append(ParsedEvent("file", _bounded(change["path"]), {"change": kind}))
    return events


def _usage_events(usage: dict) -> list[ParsedEvent]:
    data = {}
    for name in ["input_tokens", "output_tokens"]:
        if type(usage[name]) is not int:
            return []
        data[name] = usage[name]
    text = f"{data['input_tokens']} tokens in, {data['output_tokens']} out"
    return [ParsedEvent("usage", text, data)]


register(CodexAgent())
