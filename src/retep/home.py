"""The overview that the interface opens with. Its input is the JSON of GET /status and /jobs."""

from rich.console import Group, RenderableType
from rich.text import Text

from retep.render import (
    DAY,
    add_jobs_and_processes,
    add_personal,
    add_section,
    age,
    clean,
    first_line,
    grid,
    header,
    project_lines,
    stale_notes,
    state_name,
)
from retep.today import pressing, todo_rows

ACCENT = "#6b9e5b"  # cactus green
MAX_PROJECTS = 6
MAX_RECENT = 3
MAX_TODOS = 5
ENDED = ("succeeded", "failed")


def render_home(
    view: dict, jobs: list[dict], now: float, todos: list[dict] | None = None
) -> RenderableType:
    """Lay out what needs the person, what runs, the day, what ended lately, and projects.

    todos are open ones. Those that are due within days show.
    """
    title = Text(header(view, now), style="dim")
    title.stylize(f"not dim bold {ACCENT}", 0, len("Retep"))
    parts = [Text(""), title]
    # Other processes are left to /status: here they would hide the jobs.
    only_jobs = dict(view)
    only_jobs["running"] = []
    add_jobs_and_processes(parts, only_jobs, set(), now)
    due = pressing(todos or [], now)
    if due:
        add_section(parts, "TO DO", grid(todo_rows(due[:MAX_TODOS], now)))
        if len(due) > MAX_TODOS:
            parts.append(Text(f"  and {len(due) - MAX_TODOS} more: retep todo", style="dim"))
    add_personal(parts, view, now)

    rows = []
    for job in jobs:
        if job["state"] not in ENDED or job["finished_at"] is None:
            continue
        if now - job["finished_at"] < DAY and len(rows) < MAX_RECENT:
            details = f"{state_name(job['state'])} {age(job['finished_at'], now)}"
            details += " · " + first_line(job["prompt"])
            rows.append(("job " + clean(job["id"]), clean(job["project_name"]), details))
    if rows:
        add_section(parts, "FINISHED", grid(rows))

    rows = []
    for project in view["active"][:MAX_PROJECTS]:
        notes = stale_notes(project, view["refreshed_at"], set(), now)
        rows.append((clean(project["name"]), project_lines(project, notes, now)[0]))
    if rows:
        add_section(parts, "ACTIVE PROJECTS", grid(rows))
    left_out = []
    if len(view["active"]) > MAX_PROJECTS:
        left_out.append(f"{len(view['active']) - MAX_PROJECTS} more active")
    if view["quiet"]:
        left_out.append(f"{len(view['quiet'])} quiet")
    if view["missing"]:
        left_out.append(f"{len(view['missing'])} missing")
    if view["errors"]:
        left_out.append(f"{len(view['errors'])} with problems")
    if left_out:
        parts.append(Text("  " + ", ".join(left_out) + ": /status", style="dim"))
    return Group(*parts)
