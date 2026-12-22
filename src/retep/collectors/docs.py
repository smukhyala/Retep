"""Tasks and headings from known documents."""

import re
from pathlib import Path

from retep.collectors.base import Context, ProjectCollector, register
from retep.models import Fact, Project
from retep.redact import redact

KNOWN_NAMES = ["AGENTS.md", "README.md", "STATUS.md", "TASKS.md", "DECISIONS.md"]
FOLDERS = ["", "docs"]
READ_LIMIT = 200_000
TASK_LIMIT = 10
HEADING_LIMIT = 10

TASK = re.compile(r"\s*- \[ \]\s+(.*\S)")
HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


class DocsCollector(ProjectCollector):
    """Collects unchecked tasks and headings from the five known files."""

    name = "docs"

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's docs.* facts."""
        facts = []
        task_count = 0
        heading_count = 0
        for path in _documents(project, context):
            file = path.relative_to(project.path).as_posix()
            tasks, headings = _scan(_read(path))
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
        return facts


def _documents(project: Project, context: Context) -> list[Path]:
    """Return the known documents that are safe to read."""
    other_projects = []
    for other in context.projects:
        if other.id != project.id:
            other_projects.append(other.path)
    root = project.path.resolve()
    result = []
    for folder in FOLDERS:
        directory = project.path / folder
        if directory in other_projects:
            continue
        for name in KNOWN_NAMES:
            path = directory / name
            # A link may only lead to a known document inside this project.
            target = path.resolve()
            if target.name in KNOWN_NAMES and target.is_relative_to(root) and target.is_file():
                result.append(path)
    return result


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
        line = raw.rstrip("\r")
        marker = FENCE.match(line)
        if fence:
            # Only a bare run of the same character, at least as long, closes a block.
            if marker and marker.group(1).startswith(fence) and not marker.group(2).strip():
                fence = ""
            continue
        if marker:
            fence = marker.group(1)
            continue
        task = TASK.match(line)
        if task:
            tasks.append((task.group(1), number))
        heading = HEADING.match(line)
        if heading and heading.group(1):
            headings.append(heading.group(1))
    return tasks, headings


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
