"""Runs jobs with Claude Code."""

import logging
import re
from pathlib import Path

from retep import claude_cli, codex_cli, planlimit, tokens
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
    PIECE_START,
    bounded,
    clean,
    message_text,
    parse_object,
    parse_report,
)
from retep.models import PROFILES, Report
from retep.tokens import NewLines, Tokens

log = logging.getLogger(__name__)

NOT_INSTALLED = "Claude Code is not installed."
# These could end a permission rule early or make it a pattern that misses the file.
PATTERN_CHARACTERS = "*?[]\\!"
# With a longer path, Claude Code gives commands the temporary folder all sessions share.
LONGEST_TEMPORARY = 33
CERTIFICATES = "/private/etc/ssl/cert.pem"
# Without it in the Command Line Tools, nothing in there can be started. They have no usr/bin/xcrun.
TOOLS_STARTER = "usr/lib/libxcrun.dylib"
# How the result of a failed command starts. What else can fail, as a refusal, has no number.
EXIT_CODE = re.compile(r"Exit code (\d{1,9})\b")
TIMED_OUT = "Command timed out after"
IN_BACKGROUND = ("Command running in background", "Command was moved to the background")


class ClaudeAgent(Agent):
    """Runs Claude Code in its sandbox, without the person's or the project's settings."""

    name = "claude"
    # Phone jobs stay closed to it until the person decides otherwise: the limits held when
    # they were tried, but Claude Code's own guide does not call its sandbox a boundary.
    confined = False
    # It leaves a folder where it works, which would be the person's own.
    needs_repository = True
    longest_temporary = LONGEST_TEMPORARY

    def __init__(self):
        self._runs: dict[Path, _RunTotal] = {}  # by the output of the running attempt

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
        environment = base_environment(workspace)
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
        if (codex_cli.DEVELOPER_TOOLS / TOOLS_STARTER).is_file():
            # make, git and python3 in /usr/bin only start the tools in the folder that is chosen
            # for the Mac. They look that up through /var, which is such a link too, and fail. With
            # this they do not look. To open /var could open what other programs keep there.
            environment["DEVELOPER_DIR"] = str(codex_cli.DEVELOPER_TOOLS)
        return Launch(command, environment)

    def read_line(self, line: str) -> list[ParsedEvent]:
        """Return the events in one line of Claude Code's JSON output."""
        data = _whole(line)
        try:
            if data["type"] == "assistant":
                return _said(data["message"]["content"])
            if data["type"] == "user":
                return _used_tools(data)
            if data["type"] == "result":
                return _ended(data)
        except (KeyError, TypeError):
            return []
        return []

    def session_id(self, line: str) -> str | None:
        """Return the session ID if this line starts the session."""
        data = _whole(line)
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
                    data = _whole(line)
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
                    data = _whole(line)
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

    def tokens(self, output: Path, session_id: str | None, ended: bool) -> Tokens | None:
        """Return what this run used, without earlier ones of the session.

        Until its result comes, that is too low by what the message being written has put out:
        Claude Code tells that only when the message ends.
        """
        run = self._runs.get(output)
        if run is None:
            run = _RunTotal(output)
            self._runs[output] = run
        if ended:
            del self._runs[output]
        return run.read(ended)

    def forget(self, output: Path) -> None:
        """Drop how far the output of an attempt was read."""
        self._runs.pop(output, None)


class _RunTotal:
    """The usage in the output of one run, while that grows."""

    def __init__(self, output: Path):
        self._lines = NewLines(output)
        self._results: list[Tokens] = []
        # By message, because one is printed again for each of its blocks.
        self._messages: dict[str, Tokens] = {}  # since the last result
        self._of_subagents: dict[str, Tokens] = {}
        # The message that each stream began last, by session and subagent.
        self._begun: dict[tuple, dict] = {}
        self._complete: set[str] = set()  # messages whose final usage is known
        self._is_known = True  # False if a usage that counts has an unknown form
        self._odd_end_noted = False

    def read(self, ended: bool) -> Tokens | None:
        """Return the total, or None if there is none yet. Raises ValueError for an unknown form."""
        try:
            for line in self._lines.read(ended):
                text = line.decode("utf-8", errors="replace")
                # Of the many pieces of a message, only its start and its end tell its usage.
                if text.startswith(PIECE_START) and '"message_' not in text:
                    continue
                self._take(parse_object(text))
        except FileNotFoundError:
            return None
        if not self._is_known:
            raise ValueError(tokens.UNKNOWN_FORM)
        counts = [*self._results, *self._messages.values(), *self._of_subagents.values()]
        if not counts:
            return None
        return tokens.add(counts)

    def _take(self, data: dict) -> None:
        try:
            if data.get("type") == "assistant":
                self._take_message(data, data.get("message"))
            if data.get("type") == "stream_event":
                self._take_piece(data)
            if data.get("type") == "result":
                used = _used(data.get("usage"))
                # After a crash it may be empty, and then the messages say more.
                if used != Tokens():
                    # It covers the messages since the last one, but none of a subagent.
                    self._results.append(used)
                    self._messages = {}
                    self._is_known = True
        except ValueError:
            self._is_known = False

    def _take_piece(self, data: dict) -> None:
        event = data.get("event")
        if type(event) is not dict:
            return
        stream = (data.get("session_id"), data.get("parent_tool_use_id"))
        if event.get("type") == "message_start":
            self._begun.pop(stream, None)
            self._take_message(data, event.get("message"))
            self._begun[stream] = event["message"]
        if event.get("type") == "message_delta" and stream in self._begun:
            # It does not name its message.
            message = self._begun[stream]
            try:
                used = _used_at_end(message["usage"], event.get("usage"))
            except ValueError:
                # The number from the message's start stays, which is only too low.
                if not self._odd_end_noted:
                    self._odd_end_noted = True
                    log.warning("the end of a message was not counted: %s", tokens.UNKNOWN_FORM)
                return
            self._messages_of(data)[message["id"]] = used
            self._complete.add(message["id"])

    def _messages_of(self, data: dict) -> dict[str, Tokens]:
        if data.get("parent_tool_use_id") is not None:
            return self._of_subagents
        return self._messages

    def _take_message(self, data: dict, message) -> None:
        """Count a message by a usage from before its end, unless the final one is known."""
        if type(message) is not dict or type(message.get("id")) is not str:
            raise ValueError(tokens.UNKNOWN_FORM)
        used = _used(message.get("usage"))
        if message["id"] in self._complete:
            return
        messages = self._messages_of(data)
        before = messages.get(message["id"], Tokens())
        messages[message["id"]] = Tokens(max(used.new, before.new), max(used.cached, before.cached))


def _used(usage) -> Tokens:
    """Return the tokens in a usage of Claude. Writing to the cache is new input."""
    names = [
        "input_tokens",
        "cache_creation_input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
    ]
    read, kept, written, cached = tokens.numbers(usage, names)
    return Tokens(read + kept + written, cached)


def _used_at_end(begun: dict, usage) -> Tokens:
    """Return the tokens of a message by the usage at its end, which may leave out its input."""
    if type(usage) is not dict:
        raise ValueError(tokens.UNKNOWN_FORM)
    complete = dict(begun)
    for name, value in usage.items():
        if value is not None:
            complete[name] = value
    return _used(complete)


def _whole(line: str) -> dict:
    """Return the object in a line of output, or an empty one for a piece of a message."""
    if line.startswith(PIECE_START):
        return {}
    return parse_object(line)


def _refused_until(output: Path) -> float | None:
    """Return the reset that came with the last refusal, which is more exact than the words."""
    found = None
    with output.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            data = _whole(line)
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

    How a command ended is in a later line, which has only the ID of its use.
    """
    events = []
    for block in content:
        if block["type"] == "text":
            text = message_text(block["text"])
            if text.strip():
                events.append(ParsedEvent("message", text, {}))
        if block["type"] == "tool_use" and block["name"] == "Bash":
            data = {"exit_code": None, "output": ""}
            if type(block.get("id")) is str:
                data["id"] = clean(block["id"])
            events.append(ParsedEvent("command", bounded(block["input"]["command"]), data))
    return events


def _used_tools(data: dict) -> list[ParsedEvent]:
    """Return what a line with the results of tools tells: a changed file, or how a command ended."""
    use = data.get("tool_use_result")
    events = _changed(use)
    message = data.get("message")
    if type(message) is not dict or type(message.get("content")) is not list:
        return events
    for block in message["content"]:
        if type(block) is not dict or block.get("type") != "tool_result":
            continue
        if type(block.get("tool_use_id")) is not str or type(block.get("is_error")) is not bool:
            continue
        # A line does not name the tool, but only the result of a command has this. A failure
        # has just a text, so that of another tool is told as well, with an ID of no command.
        if type(use) is dict and "stdout" not in use:
            continue
        ended = {"id": clean(block["tool_use_id"]), "exit_code": _exit_code(block, use)}
        events.append(ParsedEvent("command_end", "", ended))
    return events


def _exit_code(block: dict, use) -> int | None:
    """Return how a command ended, or None if it did not end by itself or that cannot be told."""
    if type(use) is dict:
        if use.get("interrupted") or use.get("backgroundTaskId"):
            return None
        # Such as "No matches found": the exit code was 1, but Claude Code sees no error in that.
        if use.get("returnCodeInterpretation"):
            return None
    text = block.get("content")
    if type(text) is list:
        parts = []
        for part in text:
            if type(part) is dict and type(part.get("text")) is str:
                parts.append(part["text"])
        text = "\n".join(parts)
    if type(text) is not str:
        text = ""
    if text.startswith(IN_BACKGROUND):
        return None
    if not block["is_error"]:
        return 0
    if TIMED_OUT in text:
        return None
    found = EXIT_CODE.match(text)
    if found is None:
        return 1
    return int(found[1]) or 1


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
