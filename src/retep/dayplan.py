"""plan: today, split into what the person does and when, and what agents could do meanwhile.

Rules decide both, and no model. How long something takes is not guessed from its words: it is an
hour, unless the to-do says otherwise in brackets.
"""

import re
import sys
import time
from datetime import date, datetime, timedelta

from rich.console import Console, Group
from rich.text import Text

from retep import client, commands, jobcommands, nightcommand, today, todo, week
from retep.render import DAY, add_section, clean, due_when, first_line, grid

SOURCES = ("google", "canvas")
MINUTES = 60
MOST_MINUTES = 12 * 60
STEP = 900  # seconds; a block begins on a quarter of an hour
MOST_YOURS = 8
FEW = 3  # with less to do than this, something without a near day is added
LONG_LATE = 7 * DAY
# A to-do that begins so is for a person, also when it is about a repository.
FOR_PEOPLE = (
    "ask", "attend", "book", "buy", "call", "choose", "decide", "discuss", "email", "go", "invite", "mail", "meet",
    "message", "pay", "phone", "practice", "present", "record", "reply", "schedule", "send", "sign", "talk", "tell", "text", "think",
)
NOTE = "An hour each, unless a to-do says how long, such as (30m) or (2h)."


def split(found: dict, problems: dict, offered: list[dict], now: float) -> dict:
    """Return {"notices", "yours", "agents"}. found and problems are as today.read has them.

    offered are the to-dos that a night shift would take. One of yours is {"id", "title", "when",
    "start", "end"}, by the clock, without times if there is no room or the calendar is not known.
    """
    agents = []
    taken = set()
    for item in offered:
        if is_for_agents(item["title"]):
            agents.append(item)
            taken.add(item["id"])
    laid_out = week.lay_out(found, problems, now)
    free = laid_out["days"][0]["free"]
    yours = []
    room = []
    for start, end in free or []:
        room.append([_rounded(start), end])
    for item in _yours(found, taken, now):
        seconds = minutes_of(item["title"]) * 60
        mine = {**item, "start": None, "end": None}
        for gap in room:
            if mine["start"] is None and gap[1] - gap[0] >= seconds:
                mine["start"] = gap[0]
                mine["end"] = gap[0] + seconds
                gap[0] = _rounded(mine["end"])
        yours.append(mine)

    def begin(mine: dict) -> tuple:
        return mine["start"] is None, mine["start"] or 0

    yours.sort(key=begin)
    return {"notices": laid_out["notices"], "knows_times": free is not None, "yours": yours, "agents": agents}


def is_for_agents(title: str) -> bool:
    """Say whether a to-do about a repository sounds like work for an agent."""
    words = re.findall(r"[\w-]+", title.casefold())
    return bool(words) and words[0] not in FOR_PEOPLE


def minutes_of(title: str) -> int:
    """Return how long a to-do says it takes, or an hour."""
    said = re.search(r"\((\d+(?:\.\d+)?)\s*(m|min|mins|minutes|h|hr|hrs|hour|hours)\)", title, re.I)
    if said is None:
        return MINUTES
    minutes = round(float(said[1]) * (60 if said[2].lower().startswith("h") else 1))
    return minutes if 0 < minutes <= MOST_MINUTES else MINUTES


def _rounded(at: float) -> float:
    """Return the next quarter of an hour."""
    return -(-at // STEP) * STEP


def _yours(found: dict, taken: set[int], now: float) -> list[dict]:
    """Return what the person should do today: what is due by tomorrow night, and a little more on a free day."""
    left_out = set(taken)
    undated = []
    for item in found.get("todos", []):
        if item.get("category") in (todo.WAITING, todo.SKYDIVE) or item.get("job_id") not in (None, "refused"):
            left_out.add(item["id"])
        elif item["due"] is None and item["source"] == "you" and item["id"] not in taken:
            undated.append(item)
    near = []
    later = []
    day = date.fromtimestamp(now) + timedelta(days=2)
    end_of_tomorrow = datetime(day.year, day.month, day.day).timestamp()
    for item in today.pick(found, now)["due_this_week"]:
        # A note says that a mail confirms it, or that the person took it off their list.
        is_settled = False
        for note in item["notes"]:
            if note.startswith(("mail says submitted", "off your")):
                is_settled = True
        if is_settled or item["id"] in left_out or item["due"] < now - LONG_LATE:
            continue
        kept = {"id": item["id"], "title": item["title"], "when": item["when"]}
        if item["due"] < end_of_tomorrow:
            near.append(kept)
        else:
            later.append(kept)
    for item in undated:
        later.append({"id": item["id"], "title": item["title"], "when": ""})
    return near[:MOST_YOURS] + later[: max(0, FEW - len(near))]


def yours_rows(plan: dict) -> list[tuple[str, str]]:
    """Return when and what for each of the person's own things, by the clock, then those without a time."""
    rows = []
    for mine in plan["yours"]:
        when = "no room today" if plan["knows_times"] else ""
        if mine["start"] is not None:
            when = f"{_clock(mine['start'])}–{_clock(mine['end'])}"
        about = first_line(mine["title"], 80)
        if mine["when"]:
            about += f"  · {clean(mine['when'])}"
        if mine["id"] is not None:
            about += f" · to-do {mine['id']}"
        rows.append((when, about))
    return rows


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def agent_rows(agents: list[dict], now: float) -> list[tuple[str, ...]]:
    """Return number, project, day and title of what agents could do."""
    rows = []
    for item in agents:
        rows.append((str(item["id"]), clean(item["project"]), due_when(item, now), first_line(item["title"], 80)))
    return rows


def render_plan(plan: dict, now: float) -> Group:
    """Lay out both lists."""
    parts = []
    for notice in plan["notices"]:
        parts.append(Text("\n" + clean(notice), style="yellow"))
    if plan["yours"]:
        add_section(parts, "YOURS", grid(yours_rows(plan)))
        if plan["knows_times"]:
            parts.append(Text("  " + NOTE, style="dim"))
    else:
        parts.append(Text("\nNothing is waiting for you today."))
    if plan["agents"]:
        add_section(parts, "YOUR AGENTS", grid(agent_rows(plan["agents"], now)))
        parts.append(Text("  A team for each, on a branch of its own. Nothing is merged or pushed.", style="dim"))
    else:
        parts.append(
            Text(
                "\nNothing here is for agents. They take to-dos that name a project where they may work:"
                " retep todo add <what to do in which project>",
                style="dim",
            )
        )
    return Group(*parts)


def run_plan(args: list[str], as_json: bool) -> int:
    """plan: split the day, and start agents on their part after a yes."""
    if args:
        raise jobcommands._usage("plan [--json]")
    commands.tell_waiting("Looking at your calendar, courses and to-dos…")
    found, problems = today.read(SOURCES)
    daemon = client.Client()
    now = time.time()
    plan = split(found, problems, daemon.get("/night")["offered"], now)
    if as_json:
        jobcommands._print_json(plan)
        return 0
    Console().print(render_plan(plan, now))
    if not plan["agents"]:
        return 0
    chosen = nightcommand.choose("Start your agents? Enter for all, numbers for some, n for none: ", plan["agents"])
    if not chosen:
        print("Nothing was started.")
        return 0
    is_fine = True
    for item in plan["agents"]:
        if item["id"] in chosen:
            is_fine = _start(daemon, item) and is_fine
    return 0 if is_fine else 1


def _start(daemon, item: dict) -> bool:
    """Have a team do a to-do, and say so. Return whether it was taken."""
    body = {
        "project": item["project"], "prompt": item["title"] + jobcommands.AWAY, "profile": "edit", "origin": "cli",
        "team": True, "submission_id": jobcommands._new_submission(),
    }
    title = first_line(item["title"], 60)
    try:
        job = jobcommands._submit(daemon, body)["job"]
        daemon.post(f"/todos/{item['id']}/change", {"job_id": job["id"]})
    except client.RequestFailed as error:
        print(f"Not started: {title}. {clean(error)}", file=sys.stderr)
        return False
    print(f"Started: {title}. Watch it: retep watch {clean(job['id'])}")
    return True
