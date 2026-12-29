"""handoff: go on with a Claude or Codex session in the other agent, in the same folder.

The other agent is told what was asked for, what was said last and what changed. That is read
from the session's own file, only now, and goes to the other agent's company, so the person
sees it on request and is asked first. Secrets that look like secrets are masked.
"""

import json
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import psutil

from retep import agentsview, claude_cli, client, codex_cli, gitio, jobcommands, memory
from retep.collectors import sessions
from retep.collectors.processes import agent_for
from retep.paths import is_inside, true_path
from retep.redact import SECRET_NAMES, redact
from retep.render import ago, clean, first_line

USAGE = "handoff <project or session id> [--to codex|claude] [--show] [--json]"
OTHER = {"claude": "codex", "codex": "claude"}
DAYS = 14
FIRST_ASKED = 2  # the person's first messages, which say what it is about
LAST_ASKED = 6
LAST_SAID = 3
MESSAGE_LENGTH = 2500
DIFF_LENGTH = 12_000
MAX_BYTES = 200_000_000
LOGIN_FILES = [".netrc", ".npmrc", ".pypirc"]  # these hold passwords and tokens too


@dataclass
class Session:
    """A conversation found on this Mac."""

    agent: str
    folder: Path
    at: float
    asked: list[str]  # what the person wrote, in order
    said: list[str]  # what the agent answered


def find(where: str, now: float) -> tuple[Session, str | None]:
    """Return the session meant by a project or an ID, and the name of the project it is in.

    For a project, a session is passed over if its folder is gone, as a merged worktree is, or
    if nothing was asked in it yet.
    """
    daemon = client.Client()
    projects = daemon.get("/projects")["projects"]
    folder = None
    agent = None
    session_id = None
    for project in projects:
        if project["name"].casefold() == where.casefold():
            folder = Path(project["path"])
    if folder is None:
        for given in agentsview.claude_sessions() or []:
            if where and where in (given["id"], given["session_id"]):
                folder = Path(given["folder"])
                agent = "claude"
                session_id = given["session_id"]
    if folder is None:
        # Codex keeps no list of open sessions, so agents shows its processes.
        folder = _codex_folder(where)
        agent = "codex"
    if folder is None:
        for job in daemon.get("/jobs")["jobs"]:
            if job["id"] == where and job.get("is_team"):
                raise ValueError(
                    "That job is done by a team, which cannot be handed over. To have it planned again for"
                    f' one agent: retep resume {where} "<message>" --agent codex, or --agent claude'
                )
            if job["id"] == where:
                other = OTHER.get(job["agent"], "claude")
                raise ValueError(f"That is a job of Retep's. Hand it over with: retep resume {where} --agent {other}")
        raise ValueError(f"There is no project or session {where}. See: retep agents")
    problem = f"No session of the last {DAYS} days was found for {where}."
    codex_home, claude_home = sessions.homes()
    for found in sessions._sessions(codex_home, claude_home, now - DAYS * 86400):
        if session_id is not None:
            matches = found.file.stem == session_id
        else:
            matches = is_inside(found.folder, true_path(folder)) and agent in (None, found.agent)
        if matches and not found.folder.is_dir():
            problem = f"The folder {found.folder} is gone."
            matches = False
        if matches:
            asked, said = read_messages(found.agent, found.file)
            if not asked:
                problem = "Nothing that you asked for could be read in that session."
                matches = False
        if matches:
            inside = agentsview.project_of(str(found.folder), projects)
            known_name = None
            for project in projects:
                if project["name"] == inside:
                    known_name = inside
            return Session(found.agent, found.folder, found.at, asked, said), known_name
    raise ValueError(problem)


def _codex_folder(where: str) -> Path | None:
    """Return the folder of the open Codex session with this process number, or None."""
    if not where.isdecimal():
        return None
    try:
        process = psutil.Process(int(where))
        if agent_for(process.name()) == "codex":
            return Path(process.cwd())
    except (psutil.Error, OSError, OverflowError):
        pass
    return None


def read_messages(agent: str, file: Path) -> tuple[list[str], list[str]]:
    """Return what the person asked and what the agent said, each in order."""
    if file.stat().st_size > MAX_BYTES:
        raise ValueError("That session is too long to read.")
    with file.open(encoding="utf-8", errors="replace") as lines:
        return messages(agent, lines)


def messages(agent: str, lines: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return the same as read_messages, from lines of a session's file."""
    asked = []
    said = []
    for line in lines:
        try:
            role, text = _message(agent, json.loads(line))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        text = text.strip()
        # The programs put their own notes among the person's messages, as <tags>.
        if not text or (role == "user" and text.startswith(("<", "# AGENTS.md", "Caveat:", "[Request interrupted"))):
            continue
        chosen = asked if role == "user" else said
        if not chosen or chosen[-1] != text:
            chosen.append(text)
    return asked, said


def _message(agent: str, record: dict) -> tuple[str, str]:
    """Return who wrote a line of a session and its text, which is empty for other lines."""
    if agent == "claude":
        for mark in ("isMeta", "isSidechain", "isCompactSummary"):
            if record.get(mark):
                return "", ""
        if record["type"] not in ("user", "assistant"):
            return "", ""
        given = record["message"]
    else:
        given = record["payload"]
        if record["type"] != "response_item" or given["type"] != "message":
            return "", ""
        if given["role"] not in ("user", "assistant"):
            return "", ""
    content = given["content"]
    if type(content) is str:
        return given["role"], content
    parts = []
    for item in content:
        if item.get("type") in ("text", "input_text", "output_text"):
            parts.append(item["text"])
    return given["role"], "\n".join(parts)


def changes_in(folder: Path) -> str:
    """Describe the folder's repository: its branch, changed files and diff."""
    try:
        branch = gitio.run_git(folder, ["rev-parse", "--abbrev-ref", "HEAD"]).strip()
        status = gitio.run_git(folder, ["status", "--short", "--ignore-submodules=dirty"], 60).rstrip()
        # Files whose names look secret are listed above, but their content stays here.
        # The same goes for all that is in a folder with such a name.
        hidden = []
        for pattern in [*SECRET_NAMES, *LOGIN_FILES, ".env*"]:
            hidden.append(f":(exclude,icase,glob)**/{pattern}")
            hidden.append(f":(exclude,icase,glob)**/{pattern}/**")
        diff = gitio.run_git(
            folder, ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty", "HEAD", "--", ".", *hidden], 60
        )
    except gitio.GitError:
        return "This folder has no repository with commits, so look at the files themselves."
    parts = [f"Branch: {branch}", "Changed and new files:\n" + (status[:4000] or "none")]
    if diff:
        # Masked before it is cut, which could leave half of a secret.
        shown = redact(diff)[:DIFF_LENGTH]
        if len(diff) > DIFF_LENGTH:
            shown += "\n[the rest is left out: run git diff]"
        parts.append("Changes not committed yet:\n" + shown)
    return "\n\n".join(parts)


def brief(session: Session, changes: str, notes: list[dict]) -> str:
    """Return what the other agent is told."""
    asked = session.asked
    said = session.said
    parts = [
        f"You are taking over work that another agent, {session.agent}, did in this folder."
        " Go on from where it stopped. First look at the files: they are right where this differs."
        " Then say in a few lines what is done and what is left, before you change anything."
    ]
    first = asked[:FIRST_ASKED]
    later = asked[FIRST_ASKED:][-LAST_ASKED:]
    left_out = len(asked) - len(first) - len(later)
    parts.append("What the person first asked for:\n\n" + _quote(first))
    if later:
        note = f" ({left_out} messages in between are left out)" if left_out else ""
        parts.append(f"What they asked for last{note}:\n\n" + _quote(later))
    if said:
        parts.append(f"What {session.agent} said last:\n\n" + _quote(said[-LAST_SAID:]))
    kept = memory.told(notes)
    if kept is not None:
        parts.append(kept)
    parts.append("The state of the folder:\n\n" + changes)
    # An argument of a program cannot hold a zero byte.
    return redact("\n\n".join(parts)).replace("\0", "")


def _quote(messages: list[str]) -> str:
    result = []
    for text in messages:
        text = redact(text)
        if len(text) > MESSAGE_LENGTH:
            text = text[:MESSAGE_LENGTH] + " [cut]"
        result.append("> " + text.replace("\n", "\n> "))
    return "\n\n".join(result)


def program(agent: str) -> str:
    """Return the agent's program, or raise ValueError."""
    found = codex_cli.find_codex() if agent == "codex" else claude_cli.find_claude()
    if found is None:
        raise ValueError(f"{agent.capitalize()} is not installed.")
    return str(found)


def run_handoff(args: list[str], as_json: bool) -> int:
    """handoff <project or session id>: open the other agent where this one stopped."""
    words, options = jobcommands._parse(args, ["--to"], ["--show"], USAGE)
    if len(words) != 1 or options.get("--to", "codex") not in OTHER:
        raise jobcommands._usage(USAGE)
    try:
        session, project = find(words[0], time.time())
        to = options.get("--to") or OTHER[session.agent]
        start = program(to)
        text = brief(session, changes_in(session.folder), _notes(project))
    except (ValueError, OSError) as error:
        print(clean(error), file=sys.stderr)
        return 1
    about = {
        "from": session.agent, "to": to, "folder": str(session.folder), "last_active": session.at,
        "first_request": first_line(session.asked[0], 120), "brief": text,
    }
    if as_json:
        jobcommands._print_json(about)
        return 0
    print(f"From:   {session.agent.capitalize()}, last active {ago(session.at, time.time())}")
    print(f"To:     {to.capitalize()}, in {clean(session.folder)}")
    print(f"About:  {first_line(session.asked[0], 120)}")
    if "--show" in options:
        print()
        for line in text.split("\n"):
            print("  " + clean(line))
        return 0
    if not jobcommands._has_terminal():
        print("Opening an agent needs a terminal. To see what it would be told: --show", file=sys.stderr)
        return 1
    print(f"{to.capitalize()} gets your main messages from that session, its last answers and the")
    print(f"uncommitted changes: {len(text):,} characters. Read them first with: --show")
    print(f"It works in the same folder, so leave the {session.agent.capitalize()} session alone meanwhile.")
    if not jobcommands._commands()._ask_yes(f"Open {to.capitalize()} there now?", sys.stdout):
        print("Nothing was opened.")
        return 0
    sys.stdout.flush()
    return subprocess.run([start, text], cwd=session.folder, check=False).returncode


def _notes(project: str | None) -> list[dict]:
    """Return the notes for a project. Outside of any, those for every project."""
    if project is not None:
        return client.Client().get("/memories?project=" + quote(project, safe=""))["memories"]
    found = []
    for note in client.Client().get("/memories")["memories"]:
        if note["everywhere"]:
            found.append(note)
    return found
