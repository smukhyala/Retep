"""The goals in the database, what was logged for them, and their steps."""

import math
import threading
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from retep import goals, schema, todo

STATES = ("active", "done", "dropped")
BACK_DAYS = 31  # how far back an entry can be made
UNDO_SECONDS = 86_400
WITH = "with"  # in goal_changes.state, of an entry that came with the one before it


class Unreadable(Exception):
    """A goal in the database cannot be read. Its text says nothing of what is there."""

    def __init__(self, goal_id: int):
        super().__init__(f"Goal {goal_id} could not be read. To take it off the list: goals drop {goal_id}")
        self.goal_id = goal_id


class GoalStore:
    """Every query about goals. Safe to share between threads.

    A goal is {"id", "title", "kind", "target", "unit", "due", "state", "added", "created_at",
    "finished_at", "earlier_targets"}, as goals.py reads it: due is a date or None, added the day
    it was added, and earlier_targets the days a week that a habit had before: [{"until", "target"}].
    An entry is {"id", "goal_id", "day", "value", "made_at"}, and its day stays as it was given,
    wherever the Mac is later. A step is {"id", "goal_id", "title", "done_at"}.
    What cannot be read raises Unreadable.
    """

    def __init__(self, path: Path, read_only: bool = False):
        self._lock = threading.RLock()
        self._connection = schema.connect_to_read(path) if read_only else schema.connect(path)

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._connection.close()

    def together(self):
        """Make all changes of a with block at once, or none of them if one fails."""
        return self._writing()

    def goals(self, state: str | None = "active") -> list[dict]:
        """Return the goals in a state, or with None all of them. Finished ones that cannot be read are left out."""
        with self._lock:
            if state is None:
                rows = self._connection.execute("SELECT * FROM goals ORDER BY id")
            else:
                rows = self._connection.execute("SELECT * FROM goals WHERE state = ? ORDER BY id", (state,))
            found = []
            for row in rows.fetchall():
                try:
                    found.append(self._read(row))
                except Unreadable:
                    if row["state"] == "active":
                        raise
            return found

    def plain(self, goal_id: int) -> dict:
        """Return the {"id", "title", "state"} of a goal, also of one that cannot be read."""
        with self._lock:
            row = self._row(goal_id)
            return {"id": row["id"], "title": row["title"], "state": row["state"]}

    def numbers(self) -> list[int]:
        """Return the numbers of all goals, also of those that cannot be read."""
        with self._lock:
            rows = self._connection.execute("SELECT id FROM goals ORDER BY id").fetchall()
        found = []
        for row in rows:
            found.append(row["id"])
        return found

    def goal(self, goal_id: int) -> dict:
        """Return one goal, in whatever state. Raises ValueError if there is none."""
        with self._lock:
            return self._one(goal_id)

    def titled(self, title: str) -> list[dict]:
        """Return the open goals with this title, ignoring case and spaces."""
        wanted = " ".join(title.casefold().split())
        found = []
        for goal in self.goals():
            if " ".join(goal["title"].casefold().split()) == wanted:
                found.append(goal)
        return found

    def add(self, goal: dict, now: float, beside: Collection[int] = ()) -> dict | None:
        """Add a goal as goalreading.parse gave it, with its steps, and return it as stored.

        None if a goal with its title is open, so that a list can be pasted twice. The goals with
        the numbers in beside do not count, such as those of the same list.
        """
        with self._writing():
            for there in self.titled(goal["title"]):
                if there["id"] not in beside:
                    return None
            made = self._connection.execute(
                "INSERT INTO goals (title, kind, target, unit, due, state, added, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                (goal["title"], goal["kind"], goal["target"], goal["unit"], _day_text(goal["due"]),
                 date.fromtimestamp(now).isoformat(), now),
            )
            for title in goal["steps"]:
                self._insert_step(made.lastrowid, title)
            self._note(made.lastrowid, "added", now)
            return self._one(made.lastrowid)

    def edit(self, goal_id: int, goal: dict, now: float) -> dict:
        """Take new words for a goal. What was logged and the finished steps stay.

        If the words name steps, the unfinished ones become those. A goal with entries keeps its
        kind: what was logged means something else in another one.
        """
        with self._writing():
            before = self._one(goal_id)
            if before["kind"] != goal["kind"] and self.entries(goal_id):
                raise ValueError(
                    "What was logged would mean something else. To follow this another way, drop it and add"
                    f" the new one: goals drop {goal_id}, then goals add <words>"
                )
            self._connection.execute(
                "UPDATE goals SET title = ?, kind = ?, target = ?, unit = ?, due = ? WHERE id = ?",
                (goal["title"], goal["kind"], goal["target"], goal["unit"], _day_text(goal["due"]), goal_id),
            )
            if goal["steps"]:
                wanted = {}
                for title in goal["steps"]:
                    wanted[todo.key_of(title)] = title
                for step in self.steps(goal_id):
                    key = todo.key_of(step["title"])
                    if key in wanted:
                        del wanted[key]
                    elif step["done_at"] is None:
                        self._connection.execute("DELETE FROM goal_steps WHERE id = ?", (step["id"],))
                for title in wanted.values():
                    self._insert_step(goal_id, title)
            had = before["target"] if before["kind"] == "habit" and before["target"] != goal["target"] else None
            self._note(goal_id, "edited", now, target=had)
            return self._one(goal_id)

    def entries(self, goal_id: int) -> list[dict]:
        """Return what was logged for a goal, by day, and within a day as it was made."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM goal_entries WHERE goal_id = ? ORDER BY day, id", (goal_id,)
            ).fetchall()
        found = []
        for row in rows:
            found.append(_entry(row))
        return found

    def log(self, goal_id: int, day: date, value: float, now: float) -> dict | None:
        """Log a number for a day and return the entry, or None if a habit already has that day.

        For a habit, any number above 0 marks the day. Raises ValueError, with one line to show.
        """
        if not math.isfinite(value):
            raise ValueError("That is not a number.")
        check_day(day, now)
        with self._writing():
            goal = self._one(goal_id)
            if goal["state"] != "active":
                raise ValueError(f"This goal is {goal['state']}, so nothing more is logged for it.")
            if goal["kind"] == "steps":
                raise ValueError("This goal has no number to log.")
            problem = None if goal["kind"] == "habit" else goals.problem_with(goal, value)
            if problem is not None:
                raise ValueError(problem)
            if goal["kind"] == "habit":
                if value <= 0:
                    raise ValueError("A day of a habit is logged with: goals done <goal>")
                row = self._connection.execute(
                    "SELECT 1 FROM goal_entries WHERE goal_id = ? AND day = ?", (goal_id, day.isoformat())
                ).fetchone()
                if row is not None:
                    return None
                value = 1
            elif goal["kind"] == "count" and value == 0:
                raise ValueError("There is nothing to log in 0.")
            elif goal["kind"] == "count":
                total = value
                for entry in self.entries(goal_id):
                    total += entry["value"]
                if round(total, 6) < 0:
                    raise ValueError("That would take the total below 0.")
                if not math.isfinite(total):
                    raise ValueError("That number is too large.")
            made = self._connection.execute(
                "INSERT INTO goal_entries (goal_id, day, value, made_at) VALUES (?, ?, ?, ?)",
                (goal_id, day.isoformat(), value, now),
            )
            self._note(goal_id, "entry", now, item_id=made.lastrowid)
            row = self._connection.execute("SELECT * FROM goal_entries WHERE id = ?", (made.lastrowid,)).fetchone()
            return _entry(row)

    def log_run(self, goal_id: int, day: date, value: float, now: float) -> tuple[dict | None, list[int]]:
        """Do what log does. If it is a run, also mark the day of each cardio habit that lacks it.

        Returns the entry, and the numbers of those habits. undo takes back all of it at once.
        """
        with self._writing():
            entry = self.log(goal_id, day, value, now)
            marked = []
            # A number below 0 corrects an earlier one.
            if entry is None or value <= 0 or not goals.is_run(self._one(goal_id)):
                return entry, marked
            for goal in self.goals():
                if goal["id"] != goal_id and goals.is_cardio(goal) and self.log(goal["id"], day, 1, now) is not None:
                    # The mark that this came with the change before it.
                    self._connection.execute("UPDATE goal_changes SET state = ? WHERE id = last_insert_rowid()", (WITH,))
                    marked.append(goal["id"])
            return entry, marked

    def undo(self, now: float) -> dict | None:
        """Take back what was done last in the last day, to any goal.

        That is an entry, a finished step, or a goal made done or dropped, or opened again. If the
        last change was another one, nothing is changed: never is an older one taken back instead.
        Returns {"goal", "what", "undone"}. what is "entry", with "day" and "value", "step", with
        "step", or "done", "dropped" or "active", which is the state it had until now. Not undone
        are "added", "edited" and "step added". None if there is nothing to take back. "also" has the
        numbers of the cardio habits whose day came with a run, and went with it.
        """
        with self._writing():
            change = self._last_change()
            if change is None or change["at"] < now - UNDO_SECONDS:
                return None
            also = []
            while change["what"] == "entry" and change["state"] == WITH:
                self._connection.execute("DELETE FROM goal_entries WHERE id = ?", (change["item_id"],))
                self._connection.execute("DELETE FROM goal_changes WHERE id = ?", (change["id"],))
                also.append(change["goal_id"])
                change = self._last_change()
            goal_id = change["goal_id"]
            found = {"what": change["what"], "undone": True, "also": also}
            if change["what"] == "moved":
                found["what"] = self._one(goal_id)["state"]
                self._connection.execute(
                    "UPDATE goals SET state = ?, finished_at = ? WHERE id = ?", (change["state"], change["finished_at"], goal_id)
                )
            elif change["what"] == "step":
                found["step"] = self._step(change["item_id"])["title"]
                self._connection.execute("UPDATE goal_steps SET done_at = NULL WHERE id = ?", (change["item_id"],))
            elif change["what"] == "entry":
                row = self._connection.execute("SELECT * FROM goal_entries WHERE id = ?", (change["item_id"],)).fetchone()
                entry = _entry(row)
                found.update(day=entry["day"], value=entry["value"])
                self._connection.execute("DELETE FROM goal_entries WHERE id = ?", (change["item_id"],))
            else:
                return {**found, "undone": False, "goal": self._one(goal_id)}
            self._connection.execute("DELETE FROM goal_changes WHERE id = ?", (change["id"],))
            return {**found, "goal": self._one(goal_id)}

    def _last_change(self):
        return self._connection.execute("SELECT * FROM goal_changes ORDER BY id DESC LIMIT 1").fetchone()

    def steps(self, goal_id: int) -> list[dict]:
        """Return a goal's steps in the order they were added."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM goal_steps WHERE goal_id = ? ORDER BY id", (goal_id,)
            ).fetchall()
        found = []
        for row in rows:
            found.append(dict(row))
        return found

    def add_step(self, goal_id: int, title: str, now: float) -> dict:
        """Add a step to a goal with steps, and return it."""
        title = todo.tidy_title(title)
        if not title:
            raise ValueError("A step needs a name.")
        with self._writing():
            if self._one(goal_id)["kind"] != "steps":
                raise ValueError("This goal takes no steps. It is counted by what you log.")
            step_id = self._insert_step(goal_id, title)
            self._note(goal_id, "step added", now, item_id=step_id)
            return self._step(step_id)

    def finish_step(self, step_id: int, now: float, day: date | None = None) -> dict | None:
        """Finish a step, today or on an earlier day, and return it, or None if it was finished before."""
        done_at = _time_on(day, now)
        with self._writing():
            step = self._step(step_id)
            if step["done_at"] is not None:
                return None
            self._connection.execute("UPDATE goal_steps SET done_at = ? WHERE id = ?", (done_at, step_id))
            self._note(step["goal_id"], "step", now, item_id=step_id)
            return self._step(step_id)

    def move(self, goal_id: int, state: str, now: float, day: date | None = None) -> dict:
        """Make a goal "active", "done" or "dropped", today or on an earlier day, and return it. Its history stays."""
        if state not in STATES:
            raise ValueError(f"{state} is not a state.")
        finished_at = None if state == "active" else _time_on(day, now)
        with self._writing():
            # A goal that cannot be read can still be dropped, so nothing more of it is looked at.
            row = self._row(goal_id)
            if state == "active" and row["state"] != "active" and self.titled(row["title"]):
                raise ValueError("A goal with that name is open already. See it: goals")
            if state != row["state"]:
                self._connection.execute(
                    "UPDATE goals SET state = ?, finished_at = ? WHERE id = ?", (state, finished_at, goal_id)
                )
                self._note(goal_id, "moved", now, state=row["state"], finished_at=row["finished_at"])
        return self.goal(goal_id)

    def _insert_step(self, goal_id: int, title: str) -> int:
        return self._connection.execute(
            "INSERT INTO goal_steps (goal_id, title) VALUES (?, ?)", (goal_id, title)
        ).lastrowid

    def _step(self, step_id: int) -> dict:
        row = self._connection.execute("SELECT * FROM goal_steps WHERE id = ?", (step_id,)).fetchone()
        if row is None:
            raise ValueError(f"There is no step {step_id}.")
        return dict(row)

    def _note(
        self, goal_id: int, what: str, now: float, item_id: int | None = None, state: str | None = None,
        finished_at: float | None = None, target: float | None = None,
    ) -> None:
        """Remember a change, for undo and for the weeks before an edit."""
        self._connection.execute(
            "INSERT INTO goal_changes (goal_id, what, at, item_id, state, finished_at, target) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (goal_id, what, now, item_id, state, finished_at, target),
        )

    def _row(self, goal_id: int):
        row = self._connection.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
        if row is None:
            raise ValueError(f"There is no goal {goal_id}.")
        return row

    def _one(self, goal_id: int) -> dict:
        return self._read(self._row(goal_id))

    def _read(self, row) -> dict:
        goal = dict(row)
        del goal["moved_from"]  # Nothing uses this column: see goal_changes.
        try:
            goal["due"] = None if goal["due"] is None else date.fromisoformat(goal["due"])
            goal["added"] = date.fromisoformat(goal["added"])
        except (ValueError, TypeError):
            raise Unreadable(goal["id"]) from None
        goal["earlier_targets"] = []
        for change in self._connection.execute(
            "SELECT at, target FROM goal_changes WHERE goal_id = ? AND target IS NOT NULL ORDER BY id", (goal["id"],)
        ).fetchall():
            goal["earlier_targets"].append({"until": date.fromtimestamp(change["at"]), "target": change["target"]})
        return goal

    @contextmanager
    def _writing(self) -> Iterator[None]:
        with self._lock:
            if self._connection.in_transaction:
                yield  # Within together, which ends it.
                return
            self._connection.execute("BEGIN IMMEDIATE")
            with self._connection:
                yield


def check_day(day: date, now: float) -> None:
    """Raise ValueError unless something can be logged for this day."""
    today = date.fromtimestamp(now)
    if day > today:
        raise ValueError("That day has not come yet.")
    if day < today - timedelta(days=BACK_DAYS):
        raise ValueError(f"Only today and the last {BACK_DAYS} days can be logged.")


def _time_on(day: date | None, now: float) -> float:
    """Return now, or noon of an earlier day."""
    if day is None or day == date.fromtimestamp(now):
        return now
    check_day(day, now)
    return datetime(day.year, day.month, day.day, 12).timestamp()


def _entry(row) -> dict:
    entry = dict(row)
    try:
        entry["day"] = date.fromisoformat(entry["day"])
    except (ValueError, TypeError):
        raise Unreadable(entry["goal_id"]) from None
    return entry


def _day_text(day: date | None) -> str | None:
    return None if day is None else day.isoformat()
