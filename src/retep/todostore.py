"""The to-do list in the database, and which mails and notes were looked through for it."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from retep import schema, todo

STATES = ("open", "done", "deleted")
KEPT = "todo kept:"  # and the number, in the table meta
CHANGEABLE = ("title", "category", "due", "is_new", "project", "job_id", "found_due")


class TodoStore:
    """Every query about to-dos. Safe to share between threads.

    A to-do is {"id", "title", "category", "due", "found_due", "state", "source", "source_key", "about",
    "is_new", "project", "can_research", "job_id", "created_at", "finished_at", "moved_by"}. source is
    "you", "paste", "mail", "granola" or "canvas", and about says which one, for the person.
    found_due is the day the source gave last. If due differs, the person chose it. moved_by is
    "you" or "canvas", whoever changed its state last, or None.
    """

    def __init__(self, path: Path, read_only: bool = False):
        self._lock = threading.RLock()
        self._connection = schema.connect_to_read(path) if read_only else schema.connect(path)

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._connection.close()

    def items(self, state: str | None = "open") -> list[dict]:
        """Return the to-dos in a state, or with None all but the deleted ones."""
        with self._lock:
            if state is None:
                rows = self._connection.execute("SELECT * FROM todos WHERE state != 'deleted' ORDER BY id")
            else:
                rows = self._connection.execute("SELECT * FROM todos WHERE state = ? ORDER BY id", (state,))
            found = []
            for row in rows.fetchall():
                found.append(dict(row))
            return found

    def used_lists(self) -> list[str]:
        """Return each list that a to-do is in, by first use, also of finished and deleted ones."""
        with self._lock:
            rows = self._connection.execute("SELECT category FROM todos GROUP BY category ORDER BY MIN(id)")
            names = []
            for row in rows.fetchall():
                names.append(row["category"])
            return names

    def gone_titles(self, since: float) -> list[str]:
        """Return the titles of what was finished or deleted since a time."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT title FROM todos WHERE state != 'open' AND finished_at > ? ORDER BY id", (since,)
            )
            titles = []
            for row in rows.fetchall():
                titles.append(row["title"])
            return titles

    def off_list(self) -> list[str]:
        """Return the addresses of the Canvas work that is done or deleted here."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT source_key FROM todos WHERE source = 'canvas' AND state != 'open'"
            ).fetchall()
        found = []
        for row in rows:
            found.append(row["source_key"])
        return found

    def add(
        self, title: str, category: str, now: float, due: float | None = None, source: str = "you",
        source_key: str | None = None, about: str = "", project: str | None = None,
        can_research: bool = False,
    ) -> dict | None:
        """Add one, or return None if it is known.

        What the person typed is known only while it is open. What was found elsewhere is also
        known when it was done or deleted, so it does not come back.
        """
        with self._writing():
            for row in self._connection.execute("SELECT * FROM todos").fetchall():
                same = todo.key_of(row["title"]) == todo.key_of(title)
                if source_key is not None and source == "canvas":
                    same = row["source_key"] == source_key
                if same and (row["state"] == "open" or source not in ("you", "paste")):
                    return None
            made = self._connection.execute(
                "INSERT INTO todos (title, category, due, found_due, state, source, source_key, about, is_new,"
                " project, can_research, created_at) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)",
                (title, category, due, due, source, source_key, about, int(source not in ("you", "paste")),
                 project, int(can_research), now),
            )
            return self._one(made.lastrowid)

    def change(self, todo_id: int, decided_at: float | None = None, **values) -> dict:
        """Change fields of a to-do and return it.

        decided_at is when the person chose this, which is saved with it. What Retep does by
        itself has none.
        """
        with self._writing():
            for name, value in values.items():
                if name not in CHANGEABLE:
                    raise ValueError(f"{name} cannot be changed.")
                self._connection.execute(f"UPDATE todos SET {name} = ? WHERE id = ?", (value, todo_id))
            if decided_at is not None:
                self._note_decided(todo_id, decided_at)
            return self._one(todo_id)

    def move(self, todo_id: int, state: str, now: float, by: str = "you") -> dict:
        """Finish, delete or reopen a to-do and return it. by is who does it: "you" or "canvas"."""
        if state not in STATES:
            raise ValueError(f"{state} is not a state.")
        with self._writing():
            self._connection.execute(
                "UPDATE todos SET state = ?, finished_at = ?, moved_by = ?, is_new = 0 WHERE id = ?",
                (state, None if state == "open" else now, by, todo_id),
            )
            return self._one(todo_id)

    def decide(self, todo_id: int, now: float, state: str = "open", due: float | None = None) -> dict:
        """Save what the person decided about a to-do, all of it or nothing, and return it.

        With due, that is its new day. It is not asked about again for a while.
        """
        with self._writing():
            self._decide(todo_id, now, state, due)
            return self._one(todo_id)

    def decide_canvas(
        self, title: str, url: str, course: str, now: float, state: str = "open", due: float | None = None
    ) -> dict:
        """The same for Canvas work, which is put on the list first if it is not there."""
        with self._writing():
            row = self._connection.execute(
                "SELECT id FROM todos WHERE source = 'canvas' AND source_key = ? ORDER BY id DESC", (url,)
            ).fetchone()
            if row is not None:
                todo_id = row["id"]
            else:
                todo_id = self._connection.execute(
                    "INSERT INTO todos (title, category, state, source, source_key, about, is_new, can_research, created_at)"
                    " VALUES (?, 'School', 'open', 'canvas', ?, ?, 0, 0, ?)",
                    (title, url, course, now),
                ).lastrowid
            self._decide(todo_id, now, state, due)
            return self._one(todo_id)

    def _decide(self, todo_id: int, now: float, state: str, due: float | None) -> None:
        if state not in STATES:
            raise ValueError(f"{state} is not a state.")
        # By the person, so Canvas does not undo it.
        self._connection.execute(
            "UPDATE todos SET state = ?, finished_at = ?, moved_by = 'you', is_new = 0 WHERE id = ?",
            (state, None if state == "open" else now, todo_id),
        )
        if due is not None:
            self._connection.execute("UPDATE todos SET due = ? WHERE id = ?", (due, todo_id))
        self._note_decided(todo_id, now)

    def _note_decided(self, todo_id: int, now: float) -> None:
        self._connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"{KEPT}{todo_id}", now))

    def kept(self) -> dict[int, float]:
        """Return when the person last decided about each to-do, or chose its day, by its number."""
        with self._lock:
            rows = self._connection.execute("SELECT key, value FROM meta WHERE key LIKE ?", (KEPT + "%",)).fetchall()
        found = {}
        for row in rows:
            found[int(row["key"].removeprefix(KEPT))] = row["value"]
        return found

    def seen(self) -> None:
        """Take the mark "new" off every to-do, once all were shown. This decides nothing about them."""
        with self._writing():
            self._connection.execute("UPDATE todos SET is_new = 0")

    def looked_through(self, key: str) -> bool:
        """Say whether a mail or note was looked through before."""
        with self._lock:
            row = self._connection.execute("SELECT 1 FROM harvested WHERE source_key = ?", (key,)).fetchone()
            return row is not None

    def note_looked_through(self, keys: list[str], now: float) -> None:
        """Remember that these mails or notes need no second look."""
        with self._writing():
            for key in keys:
                self._connection.execute("INSERT OR IGNORE INTO harvested VALUES (?, ?)", (key, now))

    def _one(self, todo_id: int) -> dict:
        row = self._connection.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
        if row is None:
            raise ValueError(f"There is no item {todo_id}.")
        return dict(row)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            with self._connection:
                yield
