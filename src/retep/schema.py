"""The database's versions, and how one becomes the next."""

import errno
import fcntl
import os
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path

# Seconds to wait for a database that another connection has locked.
LOCK_WAIT = 5.0
PART = 1024 * 1024  # bytes compared at once

# MIGRATIONS[n] turns version n into version n + 1. Never change an entry that has been
# released: databases that have passed it will not run it again.
MIGRATIONS = [
    [
        """
        CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            local_key TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            path TEXT NOT NULL,
            remote_hint TEXT,
            missing INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE checkouts (
            project_id TEXT NOT NULL,
            path TEXT NOT NULL,
            is_main INTEGER NOT NULL,
            last_active REAL NOT NULL,
            last_work REAL
        )
        """,
        "CREATE INDEX checkouts_by_project ON checkouts (project_id)",
        # scope is the project_id given to replace_facts. It differs from project_id for
        # machine collectors, whose facts may name a project.
        """
        CREATE TABLE facts (
            id TEXT PRIMARY KEY,
            scope TEXT,
            project_id TEXT,
            collector TEXT NOT NULL,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT NOT NULL,
            observed_at REAL NOT NULL
        )
        """,
        "CREATE INDEX facts_by_scope ON facts (collector, scope)",
        """
        CREATE TABLE errors (
            collector TEXT NOT NULL,
            project_id TEXT,
            message TEXT NOT NULL,
            at REAL NOT NULL
        )
        """,
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value REAL NOT NULL)",
    ],
    [
        # Apart from the submission columns, these are the fields of models.Job.
        # report and changed_files are JSON.
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            project_name TEXT NOT NULL,
            prompt TEXT NOT NULL,
            agent TEXT NOT NULL,
            profile TEXT NOT NULL,
            origin TEXT NOT NULL,
            machine TEXT NOT NULL,
            state TEXT NOT NULL,
            created_at REAL NOT NULL,
            finished_at REAL,
            base_ref TEXT,
            base_commit TEXT,
            branch TEXT,
            worktree TEXT,
            report TEXT,
            error TEXT,
            note TEXT,
            common_dir TEXT,
            git_dir TEXT,
            from_ref TEXT,
            uncommitted INTEGER NOT NULL DEFAULT 0,
            changed_files TEXT NOT NULL DEFAULT '[]',
            next_message TEXT,
            next_agent TEXT,
            next_profile TEXT,
            submission_id TEXT UNIQUE,
            submission_hash TEXT NOT NULL
        )
        """,
        "CREATE INDEX jobs_by_state ON jobs (state)",
        "CREATE INDEX jobs_by_project ON jobs (project_id)",
        """
        CREATE TABLE attempts (
            job_id TEXT NOT NULL,
            number INTEGER NOT NULL,
            agent TEXT NOT NULL,
            profile TEXT NOT NULL,
            prompt TEXT NOT NULL,
            session_id TEXT,
            state TEXT NOT NULL,
            started_at REAL NOT NULL,
            finished_at REAL,
            PRIMARY KEY (job_id, number)
        )
        """,
        # A row means that agents may run in the project.
        "CREATE TABLE permissions (project_id TEXT PRIMARY KEY, setup_command TEXT)",
        # Tells a folder from a later one at the same path. See store._identity.
        "ALTER TABLE projects ADD COLUMN identity TEXT",
    ],
    [
        # Submissions that must never make a job. state is 'cancelled' or 'refused', and
        # reason says why it was refused. Rows are kept forever.
        """
        CREATE TABLE inbox (
            submission_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            reason TEXT,
            at REAL NOT NULL
        )
        """,
        # The digest of what was last written to each file that Retep publishes.
        "CREATE TABLE published (name TEXT PRIMARY KEY, digest TEXT NOT NULL)",
    ],
    [
        # What the person said of a project: 1 for active, 0 for not. Without a row, its last
        # activity decides.
        "CREATE TABLE marks (project_id TEXT PRIMARY KEY, active INTEGER NOT NULL)",
    ],
    [
        # The address of the pull request that the person had made of the job's work.
        "ALTER TABLE jobs ADD COLUMN pull_request TEXT",
        # What the person asked Retep to remember. Without a project, it is for all of them.
        """
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT,
            text TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """,
    ],
    [
        # The to-do list. Deleted rows stay, so what was found in a mail does not come back.
        """
        CREATE TABLE todos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            due REAL,
            state TEXT NOT NULL,
            source TEXT NOT NULL,
            source_key TEXT,
            about TEXT NOT NULL,
            is_new INTEGER NOT NULL,
            project TEXT,
            can_research INTEGER NOT NULL,
            job_id TEXT,
            created_at REAL NOT NULL,
            finished_at REAL
        )
        """,
        # Mails and notes that were looked through for to-dos. Only their IDs are kept.
        "CREATE TABLE harvested (source_key TEXT PRIMARY KEY, at REAL NOT NULL)",
    ],
    [
        # The day that the source of a to-do gave last. If due differs, the person chose it.
        "ALTER TABLE todos ADD COLUMN found_due REAL",
        "UPDATE todos SET found_due = due",
        # Who finished, deleted or reopened it last: "you" or "canvas".
        "ALTER TABLE todos ADD COLUMN moved_by TEXT",
    ],
    [
        # When the job's work was seen on a branch of the person's own, or its pull request merged.
        "ALTER TABLE jobs ADD COLUMN landed_at REAL",
    ],
    [
        # The model that the person asked for, for the job's agent.
        "ALTER TABLE jobs ADD COLUMN model TEXT",
    ],
    [
        # The commit that the person agreed to run setup on, though it is not their own.
        "ALTER TABLE jobs ADD COLUMN setup_commit TEXT",
    ],
    [
        # What the agent used in the attempt. Without a value, nobody could tell.
        "ALTER TABLE attempts ADD COLUMN new_tokens INTEGER",
        "ALTER TABLE attempts ADD COLUMN cached_tokens INTEGER",
    ],
    [
        # A job that a team does, and in each of its agents' own jobs, which job that is.
        # plan and merged are JSON.
        "ALTER TABLE jobs ADD COLUMN is_team INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE jobs ADD COLUMN parent_id TEXT",
        "ALTER TABLE jobs ADD COLUMN role TEXT",
        "ALTER TABLE jobs ADD COLUMN piece INTEGER",
        "ALTER TABLE jobs ADD COLUMN plan TEXT",
        "ALTER TABLE jobs ADD COLUMN plan_number INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE jobs ADD COLUMN token_limit INTEGER",
        "ALTER TABLE jobs ADD COLUMN merged TEXT NOT NULL DEFAULT '[]'",
        "CREATE INDEX jobs_by_parent ON jobs (parent_id)",
        # Which round of fixes an attempt belongs to, and why it was started.
        "ALTER TABLE attempts ADD COLUMN round INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE attempts ADD COLUMN reason TEXT",
    ],
    [
        # Who wrote the job's error: 'retep' or an agent. Without a value, nobody recorded it.
        "ALTER TABLE jobs ADD COLUMN error_by TEXT",
    ],
    [
        # Goals, what was logged for them, and their steps. A day is YYYY-MM-DD on the person's
        # clock, so that it stays that day wherever the Mac is later.
        """
        CREATE TABLE goals (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            kind TEXT NOT NULL,
            target REAL,
            unit TEXT NOT NULL,
            due TEXT,
            state TEXT NOT NULL,
            added TEXT NOT NULL,
            created_at REAL NOT NULL,
            finished_at REAL,
            -- The state it had before it was finished or dropped, so that this can be taken back.
            moved_from TEXT
        )
        """,
        """
        CREATE TABLE goal_entries (
            id INTEGER PRIMARY KEY,
            goal_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            value REAL NOT NULL,
            made_at REAL NOT NULL
        )
        """,
        "CREATE INDEX goal_entries_by_goal ON goal_entries (goal_id, day)",
        """
        CREATE TABLE goal_steps (
            id INTEGER PRIMARY KEY,
            goal_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            done_at REAL
        )
        """,
        "CREATE INDEX goal_steps_by_goal ON goal_steps (goal_id)",
    ],
    [
        # Every change to a goal in turn, so that the last one can be taken back. what is "added",
        # "edited", "step added", "entry", "step" or "moved". item_id is the entry or the step,
        # state and finished_at are those before a move, and target is the number of days a week
        # that a habit had before an edit changed it. With this, goals.moved_from is not used.
        """
        CREATE TABLE goal_changes (
            id INTEGER PRIMARY KEY,
            goal_id INTEGER NOT NULL,
            what TEXT NOT NULL,
            at REAL NOT NULL,
            item_id INTEGER,
            state TEXT,
            finished_at REAL,
            target REAL
        )
        """,
        "CREATE INDEX goal_changes_by_goal ON goal_changes (goal_id)",
    ],
    [
        # What the next attempt of a team's agent is for, how often its work clashed with that of
        # others, how a team ended, the agent that the person chose for a job, if any, the work of
        # an agent that was taken out because it clashed, as JSON, the first attempt that counts
        # for the limit of a job, why another agent than the usual one has a role, and which agent
        # of a team the person was shown asking.
        "ALTER TABLE jobs ADD COLUMN next_round INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE jobs ADD COLUMN next_reason TEXT",
        "ALTER TABLE jobs ADD COLUMN clashes INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE jobs ADD COLUMN ending TEXT",
        "ALTER TABLE jobs ADD COLUMN chosen_agent TEXT",
        "ALTER TABLE jobs ADD COLUMN taken_out TEXT NOT NULL DEFAULT '[]'",
        "ALTER TABLE jobs ADD COLUMN limit_from INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE jobs ADD COLUMN switched TEXT",
        "ALTER TABLE jobs ADD COLUMN asking TEXT",
    ],
]


def connect(path: Path) -> sqlite3.Connection:
    """Open the database for use by several threads, creating or migrating it if needed.

    Raises RuntimeError, with one line to show, when a newer Retep wrote it.
    """
    # It holds mail subjects and tasks. SQLite gives its other files the same mode.
    path.touch(mode=0o600)
    path.chmod(0o600)
    connection = sqlite3.connect(path, timeout=LOCK_WAIT, check_same_thread=False)
    try:
        connection.row_factory = sqlite3.Row
        _use_wal(connection)
        _migrate(connection, path)
    except BaseException:
        connection.close()
        raise
    return connection


def connect_to_read(path: Path) -> sqlite3.Connection:
    """Open the database without changing anything, also from a sandbox that forbids writing.

    Raises RuntimeError if it is not there, or if another version of Retep made it.
    """
    if not path.is_file():
        raise RuntimeError("Retep has stored nothing yet. Run: retep init")
    where = path.absolute().as_uri() + "?mode=ro"
    if not path.with_name(path.name + "-wal").exists():
        # Nobody has it open, and SQLite could not make the files it wants for sharing.
        where += "&immutable=1"
    connection = sqlite3.connect(where, uri=True, timeout=LOCK_WAIT, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    try:
        if _version(connection) != len(MIGRATIONS):
            raise RuntimeError("Another version of Retep made the database. Run: retep daemon restart")
    except BaseException:
        connection.close()
        raise
    return connection


def _use_wal(connection: sqlite3.Connection) -> None:
    """Switch to write-ahead logging, waiting while another connection is in the way.

    SQLite does not always wait by itself here: two connections that switch a new database
    at once would wait for each other, so it fails one of them immediately.
    """
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            # The low byte is the kind of error, and the rest is detail.
            is_busy = error.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
            if not is_busy or time.monotonic() >= deadline:
                raise
        time.sleep(0.01)


def _migrate(connection: sqlite3.Connection, path: Path) -> None:
    """Bring the database to the latest version, in one transaction, and keep a copy of the old one."""
    if _version(connection) == len(MIGRATIONS):
        return
    held = []
    try:
        _migrate_locked(connection, path, held)
    finally:
        # Only now. If one was the database itself, closing it would end SQLite's locks on it.
        for handle in held:
            os.close(handle)


def _migrate_locked(connection: sqlite3.Connection, path: Path, held: list[int]) -> None:
    connection.execute("BEGIN IMMEDIATE")
    with connection:
        # Read again: another connection may have migrated it before this one had the lock.
        version = _version(connection)
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"{path} has unknown schema version {version}. A newer Retep made it."
            )
        kept = _keep_copy(path, version, held) if version > 0 else None
        for statements in MIGRATIONS[version:]:
            for statement in statements:
                connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
        if kept is not None and not kept.is_in_place():
            # Raised before anything of the upgrade is saved.
            raise RuntimeError(f"{path} was not upgraded, because the copy kept of it was changed or replaced.")


def backups(path: Path, version: int) -> list[Path]:
    """Return the copies kept of a database at a version, oldest first."""
    found = []
    number = 1
    while os.path.lexists(_backup_path(path, version, number)):
        found.append(_backup_path(path, version, number))
        number += 1
    return found


def _backup_path(path: Path, version: int, number: int) -> Path:
    ending = "" if number == 1 else f".{number}"
    return path.with_name(f"{path.name}.version-{version}{ending}")


class _Kept:
    """An opened file, and the name it is to be found under. All questions are about that file."""

    def __init__(self, handle: int, name: Path):
        self.handle = handle
        self.name = name
        self._about = self._now(os.fstat(handle))

    def is_in_place(self) -> bool:
        """Say whether its name still leads to this very file, by no link, and it is unchanged."""
        try:
            named = self.name.lstat()
        except OSError:
            return False
        return self._now(os.fstat(self.handle)) == self._about == self._now(named)

    def is_independent(self, path: Path) -> bool:
        """Say whether it is surely another file than the database, so that no upgrade changes it."""
        return _is_independent(os.fstat(self.handle), path)

    @staticmethod
    def _now(about: os.stat_result) -> tuple:
        kind = stat.S_ISREG(about.st_mode)
        return about.st_dev, about.st_ino, kind, about.st_nlink, about.st_size, about.st_mtime_ns


def _keep_copy(path: Path, version: int, held: list[int]) -> _Kept:
    """Copy the database as it is, because an older Retep cannot open it once it is changed.

    The caller holds the lock for writing, so nothing changes meanwhile. If this fails, so does
    the upgrade, and the database stays as it was. No file that is there already is changed or
    removed: a copy from an earlier upgrade may be the only one of what was in it. The caller
    closes the files in held once the upgrade is over.
    """
    # mkstemp makes a new file under a name that nobody has, readable only by this person.
    handle, name = tempfile.mkstemp(prefix=f"{path.name}.version-{version}.", suffix=".new", dir=path.parent)
    held.append(handle)
    new = Path(name)
    try:
        with closing(sqlite3.connect(path, timeout=LOCK_WAIT)) as source, closing(sqlite3.connect(new)) as copy:
            source.backup(copy)
            # In one file, without others beside it.
            copy.execute("PRAGMA journal_mode = DELETE")
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or _version(copy) != version:
                raise RuntimeError(f"{path} was not upgraded, because the copy kept of it is damaged.")
        if not os.path.samestat(os.fstat(handle), new.lstat()):
            raise RuntimeError(f"{path} was not upgraded, because the copy kept of it was replaced.")
        for earlier in backups(path, version):
            # Such as after an upgrade that failed and is tried again. Without this, a Retep that
            # is started again and again would fill the disk.
            kept = _open_equal(earlier, handle, path, held)
            if kept is not None:
                _make_durable(kept.handle)
                _make_folder_durable(path.parent)
                if kept.is_in_place():
                    return kept
        _make_durable(handle)
        number = 1
        while True:
            try:
                # Unlike a rename, this fails if the name is taken, also by a broken link.
                os.link(new, _backup_path(path, version, number))
                break
            except FileExistsError:
                number += 1
    finally:
        if os.path.lexists(new) and os.path.samestat(os.fstat(handle), new.lstat()):
            new.unlink()  # Its other name stays.
    kept = _Kept(handle, _backup_path(path, version, number))
    # Only then is its name sure to be there after a power cut.
    _make_folder_durable(path.parent)
    if not kept.is_in_place() or not kept.is_independent(path):
        raise RuntimeError(f"{path} was not upgraded, because the copy kept of it was changed or replaced.")
    return kept


def _open_equal(earlier: Path, new: int, path: Path, held: list[int]) -> _Kept | None:
    """Open an earlier copy and return it if it is a file of its own with the same bytes as new."""
    try:
        if not _is_independent(earlier.lstat(), path):
            return None
        handle = os.open(earlier, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None  # It is not one to rely on, whatever it is.
    held.append(handle)
    # Asked again of the opened file, since something else may have come under its name.
    kept = _Kept(handle, earlier)
    if not kept.is_independent(path) or os.fstat(handle).st_size != os.fstat(new).st_size:
        return None
    place = 0
    while True:
        part = os.pread(handle, PART, place)
        if part != os.pread(new, PART, place):
            return None
        if not part:
            return kept
        place += len(part)


def _is_independent(about: os.stat_result, path: Path) -> bool:
    # A plain file with one name is reached by no other, unless the database's own name leads to it.
    return stat.S_ISREG(about.st_mode) and about.st_nlink == 1 and not os.path.samestat(about, path.stat())


def _make_folder_durable(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY)
    try:
        _make_durable(handle)
    finally:
        os.close(handle)


def _make_durable(handle: int) -> None:
    """Wait until an opened file, or the names in an opened folder, are on the disk, or raise OSError."""
    os.fsync(handle)
    if hasattr(fcntl, "F_FULLFSYNC"):
        try:
            # On a Mac, fsync alone may leave it in the disk's own memory.
            fcntl.fcntl(handle, fcntl.F_FULLFSYNC)
        except OSError as error:
            if error.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOTTY):
                raise  # Any other disk has no more to offer than fsync.


def _version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]
