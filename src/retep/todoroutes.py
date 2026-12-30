"""The daemon's routes for the to-do list, all JSON.

    GET  /todos?done=        Todos. With done=1, finished ones too
    GET  /todos/triage       {"entries": [as triage.queue has them]}
    POST /todos/{id}/decide  body {"state": "open" | "done" | "deleted", "due"?}; {"item": Todo}.
                             All of a decision or, with an error, nothing of it is saved
    POST /todos/canvas       body {"url", "state", "due"?}; the same for Canvas work not on the list
    POST /todos/work         body {"text"}: what the person has to do, in their words; Added, and
                             "note": str | null if no model could be asked
    POST /todos/harvest      body {"text", "about"}: a paste, a mail or a note the person chose; Added
    POST /todos/read         looks through new mail and notes now; Added and "error"
    POST /todos/seen         {"ok": true}: all were shown, so none is marked as new
    POST /todos/later        body {"text"}: a task to do in Skydive later; {"item": Todo}
    POST /todos/{id}/change  body {"category"?, "due"?, "no_due"?, "title"?, "job_id"?}; {"item": Todo}
    POST /todos/{id}/move    body {"state": "open" | "done" | "deleted"}; {"item": Todo}
    GET  /todos/settings     {"mail", "granola", "jobs": bool, "block": [str], "error": str | null,
                             "sending": "mail" | "granola" | null}. sending is what the model has now.
                             After a switch is confirmed off, nothing more of its kind is sent
    POST /todos/settings     body {"name", "on"} or {"block" or "unblock": str}; the same

    Todos  {"items": [Todo], "left": [Todo], "off_list": [str], "error": str | null,
           "lists": [str]}, and Todo is a row of todostore. lists has every list, built-in ones too,
           in the order to show them. An item can be in one that the person removed since. left is
           what was finished in the last day because Canvas no longer lists it. off_list has the
           addresses of Canvas work that is done or deleted here
    Added  {"added": [Todo]}
"""

import time
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from retep import liveconfig, todo
from retep.config import Config
from retep.harvester import Harvester
from retep.reasoner.base import ReasonerError

SWITCHES = {"mail": "todo_mail", "granola": "todo_granola", "jobs": "todo_jobs"}
LEFT_SECONDS = 86400  # for so long, the list says what left it by itself


class TextRequest(BaseModel):
    text: str = Field(min_length=1, max_length=60_000)


class HarvestRequest(BaseModel):
    text: str | None = Field(default=None, max_length=60_000)
    about: str = ""


class ChangeRequest(BaseModel):
    title: str | None = None
    category: str | None = None
    due: float | None = None
    no_due: bool = False
    job_id: str | None = None


class MoveRequest(BaseModel):
    state: str


class DecisionRequest(BaseModel):
    state: Literal["open", "done", "deleted"]
    due: float | None = None


class CanvasRequest(DecisionRequest):
    url: str


class SettingsRequest(BaseModel):
    name: str | None = None
    on: bool = False
    block: str | None = None
    unblock: str | None = None


def add_todo_routes(app: FastAPI, harvester: Harvester, config: Config) -> None:
    """Add every route above to the daemon's application."""
    todos = harvester.todos

    def answer(work) -> object:
        try:
            return work()
        except (ReasonerError, ValueError, TypeError, OSError) as error:
            return JSONResponse(status_code=400, content={"detail": " ".join(str(error).split())[:300]})

    def settings() -> dict:
        state = {"block": config.todo_block, "error": harvester.error, "sending": harvester.sending}
        for name, field in SWITCHES.items():
            state[name] = getattr(config, field)
        return state

    @app.get("/todos")
    def list_todos(done: bool = False) -> dict:
        now = time.time()
        harvester.follow_canvas(now)
        items = todos.items(None if done else "open")
        left = []
        for item in todos.items("done"):
            if item["moved_by"] == "canvas" and item["finished_at"] > now - LEFT_SECONDS:
                left.append(item)
        return {"items": items, "left": left, "off_list": todos.off_list(), "error": harvester.error,
                "to_sort": len(harvester.to_sort(now)), "lists": todo.categories(config.lists or [])}

    @app.get("/todos/triage")
    def to_sort() -> dict:
        now = time.time()
        harvester.follow_canvas(now)
        return {"entries": harvester.to_sort(now)}

    @app.post("/todos/canvas")
    def decide_canvas(body: CanvasRequest):
        return answer(lambda: {"item": harvester.decide_canvas(body.url, body.state, body.due, time.time())})

    @app.post("/todos/{todo_id}/decide")
    def decide(todo_id: int, body: DecisionRequest):
        return answer(lambda: {"item": todos.decide(todo_id, time.time(), body.state, body.due)})

    @app.post("/todos/work")
    def add_work(body: TextRequest):
        def work() -> dict:
            now = time.time()
            try:
                return {"added": harvester.harvest_long("you", "", body.text, now), "note": None}
            except ReasonerError as error:
                # What somebody wants to remember must not be lost because a model is away.
                added = []
                # Of a long text, a part may have been sorted already.
                lines = todo.as_typed(body.text, now) if len(body.text) <= todo.MAX_TEXT else []
                for title, due in lines:
                    item = todos.add(title, todo.OTHER, now, due)
                    if item is not None:
                        added.append(item)
                if not added:
                    raise
                return {"added": added, "note": f"{error} So this was kept as you typed it."}

        return answer(work)

    @app.post("/todos/harvest")
    def harvest(body: HarvestRequest):
        def work() -> dict:
            if not (body.text or "").strip():
                raise ValueError("There is no text to look through.")
            return {"added": harvester.harvest_long("paste", body.about, body.text, time.time())}

        return answer(work)

    @app.post("/todos/read")
    def read_now():
        def work() -> dict:
            added = harvester.read_new(time.time())
            if harvester.error is not None and not added:
                raise ValueError(harvester.error)
            return {"added": added, "error": harvester.error}

        return answer(work)

    @app.post("/todos/seen")
    def seen() -> dict:
        todos.seen()
        return {"ok": True}

    @app.post("/todos/later")
    def later(body: TextRequest):
        def work() -> dict:
            # Skydive gets these words, so they are kept whole or not at all.
            title = todo.tidy_title(body.text, len(body.text))
            if not title or len(title) > todo.MAX_TASK:
                raise ValueError(f"A task for later needs 1 to {todo.MAX_TASK:,} characters.")
            item = todos.add(title, todo.SKYDIVE, time.time())
            if item is None:
                raise ValueError("That is on the list already.")
            return {"item": item}

        return answer(work)

    @app.get("/todos/settings")
    def get_settings() -> dict:
        return settings()

    @app.post("/todos/settings")
    def change_settings(body: SettingsRequest):
        def apply(latest: Config) -> None:
            blocked = []
            for sender in latest.todo_block:
                if sender.casefold() != (body.unblock or "").strip().casefold():
                    blocked.append(sender)
            # Asked here, where no connection can come or go before the yes is saved.
            if body.name == "granola" and body.on:
                if liveconfig.is_held(SWITCHES["granola"]):
                    raise ValueError("Granola is being connected or disconnected now. Try again in a moment.")
                if not latest.granola:
                    raise ValueError("Granola is not connected. First: retep connect granola")
            if body.name == "mail" and body.on and not latest.google:
                raise ValueError("No mail account is connected. First: retep connect google")
            if body.name is not None:
                setattr(latest, SWITCHES[body.name], body.on)
            sender = (body.block or "").strip()
            if sender and sender not in blocked:
                blocked.append(sender)
            latest.todo_block = blocked

        def work() -> dict:
            if body.name is not None and body.name not in SWITCHES:
                raise ValueError("Choose one of: " + ", ".join(SWITCHES))
            liveconfig.change(config, apply)
            return settings()

        return answer(work)

    @app.post("/todos/{todo_id}/change")
    def change(todo_id: int, body: ChangeRequest):
        def work() -> dict:
            values = {}
            if body.category is not None:
                names = todo.categories(config.lists or [])
                if body.category not in names:
                    raise ValueError("Choose one of: " + ", ".join(names))
                values["category"] = body.category
            if body.title is not None:
                values["title"] = todo.tidy_title(body.title)
                if not values["title"]:
                    raise ValueError("A to-do needs a name.")
            if body.due is not None or body.no_due:
                values["due"] = None if body.no_due else body.due
                # Also when that is the day it had already, which nothing else would tell.
                values["decided_at"] = time.time()
            if body.job_id is not None:
                values["job_id"] = body.job_id
            return {"item": todos.change(todo_id, **values)}

        return answer(work)

    @app.post("/todos/{todo_id}/move")
    def move(todo_id: int, body: MoveRequest):
        return answer(lambda: {"item": todos.move(todo_id, body.state, time.time())})
