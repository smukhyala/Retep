"""Every agent at work on this Mac: Retep's jobs, and Claude and Codex sessions opened elsewhere."""

import json
import subprocess
import time
from pathlib import Path

from rich.console import Console, Group
from rich.text import Text

from retep import claude_cli, client
from retep.paths import is_inside
from retep.render import add_section, age, clean, first_line, grid, state_name

SECONDS = 15
OPEN_JOBS = ("needs_approval", "interrupted", "running", "queued")
# What Claude Code calls a session's status or state, in words.
MEANINGS = {"busy": "working", "idle": "waiting for you", "blocked": "needs you"}


def claude_sessions() -> list[dict] | None:
    """Return the sessions Claude Code says are open, or None if it does not say."""
    claude = claude_cli.find_claude()
    if claude is None:
        return None
    try:
        done = subprocess.run(
            [str(claude), "agents", "--json"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, check=False,
        )
        sessions = []
        for given in json.loads(done.stdout):
            started = given.get("startedAt")
            state = str(given.get("status") or given.get("state") or "")
            sessions.append(
                {
                    "agent": "claude",
                    "folder": str(given.get("cwd") or ""),
                    "kind": str(given.get("kind") or ""),
                    "state": MEANINGS.get(state, state or "open"),
                    "name": str(given.get("name") or ""),
                    "started_at": None if started is None else float(started) / 1000,
                }
            )
        return sessions
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, AttributeError):
        return None


def project_of(folder: str, projects: list[dict]) -> str:
    """Return the project a folder is in, or the folder's own name."""
    best = None
    for project in projects:
        if is_inside(Path(folder), Path(project["path"])):
            if best is None or len(project["path"]) > len(best["path"]):
                best = project
    if best is not None:
        return best["name"]
    return Path(folder).name or "unknown"


def collect() -> dict:
    """Gather everything that render_agents shows."""
    daemon = client.Client()
    projects = daemon.get("/projects")["projects"]
    jobs = []
    for job in daemon.get("/jobs")["jobs"]:
        if job["state"] in OPEN_JOBS:
            jobs.append(job)
    view = daemon.get("/status")
    sessions = claude_sessions()
    found = []
    for session in sessions or []:
        found.append({**session, "project": project_of(session["folder"], projects)})
    for fact in view["running"]:
        value = fact["value"]
        name = value.get("agent")
        # Claude's own list says more than its processes do.
        if name == "codex" or (name == "claude" and sessions is None):
            project = view["project_names"].get(fact["project_id"], "unknown")
            found.append(
                {
                    "agent": name, "folder": "", "kind": "process", "state": "open", "name": "",
                    "started_at": value["started_at"], "project": project,
                }
            )
    return {"jobs": jobs, "sessions": found}


def render_agents(answer: dict, now: float) -> Group:
    """Lay out the jobs, then the sessions of each agent."""
    parts = []
    if answer["jobs"]:
        rows = []
        for job in answer["jobs"]:
            rows.append(
                (clean(job["id"]), clean(job["project_name"]),
                 f"{state_name(job['state'])} · {first_line(job['prompt'])}")
            )
        add_section(parts, f"RETEP JOBS ({len(rows)})", grid(rows))
        parts.append(Text("  More: retep jobs <id>", style="dim"))
    agents = {}
    for session in answer["sessions"]:
        agents.setdefault(session["agent"], []).append(session)
    for agent in sorted(agents):
        rows = []
        for session in agents[agent]:
            details = clean(session["state"])
            if session["kind"] == "background":
                details += " · in the background"
            if session["started_at"] is not None:
                details += f" · started {age(session['started_at'], now)}"
            if session["name"]:
                details += " · " + first_line(session["name"])
            rows.append((clean(session["project"]), details))
        add_section(parts, f"{agent.upper()} SESSIONS ({len(rows)})", grid(rows))
    if not parts:
        parts.append(Text("No agent is working on this Mac."))
    parts.append(Text("\nStart one: retep run <project> <task>. What is left: retep usage", style="dim"))
    return Group(*parts)


def run_agents(args: list[str], as_json: bool) -> int:
    """Show every agent at work."""
    from retep import commands

    if args:
        raise commands.UsageError("agents [--json]")
    answer = collect()
    if as_json:
        commands._print_json(answer)
    else:
        Console().print(render_agents(answer, time.time()))
    return 0
