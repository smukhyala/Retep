"""The database's versions, and how one becomes the next."""

import sqlite3
import time
from pathlib import Path

# Seconds to wait for a database that another connection has locked.
LOCK_WAIT = 5.0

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
    """Bring the database to the latest version, in one transaction."""
    if _version(connection) == len(MIGRATIONS):
        return
    connection.execute("BEGIN IMMEDIATE")
    with connection:
        # Read again: another connection may have migrated it before this one had the lock.
        version = _version(connection)
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"{path} has unknown schema version {version}. A newer Retep made it."
            )
        for statements in MIGRATIONS[version:]:
            for statement in statements:
                connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")


def _version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]
