"""The night shift: teams of agents do to-dos the person chose, one after the other, while they sleep.

It starts only when the person says so, for that night, and runs in the daemon. How far it is
stands in night.json, so a daemon that restarts goes on and starts nothing twice.
"""

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import closing

from retep import paths, todo, usage, waiting
from retep.config import Config
from retep.jobcommands import AWAY
from retep.jobstore import JobStore
from retep.models import Job, JobRequest
from retep.store import Store
from retep.todostore import TodoStore

ORIGIN = "night"
LOOK_SECONDS = 20.0
CLOSE_SECONDS = 2.0
KEPT = 30  # percent of a plan that stays for the person's own day
RETRY_SECONDS = 600.0  # before a plan that could not be read is asked again
AFTER_RESET = 60.0
MOST_FAILURES = 3  # in a row
MOST_HOURS = 24
SHOWN_SECONDS = 86400  # for so long, the opening screen tells of a shift that is over

ALL_DONE = "All of it was tried."
MORNING = "The morning came first."
NO_ROOM = f"The plans had no more than the {KEPT}% that stay for your day."
FAILING = f"{MOST_FAILURES} jobs in a row failed, so it stopped."
STOPPED = "You stopped it."
AT_WORK = ("queued", "running")
FAILED = ("failed", "cancelled", "interrupted")

log = logging.getLogger(__name__)


class NightShift:
    """Starts the next job when the last one has ended, until something says to stop."""

    def __init__(
        self, store: Store, jobs: JobStore, runner, config: Config, todos: TodoStore,
        plans: Callable[[], list[usage.Plan]] = usage.read_plans,
        tell: Callable[[str, str], None] = lambda title, text: None,
    ):
        """runner needs only submit, as Runner has it. tell shows a notification."""
        self._store = store
        self._jobs = jobs
        self._runner = runner
        self._config = config
        self._todos = todos
        self.plans = plans
        self._tell = tell
        self._lock = threading.RLock()  # for night.json, and not held while the plans are read
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Begin looking, in the background."""
        self._thread = threading.Thread(target=self._loop, name="retep-night", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop looking. A job that runs goes on, and so does the shift with the next daemon."""
        self._closing.set()
        if self._thread is not None:
            self._thread.join(CLOSE_SECONDS)

    def _loop(self) -> None:
        while not self._closing.wait(LOOK_SECONDS):
            try:
                self.look(time.time())
            except Exception:
                log.exception("the night shift could not go on")

    def offered(self) -> list[dict]:
        """Return the open to-dos that can be chosen, those that are due first."""
        allowed = self._allowed()
        found = []
        for item in self._todos.items():
            if self._fits(item, allowed):
                found.append(item)
        return sorted(found, key=lambda item: (item["due"] is None, item["due"] or 0, item["id"]))

    def _allowed(self) -> set[str]:
        """Return the names of the repositories that agents may work in."""
        names = set()
        for project in self._store.projects():
            if project.kind == "git" and not project.missing and self._jobs.permission(project.id)[0]:
                names.add(project.name)
        return names

    def _fits(self, item: dict, allowed: set[str]) -> bool:
        # Only what the person typed: nothing from a mail may start an agent. And no coursework.
        if item["state"] != "open" or item["source"] != "you" or item["category"] == todo.SCHOOL:
            return False
        return item["project"] in allowed and not self._has_job(item["job_id"])

    def _has_job(self, job_id: str | None) -> bool:
        """Say whether a job for a to-do still counts: not one that failed, or only looked into it."""
        if job_id is None or job_id == "refused":
            return False
        try:
            job = self._jobs.job(job_id)
        except ValueError:
            return True
        return job.state not in FAILED and job.profile != "read"

    def begin(self, ids: list[int], until: float, token_limit: int | None, now: float) -> dict:
        """Begin a shift with these to-dos, in this order. Raises ValueError if that cannot be."""
        with self._lock:
            if is_on():
                raise ValueError("A night shift is on already. To end it: retep night stop")
            if not now < until <= now + MOST_HOURS * 3600:
                raise ValueError(f"A night shift ends within {MOST_HOURS} hours.")
            offered = {}
            for item in self.offered():
                offered[item["id"]] = item
            items = []
            chosen = set()
            for todo_id in ids:
                if todo_id not in offered:
                    raise ValueError(f"To-do {todo_id} cannot be done at night. See: retep night start")
                if todo_id not in chosen:
                    chosen.add(todo_id)
                    item = offered[todo_id]
                    items.append(
                        {"todo": todo_id, "title": item["title"], "project": item["project"], "job": None, "skipped": None}
                    )
            if not items:
                raise ValueError("Choose at least one to-do.")
            state = {
                "begun_at": now, "until": until, "token_limit": token_limit, "items": items,
                "stopping": False, "waits_until": None, "ended_at": None, "why": None,
            }
            _save(state)
            return state

    def stop(self, now: float) -> dict | None:
        """Start no more jobs. One that runs goes on. Return the shift, or None if none is on."""
        with self._lock:
            if not is_on():
                return None
            state = load()
            state["stopping"] = True
            if self._running(state) is None:
                state["ended_at"] = now
                state["why"] = STOPPED
            _save(state)
            return state

    def look(self, now: float) -> None:
        """Start the next job if it is time, or end the shift."""
        with self._lock:
            if not self._is_due(now):
                return
        # This can take half a minute, and "stop" must not wait for it.
        plans = self.plans()
        with self._lock:
            if self._is_due(now):
                self._start_next(plans, now)

    def _is_due(self, now: float) -> bool:
        """Say whether a job should start now. Ends the shift if none will any more."""
        state = load()
        if state is None or state["ended_at"] is not None:
            return False
        self._settle(state)
        if self._running(state) is not None:
            return False
        why = None
        if state["stopping"]:
            why = STOPPED
        elif _next(state) is None:
            why = ALL_DONE
        elif now >= state["until"]:
            why = MORNING
        elif self._failures(state) >= MOST_FAILURES:
            why = FAILING
        if why is not None:
            self._end(state, why, now)
            return False
        return state["waits_until"] is None or now >= state["waits_until"]

    def _settle(self, state: dict) -> None:
        """Note jobs that were made right before Retep ended, and to-dos that are out of the way."""
        allowed = self._allowed()
        open_now = {}
        for item in self._todos.items():
            open_now[item["id"]] = item
        for item in state["items"]:
            if item["job"] is not None or item["skipped"] is not None:
                continue
            made = self._jobs.job_of(_submission(state, item))
            if made is not None:
                item["job"] = made.id
                self._todos.change(item["todo"], job_id=made.id)
            elif item["todo"] not in open_now or not self._fits(open_now[item["todo"]], allowed):
                item["skipped"] = "It was done or changed meanwhile."
        _save(state)

    def _running(self, state: dict) -> Job | None:
        for item in state["items"]:
            if item["job"] is not None:
                job = self._jobs.job(item["job"])
                if job.state in AT_WORK:
                    return job
        return None

    def _failures(self, state: dict) -> int:
        """Return how many of the last jobs in a row failed, not counting a used up plan."""
        count = 0
        for item in state["items"]:
            if item["job"] is None or waiting.ended_so(item["job"]):
                continue
            count = count + 1 if self._jobs.job(item["job"]).state in FAILED else 0
        return count

    def _start_next(self, plans: list[usage.Plan], now: float) -> None:
        state = load()
        agents = set(self._config.team.values())
        has_room, agent, back = room(plans, agents, state["until"])
        if not has_room:
            for plan in plans:
                if plan.agent in agents and plan.error is not None and back is None:
                    back = now + RETRY_SECONDS  # Not knowing is no reason to give up the night.
            if back is None:
                self._end(state, NO_ROOM, now)
                return
            state["waits_until"] = max(back + AFTER_RESET, now + AFTER_RESET)
            _save(state)
            return
        state["waits_until"] = None
        item = _next(state)
        # As the to-do is now: the person may have reworded it since.
        for current in self._todos.items():
            if current["id"] == item["todo"]:
                item["title"] = current["title"]
                item["project"] = current["project"]
        request = JobRequest(
            project=item["project"], prompt=item["title"] + AWAY, profile="edit", agent=agent, origin=ORIGIN,
            submission_id=_submission(state, item), team=True, token_limit=state["token_limit"],
        )
        try:
            job, _ = self._runner.submit(request)
            item["job"] = job.id
            self._todos.change(item["todo"], job_id=job.id)
        except ValueError as error:
            log.info("no night job for to-do %s: %s", item["todo"], error)
            item["skipped"] = str(error)
        _save(state)

    def _end(self, state: dict, why: str, now: float) -> None:
        state["ended_at"] = now
        state["why"] = why
        state["waits_until"] = None
        _save(state)
        if self._config.notify:
            self._tell("The night shift is over", f"{_count(state, self._jobs)} to look at: retep night")


def room(plans: list[usage.Plan], agents: set[str], until: float) -> tuple[bool, str | None, float | None]:
    """Say whether a job may start, with which agent alone if not all have room, and when to ask again.

    What a plan has left is lost at its reset. So a window that resets before the morning may be
    used nearly up, and of any other a share is kept. A plan that is not known has no room. The
    time is None if waiting until the morning would not help.
    """
    usable = []
    back = None
    for plan in plans:
        if plan.agent not in agents or plan.error is not None:
            continue
        counted = 0
        resets = []
        is_lasting = False  # whether it is still short in the morning
        for window in plan.windows:
            if not window.general:
                continue
            counted += 1
            is_back = window.resets_at is not None and window.resets_at < until
            if 100 - window.used >= (usage.LOW if is_back else KEPT):
                continue
            if is_back:
                resets.append(window.resets_at)
            else:
                is_lasting = True
        if counted and not resets and not is_lasting:
            usable.append(plan.agent)
        elif resets and not is_lasting:
            back = max(resets) if back is None else min(back, max(resets))
    if not usable:
        return False, None, back
    return True, None if set(usable) == agents else usable[0], None


def load() -> dict | None:
    """Return the shift that is on, or else the last one. None if there was none."""
    try:
        return json.loads((paths.location() / "night.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        log.exception("night.json could not be read")
        return None


def _save(state: dict) -> None:
    target = paths.home() / "night.json"
    temporary = target.with_suffix(".json.new")
    temporary.write_text(json.dumps(state, indent=1), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, target)


def is_on() -> bool:
    """Say whether a shift is on."""
    state = load()
    return state is not None and state["ended_at"] is None


def line(now: float) -> str | None:
    """Return one line about the shift that is on or was just over, for the opening screen."""
    state = load()
    if state is None:
        return None
    if state["ended_at"] is None:
        until = time.strftime("%H:%M", time.localtime(state["until"]))
        return f"Night shift: on until {until}: /night"
    if now - state["ended_at"] > SHOWN_SECONDS:
        return None
    with closing(JobStore(paths.location() / "retep.db", read_only=True)) as jobs:
        return f"Night shift: over, {_count(state, jobs)} to look at: /night"


def waits_for_you(job: Job) -> bool:
    """Say whether a job has work or a question that the person has not dealt with."""
    if job.state == "needs_approval":
        return True
    has_work = job.state == "succeeded" and job.changed_files and job.branch is not None
    return bool(has_work and job.pull_request is None and not job.has_landed())


def _count(state: dict, jobs: JobStore) -> str:
    """Return how many of the to-dos have something to look at, such as "2 of 3"."""
    count = 0
    for item in state["items"]:
        if item["job"] is not None and waits_for_you(jobs.job(item["job"])):
            count += 1
    return f"{count} of {len(state['items'])}"


def _next(state: dict) -> dict | None:
    for item in state["items"]:
        if item["job"] is None and item["skipped"] is None:
            return item
    return None


def _submission(state: dict, item: dict) -> str:
    return f"night-{int(state['begun_at'] * 1000)}-{item['todo']}"
