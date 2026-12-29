"""How much is left of the Codex and Claude plans, as their own programs report it.

Retep reads no credentials for this: each program uses its own sign-in, and no model runs.
"""

import json
import re
import select
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from rich.console import Console, Group
from rich.text import Text

from retep import claude_cli, codex_cli
from retep.render import clean

SECONDS = 25
BAR = 20
LOW = 10  # percent left at which a plan is not suggested
DAY = 86400
LENGTHS = {300: "5 hours", 1440: "Day", 10080: "Week"}
GREEN = "#6b9e5b"


class UsageProblem(Exception):
    """A plan cannot be read. The message is one line."""


@dataclass
class Window:
    """One allowance. resets is as the program wrote it, if its time could not be read."""

    name: str
    used: float  # percent
    resets_at: float | None
    seconds: int | None  # how long the whole window is
    resets: str = ""
    general: bool = True  # False for one that counts a single model


@dataclass
class Plan:
    """What one agent's plan has left."""

    agent: str
    plan: str = ""
    windows: list[Window] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str | None = None
    account: str = ""  # the address it is signed in with, if the program says


class PlanReader(ABC):
    """Asks one agent's program about its plan."""

    agent: str

    @abstractmethod
    def read(self) -> Plan:
        """Return the plan, or raise UsageProblem."""


class CodexReader(PlanReader):
    """Asks Codex's app server, which its own apps use too."""

    agent = "codex"

    def read(self) -> Plan:
        """Return the plan, or raise UsageProblem."""
        codex = codex_cli.find_codex()
        if codex is None:
            raise UsageProblem("Codex is not installed.")
        try:
            limits, account = _ask_codex(codex)
            plan = codex_plan(limits)
            plan.account = str((account.get("account") or {}).get("email") or "")
            return plan
        except (KeyError, TypeError, ValueError, AttributeError):
            raise UsageProblem("Codex answered in a way that Retep does not understand.") from None


class ClaudeReader(PlanReader):
    """Runs Claude Code's own /usage, which asks no model."""

    agent = "claude"

    def read(self) -> Plan:
        """Return the plan, or raise UsageProblem."""
        claude = claude_cli.find_claude()
        if claude is None:
            raise UsageProblem("Claude Code is not installed.")
        command = [str(claude), "--print", "/usage", "--output-format", "json"]
        # No settings, so none of the person's hooks or servers start for this.
        command += ["--no-session-persistence", "--setting-sources", "", "--strict-mcp-config"]
        with tempfile.TemporaryDirectory(prefix="retep-usage-") as folder:
            try:
                done = _run_claude(command, folder)
            except (OSError, subprocess.TimeoutExpired):
                raise UsageProblem("Claude Code did not answer.") from None
            try:
                plan = claude_plan(str(json.loads(done.stdout)["result"]), time.time())
            except (KeyError, TypeError, ValueError):
                raise UsageProblem("Claude Code did not say how much is used.") from None
            try:
                status = json.loads(_run_claude([str(claude), "auth", "status", "--json"], folder).stdout)
                plan.account = str(status.get("email") or "")
                plan.plan = str(status.get("subscriptionType") or "")
            except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
                pass  # What is left matters more than whose it is.
        return plan


READERS: list[PlanReader] = [CodexReader(), ClaudeReader()]


def _run_claude(command: list[str], folder: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        command, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, timeout=SECONDS, check=False,
    )


def _ask_codex(codex: Path) -> tuple[dict, dict]:
    """Return the answers about the limits and about the account."""
    try:
        process = subprocess.Popen(
            [str(codex), "app-server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise UsageProblem("Codex could not be started.") from None
    end = time.monotonic() + SECONDS
    try:
        info = {"name": "retep", "title": "Retep", "version": "0.1.0"}
        _send(process, {"id": 1, "method": "initialize", "params": {"clientInfo": info}})
        _answer(process, 1, end)
        _send(process, {"method": "initialized"})
        _send(process, {"id": 2, "method": "account/rateLimits/read"})
        limits = _answer(process, 2, end)
        try:
            _send(process, {"id": 3, "method": "account/read", "params": {}})
            account = _answer(process, 3, end)
        except (UsageProblem, OSError):
            account = {}  # What is left matters more than whose it is.
        return limits, account
    except OSError:
        raise UsageProblem("Codex ended without an answer.") from None
    finally:
        process.kill()
        process.communicate()


def _send(process: subprocess.Popen, message: dict) -> None:
    process.stdin.write(json.dumps(message).encode() + b"\n")
    process.stdin.flush()


def _answer(process: subprocess.Popen, number: int, end: float) -> dict:
    """Return the result of one request, passing over notices."""
    waiting = b""
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
            raise UsageProblem("Codex did not answer in time.")
        part = process.stdout.read1(65536)
        if not part:
            raise UsageProblem("Codex ended without an answer.")
        waiting += part
        *lines, waiting = waiting.split(b"\n")
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("id") == number and ("result" in message or "error" in message):
                if "error" in message:
                    raise UsageProblem("Codex could not say. Are you signed in? Run: codex login")
                return message["result"]


def codex_plan(answer: dict) -> Plan:
    """Read the answer to account/rateLimits/read."""
    limits = answer["rateLimits"]
    plan = Plan("codex", str(limits.get("planType") or ""))
    for name in ("primary", "secondary"):
        window = limits.get(name)
        if window is None:
            continue
        minutes = window.get("windowDurationMins")
        seconds = None if minutes is None else int(minutes) * 60
        label = LENGTHS.get(minutes, f"{round((minutes or 0) / 60)} hours" if minutes else "Limit")
        resets_at = window.get("resetsAt")
        if resets_at is not None:
            resets_at = float(resets_at)
        plan.windows.append(Window(label, float(window["usedPercent"]), resets_at, seconds))
    credits = limits.get("credits") or {}
    if credits.get("hasCredits"):
        plan.notes.append(f"Credits: {credits.get('balance')}")
    for reset in (answer.get("rateLimitResetCredits") or {}).get("credits") or []:
        if reset.get("status") == "available":
            note = "You have a free limit reset in Codex"
            if reset.get("expiresAt"):
                note += f". It expires {_moment(float(reset['expiresAt']))}"
            plan.notes.append(note + ".")
    return plan


def claude_plan(text: str, now: float) -> Plan:
    """Read what /usage prints, such as "Current week (all models): 40% used · resets Jan 1 at 7am (Zone)"."""
    plan = Plan("claude")
    pattern = r"^Current ([^:\n]+): (\d+(?:\.\d+)?)% used(?:[^\n]*?resets ([^\n]+))?$"
    for found in re.finditer(pattern, text, re.MULTILINE):
        name = found[1]
        seconds = 5 * 3600 if name.startswith("session") else 7 * DAY
        label = name[0].upper() + name[1:]
        resets = found[3] or ""
        general = name.startswith("session") or name in ("week", "week (all models)")
        window = Window(label, float(found[2]), _read_moment(resets, now), seconds, resets, general)
        plan.windows.append(window)
    if not plan.windows:
        raise UsageProblem("Claude Code did not say how much is used.")
    return plan


def _read_moment(text: str, now: float) -> float | None:
    """Return the time in "Jan 1, 2027 at 7am (America/Los_Angeles)", or None.

    Claude Code leaves out the year if it is this one, and the date if it is within a day.
    """
    pattern = r"(?:(\w+ \d+)(?:, (\d{4}))? at )?(\d+)(:\d+)?([ap]m) \(([\w/+-]+)\)"
    found = re.fullmatch(pattern, text)
    if found is None:
        return None
    try:
        today = datetime.fromtimestamp(now, ZoneInfo(found[6]))
        day = found[1] or today.strftime("%b %d")
        written = f"{day} {found[2] or today.year} {found[3]}{found[4] or ':00'}{found[5]}"
        then = datetime.strptime(written, "%b %d %Y %I:%M%p").replace(tzinfo=today.tzinfo)
        # The answer may be a moment older than the reset it names.
        if found[1] is None and then < today - timedelta(minutes=5):
            then += timedelta(days=1)
        return then.timestamp()
    except (ValueError, OSError, KeyError):
        return None


def read_plans() -> list[Plan]:
    """Ask every program at the same time."""

    def read(reader: PlanReader) -> Plan:
        try:
            return reader.read()
        except UsageProblem as problem:
            return Plan(reader.agent, error=str(problem))

    with ThreadPoolExecutor(max_workers=len(READERS)) as pool:
        return list(pool.map(read, READERS))


def suggest(plans: list[Plan], now: float) -> str | None:
    """Say which agent to use next, and why. None if there are not two to compare."""
    known = []
    for plan in plans:
        tightest = _tightest(plan)
        if tightest is not None:
            known.append((plan, tightest, _longest(plan)))
    if len(known) < 2:
        return None
    usable = []
    for plan, tightest, longest in known:
        if 100 - tightest.used >= LOW:
            usable.append((plan, longest))
    if not usable:
        return "Both plans are nearly used up."
    if len(usable) == 1:
        return f"Use {_title(usable[0][0].agent)}: the other plan is nearly used up."

    def spare(item: tuple[Plan, Window]) -> float:
        # What is left is lost at the reset, so what resets soon comes first. A window of
        # hours says nothing here: using it up also draws on the week.
        window = item[1]
        days = 7.0 if window.resets_at is None else max((window.resets_at - now) / DAY, 0.25)
        return (100 - window.used) / days

    plan, window = max(usable, key=spare)
    left = f"{100 - window.used:.0f}% is left"
    if window.resets_at is not None:
        left += f" and it resets in {_length(window.resets_at - now)}"
    return f"Use {_title(plan.agent)} first: {left}."


def left(plan: Plan) -> float | None:
    """Return the percent left of a plan, or None if it names no window that counts all models."""
    tightest = _tightest(plan)
    return None if tightest is None else 100 - tightest.used


def _tightest(plan: Plan) -> Window | None:
    best = None
    for window in plan.windows:
        if window.general and (best is None or window.used > best.used):
            best = window
    return best


def _longest(plan: Plan) -> Window:
    """Return the window that lasts longest, for a plan that has a general one."""
    best = None
    for window in plan.windows:
        if window.general and (best is None or (window.seconds or 0) > (best.seconds or 0)):
            best = window
    return best


def render_usage(plans: list[Plan], now: float) -> Group:
    """Lay out each plan with a bar for what is left."""
    parts = []
    for plan in plans:
        title = Text("\n" + _title(plan.agent), style="bold")
        if plan.plan:
            title.append(f"  {clean(plan.plan)} plan", style="not bold dim")
        if plan.account:
            title.append(f"  {clean(plan.account)}", style="not bold dim")
        parts.append(title)
        if plan.error is not None:
            parts.append(Text("  " + clean(plan.error), style="yellow"))
        width = 0
        for window in plan.windows:
            width = max(width, len(clean(window.name)))
        for window in plan.windows:
            parts.append(_bar(window, width, now))
        for note in plan.notes:
            parts.append(Text("  " + clean(note), style=GREEN))
    suggestion = suggest(plans, now)
    if suggestion is not None:
        parts.append(Text("\nSuggestion: " + suggestion))
    parts.append(Text("\nEach is one plan for everything: Retep's jobs and your own sessions.", style="dim"))
    return Group(*parts)


def _bar(window: Window, width: int, now: float) -> Text:
    left = min(max(100 - window.used, 0), 100)
    filled = round(left / 100 * BAR)
    color = GREEN
    if left < LOW:
        color = "red"
    elif left < 30:
        color = "yellow"
    line = Text(f"  {clean(window.name):<{width}}  ")
    line.append("━" * filled, style=color)
    line.append("┄" * (BAR - filled), style="bright_black")
    line.append(f"  {left:3.0f}% left")
    if window.resets_at is not None and window.resets_at > now:
        line.append(f"  resets {_moment(window.resets_at)}", style="dim")
        pace = _pace(window, now)
        if pace:
            line.append("\n" + " " * (width + 4) + pace, style="yellow")
    elif window.resets:
        line.append("  resets " + clean(window.resets), style="dim")
    return line


def _pace(window: Window, now: float) -> str:
    """Say when the window runs out, if it does before its reset at the pace so far."""
    if window.seconds is None or window.used < 5 or window.used >= 100:
        return ""
    gone = window.seconds - (window.resets_at - now)
    if gone < window.seconds * 0.05:
        return ""  # too early to tell
    runs_out = (100 - window.used) / (window.used / gone)
    if now + runs_out >= window.resets_at:
        return ""
    return f"At this pace it runs out in {_length(runs_out)}, before the reset."


def _length(seconds: float) -> str:
    minutes = max(int(seconds // 60), 1)
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h"
    return f"{hours // 24} days"


def _moment(at: float) -> str:
    then = time.localtime(at)
    return f"{time.strftime('%a', then)} {then.tm_mday} {time.strftime('%b %H:%M', then)}"


def _title(agent: str) -> str:
    return agent.capitalize()


def run_usage(args: list[str], as_json: bool) -> int:
    """Show what is left of each plan."""
    from retep import commands

    if args:
        raise commands.UsageError("usage [--json]")
    commands.tell_waiting("Asking Codex and Claude…")
    plans = read_plans()
    if as_json:
        answer = []
        for plan in plans:
            answer.append(asdict(plan))
        commands._print_json({"plans": answer, "suggestion": suggest(plans, time.time())})
    else:
        Console().print(render_usage(plans, time.time()))
    for plan in plans:
        if plan.error is None:
            return 0
    return 1
