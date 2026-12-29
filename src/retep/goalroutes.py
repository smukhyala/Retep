"""The daemon's routes for goals, all JSON. Days are YYYY-MM-DD, as the person's Mac counts them.

    GET  /goals?all=         {"goals": [Goal]}. With all=1, finished and dropped ones too, and "unread",
                             the numbers of those that cannot be read
    GET  /goals/{id}         {"goal": Goal, with "entries": [{"id", "goal_id", "day", "value", "made_at"}]}
    POST /goals              body {"text", "save"?}; {"goals": [Goal]}, one for each line that has one.
                             With "save": false nothing is saved, and each has only what goalreading.parse
                             returns. Both ways each also has "line" and "understood". A line is left out if
                             "already" has the number of an open goal with its title, where "differs"
                             says that it reads otherwise, or if "repeats" has the place, from 1, of
                             an earlier line that reads the same
    POST /goals/{id}/log     body {"value", "day"}; Changed, with "entry": null if the habit had that day,
                             and "also": [Goal], the cardio habits whose day a run marked too
    POST /goals/{id}/step    body {"title"} adds a step, {"done": its id, "day"?} finishes it; Changed, with
                             "step": null if it was finished before
    POST /goals/{id}/edit    body {"text"}; Changed
    POST /goals/{id}/move    body {"state": "active" | "done" | "dropped", "day"?}; Changed
    POST /goals/undo         GoalStore.undo's answer, with a Goal, and Goals in "also"

    Goal     a goal of goalstore with "progress" as goals.progress has it, "steps", and "start",
             the first value of a measure or null
    Changed  {"goal": Goal, "met": bool}, where met says that this change met it. A goal that cannot be
             read can be finished or dropped, and then has only "id", "title" and "state"

What the person wrote is in no message, so that it cannot get into a log. An error that was not
foreseen is logged by its kind only, as SQLite and others put what they read into its text.
"""

import logging
import sqlite3
import time
from datetime import date
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from retep import goalreading, goals
from retep.goalstore import GoalStore, Unreadable

MAX_LENGTH = 60_000  # characters of a pasted list
UNREADABLE = "The goals could not be read."
NOT_SAVED = "The goals are in use or cannot be changed just now, so nothing was logged or changed. Try again."

log = logging.getLogger(__name__)


class AddRequest(BaseModel):
    text: str = Field(max_length=MAX_LENGTH)
    save: bool = True


class EditRequest(BaseModel):
    text: str = Field(max_length=MAX_LENGTH)


class LogRequest(BaseModel):
    value: float
    day: date


class StepRequest(BaseModel):
    title: str | None = Field(default=None, max_length=MAX_LENGTH)
    done: int | None = None
    day: date | None = None


class MoveRequest(BaseModel):
    state: Literal["active", "done", "dropped"]
    day: date | None = None


def shown(store: GoalStore, goal: dict, today: date) -> dict:
    """Return a goal with its steps and how it stands."""
    entries = store.entries(goal["id"])
    steps = store.steps(goal["id"])
    start = None
    if goal["kind"] == "measure" and entries:
        start = entries[0]["value"]
    return {**goal, "progress": goals.progress(goal, entries, steps, today), "steps": steps, "start": start}


def _reads_differently(store: GoalStore, there: dict, goal: dict) -> bool:
    """Say whether words name something else than the open goal with their title."""
    for name in ("kind", "target", "unit", "due"):
        if there[name] != goal[name]:
            return True
    known = set()
    for step in store.steps(there["id"]):
        known.add(step["title"].casefold())
    # Steps that were added to the goal later need not be in the words.
    for title in goal["steps"]:
        if title.casefold() not in known:
            return True
    return False


def _reading(goal: dict) -> tuple:
    """Return all that a line says, to find one that is there twice."""
    steps = []
    for title in goal["steps"]:
        steps.append(title.casefold())
    title = " ".join(goal["title"].casefold().split())
    return title, goal["kind"], goal["target"], goal["unit"], goal["due"], steps


def add_goal_routes(app: FastAPI, store: GoalStore) -> None:
    """Add every route above to the daemon's application."""

    def answer(work, is_write: bool = False) -> object:
        try:
            return work()
        except Unreadable as error:
            log.warning("a request about goals failed: %s", type(error).__name__)
            return JSONResponse(status_code=400, content={"detail": str(error)})
        except (ValueError, TypeError, OSError, OverflowError) as error:
            return JSONResponse(status_code=400, content={"detail": " ".join(str(error).split())[:300]})
        except Exception as error:
            log.warning("a request about goals failed: %s", type(error).__name__)
            # A database that is locked or full has a code. A text that is no text has none.
            is_refused = type(error) is sqlite3.OperationalError and hasattr(error, "sqlite_errorcode")
            return JSONResponse(status_code=400, content={"detail": NOT_SAVED if is_write and is_refused else UNREADABLE})

    def changed(goal_id: int, work) -> dict:
        """Do the work on a goal, and say how it stands and whether that met it."""
        now = time.time()
        today = date.fromtimestamp(now)
        before = shown(store, store.goal(goal_id), today)["progress"]["state"]
        found = work(now) or {}
        goal = shown(store, store.goal(goal_id), today)
        return {**found, "goal": goal, "met": before != "met" and goal["progress"]["state"] == "met"}

    def standing(numbers: list[int], now: float) -> list[dict]:
        found = []
        for number in numbers:
            found.append(shown(store, store.goal(number), date.fromtimestamp(now)))
        return found

    @app.get("/goals")
    def list_goals(all: bool = False):
        def work() -> dict:
            today = date.fromtimestamp(time.time())
            found = []
            unread = store.numbers() if all else []
            for goal in store.goals(None if all else "active"):
                try:
                    found.append(shown(store, goal, today))
                except Unreadable:
                    if goal["state"] == "active":
                        raise
                    continue
                if all:
                    unread.remove(goal["id"])
            return {"goals": found, "unread": unread} if all else {"goals": found}

        return answer(work)

    @app.get("/goals/{goal_id}")
    def one_goal(goal_id: int):
        def work() -> dict:
            goal = shown(store, store.goal(goal_id), date.fromtimestamp(time.time()))
            goal["entries"] = store.entries(goal_id)
            return {"goal": goal}

        return answer(work)

    @app.post("/goals")
    def add_goals(body: AddRequest):
        def work() -> dict:
            now = time.time()
            today = date.fromtimestamp(now)
            found = []
            read = goalreading.parse(body.text, today)
            if not read:
                raise ValueError("There is no goal in that. For example: goals add Swim 3x a week")
            added = []  # the numbers of this list's own goals
            for place, (line, goal) in enumerate(zip(goalreading.lines(body.text), read, strict=True)):
                told = {"line": line, "understood": goalreading.understood(goal, today), "repeats": None}
                for earlier in range(place):
                    if told["repeats"] is None and _reading(read[earlier]) == _reading(goal):
                        told["repeats"] = earlier + 1
                there = None
                # Of several open goals with this title, the one that reads the same.
                for known in store.titled(goal["title"]):
                    if known["id"] not in added and (there is None or _reads_differently(store, there, goal)):
                        there = known
                made = None
                if body.save and told["repeats"] is None and there is None:
                    made = store.add(goal, now, added)
                    if made is None:
                        # Another window has just saved it.
                        there = store.titled(goal["title"])[0]
                    else:
                        added.append(made["id"])
                told["already"] = None if there is None else there["id"]
                told["differs"] = there is not None and _reads_differently(store, there, goal)
                if made or (body.save and there):
                    goal = shown(store, made or there, today)
                found.append({**goal, **told})
            return {"goals": found}

        def saved() -> dict:
            # All lines or none, so that a message that nothing was saved is true.
            with store.together():
                return work()

        return answer(saved if body.save else work, body.save)

    @app.post("/goals/undo")
    def undo():
        def work() -> dict:
            now = time.time()
            undone = store.undo(now)
            if undone is None:
                raise ValueError("There is nothing left from the last day to take back.")
            goal = shown(store, undone["goal"], date.fromtimestamp(now))
            return {**undone, "goal": goal, "also": standing(undone["also"], now)}

        return answer(work, True)

    @app.post("/goals/{goal_id}/log")
    def log_entry(goal_id: int, body: LogRequest):
        def work(now: float) -> dict:
            entry, marked = store.log_run(goal_id, body.day, body.value, now)
            return {"entry": entry, "also": standing(marked, now)}

        return answer(lambda: changed(goal_id, work), True)

    @app.post("/goals/{goal_id}/step")
    def step(goal_id: int, body: StepRequest):
        def work(now: float) -> dict:
            if body.done is None:
                return {"step": store.add_step(goal_id, body.title or "", now)}
            for known in store.steps(goal_id):
                if known["id"] == body.done:
                    return {"step": store.finish_step(body.done, now, body.day)}
            raise ValueError("That goal has no such step.")

        return answer(lambda: changed(goal_id, work), True)

    @app.post("/goals/{goal_id}/edit")
    def edit(goal_id: int, body: EditRequest):
        def work(now: float) -> None:
            found = goalreading.parse(body.text, date.fromtimestamp(now))
            if len(found) != 1:
                raise ValueError("Say the goal in one line.")
            store.edit(goal_id, found[0], now)

        return answer(lambda: changed(goal_id, work), True)

    @app.post("/goals/{goal_id}/move")
    def move(goal_id: int, body: MoveRequest):
        def work(now: float) -> None:
            store.move(goal_id, body.state, now, body.day)

        def moved() -> dict:
            try:
                return changed(goal_id, work)
            except Unreadable as error:
                # One that cannot be read can still be taken off the list.
                if body.state == "active" or error.goal_id != goal_id:
                    raise
                try:
                    work(time.time())
                except Unreadable:
                    pass  # It is moved, and only what it is now cannot be read.
                return {"goal": store.plain(goal_id), "met": False}

        return answer(moved, True)
