"""Codex and Claude sessions.

Only the working folder and the file's modification time are taken from a session file.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from retep import discovery
from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact

CLAUDE_LINE_LIMIT = 50
SECONDS_PER_DAY = 86400


@dataclass
class _Session:
    agent: str
    folder: Path
    at: float
    file: Path


def session_dirs(codex_home: Path, claude_home: Path, since: float) -> list[Path]:
    """Return the existing folders of sessions active since a time, without duplicates."""
    folders = []
    seen = set()
    for session in _sessions(codex_home, claude_home, since):
        if session.folder not in seen:
            seen.add(session.folder)
            if _is_dir(session.folder):
                folders.append(session.folder)
    return folders


class SessionsCollector(MachineCollector):
    """Collects the folder and last activity of agent sessions."""

    name = "sessions"

    def __init__(self, codex_home: Path | None = None, claude_home: Path | None = None):
        """A home left as None is the agent's own: its environment variable or its default."""
        self.codex_home = codex_home
        self.claude_home = claude_home

    def collect(self, context: Context) -> list[Fact]:
        """Return session.recent facts: the latest per agent and folder, in a project.

        The folder may have been deleted since. The session still counts for its project.
        """
        codex_home = self.codex_home
        if codex_home is None:
            codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        claude_home = self.claude_home
        if claude_home is None:
            claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        since = context.now - context.config.active_days * SECONDS_PER_DAY

        facts = []
        seen = set()
        counts = {}
        for session in _sessions(codex_home, claude_home, since):
            key = (session.agent, session.folder)
            if key in seen:
                continue
            seen.add(key)
            project = discovery.project_for(session.folder, context.projects)
            if project is None:
                continue
            if discovery.is_excluded(session.folder, project, context.config):
                continue
            counts[project.id] = counts.get(project.id, 0) + 1
            fact = Fact(
                id=f"session.recent:{project.id}:{counts[project.id]}",
                project_id=project.id,
                collector=self.name,
                kind="session.recent",
                value={
                    "agent": session.agent,
                    "folder": str(session.folder),
                    "at": session.at,
                },
                source=str(session.file),
                observed_at=context.now,
            )
            facts.append(fact)
        return facts


def _sessions(codex_home: Path, claude_home: Path, since: float) -> list[_Session]:
    """Return the readable sessions active since a time, newest first."""
    sessions = []
    # Codex names the folder on the first line; Claude on one of the early lines.
    sources = [
        ("codex", codex_home, "sessions/*/*/*/*.jsonl", 1, _codex_cwd),
        ("claude", claude_home, "projects/*/*.jsonl", CLAUDE_LINE_LIMIT, _claude_cwd),
    ]
    for agent, home, pattern, line_limit, read_cwd in sources:
        for file in home.glob(pattern):
            try:
                at = file.stat().st_mtime
                if at < since:
                    continue
                folder = _folder(file, line_limit, read_cwd)
            except OSError:
                continue
            if folder is not None:
                sessions.append(_Session(agent, folder, at, file))
    sessions.sort(key=lambda session: session.at, reverse=True)
    return sessions


def _folder(file: Path, line_limit: int, read_cwd) -> Path | None:
    """Return the first absolute folder named in the file's first lines, or None."""
    with file.open(encoding="utf-8", errors="replace") as lines:
        for _ in range(line_limit):
            line = lines.readline()
            if not line:
                break
            try:
                folder = Path(read_cwd(json.loads(line)))
                if folder.is_absolute():
                    return folder.resolve()
            except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
                continue
    return None


def _codex_cwd(record: dict) -> str:
    if record.get("type") != "session_meta":
        raise ValueError("Not a session_meta line.")
    return record["payload"]["cwd"]


def _claude_cwd(record: dict) -> str:
    return record["cwd"]


def _is_dir(folder: Path) -> bool:
    """Like Path.is_dir, but a path that may not be looked at is not a folder."""
    try:
        return folder.is_dir()
    except OSError:
        return False


register(SessionsCollector())
