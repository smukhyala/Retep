"""Projects and collected facts in the SQLite database: every query about them."""

import json
import secrets
import sqlite3
import stat
import threading
import time
from pathlib import Path

from retep import schema
from retep.discovery import is_same
from retep.jobstore import drop_permission, move_jobs
from retep.models import Checkout, CollectorError, Fact, FoundProject, Project
from retep.paths import is_inside, true_path

# Values of projects.missing. A hidden project was not found, but its folder is still there.
PRESENT = 0
MISSING = 1
HIDDEN = 2


class Store:
    """All stored state, behind one connection and one lock. Safe to share between threads."""

    def __init__(self, path: Path, read_only: bool = False):
        self._lock = threading.RLock()
        self._connection = schema.connect_to_read(path) if read_only else schema.connect(path)

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._connection.close()

    def sync_projects(
        self, found: list[FoundProject], unreadable: list[Path] | None = None
    ) -> list[Project]:
        """Record what discovery found and return those projects.

        Known projects keep their ID. One that may be another project now loses the
        permission to run agents: see _is_unchanged. Projects not found stay in
        projects() and are left out of the returned list. They are marked missing when their
        folder is gone or now belongs to another project, and hidden otherwise. Those under a
        folder in unreadable are left as they were.
        """
        with self._lock, self._connection:
            found_keys = set()
            for item in found:
                found_keys.add(item.local_key)
            found_ids = set()
            unmatched = []
            for item in found:
                project_id = self._claim_id_by_key(item, found_keys)
                if project_id is None:
                    unmatched.append(item)
                    continue
                self._update_project(project_id, item)
                found_ids.add(project_id)
            # Only now, so that a path cannot give away an ID that a key still matches.
            for item in unmatched:
                # Again, so that an item with the key of one just added cannot fail the sync.
                project_id = self._claim_id_by_key(item, found_keys)
                if project_id is None:
                    project_id = self._matching_id_by_path(item, found_keys)
                if project_id is None:
                    project_id = secrets.token_hex(6)
                    self._connection.execute(
                        "INSERT INTO projects VALUES (?, ?, '', ?, ?, ?, 0, NULL)",
                        (project_id, item.local_key, item.kind, str(item.path), item.remote_hint),
                    )
                self._update_project(project_id, item)
                found_ids.add(project_id)
            occupied = set()
            for item in found:
                for checkout in item.checkouts:
                    occupied.add(true_path(checkout.path))
            self._mark_not_found(found_ids, unreadable or [], occupied)
            self._assign_names()
            self._drop_orphans()
            present = []
            for project in self.projects():
                if project.id in found_ids:
                    present.append(project)
            return present

    def projects(self) -> list[Project]:
        """Return every known project, including missing and hidden ones, by name."""
        with self._lock:
            checkouts = {}
            for row in self._connection.execute("SELECT * FROM checkouts ORDER BY rowid"):
                checkout = Checkout(
                    Path(row["path"]), bool(row["is_main"]), row["last_active"], row["last_work"]
                )
                checkouts.setdefault(row["project_id"], []).append(checkout)
            result = []
            for row in self._connection.execute("SELECT * FROM projects ORDER BY name, id"):
                project = Project(
                    id=row["id"],
                    name=row["name"],
                    kind=row["kind"],
                    path=Path(row["path"]),
                    remote_hint=row["remote_hint"],
                    checkouts=checkouts.get(row["id"], []),
                    missing=row["missing"] == MISSING,
                    hidden=row["missing"] == HIDDEN,
                )
                result.append(project)
            return result

    def marks(self) -> dict[str, bool]:
        """Return, by project ID, which projects the person marked as active or not."""
        with self._lock:
            result = {}
            for row in self._connection.execute("SELECT project_id, active FROM marks"):
                result[row["project_id"]] = bool(row["active"])
            return result

    def mark(self, name: str, active: bool | None) -> str:
        """Mark a project as active or not, or with None let its activity decide.

        Letter case in the name does not matter. Returns the project's own name, or raises
        ValueError, with a message fit to show, if there is no such project.
        """
        with self._lock, self._connection:
            found = []
            for project in self.projects():
                if project.hidden or project.missing:
                    continue
                if project.name == name:
                    found = [project]
                    break
                if project.name.casefold() == name.casefold():
                    found.append(project)
            if len(found) != 1:
                raise ValueError(f"There is no project named {name}. See: retep status projects")
            project = found[0]
            if active is None:
                self._connection.execute("DELETE FROM marks WHERE project_id = ?", (project.id,))
            else:
                self._connection.execute(
                    "INSERT OR REPLACE INTO marks VALUES (?, ?)", (project.id, int(active))
                )
            return project.name

    def relink(self, name: str, new_path: Path) -> Project:
        """Give a missing project the place of the one now found at new_path.

        The missing project keeps its ID and gets the jobs of the newer duplicate, which is
        removed. Agents need permission again. Raises
        ValueError, with a message fit to show, when that is not possible.
        """
        with self._lock, self._connection:
            original = None
            duplicate = None
            for project in self.projects():
                if project.name == name:
                    original = project
                if project.missing or project.hidden:
                    continue
                if true_path(project.path) == true_path(new_path):
                    duplicate = project
            if original is None:
                raise ValueError(f"There is no project named {name}.")
            if not original.missing:
                raise ValueError(f"{name} is still at {original.path}, so it cannot be relinked.")
            if duplicate is None:
                raise ValueError(f"No project has been found at {new_path} yet.")
            row = self._connection.execute(
                "SELECT local_key FROM projects WHERE id = ?", (duplicate.id,)
            ).fetchone()
            self._remove_duplicate(duplicate.id, original.id)
            self._drop_orphans()
            moved = FoundProject(
                local_key=row["local_key"],
                kind=duplicate.kind,
                path=duplicate.path,
                remote_hint=duplicate.remote_hint,
                checkouts=duplicate.checkouts,
            )
            self._update_project(original.id, moved)
            self._assign_names()
            for project in self.projects():
                if project.id == original.id:
                    return project
            raise RuntimeError("the relinked project disappeared")

    def replace_facts(
        self, collector: str, project_id: str | None, facts: list[Fact], error: str | None
    ) -> None:
        """Store the outcome of one collector run.

        project_id is the project the collector ran for, or None for a machine collector,
        whose facts may still name projects. On success the facts replace that run's
        previous ones and its error is cleared. With an error, old facts are kept.
        Nothing is stored for a project that was removed while the collector ran.
        """
        with self._lock, self._connection:
            known = {None}
            for row in self._connection.execute("SELECT id FROM projects"):
                known.add(row["id"])
            if project_id not in known:
                return
            self._connection.execute(
                "DELETE FROM errors WHERE collector = ? AND project_id IS ?",
                (collector, project_id),
            )
            if error is not None:
                self._connection.execute(
                    "INSERT INTO errors VALUES (?, ?, ?, ?)",
                    (collector, project_id, error, time.time()),
                )
                return
            self._connection.execute(
                "DELETE FROM facts WHERE collector = ? AND scope IS ?", (collector, project_id)
            )
            for fact in facts:
                if fact.project_id not in known:
                    continue
                self._connection.execute(
                    "INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        fact.id,
                        project_id,
                        fact.project_id,
                        collector,
                        fact.kind,
                        json.dumps(fact.value),
                        fact.source,
                        fact.observed_at,
                    ),
                )

    def facts(self) -> list[Fact]:
        """Return every fact. Facts from one collector run keep their order."""
        with self._lock:
            result = []
            for row in self._connection.execute("SELECT * FROM facts ORDER BY rowid"):
                fact = Fact(
                    id=row["id"],
                    project_id=row["project_id"],
                    collector=row["collector"],
                    kind=row["kind"],
                    value=json.loads(row["value"]),
                    source=row["source"],
                    observed_at=row["observed_at"],
                )
                result.append(fact)
            return result

    def errors(self) -> list[CollectorError]:
        """Return the current error of each failing collector, oldest first."""
        with self._lock:
            result = []
            for row in self._connection.execute("SELECT * FROM errors ORDER BY at, rowid"):
                error = CollectorError(
                    collector=row["collector"],
                    project_id=row["project_id"],
                    message=row["message"],
                    at=row["at"],
                )
                result.append(error)
            return result

    def set_refreshed(self, at: float) -> None:
        """Record when the last full refresh finished."""
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO meta VALUES ('refreshed_at', ?)", (at,)
            )

    def refreshed_at(self) -> float | None:
        """Return when the last full refresh finished, or None before the first."""
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM meta WHERE key = 'refreshed_at'"
            ).fetchone()
            if row is None:
                return None
            return row["value"]

    def _claim_id_by_key(self, item: FoundProject, found_keys: set[str]) -> str | None:
        """Return the ID stored for a found project's key, or None.

        A rename by letter case alone changes the key's spelling, and earlier versions then
        stored the project again. The oldest ID is kept and such duplicates are deleted.
        """
        matches = []
        for row in self._rows():
            key = row["local_key"]
            if key == item.local_key:
                matches.append(row["id"])
            elif key not in found_keys and _is_place(Path(key), Path(item.local_key)):
                matches.append(row["id"])
        for project_id in matches[1:]:
            self._remove_duplicate(project_id, matches[0])
        if matches:
            return matches[0]
        return None

    def _remove_duplicate(self, project_id: str, kept_id: str) -> None:
        """Delete a second record of a project. Its jobs go to the one that is kept."""
        move_jobs(self._connection, project_id, kept_id)
        self._connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    def _matching_id_by_path(self, item: FoundProject, found_keys: set[str]) -> str | None:
        """Return the ID of a project that was not found by key and was at this path, or None.

        The key changes when a folder gains its repository, or the git data moves. Another
        repository at this path is another project, unless both have the same remote.
        """
        matches = []
        for row in self._rows():
            if row["local_key"] in found_keys or not _is_place(Path(row["path"]), item.path):
                continue
            has_same_remote = item.remote_hint and row["remote_hint"] == item.remote_hint
            if row["kind"] == "folder" or has_same_remote:
                matches.append(row)
        for row in matches:
            if row["missing"] == PRESENT:
                return row["id"]
        if matches:
            return matches[0]["id"]
        return None

    def _rows(self) -> list[sqlite3.Row]:
        """Return the identity of every stored project, oldest first."""
        return self._connection.execute(
            "SELECT id, local_key, kind, path, remote_hint, missing FROM projects ORDER BY rowid"
        ).fetchall()

    def _mark_not_found(
        self, found_ids: set[str], unreadable: list[Path], occupied: set[Path]
    ) -> None:
        """Set the state of projects not found. occupied holds the checkouts that were.

        A project whose folder now belongs to another is missing, so it can be relinked.
        """
        for row in self._rows():
            path = Path(row["path"])
            unknown = False
            for folder in unreadable:
                if is_inside(path, folder):
                    unknown = True
            if row["id"] in found_ids or unknown:
                continue
            state = HIDDEN
            if _is_gone(path) or true_path(path) in occupied:
                state = MISSING
            self._connection.execute(
                "UPDATE projects SET missing = ? WHERE id = ?", (state, row["id"])
            )

    def _update_project(self, project_id: str, item: FoundProject) -> None:
        row = self._connection.execute(
            "SELECT local_key, kind, remote_hint, identity FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        identity = _identity(Path(item.local_key))
        if not _is_unchanged(row, item, identity):
            drop_permission(self._connection, project_id)
        self._connection.execute(
            "UPDATE projects SET local_key = ?, kind = ?, path = ?, remote_hint = ?, missing = 0,"
            " identity = ? WHERE id = ?",
            (item.local_key, item.kind, str(item.path), item.remote_hint, identity, project_id),
        )
        self._connection.execute("DELETE FROM checkouts WHERE project_id = ?", (project_id,))
        for checkout in item.checkouts:
            self._connection.execute(
                "INSERT INTO checkouts VALUES (?, ?, ?, ?, ?)",
                (
                    project_id,
                    str(checkout.path),
                    int(checkout.is_main),
                    checkout.last_active,
                    checkout.last_work,
                ),
            )

    def _assign_names(self) -> None:
        """Name each project by its folder, adding parent folders until names differ.

        Those that are there choose first, so a deleted or skipped one lengthens no name.
        """
        taken = set()
        for state in (PRESENT, MISSING, HIDDEN):
            waiting = {}
            rows = self._connection.execute(
                "SELECT id, path FROM projects WHERE missing = ?", (state,)
            )
            for row in rows:
                waiting[row["id"]] = Path(row["path"])
            self._name(waiting, taken)

    def _name(self, waiting: dict[str, Path], taken: set[str]) -> None:
        """Give each waiting project a name that is not taken, and add it to those that are."""
        depth = 1
        while waiting:
            groups = {}
            for project_id, path in waiting.items():
                name = "/".join(path.parts[-depth:])
                groups.setdefault(name, []).append(project_id)
            named = []
            for name, project_ids in groups.items():
                for project_id in project_ids:
                    path = waiting[project_id]
                    unique_name = name
                    if len(project_ids) > 1 or name in taken:
                        if depth < len(path.parts):
                            continue
                        unique_name = f"{path} ({project_id})"
                    self._connection.execute(
                        "UPDATE projects SET name = ? WHERE id = ?", (unique_name, project_id)
                    )
                    named.append(unique_name)
                    del waiting[project_id]
            taken.update(named)
            depth += 1

    def _drop_orphans(self) -> None:
        """Remove rows of deleted projects, and errors of projects that were not found."""
        self._connection.execute(
            "DELETE FROM checkouts WHERE project_id NOT IN (SELECT id FROM projects)"
        )
        self._connection.execute(
            "DELETE FROM marks WHERE project_id NOT IN (SELECT id FROM projects)"
        )
        self._connection.execute(
            "DELETE FROM facts WHERE project_id NOT IN (SELECT id FROM projects)"
            " OR scope NOT IN (SELECT id FROM projects)"
        )
        self._connection.execute(
            "DELETE FROM errors WHERE project_id NOT IN (SELECT id FROM projects WHERE missing = 0)"
        )


def _is_unchanged(row: sqlite3.Row, item: FoundProject, identity: str | None) -> bool:
    """Say whether a found project is surely the stored one, not another put in its place."""
    if row["kind"] != item.kind or row["remote_hint"] != item.remote_hint:
        return False
    if row["identity"] != identity:
        return False
    return _is_place(Path(row["local_key"]), Path(item.local_key))


def _identity(folder: Path) -> str | None:
    """Return what tells a folder from a later one at its path, or None if it is not there.

    The device number is left out, because macOS may give a disk another one at each start.
    """
    try:
        status = folder.stat()
    except OSError:
        return None
    return f"{status.st_ino}:{status.st_birthtime}"


def _is_place(known: Path, found: Path) -> bool:
    """Say whether two paths are one place, spelled the same but for letter case.

    is_same alone would follow a link left where a deleted project was.
    """
    if known == found:
        return True
    return str(known).casefold() == str(found).casefold() and is_same(known, found)


def _is_gone(folder: Path) -> bool:
    """Say whether a folder is no longer there. One that may not be looked at is not gone."""
    try:
        return not stat.S_ISDIR(folder.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
