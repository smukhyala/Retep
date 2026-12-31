"""The daemon's routes for the night shift, all JSON.

    GET  /night        {"night": as nightshift.load, each item with "result", "offered": [Todo]}.
                       result is null without a job, or {"state", "did", "waits_for_you"}
    GET  /night/plans  {"plans": [{"agent", "left": percent | null}]}. This can take half a minute
    POST /night        body {"todos": [number], "until", "token_limit"?}; as GET /night
    POST /night/stop   the same, and "stopped": false if none was on
"""

import time
from dataclasses import asdict

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from retep import nightshift, usage, waiting
from retep.config import Config
from retep.jobstore import JobStore, paths_to_text
from retep.render import job_state


class ShiftRequest(BaseModel):
    todos: list[int] = Field(min_length=1, max_length=100)
    until: float
    token_limit: int | None = Field(default=None, ge=1)


def with_results(state: dict | None, jobs: JobStore, now: float) -> dict | None:
    """Add "result" to each item of a shift, as GET /night has it, and return the shift."""
    if state is None:
        return None
    for item in state["items"]:
        item["result"] = None
        if item["job"] is not None:
            job = jobs.job(item["job"])
            item["result"] = {
                "state": job_state(waiting.add_to(paths_to_text(asdict(job))), now),
                "did": "" if job.report is None else job.report.did,
                "waits_for_you": nightshift.waits_for_you(job),
            }
    return state


def add_night_routes(app: FastAPI, night: nightshift.NightShift, jobs: JobStore, config: Config) -> None:
    """Add them to the application."""

    def shown() -> dict:
        return {"night": with_results(nightshift.load(), jobs, time.time()), "offered": night.offered()}

    @app.get("/night")
    def get_night() -> dict:
        return shown()

    @app.get("/night/plans")
    def get_plans() -> dict:
        found = []
        for plan in night.plans():
            if plan.agent in config.team.values():
                found.append({"agent": plan.agent, "left": None if plan.error is not None else usage.left(plan)})
        return {"plans": found}

    @app.post("/night")
    def begin(body: ShiftRequest):
        try:
            night.begin(body.todos, body.until, body.token_limit, time.time())
        except ValueError as error:
            return JSONResponse(status_code=400, content={"detail": str(error)})
        return shown()

    @app.post("/night/stop")
    def stop() -> dict:
        was_on = night.stop(time.time()) is not None
        return {**shown(), "stopped": was_on}
