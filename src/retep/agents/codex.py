"""Runs jobs with the Codex CLI."""

from pathlib import Path

from retep import codex_cli, planlimit
from retep.agents.base import (
    Agent,
    Launch,
    LaunchRequest,
    ParsedEvent,
    base_environment,
    check_model,
    register,
)
from retep.agents.output import (
    TEXT_LIMIT,
    bounded,
    clean,
    message_text,
    parse_object,
    parse_report,
)
from retep.models import PROFILES, Report

NOT_INSTALLED = "Codex is not installed."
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
        check_model(request.model)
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
            model=request.model,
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
        data = parse_object(line)
        try:
            if data["type"] == "turn.completed":
                return _usage_events(data["usage"])
            if data["type"] == "turn.failed":
                # Such as a used-up allowance. Lines of type "error" can be about a retry.
                return [ParsedEvent("message", bounded(data["error"]["message"]), {})]
            # A started item is reported again when it completes.
            if data["type"] != "item.completed":
                return []
            item = data["item"]
            if item["type"] == "agent_message":
                return [ParsedEvent("message", message_text(item["text"]), {})]
            if item["type"] == "command_execution":
                return _command_events(item)
            if item["type"] == "file_change":
                return _file_events(item)
        except (KeyError, TypeError):
            return []
        return []

    def session_id(self, line: str) -> str | None:
        """Return the thread ID if this line starts the thread."""
        data = parse_object(line)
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
                    data = parse_object(line)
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
        return parse_report(parse_object(message))

    def failure(self, output: Path) -> str | None:
        """Return what Codex said when its last turn failed."""
        found = None
        try:
            with output.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    data = parse_object(line)
                    if data.get("type") == "turn.failed":
                        for event in self.read_line(line):
                            found = event.text
        except OSError:
            return None
        return found

    def used_up(self, output: Path) -> planlimit.UsedUp | None:
        """Return when the plan resets if Codex gave up because it is used up."""
        words = self.failure(output)
        if not planlimit.is_used_up(words):
            return None
        said_at = output.stat().st_mtime
        return planlimit.UsedUp(planlimit.sensible(planlimit.codex_reset(words, said_at), said_at))


def _refuse_pattern(path: Path) -> None:
    for character in PATTERN_CHARACTERS:
        if character in str(path):
            message = f"{path} cannot be closed to the agent, because its path contains"
            raise ValueError(f'{message} "{character}".')


def _command_events(item: dict) -> list[ParsedEvent]:
    exit_code = item.get("exit_code")
    if type(exit_code) is not int:
        exit_code = None
    # The end of the output says how the command ended.
    output = clean(item.get("aggregated_output") or "")[-TEXT_LIMIT:]
    data = {"exit_code": exit_code, "output": output}
    return [ParsedEvent("command", bounded(item["command"]), data)]


def _file_events(item: dict) -> list[ParsedEvent]:
    if item.get("status") == "failed":
        return []
    events = []
    for change in item["changes"]:
        kind = change["kind"]
        if kind not in CHANGES:
            kind = "update"
        events.append(ParsedEvent("file", bounded(change["path"]), {"change": kind}))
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
