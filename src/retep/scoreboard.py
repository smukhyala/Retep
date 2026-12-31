"""scoreboard: whose work the person kept, Codex's or Claude's, in each project.

What counts is their own decision: merged work was kept, and discarded work was not. The board is
looked at again and again while jobs come in, so the usual margin of error would name a wrong
winner sooner or later. The ranges here hold however often one looks: they are the shares that a
bet against them, spread evenly over all shares, has not won 1/ALPHA times its stake from.
"""

import math
import shlex
import sqlite3
import sys
from contextlib import closing

from rich.console import Console, Group
from rich.text import Text

from retep import jobcommands, paths, waiting
from retep.jobinput import project_named
from retep.jobstore import JobStore
from retep.models import RETEP, STATES, Job
from retep.render import add_section, clean, grid
from retep.store import Store

USAGE = "scoreboard [<project>] [--json]"
AGENTS = ("codex", "claude")
ALPHA = 0.05  # how often a project may name a winner between equals, over all looks and agents
STEPS = 60  # halvings when an end of a range is looked for
DROPPED = "Its work was discarded."  # as jobwork.discard notes it
GAVE_UP = ("limit", "stuck")  # endings of a team that did not get it done


def read(name: str | None = None) -> dict:
    """Return {"projects": [board]}, the one with most decisions first. Raises ValueError for a wrong name.

    A board is {"project", "agents", "better", "try_next"}, and an agent in it is {"agent", "kept",
    "dropped", "failed", "waiting", "low", "high"}.
    """
    path = paths.location() / "retep.db"
    with closing(Store(path, read_only=True)) as store:
        projects = store.projects()
    wanted = None
    if name is not None:
        wanted = project_named(projects, name)
        if wanted is None:
            raise ValueError(f"There is no project named {name}. See: retep projects")
    names = {}
    for project in projects:
        names[project.id] = project.name
    tallies = {}
    with closing(JobStore(path, read_only=True)) as jobs:
        for job in jobs.own_jobs_in(STATES):
            result = _result(job)
            if result is None or (wanted is not None and job.project_id != wanted.id):
                continue
            tally = tallies.setdefault(job.project_id, {"name": names.get(job.project_id, job.project_name), "agents": {}})
            for agent in _writers(jobs, job):
                counts = tally["agents"].setdefault(agent, {"kept": 0, "dropped": 0, "failed": 0, "waiting": 0})
                counts[result] += 1
    boards = []
    for tally in tallies.values():
        if tally["agents"]:
            boards.append(_board(tally["name"], tally["agents"]))
    return {"projects": sorted(boards, key=_decided, reverse=True)}


def _result(job: Job) -> str | None:
    """Return what became of a job's work, or None if that says nothing about its agent."""
    if job.profile == "read":
        return None
    if job.landed_at is not None:
        return "kept"
    if job.state == "cancelled" and DROPPED in (job.note or ""):
        return "dropped"
    if job.state == "succeeded" and job.changed_files:
        return "waiting"
    if job.state != "failed" or waiting.ended_so(job.id):
        return None
    if job.is_team:
        return "failed" if job.ending in GAVE_UP else None
    # What Retep or the Mac had trouble with is not the agent's doing.
    return "failed" if job.ending in GAVE_UP or job.error_by not in (None, RETEP) else None


def _writers(jobs: JobStore, job: Job) -> list[str]:
    """Return the agents that did the work of a job: in a team, those of its workers."""
    if not job.is_team:
        return [job.agent]
    found = []
    for child in jobs.all_children(job.id):
        if child.role == "worker" and child.plan_number == job.plan_number and child.agent not in found:
            found.append(child.agent)
    return found


def _board(name: str, counted: dict[str, dict]) -> dict:
    agents = []
    tally = {}
    for agent in sorted(counted):
        counts = counted[agent]
        tally[agent] = [counts["kept"], counts["dropped"] + counts["failed"]]
        low, high = likely(*tally[agent])
        agents.append({"agent": agent, **counts, "low": low, "high": high})
    for agent in AGENTS:
        tally.setdefault(agent, [0, 0])

    def promise(agent: str) -> tuple:
        # The one that may still turn out best. Of two such, the one that is known less.
        return likely(*tally[agent])[1], -sum(tally[agent])

    winner = better(tally)
    return {"project": name, "agents": agents, "better": winner, "try_next": winner or max(tally, key=promise)}


def _decided(board: dict) -> int:
    count = 0
    for agent in board["agents"]:
        count += agent["kept"] + agent["dropped"] + agent["failed"]
    return count


def likely(kept: int, lost: int, alpha: float = ALPHA / len(AGENTS)) -> tuple[float, float]:
    """Return the lowest and highest share of kept work that these jobs still allow.

    The bet against a share p has grown to B(kept + 1, lost + 1) / (p^kept (1 - p)^lost). If p is
    the true share, it ever reaches 1/alpha with a chance of at most alpha (Ville's inequality).
    """
    if kept + lost == 0:
        return 0.0, 1.0
    won = math.lgamma(kept + 1) + math.lgamma(lost + 1) - math.lgamma(kept + lost + 2)

    def is_out(share: float) -> bool:
        against = won
        if kept:
            against -= kept * math.log(share)
        if lost:
            against -= lost * math.log(1 - share)
        return against >= math.log(1 / alpha)

    middle = kept / (kept + lost)
    low = 0.0 if kept == 0 else _edge(is_out, 0.0, middle)
    high = 1.0 if lost == 0 else _edge(is_out, 1.0, middle)
    return low, high


def _edge(is_out, outside: float, inside: float) -> float:
    """Return where is_out changes between two shares, by halving."""
    for _ in range(STEPS):
        middle = (outside + inside) / 2
        if is_out(middle):
            outside = middle
        else:
            inside = middle
    return inside


def better(tally: dict[str, list[int]]) -> str | None:
    """Return the agent whose range lies above those of all others, or None. tally has [kept, lost]."""
    for agent in tally:
        lowest = likely(*tally[agent])[0]
        is_above = len(tally) > 1
        for other in tally:
            if other != agent and likely(*tally[other])[1] >= lowest:
                is_above = False
        if is_above:
            return agent
    return None


def render_boards(boards: list[dict]) -> Group:
    """Lay out each project with its agents, what that says, and which agent to try next."""
    parts = []
    for board in boards:
        rows = []
        for agent in board["agents"]:
            decided = agent["kept"] + agent["dropped"] + agent["failed"]
            notes = []
            if decided:
                notes.append(f"likely {agent['low']:.0%} to {agent['high']:.0%}")
            for count, word in ((agent["dropped"], "discarded"), (agent["failed"], "failed"), (agent["waiting"], "to review")):
                if count:
                    notes.append(f"{count} {word}")
            rows.append((clean(agent["agent"]).title(), f"{agent['kept']} of {decided} kept", " · ".join(notes)))
        add_section(parts, clean(board["project"]), grid(rows))
        if board["better"] is not None:
            parts.append(Text(f"  {clean(board['better']).title()} suits it better."))
        else:
            parts.append(Text("  Too early to say which suits it better."))
        project = shlex.quote(clean(board["project"]))
        parts.append(Text(f"  Next: retep run {project} <task> --agent {clean(board['try_next'])}", style="dim"))
    parts.append(
        Text(
            "\nKept is what you merged. The ranges hold however often you look, but not if you give one agent the harder tasks.",
            style="dim",
        )
    )
    return Group(*parts)


def run_scoreboard(args: list[str], as_json: bool) -> int:
    """scoreboard: show whose work the person kept, in every project or in one."""
    if args and args[0].startswith("-"):
        raise jobcommands._usage(USAGE)
    try:
        answer = read(" ".join(args) or None)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        print(clean(error), file=sys.stderr)
        return 1
    if as_json:
        jobcommands._print_json(answer)
    elif not answer["projects"]:
        print("No agent has changed anything yet that you could keep. The board fills as you merge or discard work: retep review")
    else:
        Console().print(render_boards(answer["projects"]))
    return 0
