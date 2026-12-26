"""Recently changed files and outputs."""

import os
from collections import deque
from itertools import islice
from pathlib import Path

from retep.collectors.base import Context, ProjectCollector, register
from retep.discovery import SKIP_DIRS
from retep.models import Fact, Project
from retep.paths import true_path
from retep.redact import is_secret_name, redact

MAX_ENTRIES = 20_000
RECENT_SECONDS = 7 * 24 * 60 * 60
FUTURE_SECONDS = 5 * 60  # a time further ahead than this is wrong
MAX_RECENT = 20
MAX_OUTPUTS = 10
OUTPUT_SUFFIXES = (".log", ".csv")
OUTPUT_DIRS = frozenset(["logs", "results", "outputs", "runs"])
# Written by tools, not by people. They would crowd out real edits.
NOISE_NAMES = frozenset([".DS_Store", ".mypy_cache", ".pytest_cache", ".ruff_cache"])


class FilesCollector(ProjectCollector):
    """Collects names and times of recent files, never contents."""

    name = "files"
    heavy = True

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's files.* facts."""
        found, truncated = _walk(project.path, _closed_paths(project, context))

        changed = []
        outputs = []
        for relative, at, size in found:
            if at > context.now + FUTURE_SECONDS:
                continue
            changed.append((relative, at, size))
            if _is_output(relative):
                outputs.append((relative, at, size))
        changed.sort(key=_newest_first)
        outputs.sort(key=_newest_first)
        # The newest counts at any age: it says when the project was last worked on.
        recent = changed[:1]
        for item in changed[1:MAX_RECENT]:
            if item[1] >= context.now - RECENT_SECONDS:
                recent.append(item)

        facts = []
        for number, (relative, at, size) in enumerate(recent):
            value = {"path": redact(relative), "at": at}
            source = project.path / relative
            facts.append(self._fact(project, context, "files.recent", number, value, source))
        for number, (relative, at, size) in enumerate(outputs[:MAX_OUTPUTS]):
            value = {"path": redact(relative), "at": at, "size": size}
            source = project.path / relative
            facts.append(self._fact(project, context, "files.output", number, value, source))
        if truncated:
            value = {"limit": MAX_ENTRIES}
            facts.append(self._fact(project, context, "files.truncated", 0, value, project.path))
        return facts

    def _fact(
        self,
        project: Project,
        context: Context,
        kind: str,
        number: int,
        value: dict,
        source: Path,
    ) -> Fact:
        return Fact(
            id=f"{kind}:{project.id}:{number}",
            project_id=project.id,
            collector=self.name,
            kind=kind,
            value=value,
            source=redact(str(source)),
            observed_at=context.now,
        )


def _closed_paths(project: Project, context: Context) -> set[Path]:
    """Return the paths the walk must leave out: exclusions and other projects."""
    closed = set()
    for path in context.config.exclude:
        # Discovery resolves project paths, so exclusions must be resolved to match.
        closed.add(true_path(path.expanduser()))
    for other in context.projects:
        if other.id == project.id:
            continue
        closed.add(other.path)
        for checkout in other.checkouts:
            closed.add(checkout.path)
    return closed


def _walk(top: Path, closed: set[Path]) -> tuple[list[tuple[str, float, int]], bool]:
    """Scan shallow folders first, never following links.

    Return (relative path, modified time, size) for each file, and whether the
    scan stopped at MAX_ENTRIES. An unreadable top folder raises.
    """
    found = []
    seen = 0
    waiting = deque([top])
    while waiting:
        folder = waiting.popleft()
        try:
            # One more than is still allowed, to tell a full scan from a stopped one.
            entries = _entries(folder, MAX_ENTRIES - seen + 1)
        except OSError:
            if folder == top:
                raise
            continue
        for entry in entries:
            if seen >= MAX_ENTRIES:
                return found, True
            seen += 1
            if entry.name in NOISE_NAMES or is_secret_name(entry.name):
                continue
            path = folder / entry.name
            if path in closed:
                continue
            if entry.is_dir(follow_symlinks=False):
                if _may_enter(path):
                    waiting.append(path)
            elif entry.is_file(follow_symlinks=False):
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                relative = path.relative_to(top).as_posix()
                found.append((relative, status.st_mtime, status.st_size))
    return found, False


def _entries(folder: Path, limit: int) -> list[os.DirEntry]:
    """List at most limit entries, so that one huge folder cannot make a scan slow."""
    with os.scandir(folder) as scan:
        return sorted(islice(scan, limit), key=_entry_name)


def _entry_name(entry: os.DirEntry) -> str:
    return entry.name


def _may_enter(folder: Path) -> bool:
    if folder.name in SKIP_DIRS:
        return False
    # A repository or worktree inside the project is separate, even if not listed.
    return not os.path.lexists(folder / ".git")


def _is_output(relative: str) -> bool:
    if relative.lower().endswith(OUTPUT_SUFFIXES):
        return True
    for folder in relative.split("/")[:-1]:
        if folder in OUTPUT_DIRS:
            return True
    return False


def _newest_first(item: tuple[str, float, int]) -> tuple[float, str]:
    relative, at, size = item
    return (-at, relative)


register(FilesCollector())
