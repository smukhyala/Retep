"""The daemon's routes for finished work, notes to remember and notifications.

    POST /jobs/{id}/discard   {"job": Job}: its worktree and branch are set aside, diff.patch stays
    GET  /copies              {"copies": [{"id", "project_name", "prompt", "state", "count": int, "size": int,
                              "merged": bool, "kept": str | null, "not_looked_into": [str],
                              "only_in_agents": [str]}]},
                              not_looked_into has folders of tools in a copy that can go, and only_in_agents
                              what only those of a team's workers have, because git ignores it; count and size with those of a team's agents:
                              what finished jobs left, in bytes. kept says why a copy has to stay
    POST /jobs/{id}/clear     {"job": Job}: its worktree is set aside, its branch and diff.patch stay
    POST /jobs/{id}/pull      body {"url"}: note the pull request made of it; {"job": Job}
    GET  /memories?project=   {"memories": [{"id", "project": str | null, "everywhere": bool, "text", "created_at"}]}
                              without a project, all of them; with one, also those for every project
    POST /memories            body {"project": str | null, "text"}; {"memory": as above}
    POST /memories/forget     body {"id": int}; {"memory": what it was}
    GET  /notify              {"on": bool, "evening": int, "error": str | null}; evening is the
                              hour of the reminder of what is due, or 0
    POST /notify              body {"on": bool} or {"evening": int}; the same
    POST /notify/test         shows one notification; the same
"""

import time

from fastapi import FastAPI
from pydantic import BaseModel, Field

from retep import copies, jobwork, liveconfig, memory
from retep.config import Config
from retep.jobinput import project_named
from retep.jobroutes import _answer, _job
from retep.jobstore import JobStore
from retep.models import Project
from retep.notifier import Notifier
from retep.runner import Runner
from retep.store import Store


class PullRequest(BaseModel):
    url: str


class MemoryRequest(BaseModel):
    project: str | None = None
    text: str


class ForgetRequest(BaseModel):
    id: int


class NotifyRequest(BaseModel):
    on: bool | None = None
    evening: int | None = Field(default=None, ge=0, le=23)


def add_work_routes(app: FastAPI, runner: Runner, jobs: JobStore, store: Store, config: Config) -> None:
    """Add the routes for finished jobs and for notes."""

    def named(note: dict) -> dict:
        name = None
        for project in store.projects():
            if project.id == note["project_id"]:
                name = project.name
        everywhere = note["project_id"] is None
        return {"id": note["id"], "project": name, "everywhere": everywhere, "text": note["text"], "created_at": note["created_at"]}

    @app.post("/jobs/{job_id}/discard")
    def discard(job_id: str):
        return _answer(lambda: {"job": _job(jobs, runner.discard(jobs.job(job_id).id), config)})

    @app.get("/copies")
    def list_copies():
        return _answer(lambda: {"copies": copies.left_copies(jobs, store), "aside": copies.folders_set_aside(jobs)})

    @app.post("/jobs/{job_id}/clear")
    def clear_copy(job_id: str):
        def work() -> dict:
            job = jobs.job(job_id)
            copies.check_team(jobs, store, job)
            folders = []
            for project in store.projects():
                if project.id == job.project_id and job.worktree is not None:
                    folders = copies.not_looked_into(job, project)
            job = runner.clear_copy(job.id)
            if folders:
                note = jobwork.add_note(job.note, copies.told_not_looked_into(folders))
                job = jobs.update_job(job.id, note=note)
            return {"job": _job(jobs, job, config)}

        return _answer(work)

    @app.post("/jobs/{job_id}/pull")
    def note_pull(job_id: str, body: PullRequest):
        def work() -> dict:
            if not body.url.startswith("https://"):
                raise ValueError("That is not the address of a pull request.")
            job = jobs.job(job_id)
            # That an earlier one was merged says nothing about a new one.
            landed_at = job.landed_at if job.pull_request == body.url else None
            noted = jobs.update_job(job.id, pull_request=body.url, landed_at=landed_at)
            return {"job": _job(jobs, noted, config)}

        return _answer(work)

    @app.get("/memories")
    def list_memories(project: str | None = None):
        def work() -> dict:
            notes = jobs.memories() if project is None else jobs.memories_for(_project(store, project).id)
            result = []
            for note in notes:
                result.append(named(note))
            return {"memories": result}

        return _answer(work)

    @app.post("/memories")
    def remember(body: MemoryRequest):
        def work() -> dict:
            project_id = None if body.project is None else _project(store, body.project).id
            return {"memory": named(jobs.remember(project_id, memory.check(body.text), time.time()))}

        return _answer(work)

    @app.post("/memories/forget")
    def forget(body: ForgetRequest):
        return _answer(lambda: {"memory": named(jobs.forget(body.id))})


def _project(store: Store, name: str) -> Project:
    """Return the project a note is about."""
    project = project_named(store.projects(), name)
    if project is None:
        raise ValueError(
            f"There is no project named {name}. See: retep projects."
            " A note for every project: retep remember --everywhere <note>"
        )
    return project


def add_notify_routes(app: FastAPI, notifier: Notifier, config: Config) -> None:
    """Add the routes that turn notifications on and off."""

    def state() -> dict:
        return {"on": config.notify, "evening": config.evening, "error": notifier.error}

    @app.get("/notify")
    def get_notify() -> dict:
        return state()

    @app.post("/notify")
    def switch(body: NotifyRequest):
        def work() -> dict:
            def apply(latest: Config) -> None:
                if body.on is not None:
                    latest.notify = body.on
                if body.evening is not None:
                    latest.evening = body.evening

            liveconfig.change(config, apply)
            return state()

        return _answer(work)

    @app.post("/notify/test")
    def test() -> dict:
        notifier.tell("Retep", "This is how Retep tells you that an agent needs you.")
        return state()
