"""morning: the first screen of a day. What agents did overnight, what today holds, and one question.

It only joins what other commands know, by rules and without a model. The prompt opens with it once
a morning, from what is stored, so that it shows at once.
"""

import sqlite3
import time
from contextlib import closing
from datetime import date

from fastapi.encoders import jsonable_encoder
from rich.console import Console, Group
from rich.text import Text

from retep import (
    client, commands, config, dayplan, docommand, goalcommands, home, jobcommands, later, nightcommand, nightroutes, nightshift, paths, quiet, today,
    yesterday,
)
from retep.goalroutes import shown as shown_goal
from retep.goalstore import GoalStore, Unreadable
from retep.jobstore import JobStore
from retep.render import DAY, add_section, clean, event_rows, first_line, grid
from retep.store import Store
from retep.todostore import TodoStore

FROM_HOUR = 4
TO_HOUR = 12
NIGHT_SECONDS = 18 * 3600  # for so long, a night shift counts as the last night
SHOWN_DONE = 4
SHOWN_AGENTS = 5
SHOWN_JOBS = 5


def is_due(now: float) -> bool:
    """Say whether the prompt should open with it now: in the morning, once a day.

    Not on the first day ever, when the overview introduces Retep. That day is noted here.
    """
    file = paths.home() / "morning-shown"
    try:
        shown = file.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        note_shown(now)
        return False
    except (OSError, ValueError):
        return False
    return FROM_HOUR <= time.localtime(now).tm_hour < TO_HOUR and shown != date.fromtimestamp(now).isoformat()


def note_shown(now: float) -> None:
    """Remember that this day has had its morning."""
    (paths.home() / "morning-shown").write_text(date.fromtimestamp(now).isoformat() + "\n", encoding="utf-8")


def read_stored(now: float) -> dict:
    """Return what join does, from the database alone. Raises what home.read does."""
    stored = home.read(now)
    found = stored["found"]
    path = paths.location() / "retep.db"
    with (
        closing(Store(path, read_only=True)) as store,
        closing(JobStore(path, read_only=True)) as jobs,
        closing(TodoStore(path, read_only=True)) as todos,
        closing(GoalStore(path, read_only=True)) as goals,
    ):
        # Only asked what it would offer. It starts nothing without a runner.
        offered = nightshift.NightShift(store, jobs, None, config.load(), todos).offered()
        night = nightroutes.with_results(nightshift.load(), jobs, now)
        found["goals"] = _goals(goals, now)
    return join(found, {}, night, offered, yesterday.read(now), _question(stored["view"], now), now)


def _goals(goals: GoalStore, now: float) -> list[dict]:
    found = []
    try:
        for goal in goals.goals("active"):
            # With days as text, as the daemon sends them.
            found.append(jsonable_encoder(shown_goal(goals, goal, date.fromtimestamp(now))))
    except Unreadable:
        return []  # `goals` says what is wrong.
    return found


def _question(view: dict, now: float) -> dict | None:
    """Return the project to ask about, or None. One a day is enough."""
    waiting = quiet.look(view, now)
    return waiting[0] if waiting else None


def join(
    found: dict, problems: dict, night: dict | None, offered: list[dict], done: dict, question: dict | None, now: float
) -> dict:
    """Bring together what today.read, the night shift, yesterday.read and quiet.look say."""
    chosen = today.pick(found, now)
    return {
        "found": found, "problems": problems, "chosen": chosen, "first": today.first_items(chosen, now),
        "plan": dayplan.split(found, problems, offered, now), "night": night, "done": done, "quiet": question,
    }


def day_rows(told: dict, now: float) -> list[tuple[str, str]]:
    """Return today's events and the person's own work in one list, by the clock."""
    rows = []
    for event in told["chosen"]["events"]:
        if date.fromtimestamp(max(event["start"], now)) == date.fromtimestamp(now):
            when, what = event_rows([event], now, with_day=True)[0]
            rows.append((now if event["all_day"] else event["start"], when, what))
    end = now + 2 * DAY  # What has no time comes last.
    for mine, row in zip(_by_time(told["plan"]["yours"]), dayplan.yours_rows(told["plan"]), strict=True):
        rows.append((mine["start"] or end, row[0], row[1]))
    result = []
    for _, when, what in sorted(rows, key=lambda row: row[0]):
        result.append((when, what))
    return result


def _by_time(yours: list[dict]) -> list[dict]:
    """Sort as dayplan.yours_rows does."""

    def begin(mine: dict) -> tuple:
        return mine["start"] is None, mine["start"] or 0

    return sorted(yours, key=begin)


def render_morning(told: dict, now: float, width: int) -> Group:
    """Lay out the morning for a window of so many columns."""
    day = time.localtime(now)
    title = Text("\nGood morning", style=f"bold {home.ACCENT}")
    title.append(f"  {time.strftime('%A', day)}, {day.tm_mday} {time.strftime('%B', day)}", style="not bold dim")
    parts = [title]
    for name, problem in told["problems"].items():
        parts.append(Text(f"\nProblem with {clean(name)}: {clean(problem)}", style="yellow"))
    if told["first"]:
        add_section(parts, "START WITH", Text("  " + told["first"][0]["text"]))
        parts.append(Text("  Begin: retep do 1", style="dim"))
    _add_night(parts, told, now)
    _add_done(parts, told["done"])
    rows = day_rows(told, now)
    if rows:
        add_section(parts, "TODAY", grid(rows))
    else:
        parts.append(Text("\nNothing is planned for today."))
    pressing = later.near(later.shown(), now)
    if pressing:
        add_section(parts, "REMINDERS", grid(later.rows(pressing, now)))
        parts.append(Text("  Done with one: retep later done <number>", style="dim"))
    if told["found"].get("google", {}).get("accounts"):
        for notice in told["plan"]["notices"]:
            parts.append(Text("  " + clean(notice), style="yellow"))
    agents = told["plan"]["agents"]
    if agents:
        add_section(parts, "YOUR AGENTS COULD", grid(dayplan.agent_rows(agents[:SHOWN_AGENTS], now)))
        more = f"and {len(agents) - SHOWN_AGENTS} more. " if len(agents) > SHOWN_AGENTS else ""
        parts.append(Text(f"  {more}Start them: retep plan", style="dim"))
    if told["chosen"]["goals"]:
        heading, lines = goalcommands.today_lines(told["chosen"]["goals"], now, width)
        add_section(parts, "GOALS" + heading, Group(*lines))
    question = told["quiet"]
    if question is not None:
        add_section(parts, "ONE QUESTION", Text(f"  {clean(question['project'])}: go on, park or drop? {quiet._about(question, now)}"))
        parts.append(Text("  Answer: retep quiet", style="dim"))
    parts.append(Text("\nMail, pull requests and all the rest: retep today", style="dim"))
    return Group(*parts)


def _add_night(parts: list, told: dict, now: float) -> None:
    """Add what the last night shift did, and other jobs that wait for the person."""
    night = told["night"]
    in_night = set()
    is_last = night is not None and (night["ended_at"] is None or now - night["ended_at"] < NIGHT_SECONDS)
    if is_last:
        rows, reviews = nightcommand.result_rows(night)
        for item in night["items"]:
            in_night.add(item["job"])
        add_section(parts, "OVERNIGHT", grid(rows))
        if night["ended_at"] is None:
            parts.append(Text("  Still at work: retep night", style="dim"))
        elif night["why"] != nightshift.ALL_DONE:
            parts.append(Text("  " + night["why"], style="dim"))
        if reviews:
            parts.append(Text(""))
            parts.append(grid(reviews))
    others = []
    for job in told["chosen"]["jobs"]:
        if job["id"] not in in_night:
            verb = {"needs_approval": "approve", "interrupted": "resume"}.get(job["state"], "review")
            others.append((f"retep {verb} {clean(job['id'])}", f"{clean(job['project_name'])} · {first_line(job['prompt'], 60)}"))
    if others:
        add_section(parts, "WAITING FOR YOU", grid(others[:SHOWN_JOBS]))


def _add_done(parts: list, done: dict) -> None:
    """Add a line for each project that got something done since yesterday."""
    rows = []
    for project in done["projects"]:
        counts = []
        for what, one, many in (
            ("commits", "commit", "commits"), ("merged", "merged", "merged"), ("todos", "to-do done", "to-dos done"),
            ("canvas", "off Canvas", "off Canvas"),
        ):
            if project[what]:
                counts.append(f"{len(project[what])} {one if len(project[what]) == 1 else many}")
        if counts:
            rows.append(("no project" if project["name"] is None else clean(project["name"]), " · ".join(counts)))
    if rows:
        add_section(parts, "SINCE YESTERDAY", grid(rows[:SHOWN_DONE]))
        if len(rows) > SHOWN_DONE:
            parts.append(Text(f"  and {len(rows) - SHOWN_DONE} more: retep status yesterday", style="dim"))


def run_morning(args: list[str], as_json: bool) -> int:
    """morning: ask every source, and show it."""
    if args:
        raise jobcommands._usage("morning [--json]")
    commands.tell_waiting("Looking at your night, calendar, courses and projects…")
    found, problems = today.read()
    now = time.time()
    answer = client.Client().get("/night")
    try:
        done = yesterday.read(now)
        question = _question(found.get("projects", {}), now)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        done = {"projects": []}
        question = None
        problems["what Retep stored"] = str(error)
    told = join(found, problems, answer["night"], answer["offered"], done, question, now)
    docommand.keep(told["first"], now)
    note_shown(now)
    if as_json:
        del told["found"]
        jobcommands._print_json(told)
        return 0
    console = Console()
    console.print(render_morning(told, now, console.width))
    return 0
