"""Runs jobs with Claude Code."""

from pathlib import Path

from retep import claude_cli, codex_cli, planlimit
from retep.agents.base import (
    Agent,
    Launch,
    LaunchRequest,
    ParsedEvent,
    base_environment,
    check_model,
    register,
)
from retep.agents.output import bounded, clean, message_text, parse_object, parse_report
from retep.models import PROFILES, Report

NOT_INSTALLED = "Claude Code is not installed."
# These could end a permission rule early or make it a pattern that misses the file.
PATTERN_CHARACTERS = "*?[]\\!"
# With a longer path, Claude Code gives commands the temporary folder all sessions share.
LONGEST_TEMPORARY = 33
CERTIFICATES = "/private/etc/ssl/cert.pem"


class ClaudeAgent(Agent):
    """Runs Claude Code in its sandbox, without the person's or the project's settings."""

    name = "claude"
    # Phone jobs stay closed to it until the person decides otherwise: the limits held when
    # they were tried, but Claude Code's own guide does not call its sandbox a boundary.
    confined = False

    def available(self) -> str | None:
        """Return None, or one line saying that Claude Code is missing or too old."""
        program = claude_cli.find_claude()
        if program is None:
            return NOT_INSTALLED
        return claude_cli.version_problem(program)

    def launch(self, request: LaunchRequest) -> Launch:
        """Return the Claude Code command and environment for one attempt."""
        problem = self.available()
        if problem is not None:
            raise ValueError(problem)
        if request.profile not in PROFILES:
            raise ValueError(f"There is no profile named {request.profile}.")
        check_model(request.model)
        if request.common_dir is None:
            raise ValueError(
                "Claude Code leaves a folder where it works, so it takes no jobs in a project"
                " without a git repository. Use codex there."
            )
        temporary = request.temporary.resolve()
        if len(str(temporary)) > LONGEST_TEMPORARY:
            raise ValueError(
                f"{temporary} is too long a path for Claude Code to keep temporary files in."
                " Set RETEP_HOME to a shorter one."
            )
        workspace = request.workspace.resolve()
        common_dir = request.common_dir.resolve()
        denied = []
        for path in request.denied:
            # A link is closed together with the file it points to.
            path = workspace / path
            for closed in [path, path.resolve()]:
                _refuse_pattern(closed)
                denied.append(closed)
        for path in [workspace, common_dir]:
            _refuse_pattern(path)
        readable = codex_cli.tool_folders()
        readable.append(request.mark.resolve())
        readable.append(common_dir)
        writes = request.profile != "read"
        network = request.profile == "edit+network"
        settings = claude_cli.build_settings(
            workspace,
            writes,
            network,
            readable=readable,
            writable=[temporary],
            # A command could otherwise change the project's git data from a worktree.
            protected=[common_dir, workspace / ".git"],
            denied=denied,
        )
        schema = request.schema.read_text(encoding="utf-8")
        command = claude_cli.build_command(
            claude_cli.find_claude(), writes, settings, schema, request.session_id, request.model
        )
        environment = base_environment()
        environment["CLAUDE_CODE_TMPDIR"] = str(temporary)
        environment["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        # The end of a background command starts another turn, with a report of its own.
        environment["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
        # A program that changes itself would no longer be the one whose limits were tried.
        environment["DISABLE_AUTOUPDATER"] = "1"
        environment["GIT_CONFIG_GLOBAL"] = "/dev/null"
        environment["GIT_CONFIG_NOSYSTEM"] = "1"
        environment["XDG_CONFIG_HOME"] = str(temporary / "config")
        environment["npm_config_cache"] = str(temporary / "npm")
        # The usual path leads through a link that commands cannot follow.
        environment["CURL_CA_BUNDLE"] = CERTIFICATES
        environment["GIT_SSL_CAINFO"] = CERTIFICATES
        return Launch(command, environment)

    def read_line(self, line: str) -> list[ParsedEvent]:
        """Return the events in one line of Claude Code's JSON output."""
        data = parse_object(line)
        try:
            if data["type"] == "assistant":
                return _said(data["message"]["content"])
            if data["type"] == "user":
                return _changed(data["tool_use_result"])
            if data["type"] == "result":
                return _ended(data)
        except (KeyError, TypeError):
            return []
        return []

    def session_id(self, line: str) -> str | None:
        """Return the session ID if this line starts the session."""
        data = parse_object(line)
        if data.get("type") != "system" or data.get("subtype") != "init":
            return None
        session = data.get("session_id")
        # It goes back on a command line, where a dash would make it an option.
        if type(session) is not str or session == "" or session.startswith("-"):
            return None
        if not session.isprintable():
            return None
        return session

    def report(self, output: Path) -> Report | None:
        """Return the report, or None if the run failed or its last result has no valid one.

        A run can have several results. A later "done" does not replace an earlier report.
        """
        found = None
        last = None
        try:
            with output.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    data = parse_object(line)
                    if data.get("type") != "result":
                        continue
                    last = _report_of(data)
                    if last is not None and (found is None or last.outcome != "done"):
                        found = last
        except OSError:
            return None
        if last is None:
            return None
        return found

    def failure(self, output: Path) -> str | None:
        """Return what Claude Code said if its last result is an error."""
        found = None
        try:
            with output.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    data = parse_object(line)
                    if data.get("type") == "result":
                        found = _problem(data)
        except OSError:
            return None
        return found

    def used_up(self, output: Path) -> planlimit.UsedUp | None:
        """Return when the plan resets if Claude Code gave up because it is used up."""
        words = self.failure(output)
        if not planlimit.is_used_up(words):
            return None
        said_at = output.stat().st_mtime
        resets_at = _refused_until(output) or planlimit.claude_reset(words, said_at)
        return planlimit.UsedUp(planlimit.sensible(resets_at, said_at))


def _refused_until(output: Path) -> float | None:
    """Return the reset that came with the last refusal, which is more exact than the words."""
    found = None
    with output.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            data = parse_object(line)
            info = data.get("rate_limit_info")
            if data.get("type") != "rate_limit_event" or type(info) is not dict:
                continue
            if info.get("status") == "rejected" and type(info.get("resetsAt")) in (int, float):
                found = float(info["resetsAt"])
    return found


def _refuse_pattern(path: Path) -> None:
    for character in PATTERN_CHARACTERS:
        if character in str(path):
            message = f"{path} cannot be closed to the agent, because its path contains"
            raise ValueError(f'{message} "{character}".')


def _report_of(result: dict) -> Report | None:
    if result.get("is_error") is not False:
        return None
    report = result.get("structured_output")
    if type(report) is not dict:
        return None
    return parse_report(report)


def _said(content: list) -> list[ParsedEvent]:
    """Return what the agent wrote and the commands it asked for.

    How a command ended is in a later line that does not name it, so it is not known here.
    """
    events = []
    for block in content:
        if block["type"] == "text":
            text = message_text(block["text"])
            if text.strip():
                events.append(ParsedEvent("message", text, {}))
        if block["type"] == "tool_use" and block["name"] == "Bash":
            data = {"exit_code": None, "output": ""}
            events.append(ParsedEvent("command", bounded(block["input"]["command"]), data))
    return events


def _changed(result: dict) -> list[ParsedEvent]:
    """Return the file that a tool changed. For what was refused or failed there is only text."""
    if type(result) is not dict:
        return []
    if "oldString" in result or result.get("type") == "update":
        kind = "update"
    elif result.get("type") == "create":
        kind = "add"
    else:
        return []
    return [ParsedEvent("file", bounded(result["filePath"]), {"change": kind})]


def _problem(data: dict) -> str | None:
    """Return why a run failed, or None if its result is no error."""
    if data.get("is_error") is False:
        return None
    # Such as a sign-in that ran out, or a used-up allowance.
    text = data.get("result")
    if type(text) is not str:
        # Such as too many turns, where there is only a list of errors, or not even that.
        text = "; ".join(str(error) for error in data.get("errors") or [])
    return bounded(text or f"Claude Code ended with {data.get('subtype')}.")


def _ended(data: dict) -> list[ParsedEvent]:
    events = []
    problem = _problem(data)
    if problem is not None:
        events.append(ParsedEvent("message", problem, {}))
    usage = data["usage"]
    read = 0
    for name in ["input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"]:
        if type(usage[name]) is not int:
            return events
        read += usage[name]
    if type(usage["output_tokens"]) is not int:
        return events
    values = {"input_tokens": read, "output_tokens": usage["output_tokens"]}
    text = clean(f"{read} tokens in, {usage['output_tokens']} out")
    events.append(ParsedEvent("usage", text, values))
    return events


register(ClaudeAgent())
