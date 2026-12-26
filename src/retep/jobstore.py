"""Jobs, their attempts, and which projects allow agents: every query about them."""

import hashlib
import json
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields
from pathlib import Path

from retep import memory, schema
from retep.models import STATES, Attempt, Job, JobRequest, Project, Report

MACHINE = "local"
ATTEMPT_STATES = ["starting", "running", "finished"]

PATH_FIELDS = ["worktree", "common_dir", "git_dir"]
# A job's state changes only by move and add_attempt, which check the state it had.
FIXED_JOB_FIELDS = ["id", "state"]


def paths_to_text(values: dict) -> dict:
    """Turn the paths among a job's fields into strings, ready for JSON, and return the dict."""
    for name in PATH_FIELDS:
        if values[name] is not None:
            values[name] = str(values[name])
    return values


class DuplicateSubmission(ValueError):
    """A submission ID was used again for something else."""


class SubmissionCancelled(ValueError):
    """A submission was cancelled before it made a job."""


class JobStore:
    """The job tables of the database at path. Safe to share between threads.

    It has its own connection, so it works beside a Store on the same file. Unknown jobs
    raise ValueError with a message fit to show. Except for job(), methods take whole IDs.
    """

    def __init__(self, path: Path, read_only: bool = False):
        self._lock = threading.RLock()
        self._connection = schema.connect_to_read(path) if read_only else schema.connect(path)

    def close(self) -> None:
        """Close the database."""
        with self._lock:
            self._connection.close()

    def allow(self, project_id: str, setup_command: str | None) -> None:
        """Let agents run in a project, after its setup command if it has one."""
        with self._writing():
            self._connection.execute(
                "INSERT OR REPLACE INTO permissions VALUES (?, ?)", (project_id, setup_command)
            )

    def disallow(self, project_id: str) -> None:
        """Refuse agents in a project."""
        with self._writing():
            self._connection.execute(
                "DELETE FROM permissions WHERE project_id = ?", (project_id,)
            )

    def permission(self, project_id: str) -> tuple[bool, str | None]:
        """Return whether agents may run in a project, and its setup command."""
        with self._lock:
            row = self._connection.execute(
                "SELECT setup_command FROM permissions WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row is None:
                return False, None
            return True, row["setup_command"]

    def submitted(self, request: JobRequest) -> Job | None:
        """Return the job that this submission made before, or None if it is new.

        Raises DuplicateSubmission if its ID was used for another request.
        """
        if request.submission_id is None:
            return None
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM jobs WHERE submission_id = ?", (request.submission_id,)
            ).fetchone()
        if row is None:
            return None
        if row["submission_hash"] != _content_hash(request):
            raise DuplicateSubmission(
                f"Submission {request.submission_id} was already used"
                f" for another request, job {row['id']}."
            )
        return _to_job(row)

    def submit(
        self, request: JobRequest, project: Project, agent: str, now: float
    ) -> tuple[Job, bool]:
        """Queue a job and return it, and whether it is new.

        The same submission ID with the same request returns the job it made before. With
        another request it raises DuplicateSubmission. A submission that was cancelled before
        raises SubmissionCancelled, and one that was refused ValueError with the reason.
        """
        with self._writing():
            earlier = self.submitted(request)
            if earlier is not None:
                return earlier, False
            self._check_not_stopped(request.submission_id)
            job = Job(
                id=self._new_id(),
                project_id=project.id,
                project_name=project.name,
                prompt=request.prompt,
                agent=agent,
                profile=request.profile,
                origin=request.origin,
                machine=MACHINE,
                state="queued",
                created_at=now,
                from_ref=request.from_ref,
                model=request.model,
            )
            values = _to_columns(asdict(job))
            values["submission_id"] = request.submission_id
            values["submission_hash"] = _content_hash(request)
            self._insert("jobs", values)
            return job, True

    def cancel_submission(self, submission_id: str, now: float) -> Job | None:
        """Return the job that a submission made, or see to it that it never makes one.

        The job itself is not stopped.
        """
        with self._writing():
            job = self.job_of(submission_id)
            if job is None:
                self._stop_submission(submission_id, "cancelled", None, now)
            return job

    def job_of(self, submission_id: str) -> Job | None:
        """Return the job that a submission made, whatever it asked for, or None."""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM jobs WHERE submission_id = ?", (submission_id,)
            ).fetchone()
        if row is None:
            return None
        return _to_job(row)

    def refuse_submission(self, submission_id: str, reason: str, now: float) -> None:
        """See to it that a submission never makes a job, and keep the first reason.

        Changes nothing if it made a job or was cancelled.
        """
        with self._writing():
            if self.job_of(submission_id) is None:
                self._stop_submission(submission_id, "refused", reason, now)

    def refusal(self, submission_id: str) -> str | None:
        """Return why a submission was refused, or None if it was not."""
        with self._lock:
            row = self._connection.execute(
                "SELECT reason FROM inbox WHERE submission_id = ? AND state = 'refused'"
                " AND submission_id NOT IN"
                " (SELECT submission_id FROM jobs WHERE submission_id IS NOT NULL)",
                (submission_id,),
            ).fetchone()
        if row is None:
            return None
        return row["reason"]

    def published(self, name: str) -> str | None:
        """Return the digest of what was last published under this name, or None."""
        with self._lock:
            row = self._connection.execute(
                "SELECT digest FROM published WHERE name = ?", (name,)
            ).fetchone()
        if row is None:
            return None
        return row["digest"]

    def note_published(self, name: str, digest: str) -> None:
        """Remember what was published under this name."""
        with self._writing():
            self._connection.execute(
                "INSERT OR REPLACE INTO published VALUES (?, ?)", (name, digest)
            )

    def job(self, id_or_prefix: str) -> Job:
        """Return the job with this ID, or the only one whose ID starts this way."""
        with self._lock:
            rows = []
            if id_or_prefix:
                rows = self._connection.execute(
                    "SELECT * FROM jobs WHERE substr(id, 1, ?) = ? ORDER BY id",
                    (len(id_or_prefix), id_or_prefix),
                ).fetchall()
        if not rows:
            raise ValueError(f"There is no job {id_or_prefix}.")
        if len(rows) > 1:
            raise ValueError(f"{len(rows)} jobs start with {id_or_prefix}. Give more of the ID.")
        return _to_job(rows[0])

    def jobs(self, limit: int = 50, project_id: str | None = None) -> list[Job]:
        """Return the latest jobs, of one project or of all, newest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE ? IS NULL OR project_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (project_id, project_id, limit),
            ).fetchall()
        return _to_jobs(rows)

    def jobs_in(self, states: list[str]) -> list[Job]:
        """Return every job in one of these states, oldest first, as the queue runs them."""
        marks = ", ".join("?" * len(states))
        with self._lock:
            rows = self._connection.execute(
                f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created_at, rowid", states
            ).fetchall()
        return _to_jobs(rows)

    def jobs_from(self, origin: str) -> list[Job]:
        """Return every job with this origin, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE origin = ? ORDER BY created_at, rowid", (origin,)
            ).fetchall()
        return _to_jobs(rows)

    def update_job(self, job_id: str, **changes) -> Job:
        """Change fields of a job other than its state, and return it."""
        assignments, values = _assignments(Job, FIXED_JOB_FIELDS, changes)
        with self._writing():
            if changes:
                self._connection.execute(
                    f"UPDATE jobs SET {assignments} WHERE id = ?", [*values, job_id]
                )
            return self._whole_job(job_id)

    def move(self, job_id: str, from_states: list[str], to_state: str, **changes) -> bool:
        """Change a job's state if it is one of from_states, and say whether it was.

        changes are further fields, stored in the same step and only if the state changes.
        """
        if to_state not in STATES:
            raise ValueError(f"{to_state} is not a job state.")
        assignments, values = _assignments(Job, FIXED_JOB_FIELDS, changes)
        if assignments:
            assignments = ", " + assignments
        marks = ", ".join("?" * len(from_states))
        with self._writing():
            moved = self._connection.execute(
                f"UPDATE jobs SET state = ?{assignments} WHERE id = ? AND state IN ({marks})",
                [to_state, *values, job_id, *from_states],
            )
            return moved.rowcount == 1

    def add_attempt(
        self, job_id: str, agent: str, profile: str, prompt: str, now: float
    ) -> Attempt:
        """Claim a queued job: record its next attempt and set the job running.

        Raises ValueError if the job is not queued. The job's next_ fields are cleared,
        because the attempt now holds what they asked for.
        """
        with self._writing():
            claimed = self._connection.execute(
                "UPDATE jobs SET state = 'running', finished_at = NULL, next_message = NULL,"
                " next_agent = NULL, next_profile = NULL WHERE id = ? AND state = 'queued'",
                (job_id,),
            )
            if claimed.rowcount != 1:
                raise ValueError(f"Job {job_id} is not queued.")
            last = self._connection.execute(
                "SELECT max(number) FROM attempts WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
            attempt = Attempt(
                job_id=job_id,
                number=(last or 0) + 1,
                agent=agent,
                profile=profile,
                prompt=prompt,
                session_id=None,
                state="starting",
                started_at=now,
                finished_at=None,
            )
            self._insert("attempts", asdict(attempt))
            return attempt

    def attempts(self, job_id: str) -> list[Attempt]:
        """Return a job's attempts, first to last."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM attempts WHERE job_id = ? ORDER BY number", (job_id,)
            ).fetchall()
        result = []
        for row in rows:
            result.append(Attempt(**dict(row)))
        return result

    def update_attempt(self, job_id: str, number: int, **changes) -> Attempt:
        """Change fields of an attempt and return it."""
        if changes.get("state", "running") not in ATTEMPT_STATES:
            raise ValueError(f"{changes['state']} is not an attempt state.")
        assignments, values = _assignments(Attempt, [], changes)
        with self._writing():
            if changes:
                self._connection.execute(
                    f"UPDATE attempts SET {assignments} WHERE job_id = ? AND number = ?",
                    [*values, job_id, number],
                )
            row = self._connection.execute(
                "SELECT * FROM attempts WHERE job_id = ? AND number = ?", (job_id, number)
            ).fetchone()
            if row is None:
                raise ValueError(f"Job {job_id} has no attempt {number}.")
            return Attempt(**dict(row))

    def remember(self, project_id: str | None, text: str, now: float) -> dict:
        """Keep a note for one project, or with None for all, and return it."""
        with self._writing():
            made = self._connection.execute(
                "INSERT INTO memories (project_id, text, created_at) VALUES (?, ?, ?)",
                (project_id, text, now),
            )
            return {"id": made.lastrowid, "project_id": project_id, "text": text, "created_at": now}

    def memories(self) -> list[dict]:
        """Return every note, oldest first."""
        with self._lock:
            rows = self._connection.execute("SELECT * FROM memories ORDER BY id").fetchall()
        result = []
        for row in rows:
            result.append(dict(row))
        return result

    def memories_for(self, project_id: str) -> list[dict]:
        """Return the notes for a project and those for all of them, oldest first."""
        result = []
        for note in self.memories():
            if note["project_id"] in (None, project_id):
                result.append(note)
        return result

    def forget(self, note_id: int) -> dict:
        """Delete a note and return what it was."""
        with self._writing():
            row = self._connection.execute("SELECT * FROM memories WHERE id = ?", (note_id,)).fetchone()
            if row is None:
                raise ValueError(f"There is no note {note_id}.")
            self._connection.execute("DELETE FROM memories WHERE id = ?", (note_id,))
            return dict(row)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """Run a block as one transaction that no other connection can write during."""
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            with self._connection:
                yield

    def _new_id(self) -> str:
        while True:
            job_id = secrets.token_hex(3)
            row = self._connection.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return job_id

    def _insert(self, table: str, values: dict) -> None:
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        self._connection.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks})", list(values.values())
        )

    def _stop_submission(
        self, submission_id: str, state: str, reason: str | None, now: float
    ) -> None:
        """Record why a submission makes no job. What was recorded first stays."""
        self._connection.execute(
            "INSERT OR IGNORE INTO inbox VALUES (?, ?, ?, ?)", (submission_id, state, reason, now)
        )

    def _check_not_stopped(self, submission_id: str | None) -> None:
        row = self._connection.execute(
            "SELECT state, reason FROM inbox WHERE submission_id = ?", (submission_id,)
        ).fetchone()
        if row is None:
            return
        if row["state"] == "cancelled":
            raise SubmissionCancelled(f"Submission {submission_id} was cancelled.")
        raise ValueError(row["reason"])

    def _whole_job(self, job_id: str) -> Job:
        row = self._connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"There is no job {job_id}.")
        return _to_job(row)


def move_jobs(connection: sqlite3.Connection, from_project: str, to_project: str) -> None:
    """Give one project's jobs to another, as two records of one project become one.

    Its notes go along. The permission to run agents does not. The caller holds the transaction.
    """
    connection.execute(
        "UPDATE jobs SET project_id = ? WHERE project_id = ?", (to_project, from_project)
    )
    memory.move(connection, from_project, to_project)
    drop_permission(connection, from_project)


def drop_permission(connection: sqlite3.Connection, project_id: str) -> None:
    """Refuse agents in a project. The caller holds the transaction."""
    connection.execute("DELETE FROM permissions WHERE project_id = ?", (project_id,))


def _content_hash(request: JobRequest) -> str:
    """Identify what was asked for, in the asker's words.

    Names and defaults can come to mean something else before a request is sent again.
    """
    content = [
        request.project,
        request.prompt,
        request.profile,
        request.agent,
        request.from_ref,
    ]
    if request.model is not None:
        # Only then, so that requests from before there was a choice keep their hash.
        content.append(request.model)
    return hashlib.sha256(json.dumps(content).encode("utf-8")).hexdigest()


def _assignments(record: type, fixed: list[str], changes: dict) -> tuple[str, list]:
    """Return the SQL that sets the changed fields, and its values."""
    allowed = []
    for item in fields(record):
        if item.name not in fixed:
            allowed.append(item.name)
    parts = []
    for name in changes:
        if name not in allowed:
            raise ValueError(f"{name} cannot be changed here.")
        parts.append(f"{name} = ?")
    if changes.get("report") is not None:
        changes = {**changes, "report": asdict(changes["report"])}
    return ", ".join(parts), list(_to_columns(changes).values())


def _to_columns(values: dict) -> dict:
    """Turn a job's fields, with its report as a dict, into what the database holds."""
    result = {}
    for name, value in values.items():
        if value is not None:
            if name in PATH_FIELDS:
                value = str(value)
            elif name in ("report", "changed_files"):
                value = json.dumps(value)
        result[name] = value
    return result


def _to_job(row: sqlite3.Row) -> Job:
    values = {}
    for item in fields(Job):
        value = row[item.name]
        if value is not None:
            if item.name in PATH_FIELDS:
                value = Path(value)
            elif item.name == "report":
                value = Report(**json.loads(value))
            elif item.name == "changed_files":
                value = json.loads(value)
        values[item.name] = value
    return Job(**values)


def _to_jobs(rows: list[sqlite3.Row]) -> list[Job]:
    result = []
    for row in rows:
        result.append(_to_job(row))
    return result
