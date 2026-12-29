"""Runs jobs with the Codex CLI."""

import os
import time
from datetime import date, timedelta
from pathlib import Path

from retep import codex_cli, planlimit, tokens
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
from retep.tokens import NewLines, Tokens

NOT_INSTALLED = "Codex is not installed."
# In a path these may make Codex read it as a pattern, which then does not match the file.
PATTERN_CHARACTERS = "*?[]"
CHANGES = ["add", "update", "delete"]
# Seconds between the searches of all days for a session's file. After the last, only the days
# around the attempt's start are looked at, until it ends.
SEARCH_PAUSES = [10.0, 60.0, 300.0]


class CodexAgent(Agent):
    """Runs Codex under a strict permission profile, without the personal configuration."""

    name = "codex"
    confined = True
    counts_whole_session = True

    def __init__(self):
        self._sessions: dict[Path, _SessionTotal] = {}  # by the output of the running attempt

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
        environment = base_environment(request.workspace)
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

    def tokens(self, output: Path, session_id: str | None, ended: bool) -> Tokens | None:
        """Return the total of the session, which a resumed attempt goes on from.

        Codex prints it only when a turn completes. Until then it is in the session's own file.
        """
        if ended:
            total = _printed_total(output)
            if total is not None:
                self._sessions.pop(output, None)
                return total
        if session_id is None:
            return None
        session = self._sessions.get(output)
        if session is None or session.session_id != session_id:
            session = _SessionTotal(session_id, _day_of(output))
            self._sessions[output] = session
        if ended:
            del self._sessions[output]
        return session.read(ended)

    def forget(self, output: Path) -> None:
        """Drop how far the session file of an attempt was read."""
        self._sessions.pop(output, None)


class _SessionTotal:
    """The latest total in the file that Codex keeps of a session, while that grows."""

    def __init__(self, session_id: str, day: date):
        self.session_id = session_id
        # Codex may have taken the date just before or after midnight.
        self._days = [day, day - timedelta(days=1), day + timedelta(days=1)]
        self._pauses = [0.0, *SEARCH_PAUSES]  # before each search of all days that is left
        self._searched_at = time.monotonic()
        self._lines: NewLines | None = None  # None until the file is found
        self._total: Tokens | None = None
        self._is_known = True  # False if the latest total has an unknown form

    def read(self, ended: bool) -> Tokens | None:
        """Return the total, or None if there is none yet. Raises ValueError for an unknown form."""
        if self._lines is None:
            file = self._find(ended)
            if file is None:
                return self._total
            self._lines = NewLines(file)
        try:
            for line in self._lines.read():
                self._take(line)
        except FileNotFoundError:
            self._lines = None  # It was moved. The next time, it is looked for again.
        if not self._is_known:
            raise ValueError(tokens.UNKNOWN_FORM)
        return self._total

    def _find(self, ended: bool) -> Path | None:
        """Look for the file, and in all days only now and then: there can be very many files."""
        file = _session_file(self.session_id, self._days)
        if file is not None:
            return file
        now = time.monotonic()
        if not ended:
            if not self._pauses or now < self._searched_at + self._pauses[0]:
                return None
            self._pauses.pop(0)
        self._searched_at = now
        # A resumed session is in the folder of the day it began.
        return _session_file(self.session_id, None)

    def _take(self, line: bytes) -> None:
        # Most lines are something else, and long.
        if b"token_count" not in line:
            return
        payload = parse_object(line.decode("utf-8", errors="replace")).get("payload")
        if type(payload) is not dict or payload.get("type") != "token_count":
            return
        info = payload.get("info")
        if info is None:
            return  # Such as one that tells only of the plan.
        try:
            if type(info) is not dict:
                raise ValueError(tokens.UNKNOWN_FORM)
            self._total = _total(info.get("total_token_usage"))
            self._is_known = True
        except ValueError:
            self._is_known = False


def _day_of(output: Path) -> date:
    """Return the day an attempt started, which is today if it has no output yet."""
    try:
        return date.fromtimestamp(output.stat().st_birthtime)
    except (OSError, AttributeError):
        return date.today()


def _session_file(session_id: str, days: list[date] | None) -> Path | None:
    """Return the file that Codex keeps of a session, or None. Without days, look in all."""
    folders = ["*/*/*"]
    if days is not None:
        folders = []
        for day in days:
            folders.append(day.strftime("%Y/%m/%d"))
    # Jobs are not given CODEX_HOME, so theirs are in the usual folder whatever the person set.
    homes = [Path.home() / ".codex"]
    if os.environ.get("CODEX_HOME"):
        homes.insert(0, Path(os.environ["CODEX_HOME"]))
    for home in homes:
        sessions = home / "sessions"
        for folder in folders:
            for file in sessions.glob(f"{folder}/rollout-*.jsonl"):
                # Not part of the pattern, where the ID could mean something else.
                if file.name.endswith(f"-{session_id}.jsonl") and _is_inside(file, sessions):
                    return file
    return None


def _is_inside(file: Path, folder: Path) -> bool:
    """Say whether a file is a plain one, and no link on the way leads out of the folder."""
    if file.is_symlink() or not file.is_file():
        return False
    return file.resolve().is_relative_to(folder.resolve())


def _printed_total(output: Path) -> Tokens | None:
    """Return the total in the last turn that completed, or None without a valid one."""
    found = None
    try:
        with output.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                data = parse_object(line)
                if data.get("type") == "turn.completed":
                    try:
                        found = _total(data.get("usage"))
                    except ValueError:
                        found = None
    except OSError:
        return None
    return found


def _total(usage) -> Tokens:
    """Return the tokens in a usage of Codex. Its input includes what was read from the cache."""
    names = ["input_tokens", "cached_input_tokens", "output_tokens"]
    read, cached, written = tokens.numbers(usage, names)
    if cached > read:
        raise ValueError(tokens.UNKNOWN_FORM)
    return Tokens(read - cached + written, cached)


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
