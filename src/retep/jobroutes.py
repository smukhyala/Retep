"""The daemon's routes for jobs.

Routes, all JSON. This is the contract between daemon and commands:

    GET  /projects/setup?name=&agent=
                                  {"name", "path", "kind": "git" | "folder", "allowed": bool,
                                   "setup_command": str | null,
                                   "proposed": str | null, "agent_problem": str | null,
                                   "has_commit": bool, "missing_program": str | null}
                                  setup_command is the saved one, proposed the one that
                                  setup_commands.propose suggests now. agent_problem says why
                                  this agent, or without one the default, takes no jobs there.
                                  Without a commit, no job can start in a repository, and
                                  has_commit is false for a folder too. It is true if git
                                  cannot say. missing_program is the
                                  first program of proposed, if the daemon does not find it
    GET  /projects/start?name=&from=
                                  {"commit": str | null, "is_own": bool,
                                   "setup_command": str | null}
                                  where a job from this ref, or without one, would start now.
                                  is_own as isolation.is_own says. For a folder without a
                                  repository, commit is null and is_own true
    POST /projects/allow          body {"name", "setup_command": str | null, "path" = null}
                                  {"name", "path", "allowed": true, "setup_command"}
                                  path is where the person was shown the project. If it is
                                  not there any more, this is refused
    POST /projects/disallow       body {"name"}
                                  {"name", "path", "allowed": false, "setup_command": null}
    POST /projects/check          body {"name", "setup_commit" = null}
                                  {"name", "setup_command", "ok": bool,
                                   "exit_code": int | null, "cause": str | null,
                                   "log": str, "seconds": float, "left": str | null}
                                  tries the setup command in a copy of what is checked out,
                                  and answers when that is over, as setupcheck.SetupCheck
                                  says. The project must be allowed. A commit that is not
                                  the person's own is tried only if setup_commit is it.
                                  Refused while another check of the project runs
    POST /jobs                    body {"project", "prompt", "profile" = "edit",
                                        "agent" = null, "from_ref" = null, "origin" = "cli",
                                        "submission_id" = null, "model" = null,
                                        "setup_commit" = null, "team" = false,
                                        "token_limit" = null}, as models.JobRequest
                                  {"job": Job, "created": bool}
    GET  /jobs?project=           {"jobs": [Job], "project": str | null}, newest first, at most
                                  50. Without a project, those of all
    GET  /jobs/{id}               {"job": Job, "attempts": [Attempt], "folder": str}
                                  folder is the job's folder, for reading raw output in
                                  attempts/<number>: setup.log, output.jsonl, errors.log
    GET  /jobs/{id}/events?after=0
                                  {"events": [Event], "state": str, "ending": str | null,
                                   "is_team": bool}, oldest first, only those with a number
                                  above after. A team has none: those of its agents have. The
                                  rest is as in the job, read
                                  before the events: once it is neither "queued" nor
                                  "running", no more events come until the job is resumed
    GET  /jobs/{id}/diff          {"diff": str, "files": [str]}, empty before there is one
    GET  /jobs/{id}/watch         {"id", "project_name", "state", "headline", "recap",
                                   "recap_parts": [{"text": str, "by": str | null}],
                                   "started_at": float,
                                   "finished_at": float | null,
                                   "agents": [{"id", "name", "role": str | null,
                                               "piece": int | null, "agent", "programs": [str],
                                               "state", "word", "label",
                                               "doing": bool, "about", "activity",
                                               "decisions": [{"what", "why"}],
                                               "summary", "eli5", "new_tokens": int | null,
                                               "cached_tokens": int | null, "fix": int,
                                               "has_log": bool}],
                                   "links": [[from id, to id]],
                                   "tokens": {"new": int, "by_agent": {agent: int},
                                              "limit": int | null, "counted": int,
                                              "complete": bool},
                                   "next": {"words", "command"} | null}
                                  state is "waiting", "working", "done", "failed" or
                                  "needs_you", and word what to call it, such as "cancelled"
                                  for a "failed" one. programs are all that worked on it, in
                                  that order. about is the one of summary and eli5 to show
                                  first, or what the agent is for. recap is the texts of recap_parts joined.
                                  by names the agent whose words a part is or may hold, and
                                  is null for Retep's own. doing says that label is what the
                                  agent does, written to follow "is", and not its task or its
                                  result. activity is what it did last while it works. command
                                  goes after "retep". The person is not among the agents.
                                  Of a team, agents has every role in the order of their work,
                                  as far as it is planned. One that has not started has a name
                                  such as "tester" for its id, and has_log false. links say who
                                  hands work to whom, and fix is the round of fixes that a worker
                                  is in, or 0. counted is what counts for the limit: new
                                  also has what was used before it began anew
    POST /jobs/{id}/stop          no body; {"job": Job}. For a team, it stops every agent. An
                                  agent of a team is not stopped by itself, so that answers 400
    POST /jobs/{id}/resume        body {"message": str | null, "agent": str | null,
                                        "after_reset" = false}
                                  {"job": Job}
                                  after_reset is for a job that failed with a used-up plan: it
                                  starts once that has reset. Without it, one that waits
                                  starts now. For a team, the message is the answer if it
                                  asked something, and else makes a new plan, for which
                                  agent then has every role. Without a message its
                                  unfinished agents go on. An agent of a team is not
                                  resumed, approved or refused by itself
    POST /jobs/{id}/approve       no body; {"job": Job}
    POST /jobs/{id}/refuse        no body; {"job": Job}

{id} is a job's ID or the start of it, if no other job's ID starts that way. The person's own jobs
go before those of a team's agents.

    Job       {"id", "project_id", "project_name", "prompt", "agent", "profile", "origin",
               "machine", "state", "created_at": float, "finished_at": float | null,
               "base_ref", "base_commit", "branch", "worktree", "error", "note",
               "from_ref", "model", "setup_commit", "error_by": each str | null,
               "report": {"outcome", "summary", "requested_profile": str | null,
                          "reason": str | null, "did": str, "eli5": str,
                          "decisions": [{"what": str, "why": str}], "result": {} | null} | null,
               "uncommitted": int, "changed_files": [str],
               "simple": bool,     the eli5 setting now: show the report's simple words first
               "ending": str | null,       how a team ended, one of team.decide.ENDINGS, or "limit"
               "new_tokens": int | null,   of all its attempts that were counted, and for a team
                                           of all its agents
               "report_is_earlier": bool,  as snapshot.report_is_earlier says
               "not_combined": [{"id", "name", "branch", "commit", "place",
                                             "can_merge": bool}],   only in GET /jobs/{id}: as
                                           copies.not_combined has them, [] while it works
               "ignored_by_git": [str],    only there too, as copies.ignored_by_git has them
               "waits_until": float | null, "used_up": {"agent", "resets_at": float | null}
               | null}    these two as waiting.add_to has them
    Attempt   {"job_id", "number": int, "agent", "profile", "prompt",
               "session_id": str | null, "state", "started_at": float,
               "finished_at": float | null}
    Event     {"number": int, "attempt": int, "at": float, "kind", "text", "data": {}}

The fields mean what they mean in models.Job, Attempt and JobEvent, and paths are strings.
Job may carry more fields, which readers must ignore. "jobs" in GET /status holds the same Job
without "new_tokens" and "report_is_earlier", and "job_attempts" there {job ID: {"agent",
"started_at": float}} for each running one.

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. So does one
about an unknown project or job.
"""

import logging
import shlex
import time
from collections.abc import Callable
from dataclasses import asdict

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from retep import copies, isolation, limit, paths, setup_commands, setupcheck, snapshot, waiting
from retep.config import Config
from retep.jobinput import STILL_LOOKING, project_named
from retep.jobstore import JobStore, paths_to_text
from retep.models import Attempt, Job, JobRequest, Project
from retep.redact import redact
from retep.render import first_line, when
from retep.runner import Runner
from retep.store import Store

log = logging.getLogger(__name__)

MAX_ACTIVITY = 200  # characters of what an agent did last


class AllowRequest(BaseModel):
    name: str
    setup_command: str | None = None
    path: str | None = None


class DisallowRequest(BaseModel):
    name: str


class CheckRequest(BaseModel):
    name: str
    setup_commit: str | None = None


class SubmitRequest(BaseModel):
    project: str
    prompt: str
    profile: str = "edit"
    agent: str | None = None
    from_ref: str | None = None
    origin: str = "cli"
    submission_id: str | None = None
    model: str | None = None
    setup_commit: str | None = None
    team: bool = False
    token_limit: int | None = None


class ResumeRequest(BaseModel):
    message: str | None = None
    agent: str | None = None
    after_reset: bool = False


def add_routes(
    app: FastAPI, runner: Runner, jobs: JobStore, store: Store, config: Config, look: Callable | None = None
) -> None:
    """Add every route above to the daemon's application.

    look is Refresher.look, for a project that is not known yet. Without it, nobody looks.
    """

    @app.get("/projects/setup")
    def get_setup(name: str, agent: str | None = None):
        def work() -> dict:
            project = _present_project(store, name, look)
            allowed, command = jobs.permission(project.id)
            proposed = setup_commands.propose(project.path)
            return {
                "name": project.name,
                "path": str(project.path),
                "kind": project.kind,
                "allowed": allowed,
                "setup_command": command,
                "proposed": proposed,
                "agent_problem": runner.agent_problem(project, agent),
                "has_commit": _has_commit(project),
                "missing_program": None if proposed is None else setup_commands.missing_program(proposed),
            }

        return _answer(work)

    @app.get("/projects/start")
    def get_start(name: str, from_ref: str | None = Query(None, alias="from")):
        def work() -> dict:
            project = _present_project(store, name, look)
            commit = None
            is_own = True
            if project.kind == "git":
                commit = isolation.start_commit(project, from_ref)
                is_own = isolation.is_own(project.path, commit)
            command = jobs.permission(project.id)[1]
            return {"commit": commit, "is_own": is_own, "setup_command": command}

        return _answer(work)

    @app.post("/projects/allow")
    def allow(body: AllowRequest):
        def work() -> dict:
            project = _present_project(store, body.name, look)
            if body.path is not None and body.path != str(project.path):
                raise ValueError(f"{project.name} is now in {project.path}, not where it was shown. Nothing was allowed.")
            command = body.setup_command
            if command is not None and not command.strip():
                command = None
            jobs.allow(project.id, command)
            return _permission(project, True, command)

        return _answer(work)

    @app.post("/projects/disallow")
    def disallow(body: DisallowRequest):
        def work() -> dict:
            # Taking permission away is safe for a project that is missing or hidden too.
            project = _project(store, body.name)
            jobs.disallow(project.id)
            return _permission(project, False, None)

        return _answer(work)

    @app.post("/projects/check")
    def check(body: CheckRequest):
        def work() -> dict:
            project = _present_project(store, body.name, look)
            if project.kind == "folder":
                raise ValueError(f"{project.name} has no repository, so it has no setup to check.")
            allowed, command = jobs.permission(project.id)
            if not allowed:
                hint = f"retep projects allow {shlex.quote(project.name)}"
                raise ValueError(f"Agents are not allowed in {project.name} yet. Run: {hint}")
            if command is None:
                raise ValueError(f"{project.name} has no setup command.")
            commit = isolation.start_commit(project, None)
            if not isolation.is_own(project.path, commit) and body.setup_commit != commit:
                raise ValueError(
                    f"What is checked out in {project.name} is not on a branch of your own"
                    f" (commit {commit[:7]}), so setup is not tried without a yes."
                )
            result = setupcheck.check(project, command, commit)
            answer = {"name": project.name, "setup_command": command}
            answer.update(asdict(result))
            answer["log"] = str(result.log)
            return answer

        return _answer(work)

    @app.post("/jobs")
    def submit(body: SubmitRequest):
        def work() -> dict:
            if body.token_limit is not None and body.token_limit < 1:
                raise ValueError("A token limit has to be a number above 0.")
            job, created = runner.submit(JobRequest(**body.model_dump()))
            return {"job": _job(jobs, job, config), "created": created}

        return _answer(work)

    @app.get("/jobs")
    def list_jobs(project: str | None = None):
        def work() -> dict:
            project_id = None
            name = None
            if project is not None:
                found = project_named(store.projects(), project)
                if found is None:
                    raise ValueError(f"There is no job or project {project}. See: retep projects")
                project_id = found.id
                name = found.name
            found = jobs.jobs(project_id=project_id)
            return {"jobs": _jobs(jobs, found, config), "project": name}

        return _answer(work)

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            attempts = []
            for attempt in jobs.attempts(job.id):
                attempts.append(asdict(attempt))
            folder = str(paths.job_folder(job.id))
            values = _job(jobs, job, config)
            values["not_combined"] = _not_combined(jobs, store, job)
            values["ignored_by_git"] = copies.ignored_by_git(jobs, job)
            return {"job": values, "attempts": attempts, "folder": folder}

        return _answer(work)

    @app.get("/jobs/{job_id}/events")
    def get_events(job_id: str, after: int = 0):
        def work() -> dict:
            # The state is read first: a job that ends meanwhile is then asked about again.
            job = jobs.job(job_id)
            events = []
            for event in runner.events(job.id, after):
                events.append(asdict(event))
            return {"events": events, "state": job.state, "ending": job.ending, "is_team": job.is_team}

        return _answer(work)

    @app.get("/jobs/{job_id}/diff")
    def get_diff(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            return {"diff": _read_diff(job.id), "files": job.changed_files}

        return _answer(work)

    @app.get("/jobs/{job_id}/watch")
    def watch(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            now = time.time()
            values = _job(jobs, job, config)
            earlier = []
            if job.is_team:
                children = []
                for child in jobs.all_children(job.id):
                    attempts = jobs.attempts(child.id)
                    if child.plan_number == job.plan_number:
                        children.append((child, attempts))
                    else:
                        earlier.extend(attempts)
                members = snapshot.members_of(job, children, config.team)
            else:
                members = [snapshot.Member(job, jobs.attempts(job.id), "Agent", "", "")]
            for member in members:
                if member.job is not None:
                    member.sent = _job(jobs, member.job, config)
                    member.activity = _activity(runner, member.sent, member.attempts, now)
            most = None
            if job.parent_id is None:  # An agent of a team has none to itself.
                most = limit.of(job, config)
            left = _not_combined(jobs, store, job)
            counted = jobs.counted_tokens(job.id) or 0
            return snapshot.build(job, members, most, config.eli5, now, values, earlier, left, counted)

        return _answer(work)

    def act(job_id: str, action: Callable[[str], Job]):
        def work() -> dict:
            return {"job": _job(jobs, action(jobs.job(job_id).id), config)}

        return _answer(work)

    @app.post("/jobs/{job_id}/stop")
    def stop(job_id: str):
        return act(job_id, runner.stop)

    @app.post("/jobs/{job_id}/resume")
    def resume(job_id: str, body: ResumeRequest):
        def again(whole_id: str) -> Job:
            return runner.resume(whole_id, body.message, body.agent, body.after_reset)

        return act(job_id, again)

    @app.post("/jobs/{job_id}/approve")
    def approve(job_id: str):
        return act(job_id, runner.approve)

    @app.post("/jobs/{job_id}/refuse")
    def refuse(job_id: str):
        return act(job_id, runner.refuse)


def _answer(work: Callable[[], dict]):
    """Return what work returns, or a 400 with one line when it cannot be done."""
    try:
        return work()
    except ValueError as error:
        return _refusal(error)
    except Exception as error:
        log.exception("a request about jobs failed")
        return _refusal(error)


def _refusal(error: Exception) -> JSONResponse:
    text = " ".join(redact(str(error)).split())
    if not text:
        text = type(error).__name__
    return JSONResponse(status_code=400, content={"detail": text[:300]})


def _project(store: Store, name: str) -> Project:
    project = project_named(store.projects(), name)
    if project is None:
        raise ValueError(f"There is no project named {name}.")
    return project


def _present_project(store: Store, name: str, look: Callable | None) -> Project:
    """Return a project whose folder Retep finds, after looking once more if it is not known."""

    def is_known() -> bool:
        found = project_named(store.projects(), name)
        return found is not None and not found.hidden

    if not is_known() and look is not None and not look(is_known) and not is_known():
        raise ValueError(f"{STILL_LOOKING}, and knows none named {name} yet.")
    project = _project(store, name)
    if project.hidden:
        raise ValueError(f"There is no project named {name}.")
    if project.missing:
        raise ValueError(f"{name} is missing from {project.path}.")
    return project


def _has_commit(project: Project) -> bool:
    """Say whether a job without a ref would have a commit to start from, unless git cannot say."""
    if project.kind != "git":
        return False
    try:
        isolation.start_commit(project, None)
    except isolation.NoCommit:
        return False
    except isolation.IsolationError:
        return True
    return True


def _permission(project: Project, allowed: bool, setup_command: str | None) -> dict:
    return {
        "name": project.name,
        "path": str(project.path),
        "allowed": allowed,
        "setup_command": setup_command,
    }


def _job(jobs: JobStore, job: Job, config: Config) -> dict:
    """Return a job as plain values, ready for JSON."""
    return _jobs(jobs, [job], config)[0]


def _jobs(jobs: JobStore, found: list[Job], config: Config) -> list[dict]:
    """Return jobs as plain values, ready for JSON."""
    ids = []
    for job in found:
        ids.append(job.id)
    used = jobs.new_tokens(ids)
    ends = jobs.last_ends(ids)
    result = []
    for job in found:
        values = waiting.add_to(paths_to_text(asdict(job)))
        values["simple"] = config.eli5
        values["new_tokens"] = used.get(job.id)
        values["report_is_earlier"] = snapshot.report_is_earlier(job, ends.get(job.id))
        result.append(values)
    return result


def _not_combined(jobs: JobStore, store: Store, job: Job) -> list[dict]:
    """Return what copies.not_combined does. While a team works, that is nothing to tell."""
    if job.state in ("queued", "running"):
        return []
    for project in store.projects():
        if project.id == job.project_id:
            return copies.not_combined(jobs, job, project)
    return copies.not_combined(jobs, job, None)


def _activity(runner: Runner, job: dict, attempts: list[Attempt], now: float) -> str:
    """Say in a few words what a job's agent did last, or why the job waits, or return ""."""
    if job["waits_until"]:
        return snapshot.STARTS_LATER.format(when(job["waits_until"], now))
    if job["state"] != "running" or not attempts:
        return ""
    last = ""
    for event in runner.last_events(job["id"], attempts[-1].number):
        line = first_line(event.text, MAX_ACTIVITY)
        if not line:
            continue
        if event.kind == "message":
            last = line
        elif event.kind == "command":
            last = "ran " + line
        elif event.kind == "file":
            last = "changed " + line
    return last


def _read_diff(job_id: str) -> str:
    try:
        data = (paths.job_folder(job_id) / "diff.patch").read_bytes()
    except FileNotFoundError:
        return ""
    return data.decode("utf-8", errors="replace")
