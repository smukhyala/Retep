"""Tasks and headings from known documents."""

import re
from pathlib import Path

from retep.collectors.base import Context, ProjectCollector, register
from retep.models import Fact, Project
from retep.paths import true_path
from retep.redact import redact

KNOWN_NAMES = ["AGENTS.md", "README.md", "STATUS.md", "TASKS.md", "DECISIONS.md"]
FOLDERS = ["", "docs"]
READ_LIMIT = 200_000
TASK_LIMIT = 10
HEADING_LIMIT = 10

# These are matched against lines without trailing space, which keeps them fast.
TASK = re.compile(r"\s*[-*+] \[ \]\s+(.+)")
HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+)")
# Any indent is allowed, because blocks inside list items are indented.
FENCE = re.compile(r"\s*(`{3,}|~{3,})(.*)")


class DocsCollector(ProjectCollector):
    """Collects unchecked tasks and headings from the five known files."""

    name = "docs"
    heavy = True

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's docs.* facts. Raises only when no document can be read."""
        facts = []
        failure = None
        read_any = False
        task_count = 0
        heading_count = 0
        for path in _documents(project, context):
            file = path.relative_to(project.path).as_posix()
            try:
                text = _read(path)
            except OSError as error:
                failure = error
                continue
            read_any = True
            tasks, headings = _scan(text)
            for text, line in tasks:
                if task_count == TASK_LIMIT:
                    break
                task_count += 1
                value = {"text": redact(text), "file": file, "line": line}
                facts.append(_fact(project, context, "docs.task", task_count, value, path))
            for text in headings[:HEADING_LIMIT]:
                heading_count += 1
                value = {"text": redact(text), "file": file}
                facts.append(_fact(project, context, "docs.heading", heading_count, value, path))
        if failure is not None and not read_any:
            raise failure
        return facts


def _documents(project: Project, context: Context) -> list[Path]:
    """Return the known documents that are safe to read, each once."""
    closed = set()
    for path in context.config.exclude:
        closed.add(true_path(path.expanduser()))
    for other in context.projects:
        if other.id != project.id:
            # Discovery has resolved it. Asking the disk again for every pair takes seconds.
            closed.add(other.path)
    root = true_path(project.path)
    targets = set()
    result = []
    for folder in FOLDERS:
        for name in KNOWN_NAMES:
            path = project.path / folder / name
            # A link may only lead to a known document inside this project.
            target = true_path(path)
            if path.resolve().name not in KNOWN_NAMES or not target.is_relative_to(root):
                continue
            if target in targets or _is_closed(target, root, closed):
                continue
            try:
                is_file = target.is_file()
            except OSError:
                continue
            if is_file:
                targets.add(target)
                result.append(path)
    return result


def _is_closed(target: Path, root: Path, closed: set[Path]) -> bool:
    """Say whether target is, or lies in, an excluded path or another project below root."""
    current = target
    while current != root:
        if current in closed:
            return True
        current = current.parent
    return False


def _read(path: Path) -> str:
    """Return the start of a file, without a line cut off by the limit."""
    with path.open("rb") as handle:
        data = handle.read(READ_LIMIT + 1)
    if len(data) > READ_LIMIT:
        data = data[:READ_LIMIT]
        data = data[: data.rfind(b"\n") + 1]
    return data.decode("utf-8-sig", errors="replace")


def _scan(text: str) -> tuple[list[tuple[str, int]], list[str]]:
    """Return the unchecked tasks with line numbers, and the headings, outside code blocks."""
    tasks = []
    headings = []
    fence = ""
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip()
        marker = FENCE.match(line)
        if fence:
            # Only a bare run of the same character, at least as long, closes a block.
            if marker and marker.group(1).startswith(fence) and not marker.group(2).strip():
                fence = ""
            continue
        # Backticks after an opening run of backticks make it inline code, not a block.
        if marker and (marker.group(1)[0] == "~" or "`" not in marker.group(2)):
            fence = marker.group(1)
            continue
        task = TASK.match(line)
        if task:
            tasks.append((task.group(1), number))
        heading = HEADING.match(line)
        if heading:
            title = _without_closing_hashes(heading.group(1))
            if title:
                headings.append(title)
    return tasks, headings


def _without_closing_hashes(title: str) -> str:
    """Turn "Title ##" into "Title", but leave "C#" alone."""
    shorter = title.rstrip("#")
    if shorter.rstrip() != shorter or not shorter:
        return shorter.rstrip()
    return title


def _fact(
    project: Project, context: Context, kind: str, number: int, value: dict, path: Path
) -> Fact:
    return Fact(
        id=f"{kind}:{project.id}:{number}",
        project_id=project.id,
        collector=DocsCollector.name,
        kind=kind,
        value=value,
        source=str(path),
        observed_at=context.now,
    )


register(DocsCollector())
