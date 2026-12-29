"""Turns stored facts into the view that `retep status` shows."""

from dataclasses import asdict, dataclass, field
from operator import attrgetter

from retep import waiting
from retep.config import Config
from retep.jobstore import JobStore, paths_to_text
from retep.models import CollectorError, Fact, Job, Project
from retep.store import Store

# Fact kinds whose "at" value shows that work happened. A running process is not one.
EVIDENCE_KINDS = {"git.commit", "git.latest", "files.recent", "files.output", "session.recent"}
SECONDS_PER_DAY = 86400
FUTURE_SECONDS = 300  # a time further ahead than this is wrong, and no evidence
# The jobs status shows, in the order it shows them.
JOB_STATES = ["needs_approval", "interrupted", "running", "queued"]
REVIEW_DAYS = 7  # finished work older than this is only brought up by `review`
ENDED_DAYS = 1  # so long other jobs that ended are shown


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

    A missing project that nobody worked on for active_days is left out, unless its new place
    is known: it was probably deleted on purpose. GET /projects still lists it.

    moved gives, for a missing project's name, the path where it may be now. jobs holds
    those in JOB_STATES, and job_attempts the agent and start of each running one, by ID.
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
    jobs: list[Job] = field(default_factory=list)
    job_attempts: dict[str, dict] = field(default_factory=dict)
    to_review: list[Job] = field(default_factory=list)  # newest first
    # Those that lately failed, or ended with an answer and no changes. Newest first.
    ended: list[Job] = field(default_factory=list)
    assignments: list[dict] = field(default_factory=list)  # as canvas.open_assignments has them
    events: list[dict] = field(default_factory=list)  # these two as collectors.google has them
    mail: list[dict] = field(default_factory=list)
    todos: list[dict] = field(default_factory=list)  # the open ones, as todostore has them
    # What the person marked, by name: True keeps a project active, False keeps it quiet.
    marks: dict[str, bool] = field(default_factory=dict)
    quiet_last_active: dict[str, float] = field(default_factory=dict)  # by name; 0 if unknown


def build_status(
    store: Store,
    config: Config,
    now: float,
    refreshing: bool,
    job_store: JobStore | None = None,
) -> StatusView:
    """Build the view from what is stored, without collecting anything."""
    # Read first: if a refresh finishes meanwhile, the age shown is too old, never too new.
    refreshed_at = store.refreshed_at()
    facts_by_project = {}
    running = []
    assignments = []
    events = []
    mail = []
    problems = []
    for fact in store.facts():
        if fact.kind == "canvas.assignment":
            assignments.append(fact.value)
        elif fact.kind == "google.event":
            events.append(fact.value)
        elif fact.kind == "google.mail":
            mail.append(fact.value)
        elif fact.kind == "google.account" and fact.value["error"] is not None:
            message = f"{fact.value['account']}: {fact.value['error']}"
            problems.append(CollectorError("google", None, message, fact.observed_at))
        if fact.kind == "process.running":
            running.append(fact)
        facts_by_project.setdefault(fact.project_id, []).append(fact)

    projects = store.projects()
    oldest_active = now - config.active_days * SECONDS_PER_DAY
    project_names = {}
    missing = []
    moved = {}
    present = []
    for project in projects:
        project_names[project.id] = project.name
        if project.hidden:
            continue
        facts = facts_by_project.get(project.id, [])
        if project.missing:
            new_path = _new_path(project, projects)
            if new_path is not None:
                moved[project.name] = new_path
            if new_path is not None or _last_active(project, facts, now) >= oldest_active:
                missing.append(project.name)
            continue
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
    quiet_last_active = {}
    marks = {}
    for project_id, mark in store.marks().items():
        if project_id in project_names:
            marks[project_names[project_id]] = mark
    for view in present:
        if marks.get(view.name, view.last_active >= oldest_active):
            active.append(view)
        else:
            quiet.append(view.name)
            quiet_last_active[view.name] = view.last_active

    jobs = _jobs(job_store)

    return StatusView(
        generated_at=now,
        refreshed_at=refreshed_at,
        refreshing=refreshing,
        active=active,
        quiet=quiet,
        missing=missing,
        moved=moved,
        running=running,
        errors=[*store.errors(), *problems],
        project_names=project_names,
        jobs=jobs,
        job_attempts=_job_attempts(job_store, jobs),
        to_review=_to_review(job_store, now),
        ended=_ended(job_store, now),
        assignments=assignments,
        events=events,
        mail=mail,
        marks=marks,
        quiet_last_active=quiet_last_active,
    )


def _jobs(job_store: JobStore | None) -> list[Job]:
    """Return the jobs to show, by state in the order of JOB_STATES, then oldest first."""
    if job_store is None:
        return []
    # One query, so a job that changes state meanwhile is neither lost nor listed twice.
    found = job_store.own_jobs_in(JOB_STATES)
    found.sort(key=_state_order)
    return found


def _to_review(job_store: JobStore | None, now: float) -> list[Job]:
    """Return the jobs that lately succeeded with changes which nobody has sent on or discarded."""
    if job_store is None:
        return []
    found = []
    for job in job_store.own_jobs_in(["succeeded"]):
        waits = job.changed_files and job.branch and not job.pull_request and not job.has_landed()
        if waits and (job.finished_at or 0) > now - REVIEW_DAYS * SECONDS_PER_DAY:
            found.append(job)
    found.sort(key=attrgetter("finished_at"), reverse=True)
    return found


def _ended(job_store: JobStore | None, now: float) -> list[Job]:
    """Return the jobs that lately failed or gave an answer, which no other list has."""
    if job_store is None:
        return []
    found = []
    for job in job_store.own_jobs_in(["succeeded", "failed"]):
        has_news = job.state == "failed" or not job.changed_files
        if has_news and not job.has_landed() and (job.finished_at or 0) > now - ENDED_DAYS * SECONDS_PER_DAY:
            found.append(job)
    found.sort(key=attrgetter("finished_at"), reverse=True)
    return found


def _state_order(job: Job) -> int:
    return JOB_STATES.index(job.state)


def _job_attempts(job_store: JobStore | None, jobs: list[Job]) -> dict[str, dict]:
    """Return the latest attempt's agent and start for each running job, and a team's own start."""
    result = {}
    for job in jobs:
        if job.state != "running":
            continue
        if job.is_team:
            # Its own job has no attempts, so all of it counts.
            result[job.id] = {"agent": job.done_by(), "started_at": job.created_at}
            continue
        attempts = job_store.attempts(job.id)
        if attempts:
            latest = attempts[-1]
            result[job.id] = {"agent": latest.agent, "started_at": latest.started_at}
    return result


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
    result = asdict(view)
    for job in [*result["jobs"], *result["to_review"], *result["ended"]]:
        waiting.add_to(paths_to_text(job))
    return result
