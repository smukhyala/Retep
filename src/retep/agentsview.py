"""Every agent at work on this Mac: Retep's jobs, and Claude and Codex sessions opened elsewhere."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
from rich.console import Console, Group
from rich.text import Text

from retep import claude_cli, client
from retep.collectors.processes import agent_for
from retep.paths import is_inside
from retep.render import add_section, age, clean, first_line, grid, state_name

SECONDS = 15
END_SECONDS = 8  # how long a session gets to end by itself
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
            state = MEANINGS.get(state, state or "open")
            if given.get("kind") == "background" and given.get("pid") is None:
                # Claude Code ends an idle one after a while, and goes on listing it.
                state += ", but not running"
            sessions.append(
                {
                    # What stops it: Claude's own ID in the background, or else its process.
                    "id": str(given.get("id") or given.get("pid") or ""),
                    "pid": given.get("pid"),
                    "session_id": str(given.get("sessionId") or ""),
                    "agent": "claude",
                    "folder": str(given.get("cwd") or ""),
                    "kind": str(given.get("kind") or ""),
                    "state": state,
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
    from retep import commands

    daemon = client.Client()
    projects = daemon.get("/projects")["projects"]
    jobs = []
    for job in daemon.get("/jobs")["jobs"]:
        if job["state"] in OPEN_JOBS:
            jobs.append(job)
    # Codex sessions are known from the last look, which may be minutes old.
    view = commands.fresh_status(daemon)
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
                    "id": str(value["pid"]), "pid": value["pid"],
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
            rows.append((clean(session["id"]), clean(session["project"]), details))
        add_section(parts, f"{agent.upper()} SESSIONS ({len(rows)})", grid(rows))
    if not parts:
        parts.append(Text("No agent is working on this Mac."))
    if agents:
        parts.append(Text("\nEnd a session: retep agents stop <id>. Go on with it in the other agent: retep handoff <id>", style="dim"))
    parts.append(Text("\nStart one: retep run <project> <task>. What is left: retep usage", style="dim"))
    return Group(*parts)


def stop_session(session: dict, force: bool) -> str | None:
    """End a session that collect listed. Return why that failed, or None."""
    if session["kind"] == "background":
        # Claude Code runs these itself, and keeps the conversation.
        claude = claude_cli.find_claude()
        if claude is None:
            return "Claude Code is not installed."
        try:
            done = subprocess.run(
                [str(claude), "stop", session["id"]],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "Claude Code did not answer."
        if done.returncode != 0 and session["pid"] is None:
            return (
                "Claude Code did not confirm it, but lists no process for this session: it is"
                f" probably only left in the list. To take it off: claude rm {session['id']}"
            )
        if done.returncode != 0:
            return "Claude Code could not stop it: " + first_line(done.stderr or done.stdout, 200)
        return None
    try:
        process = psutil.Process(session["pid"])
        # The list may be minutes old, and the number may belong to another program by now.
        if agent_for(process.name()) != session["agent"]:
            return "It has ended already."
        if process.pid in _own_ancestors():
            return "Retep is running inside that session, so it does not end it."
        if force:
            process.kill()
        else:
            process.terminate()
        process.wait(END_SECONDS)
    except psutil.NoSuchProcess:
        return None
    except psutil.TimeoutExpired:
        return f"It has not ended. To end it at once: retep agents stop {session['id']} --force"
    except psutil.Error:
        return "macOS does not let Retep end it."
    return None


def _own_ancestors() -> set[int]:
    pids = {os.getpid()}
    for parent in psutil.Process().parents():
        pids.add(parent.pid)
    return pids


def _run_stop(args: list[str], as_json: bool) -> int:
    from retep import commands

    force = "--force" in args
    ids = []
    for arg in args:
        if arg != "--force":
            ids.append(arg)
    if len(ids) != 1:
        raise commands.UsageError("agents stop <id> [--force] [--json]")
    answer = collect()
    for job in answer["jobs"]:
        if job["id"] == ids[0]:
            print(f"That is one of Retep's jobs. Stop it with: retep stop {ids[0]}", file=sys.stderr)
            return 1
    chosen = None
    for session in answer["sessions"]:
        if session["id"] == ids[0]:
            chosen = session
    if chosen is None:
        print(f"No session has the ID {clean(ids[0])}. See them with: retep agents", file=sys.stderr)
        return 1
    about = f"{chosen['agent'].capitalize()} in {clean(chosen['project'])}, {clean(chosen['state'])}"
    if chosen["started_at"] is not None:
        about += f", started {age(chosen['started_at'], time.time())}"
    out = sys.stderr if as_json else sys.stdout
    print(about, file=out)
    if not commands._ask_yes("End this session? What it is doing now is cut off.", out):
        print("Nothing was stopped.", file=out)
        return 1
    problem = stop_session(chosen, force)
    if as_json:
        commands._print_json({"id": chosen["id"], "stopped": problem is None, "problem": problem})
    elif problem is None:
        print("Stopped.")
        if chosen["kind"] == "background":
            print(f"Its conversation is kept. To go on with it: claude attach {clean(chosen['id'])}")
    else:
        print(clean(problem), file=sys.stderr)
    return 0 if problem is None else 1


def run_agents(args: list[str], as_json: bool) -> int:
    """Show every agent at work, or end a session."""
    from retep import commands

    if args[:1] == ["stop"]:
        return _run_stop(args[1:], as_json)
    if args:
        raise commands.UsageError("agents [stop <id> [--force]] [--json]")
    answer = collect()
    if as_json:
        commands._print_json(answer)
    else:
        Console().print(render_agents(answer, time.time()))
    return 0
