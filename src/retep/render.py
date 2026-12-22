"""Turns daemon answers into terminal output.

Collected text is untrusted. It is only ever placed in Text objects, which Rich
never reads as markup, after clean() has removed control characters.
"""

import time
import unicodedata

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

DAY = 86400
# Invisible, but emoji and some scripts are written wrongly without them.
JOINERS = "\u200c\u200d"


def render_status(view: dict, now: float) -> RenderableType:
    """Lay out a GET /status answer."""
    names = view["project_names"]
    parts = [Text(_header(view, now), style="bold")]
    if view["running"]:
        rows = []
        for fact in view["running"]:
            rows.append(_running_row(fact, names, now))
        _add_section(parts, "RUNNING", _grid(rows))
    if view["active"]:
        rows = []
        for project in view["active"]:
            rows.append((clean(project["name"]), "\n".join(_project_lines(project, now))))
        _add_section(parts, "ACTIVE PROJECTS", _grid(rows))
    _add_names(parts, "QUIET", view["quiet"])
    _add_names(parts, "MISSING", view["missing"])
    if view["errors"]:
        lines = []
        for error in view["errors"]:
            owner = _project_name(error["project_id"], names)
            lines.append(f"  {owner}: {clean(error['collector'])}: {clean(error['message'])}")
        _add_section(parts, "PROBLEMS", Text("\n".join(lines)))
    return Group(*parts)


def render_explanation(result: dict, view: dict) -> RenderableType:
    """Lay out a POST /explain answer as a separate Inferred section, below its status view."""
    parts = [Text(""), Text("Inferred", style="bold")]
    if result["error"]:
        parts.append(Text("  No summary: " + clean(result["error"])))
    elif not result["statements"]:
        parts.append(Text("  Nothing to add."))
    labels = _fact_labels(view)
    for statement in result["statements"]:
        cited = []
        for fact_id in statement["fact_ids"]:
            label = labels.get(fact_id)
            if label is None:
                label = _label_from_id(fact_id, view["project_names"])
            if label not in cited:
                cited.append(label)
        parts.append(Text("  " + clean(statement["text"])))
        parts.append(Text("    based on: " + ", ".join(cited), style="dim"))
    return Group(*parts)


def clean(value: object) -> str:
    """Return a value as one line of text, without control or formatting characters."""
    kept = []
    for character in str(value):
        category = unicodedata.category(character)
        if character in "\t\r\n" or category in ("Zl", "Zp"):
            kept.append(" ")
        elif character in JOINERS or not category.startswith("C"):
            kept.append(character)
    return "".join(kept)


def _header(view: dict, now: float) -> str:
    refreshed_at = view["refreshed_at"]
    if refreshed_at is None:
        state = "no facts yet, the first refresh has not finished"
    else:
        state = "facts from " + _age(refreshed_at, now)
    if view["refreshing"]:
        state = state + " · refreshing"
    local = time.localtime(now)
    clock = time.strftime("%b %H:%M", local)
    return f"Retep · {local.tm_mday} {clock} · {state}"


def _age(at: float, now: float) -> str:
    """Say how long ago a time was; after two weeks, give the date."""
    seconds = max(0, now - at)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < DAY:
        return _count(int(seconds // 3600), "hour") + " ago"
    if seconds < 14 * DAY:
        return _count(int(seconds // DAY), "day") + " ago"
    then = time.localtime(at)
    date = f"{then.tm_mday} {time.strftime('%b', then)}"
    if then.tm_year != time.localtime(now).tm_year:
        date = f"{date} {then.tm_year}"
    return date


def _count(number: int, word: str) -> str:
    if number == 1:
        return f"1 {word}"
    return f"{number} {word}s"


def _duration(since: float, now: float) -> str:
    seconds = max(0, now - since)
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < DAY:
        return _count(int(seconds // 3600), "hour")
    return _count(int(seconds // DAY), "day")


def _add_section(parts: list, title: str, body: RenderableType) -> None:
    parts.append(Text(""))
    parts.append(Text(title, style="bold"))
    parts.append(body)


def _add_names(parts: list, title: str, names: list[str]) -> None:
    """Add a one-line list of projects, if there are any."""
    if not names:
        return
    cleaned = []
    for name in names:
        cleaned.append(clean(name))
    parts.append(Text(""))
    line = Text()
    line.append(f"{title} ({len(names)})", style="bold")
    line.append("  " + ", ".join(cleaned))
    parts.append(line)


def _grid(rows: list[tuple[str, str]]) -> Table:
    """Two indented columns: a name, then its details."""
    grid = Table.grid(padding=(0, 2))
    grid.add_column()
    grid.add_column(overflow="fold")
    grid.add_column(overflow="fold")
    for name, details in rows:
        grid.add_row(Text(""), Text(name, style="cyan"), Text(details))
    return grid


def _project_name(project_id: str | None, names: dict) -> str:
    if project_id is None:
        return "machine"
    return clean(names.get(project_id, project_id))


def _running_row(fact: dict, names: dict, now: float) -> tuple[str, str]:
    value = fact["value"]
    label = value.get("agent") or value["name"]
    details = f"{clean(label)} · {_duration(value['started_at'], now)}"
    return _project_name(fact["project_id"], names), details


def _project_lines(project: dict, now: float) -> list[str]:
    """Describe one active project: a summary line, then one line per other finding."""
    head = None
    commit = None
    task = None
    changed = None
    output = None
    limit = None
    changed_worktrees = 0
    sessions = {}
    for fact in project["facts"]:
        kind = fact["kind"]
        value = fact["value"]
        if kind == "git.head":
            head = value
        elif kind == "git.commit":
            commit = _newer(commit, value)
        elif kind == "git.worktree" and value["dirty"]:
            changed_worktrees += 1
        elif kind == "docs.task" and task is None:
            task = value
        elif kind == "files.recent":
            changed = _newer(changed, value)
        elif kind == "files.output":
            output = _newer(output, value)
        elif kind == "files.truncated":
            limit = value["limit"]
        elif kind == "session.recent":
            sessions[value["agent"]] = _newer(sessions.get(value["agent"]), value)

    summary = []
    if head is not None:
        summary.extend(_head_parts(head))
    if commit is not None:
        summary.append("last commit " + _age(commit["at"], now))
    # The main folder is not counted as a worktree, and "clean" speaks only for it.
    if head is not None and head["worktrees"] > 0:
        worktrees = f"{_count(head['worktrees'], 'worktree')}, {head['active_worktrees']} active"
        if changed_worktrees:
            worktrees = f"{worktrees}, {changed_worktrees} with changes"
        summary.append(worktrees)
    if not summary:
        summary.append("last activity " + _age(project["last_active"], now))

    lines = [clean(" · ".join(summary))]
    if commit is not None:
        lines.append(f'latest commit: "{clean(commit["subject"])}"')
    if task is not None:
        lines.append(f'next in {clean(task["file"])}: "{clean(task["text"])}"')
    for agent in sorted(sessions):
        lines.append(f"{clean(agent)} session {_age(sessions[agent]['at'], now)}")
    if changed is not None:
        lines.append(f"latest change: {clean(changed['path'])}, {_age(changed['at'], now)}")
    if output is not None:
        lines.append(f"latest output: {clean(output['path'])}, {_age(output['at'], now)}")
    if limit is not None:
        lines.append(f"file scan stopped at {clean(limit)} entries, so file facts may be incomplete")
    return lines


def _head_parts(head: dict) -> list[str]:
    parts = [head["branch"] or "detached"]
    if head["dirty"] == 0:
        parts.append("clean")
    else:
        parts.append(f"{head['dirty']} uncommitted")
    if head["unpushed"]:
        parts.append(f"{head['unpushed']} unpushed")
    return parts


def _newer(current: dict | None, candidate: dict) -> dict:
    if current is None or candidate["at"] > current["at"]:
        return candidate
    return current


def _fact_labels(view: dict) -> dict[str, str]:
    """Name each fact in the view by its project and kind, for citations."""
    facts = list(view["running"])
    for project in view["active"]:
        facts.extend(project["facts"])
    labels = {}
    for fact in facts:
        owner = _project_name(fact["project_id"], view["project_names"])
        labels[fact["id"]] = f"{owner} {clean(fact['kind'])}"
    return labels


def _label_from_id(fact_id: str, names: dict) -> str:
    """Name a fact that is not in the view, from its "<kind>:<project id>:<n>" ID."""
    kind, _, rest = fact_id.partition(":")
    owner = rest.rpartition(":")[0]
    if owner in names:
        return f"{clean(names[owner])} {clean(kind)}"
    return clean(fact_id)
