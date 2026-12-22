"""Turns stored facts into the view that `retep status` shows."""

from dataclasses import asdict, dataclass
from operator import attrgetter

from retep.config import Config
from retep.models import CollectorError, Fact, Project
from retep.store import Store

# Fact kinds whose "at" value shows that work happened. A running process is not one.
EVIDENCE_KINDS = {"git.commit", "git.latest", "files.recent", "files.output", "session.recent"}
SECONDS_PER_DAY = 86400
FUTURE_SECONDS = 300  # a time further ahead than this is wrong, and no evidence


@dataclass
class ProjectView:
    """One active project and its facts."""

    name: str
    kind: str
    path: str
    last_active: float
    facts: list[Fact]


@dataclass
class StatusView:
    """Everything `retep status` shows. quiet and missing hold project names.

    moved gives, for a missing project's name, the path where it may be now.
    """

    generated_at: float
    refreshed_at: float | None
    refreshing: bool
    active: list[ProjectView]
    quiet: list[str]
    missing: list[str]
    moved: dict[str, str]
    running: list[Fact]
    errors: list[CollectorError]
    project_names: dict[str, str]  # every project's name by ID, for running and errors


def build_status(store: Store, config: Config, now: float, refreshing: bool) -> StatusView:
    """Build the view from what is stored, without collecting anything."""
    # Read first: if a refresh finishes meanwhile, the age shown is too old, never too new.
    refreshed_at = store.refreshed_at()
    facts_by_project = {}
    running = []
    for fact in store.facts():
        if fact.kind == "process.running":
            running.append(fact)
        facts_by_project.setdefault(fact.project_id, []).append(fact)

    projects = store.projects()
    project_names = {}
    missing = []
    moved = {}
    present = []
    for project in projects:
        project_names[project.id] = project.name
        if project.hidden:
            continue
        if project.missing:
            missing.append(project.name)
            new_path = _new_path(project, projects)
            if new_path is not None:
                moved[project.name] = new_path
            continue
        facts = facts_by_project.get(project.id, [])
        view = ProjectView(
            name=project.name,
            kind=project.kind,
            path=str(project.path),
            last_active=_last_active(project, facts, now),
            facts=facts,
        )
        present.append(view)
    # The sort is stable, so projects with equal times stay in name order.
    present.sort(key=attrgetter("last_active"), reverse=True)

    active = []
    quiet = []
    oldest_active = now - config.active_days * SECONDS_PER_DAY
    for view in present:
        if view.last_active >= oldest_active:
            active.append(view)
        else:
            quiet.append(view.name)

    return StatusView(
        generated_at=now,
        refreshed_at=refreshed_at,
        refreshing=refreshing,
        active=active,
        quiet=quiet,
        missing=missing,
        moved=moved,
        running=running,
        errors=store.errors(),
        project_names=project_names,
    )


def _new_path(missing: Project, projects: list[Project]) -> str | None:
    """Return the path of the one present project with the same remote, if there is one."""
    if missing.remote_hint is None:
        return None
    paths = []
    for project in projects:
        if project.missing or project.hidden:
            continue
        if project.remote_hint == missing.remote_hint:
            paths.append(str(project.path))
    if len(paths) != 1:
        return None
    return paths[0]


def _last_active(project: Project, facts: list[Fact], now: float) -> float:
    """Return the time of the newest evidence of work, or 0 when there is none."""
    times = []
    # Checkouts carry git activity, including commits made in other worktrees.
    for checkout in project.checkouts:
        if checkout.last_work is None:
            times.append(checkout.last_active)
        else:
            times.append(checkout.last_work)
    for fact in facts:
        if fact.kind in EVIDENCE_KINDS:
            times.append(fact.value["at"])
    newest = 0.0
    for at in times:
        if at <= now + FUTURE_SECONDS:
            newest = max(newest, at)
    return newest


def to_dict(view: StatusView) -> dict:
    """Return the view as plain values, ready for JSON. Field names are the keys."""
    return asdict(view)
