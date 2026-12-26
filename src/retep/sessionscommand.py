"""sessions: find an earlier conversation with Claude or Codex on this Mac, and go on with it.

The agents' own files are read, only when asked, and nothing of them is stored or sent.
"""

import shlex
import sqlite3
import sys
import time
from pathlib import Path

from rich.console import Console, Group
from rich.text import Text

from retep import discovery, handoff, jobcommands, paths
from retep.collectors import sessions
from retep.models import Project
from retep.redact import redact
from retep.render import add_section, ago, clean, first_line, grid
from retep.store import Store

USAGE = "sessions [<project> | find <words> | <id>] [--days N] [--json]"
LIST_DAYS = 30
FIND_DAYS = 180
ALL_DAYS = 10_000
MAX_SHOWN = 15
TAIL = 2_000_000  # bytes read from the end of a file for what was asked last
HEAD_LINES = 400
AROUND = 60  # characters shown on each side of what was found
SHOWN_ASKED = 12
ID_LENGTH = 6


def short_id(file: Path) -> str:
    """Return the end of a session's own ID. The start of Codex's is only the time."""
    return file.stem[-ID_LENGTH:]


def full_id(agent: str, file: Path) -> str:
    """Return the ID that the agent's program takes. Codex puts the time in front of it."""
    return file.stem if agent == "claude" else file.stem[-36:]


def go_on(agent: str, folder: Path, file: Path) -> str:
    """Return the shell command that opens a session again."""
    session_id = shlex.quote(full_id(agent, file))
    start = f"claude --resume {session_id}" if agent == "claude" else f"codex resume {session_id}"
    return f"cd {shlex.quote(str(folder))} && {start}"


def recent(days: int, now: float) -> list:
    """Return the sessions of the last days, newest first, without those of Retep's own jobs."""
    own = paths.location().resolve()
    found = []
    for session in sessions._sessions(*sessions.homes(), now - days * 86400):
        if not paths.is_inside(session.folder, own):
            found.append(session)
    return found


def ends(agent: str, file: Path) -> tuple[str, str]:
    """Return what was asked first and last, without reading all of a long file."""
    first = ""
    with file.open(encoding="utf-8", errors="replace") as lines:
        head = []
        for line in lines:
            head.append(line)
            if len(head) >= HEAD_LINES:
                break
    asked, _ = handoff.messages(agent, head)
    if asked:
        first = asked[0]
    with file.open("rb") as handle:
        handle.seek(max(0, file.stat().st_size - TAIL))
        tail = handle.read().decode("utf-8", "replace").split("\n")
    asked, _ = handoff.messages(agent, tail)
    return first, asked[-1] if asked else first


def find_in(agent: str, file: Path, words: list[str]) -> str | None:
    """Return the newest message that has all the words, cut to the part around the first."""
    lines = []
    with file.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            lowered = line.casefold()
            fits = True
            for word in words:
                # Other characters may be written as codes in the file.
                if word.isascii() and word.isalnum() and word not in lowered:
                    fits = False
                    break
            if fits:
                lines.append(line)
    if not lines:
        return None
    asked, said = handoff.messages(agent, lines)
    for text in [*reversed(asked), *reversed(said)]:
        # Masked before it is cut, which could leave half of a secret.
        plain = " ".join(redact(text).split())
        lowered = plain.casefold()
        if all(word in lowered for word in words):
            at = lowered.index(words[0])
            start = max(0, at - AROUND)
            end = at + len(words[0]) + AROUND
            return ("…" if start else "") + plain[start:end] + ("…" if end < len(plain) else "")
    return None


def _projects() -> list[Project]:
    try:
        store = Store(paths.location() / "retep.db", read_only=True)
    except (RuntimeError, sqlite3.Error):
        return []  # The sessions are of use without the names too.
    try:
        return store.projects()
    finally:
        store.close()


def _where(session, projects: list[Project]) -> str:
    project = discovery.project_for(session.folder, projects)
    return session.folder.name if project is None else project.name


def run_sessions(args: list[str], as_json: bool) -> int:
    """sessions: list them, find words in them, or show one."""
    words, options = jobcommands._parse(args, ["--days"], [], USAGE)
    days = options.get("--days")
    if days is not None and not (days.isascii() and days.isdecimal() and 0 < int(days) < ALL_DAYS):
        raise jobcommands._usage(USAGE)
    now = time.time()
    projects = _projects()
    if words[:1] == ["find"]:
        wanted = " ".join(words[1:]).casefold().split()
        if not wanted:
            raise jobcommands._usage(USAGE)
        return _find(wanted, int(days or FIND_DAYS), projects, now, as_json)
    if len(words) > 1:
        raise jobcommands._usage(USAGE + "  To search: sessions find <words>")
    found = recent(int(days or LIST_DAYS), now)
    if words:
        named = []
        for session in found:
            if _where(session, projects).casefold() == words[0].casefold():
                named.append(session)
        if not named:
            for session in recent(ALL_DAYS, now):
                if short_id(session.file) == words[0].casefold():
                    return _show(session, projects, now, as_json)
            for project in projects:
                if project.name.casefold() == words[0].casefold():
                    since = int(days or LIST_DAYS)
                    print(
                        f"No conversation in {clean(project.name)} in the last {since} days."
                        f" Look further back with: --days {since * 3}", file=sys.stderr,
                    )
                    return 1
            print(f"There is no session or project {clean(words[0])} here. To search: retep sessions find <words>", file=sys.stderr)
            return 1
        found = named
    rows = []
    more = 0
    for session in found:
        if len(rows) == MAX_SHOWN:
            more = 1
            break
        try:
            first, last = ends(session.agent, session.file)
        except OSError:
            continue
        if first or last:
            rows.append(_about(session, projects, first_line(redact(last), 90)))
    return _print(rows, more, "LAST ASKED", now, as_json)


def _find(words: list[str], days: int, projects: list[Project], now: float, as_json: bool) -> int:
    jobcommands._commands().tell_waiting("Searching your conversations on this Mac…")
    rows = []
    more = 0
    for session in recent(days, now):
        try:
            text = find_in(session.agent, session.file, words)
        except OSError:
            continue
        if text is None:
            continue
        if len(rows) < MAX_SHOWN:
            rows.append(_about(session, projects, clean(text)))
        else:
            more = 1  # Counting them all would mean reading them all.
            break
    if not rows and not as_json:
        print(f"Nothing in the last {days} days has all of that. Fewer words, or --days {days * 2}, may find it.")
        return 0
    return _print(rows, more, "FOUND", now, as_json)


def _about(session, projects: list[Project], text: str) -> dict:
    return {
        "id": short_id(session.file), "agent": session.agent, "where": _where(session, projects),
        "folder": str(session.folder), "at": session.at, "text": text,
    }


def _print(rows: list[dict], more: int, title: str, now: float, as_json: bool) -> int:
    if as_json:
        jobcommands._print_json({"sessions": rows})
        return 0
    if not rows:
        print("No conversations were found. Look further back with: retep sessions --days 90")
        return 0
    lines = []
    for row in rows:
        lines.append((clean(row["id"]), ago(row["at"], now), row["agent"], clean(row["where"]), clean(row["text"])))
    parts = []
    add_section(parts, title, grid(lines))
    if more > 0:
        parts.append(Text("  Older ones are left out.", style="dim"))
    parts.append(Text("\nOpen one: retep sessions <id> · Search: retep sessions find <words>", style="dim"))
    Console().print(Group(*parts))
    return 0


def _show(session, projects: list[Project], now: float, as_json: bool) -> int:
    try:
        asked, said = handoff.read_messages(session.agent, session.file)
    except (ValueError, OSError) as error:
        print(clean(error), file=sys.stderr)
        return 1
    shown = []
    for text in asked[-SHOWN_ASKED:]:
        shown.append(first_line(redact(text), 160))
    last = redact(said[-1]) if said else ""
    command = go_on(session.agent, session.folder, session.file)
    if as_json:
        about = _about(session, projects, "")
        jobcommands._print_json({**about, "asked": shown, "last_answer": last, "command": command})
        return 0
    where = _where(session, projects)
    print(f"{session.agent.capitalize()} in {clean(where)}, last active {ago(session.at, now)}")
    print("\nWHAT YOU ASKED" + (f" (the last {SHOWN_ASKED} of {len(asked)})" if len(asked) > SHOWN_ASKED else ""))
    for text in shown:
        print("  - " + text)
    if last:
        print("\nITS LAST ANSWER")
        lines = last.strip().split("\n")
        for line in lines[:20]:
            print("  " + clean(line))
        if len(lines) > 20:
            print(f"  and {len(lines) - 20} more lines")
    print("\nGo on with it, in a terminal:")
    print("  " + clean(command))
    if not session.folder.is_dir():
        print("That folder is gone, so it cannot be opened there any more.")
    return 0
