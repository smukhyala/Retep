"""The daemon's routes for jobs.

Routes, all JSON. This is the contract between daemon and commands:

    GET  /projects/setup?name=    {"name", "path", "kind": "git" | "folder", "allowed": bool,
                                   "setup_command": str | null,
                                   "proposed": str | null}
                                  setup_command is the saved one, proposed the one that
                                  setup_commands.propose suggests now
    POST /projects/allow          body {"name", "setup_command": str | null}
                                  {"name", "path", "allowed": true, "setup_command"}
    POST /projects/disallow       body {"name"}
                                  {"name", "path", "allowed": false, "setup_command": null}
    POST /jobs                    body {"project", "prompt", "profile" = "edit",
                                        "agent" = null, "from_ref" = null, "origin" = "cli",
                                        "submission_id" = null, "model" = null}, as
                                        models.JobRequest
                                  {"job": Job, "created": bool}
    GET  /jobs?project=           {"jobs": [Job], "project": str | null}, newest first, at most
                                  50. Without a project, those of all
    GET  /jobs/{id}               {"job": Job, "attempts": [Attempt], "folder": str}
                                  folder is the job's folder, for reading raw output in
                                  attempts/<number>: setup.log, output.jsonl, errors.log
    GET  /jobs/{id}/events?after=0
                                  {"events": [Event], "state": str}, oldest first, only
                                  those with a number above after. state is the job's, read
                                  before the events: once it is neither "queued" nor
                                  "running", no more events come until the job is resumed
    GET  /jobs/{id}/diff          {"diff": str, "files": [str]}, empty before there is one
    POST /jobs/{id}/stop          no body; {"job": Job}
    POST /jobs/{id}/resume        body {"message": str | null, "agent": str | null,
                                        "after_reset" = false}
                                  {"job": Job}
                                  after_reset is for a job that failed with a used-up plan: it
                                  starts once that has reset. Without it, one that waits
                                  starts now
    POST /jobs/{id}/approve       no body; {"job": Job}
    POST /jobs/{id}/refuse        no body; {"job": Job}

{id} is a job's ID or the start of it, if no other job's ID starts that way.

    Job       {"id", "project_id", "project_name", "prompt", "agent", "profile", "origin",
               "machine", "state", "created_at": float, "finished_at": float | null,
               "base_ref", "base_commit", "branch", "worktree", "error", "note",
               "from_ref", "model": each str | null,
               "report": {"outcome", "summary", "requested_profile": str | null,
                          "reason": str | null} | null,
               "uncommitted": int, "changed_files": [str],
               "waits_until": float | null, "used_up": {"agent", "resets_at": float | null}
               | null}    these two as waiting.add_to has them
    Attempt   {"job_id", "number": int, "agent", "profile", "prompt",
               "session_id": str | null, "state", "started_at": float,
               "finished_at": float | null}
    Event     {"number": int, "attempt": int, "at": float, "kind", "text", "data": {}}

The fields mean what they mean in models.Job, Attempt and JobEvent, and paths are strings.
Job may carry more fields, which readers must ignore. "jobs" in GET /status holds the same Job,
and "job_attempts" there {job ID: {"agent", "started_at": float}} for each running one.

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. So does one
about an unknown project or job.
"""

import logging
from collections.abc import Callable
from dataclasses import asdict

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from retep import paths, setup_commands, waiting
from retep.jobinput import project_named
from retep.jobstore import JobStore, paths_to_text
from retep.models import Job, JobRequest, Project
from retep.redact import redact
from retep.runner import Runner
from retep.store import Store

log = logging.getLogger(__name__)


class AllowRequest(BaseModel):
    name: str
    setup_command: str | None = None


class DisallowRequest(BaseModel):
    name: str


class SubmitRequest(BaseModel):
    project: str
    prompt: str
    profile: str = "edit"
    agent: str | None = None
    from_ref: str | None = None
    origin: str = "cli"
    submission_id: str | None = None
    model: str | None = None


class ResumeRequest(BaseModel):
    message: str | None = None
    agent: str | None = None
    after_reset: bool = False


def add_routes(app: FastAPI, runner: Runner, jobs: JobStore, store: Store) -> None:
    """Add every route above to the daemon's application."""

    @app.get("/projects/setup")
    def get_setup(name: str):
        def work() -> dict:
            project = _present_project(store, name)
            allowed, command = jobs.permission(project.id)
            return {
                "name": project.name,
                "path": str(project.path),
                "kind": project.kind,
                "allowed": allowed,
                "setup_command": command,
                "proposed": setup_commands.propose(project.path),
            }

        return _answer(work)

    @app.post("/projects/allow")
    def allow(body: AllowRequest):
        def work() -> dict:
            project = _present_project(store, body.name)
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

    @app.post("/jobs")
    def submit(body: SubmitRequest):
        def work() -> dict:
            job, created = runner.submit(JobRequest(**body.model_dump()))
            return {"job": _job(job), "created": created}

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
            listed = []
            for job in jobs.jobs(project_id=project_id):
                listed.append(_job(job))
            return {"jobs": listed, "project": name}

        return _answer(work)

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            attempts = []
            for attempt in jobs.attempts(job.id):
                attempts.append(asdict(attempt))
            folder = str(paths.job_folder(job.id))
            return {"job": _job(job), "attempts": attempts, "folder": folder}

        return _answer(work)

    @app.get("/jobs/{job_id}/events")
    def get_events(job_id: str, after: int = 0):
        def work() -> dict:
            # The state is read first: a job that ends meanwhile is then asked about again.
            job = jobs.job(job_id)
            events = []
            for event in runner.events(job.id, after):
                events.append(asdict(event))
            return {"events": events, "state": job.state}

        return _answer(work)

    @app.get("/jobs/{job_id}/diff")
    def get_diff(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            return {"diff": _read_diff(job.id), "files": job.changed_files}

        return _answer(work)

    def act(job_id: str, action: Callable[[str], Job]):
        def work() -> dict:
            return {"job": _job(action(jobs.job(job_id).id))}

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


def _present_project(store: Store, name: str) -> Project:
    """Return a project whose folder Retep still finds."""
    project = _project(store, name)
    if project.hidden:
        raise ValueError(f"There is no project named {name}.")
    if project.missing:
        raise ValueError(f"{name} is missing from {project.path}.")
    return project


def _permission(project: Project, allowed: bool, setup_command: str | None) -> dict:
    return {
        "name": project.name,
        "path": str(project.path),
        "allowed": allowed,
        "setup_command": setup_command,
    }


def _job(job: Job) -> dict:
    """Return a job as plain values, ready for JSON."""
    return waiting.add_to(paths_to_text(asdict(job)))


def _read_diff(job_id: str) -> str:
    try:
        data = (paths.job_folder(job_id) / "diff.patch").read_bytes()
    except FileNotFoundError:
        return ""
    return data.decode("utf-8", errors="replace")
