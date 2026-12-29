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
from retep.jobinput import JobError
from retep.models import PROFILES, RETEP, STATES, Attempt, Job, JobRequest, Project, Report

MACHINE = "local"
ATTEMPT_STATES = ["starting", "running", "finished"]

PATH_FIELDS = ["worktree", "common_dir", "git_dir"]
JSON_FIELDS = ["report", "changed_files", "plan", "merged", "taken_out"]
# A job's state changes only by move and add_attempt, which check the state it had.
FIXED_JOB_FIELDS = ["id", "state"]
# Who looks first at the work once all of it is combined. Clashes are counted anew from there.
FIRST_TO_LOOK = ("tester", "checker")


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
                setup_commit=request.setup_commit,
                is_team=request.team,
                token_limit=request.token_limit,
                chosen_agent=request.agent,
            )
            self._insert_job(job, request.submission_id, _content_hash(request))
            return job, True

    def add_child(
        self,
        parent: Job,
        role: str,
        piece: int | None,
        agent: str,
        profile: str,
        prompt: str,
        now: float,
        base_commit: str | None = None,
        round: int = 0,
        switched: str | None = None,
    ) -> tuple[Job, bool]:
        """Queue the job of one agent of a team and return it, and whether it is new.

        base_commit is the full ID of the commit its agent is to start at, such as the combined
        work so far. None means where the parent started. It is given here, because the job may
        be launched as soon as it is stored. round is that of its first attempt.
        switched is as in Job.

        There is one for each role and piece of a plan. Asked for again, that one is returned
        as it is, whatever else is asked for. Raises JobError if the parent takes no children,
        or none with this profile.
        """
        submission_id = f"team:{parent.id}:{parent.plan_number}:{role}:{piece or 0}"
        with self._writing():
            earlier = self.job_of(submission_id)
            if earlier is not None:
                if earlier.parent_id != parent.id:
                    raise DuplicateSubmission(
                        f"Submission {submission_id} was already used for job {earlier.id}."
                    )
                return earlier, False
            # As it is now, since the caller's may be from before a change.
            current = self._whole_job(parent.id)
            _check_takes_child(current, parent.plan_number, profile)
            job = Job(
                id=self._new_id(),
                project_id=current.project_id,
                project_name=current.project_name,
                prompt=prompt,
                agent=agent,
                profile=profile,
                origin=current.origin,
                machine=current.machine,
                state="queued",
                created_at=now,
                base_ref=current.base_ref,
                base_commit=base_commit or current.base_commit,
                from_ref=current.from_ref,
                # In the words of the parent's agent, which mean nothing to another.
                model=current.model if agent == current.agent else None,
                setup_commit=current.setup_commit,
                parent_id=current.id,
                role=role,
                piece=piece,
                plan_number=current.plan_number,
                next_round=round,
                switched=switched,
            )
            # No request has an empty hash, so none is ever answered with a child.
            self._insert_job(job, submission_id, "")
            self._forget_clashes(job)
            return job, True

    def children(self, parent_id: str) -> list[Job]:
        """Return the jobs of a team's agents in its current plan, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE parent_id = ? AND plan_number ="
                " (SELECT plan_number FROM jobs WHERE id = ?) ORDER BY created_at, rowid",
                (parent_id, parent_id),
            ).fetchall()
        return _to_jobs(rows)

    def all_children(self, parent_id: str) -> list[Job]:
        """Return the jobs of a team's agents in every plan it had, oldest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE parent_id = ? ORDER BY created_at, rowid", (parent_id,)
            ).fetchall()
        return _to_jobs(rows)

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
        """Return the job with this ID, or the only one whose ID starts this way.

        The person's own job goes before children, whose IDs they have not seen in a list.
        """
        with self._lock:
            rows = []
            if id_or_prefix:
                rows = self._connection.execute(
                    "SELECT * FROM jobs WHERE substr(id, 1, ?) = ? ORDER BY id",
                    (len(id_or_prefix), id_or_prefix),
                ).fetchall()
        if not rows:
            raise ValueError(f"There is no job {id_or_prefix}.")
        own = []
        for row in rows:
            if row["parent_id"] is None:
                own.append(row)
        if len(own) == 1:
            return _to_job(own[0])
        if own:
            raise ValueError(f"{len(own)} jobs start with {id_or_prefix}. Give more of the ID.")
        if len(rows) > 1:
            raise ValueError(f"{len(rows)} agents' jobs start with {id_or_prefix}. Give more of the ID.")
        return _to_job(rows[0])

    def jobs(self, limit: int = 50, project_id: str | None = None) -> list[Job]:
        """Return the latest jobs, of one project or of all, newest first, without children."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE parent_id IS NULL AND (? IS NULL OR project_id = ?)"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (project_id, project_id, limit),
            ).fetchall()
        return _to_jobs(rows)

    def jobs_in(self, states: list[str]) -> list[Job]:
        """Return every job in one of these states, oldest first, as the queue runs them.

        Children are among them. For what the person sees, use own_jobs_in.
        """
        marks = ", ".join("?" * len(states))
        with self._lock:
            rows = self._connection.execute(
                f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created_at, rowid", states
            ).fetchall()
        return _to_jobs(rows)

    def own_jobs_in(self, states: list[str]) -> list[Job]:
        """Return the jobs in one of these states without children, oldest first."""
        result = []
        for job in self.jobs_in(states):
            if job.parent_id is None:
                result.append(job)
        return result

    def jobs_from(self, origin: str) -> list[Job]:
        """Return every job with this origin, oldest first, without children."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM jobs WHERE origin = ? AND parent_id IS NULL"
                " ORDER BY created_at, rowid",
                (origin,),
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
        with self._writing():
            return self._move(job_id, from_states, to_state, changes)

    def queue_child(self, job_id: str, from_states: list[str], **changes) -> bool:
        """Queue another attempt of a team's agent, as move does, and say whether it was."""
        with self._writing():
            moved = self._move(job_id, from_states, "queued", changes)
            if moved:
                self._forget_clashes(self._whole_job(job_id))
            return moved

    def set_to_work(
        self, job_id: str, from_state: str, to_state: str, agents: list[tuple[str, list[str], dict]], **changes
    ) -> None:
        """Queue agents of a team that has ended, and set the team to work, in one transaction.

        agents has the ID, the states it may have and the changes of each. Raises JobError, and
        changes nothing, if one of them or the team is in another state.
        """
        with self._writing():
            for child_id, states, given in agents:
                if not self._move(child_id, states, "queued", given):
                    raise JobError(f"Job {child_id} has changed meanwhile.")
                self._forget_clashes(self._whole_job(child_id))
            if not self._move(job_id, [from_state], to_state, changes):
                raise JobError(f"Job {job_id} has changed meanwhile.")

    def end_team(
        self,
        job_id: str,
        from_states: list[str],
        to_state: str,
        now: float,
        refused: str | None = None,
        **changes,
    ) -> bool:
        """Change a team's state as move does, for good or for a new plan, and say whether it was.

        In the same transaction its queued agents are cancelled, and whatever any agent of it was
        told or granted for its next attempt is taken back. refused is the one that asked, if the
        person said no. It ends as failed. Agents that run are to be ended by the caller.
        """
        with self._writing():
            if not self._move(job_id, from_states, to_state, changes):
                return False
            if refused is not None:
                self._move(refused, ["needs_approval"], "failed", {})
            self._connection.execute(
                "UPDATE jobs SET state = 'cancelled', finished_at = ? WHERE parent_id = ? AND state = 'queued'",
                (now, job_id),
            )
            self._connection.execute(
                "UPDATE jobs SET next_message = NULL, next_agent = NULL, next_profile = NULL"
                " WHERE parent_id = ?",
                (job_id,),
            )
            return True

    def fail_launch(self, job_id: str, agent: str, profile: str, error: str, now: float) -> bool:
        """End a queued child that cannot be launched, and say whether it was queued.

        This counts as an attempt, with the round and reason asked for. Otherwise nothing would
        show that it was tried, and it would be tried for ever. What the person said or granted
        stays on the job, because no agent has got it.
        """
        with self._writing():
            job = self._whole_job(job_id)
            attempt = self._claim(job, agent, profile, job.prompt, now)
            if attempt is None:
                return False
            attempt.state = "finished"
            attempt.finished_at = now
            self._insert("attempts", asdict(attempt))
            changes = {
                "error": error,
                "error_by": RETEP,
                "finished_at": now,
                "next_message": job.next_message,
                "next_profile": job.next_profile,
            }
            return self._move(job_id, ["running"], "failed", changes)

    def copies_of_ended_teams(self) -> list[Job]:
        """Return the children that still have a copy, though their team cannot go on with them.

        That is once it is over, or its own copy was cleared: see Job.is_cleared.
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT child.* FROM jobs AS child JOIN jobs AS parent ON child.parent_id = parent.id"
                " WHERE child.worktree IS NOT NULL"
                " AND (parent.state IN ('succeeded', 'cancelled')"
                " OR (parent.worktree IS NULL AND parent.branch IS NOT NULL"
                " AND parent.state NOT IN ('queued', 'running')))"
                " AND child.state NOT IN ('queued', 'running') ORDER BY child.created_at, child.rowid"
            ).fetchall()
        return _to_jobs(rows)

    def add_attempt(
        self, job_id: str, agent: str, profile: str, prompt: str, now: float
    ) -> Attempt:
        """Claim a queued job: record its next attempt and set the job running.

        Raises ValueError if the job is not queued. The job's next_ fields are cleared,
        because the attempt now holds what they asked for.
        """
        with self._writing():
            row = self._connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            attempt = None
            if row is not None:
                attempt = self._claim(_to_job(row), agent, profile, prompt, now)
            if attempt is None:
                raise ValueError(f"Job {job_id} is not queued.")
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

    def new_tokens(self, job_ids: list[str]) -> dict[str, int]:
        """Return the new tokens of these jobs, without those that have no count yet.

        A team has those of all its agents, in every plan it had.
        """
        marks = ", ".join("?" * len(job_ids))
        with self._lock:
            rows = self._connection.execute(
                "SELECT asked.id AS job_id, sum(attempts.new_tokens) AS used FROM jobs AS asked"
                " JOIN jobs AS one ON one.id = asked.id OR one.parent_id = asked.id"
                " JOIN attempts ON attempts.job_id = one.id"
                f" WHERE asked.id IN ({marks}) AND attempts.new_tokens IS NOT NULL GROUP BY asked.id",
                job_ids,
            ).fetchall()
        result = {}
        for row in rows:
            result[row["job_id"]] = row["used"]
        return result

    def counted_tokens(self, job_id: str) -> int | None:
        """Return the new tokens that count for a job's limit, or None if nobody could count any.

        Those are of its attempts from limit_from on, or for a team, of its agents in this plan.
        """
        with self._lock:
            row = self._connection.execute(
                "SELECT sum(attempts.new_tokens) AS used FROM jobs AS asked"
                " JOIN jobs AS one ON one.id = asked.id"
                " OR (one.parent_id = asked.id AND one.plan_number = asked.plan_number)"
                " JOIN attempts ON attempts.job_id = one.id"
                " WHERE asked.id = ? AND (one.id != asked.id OR attempts.number >= asked.limit_from)",
                (job_id,),
            ).fetchone()
        return row["used"]

    def last_ends(self, job_ids: list[str]) -> dict[str, float | None]:
        """Return when the last attempt of each of these jobs ended, without those that have none."""
        marks = ", ".join("?" * len(job_ids))
        with self._lock:
            # With max(), SQLite takes the other columns from the row that has it.
            rows = self._connection.execute(
                "SELECT job_id, finished_at, max(number) FROM attempts"
                f" WHERE job_id IN ({marks}) GROUP BY job_id",
                job_ids,
            ).fetchall()
        result = {}
        for row in rows:
            result[row["job_id"]] = row["finished_at"]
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

    def _move(self, job_id: str, from_states: list[str], to_state: str, changes: dict) -> bool:
        """Do what move says. The caller holds the transaction."""
        if to_state not in STATES:
            raise ValueError(f"{to_state} is not a job state.")
        assignments, values = _assignments(Job, FIXED_JOB_FIELDS, changes)
        if assignments:
            assignments = ", " + assignments
        marks = ", ".join("?" * len(from_states))
        moved = self._connection.execute(
            f"UPDATE jobs SET state = ?{assignments} WHERE id = ? AND state IN ({marks})",
            [to_state, *values, job_id, *from_states],
        )
        return moved.rowcount == 1

    def _claim(self, job: Job, agent: str, profile: str, prompt: str, now: float) -> Attempt | None:
        """Set a queued job running and return its next attempt, to be stored, or None.

        The caller holds the transaction, and read the job in it.
        """
        changes = {
            "finished_at": None,
            "next_message": None,
            "next_agent": None,
            "next_profile": None,
            "next_round": 0,
            "next_reason": None,
        }
        if not self._move(job.id, ["queued"], "running", changes):
            return None
        last = self._connection.execute(
            "SELECT max(number) FROM attempts WHERE job_id = ?", (job.id,)
        ).fetchone()[0]
        return Attempt(
            job_id=job.id,
            number=(last or 0) + 1,
            agent=agent,
            profile=profile,
            prompt=prompt,
            session_id=None,
            state="starting",
            started_at=now,
            finished_at=None,
            round=job.next_round,
            reason=job.next_reason,
        )

    def _forget_clashes(self, queued: Job) -> None:
        """Count clashes anew once somebody is to look at the combined work of a team."""
        if queued.role in FIRST_TO_LOOK:
            self._connection.execute(
                "UPDATE jobs SET clashes = 0 WHERE parent_id = ? AND plan_number = ?",
                (queued.parent_id, queued.plan_number),
            )

    def _new_id(self) -> str:
        while True:
            job_id = secrets.token_hex(3)
            row = self._connection.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return job_id

    def _insert_job(self, job: Job, submission_id: str | None, submission_hash: str) -> None:
        values = _to_columns(asdict(job))
        values["submission_id"] = submission_id
        values["submission_hash"] = submission_hash
        self._insert("jobs", values)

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


def _check_takes_child(parent: Job, plan_number: int, profile: str) -> None:
    """Raise JobError unless a job can have another child, in this plan and with this profile."""
    if parent.parent_id is not None:
        raise JobError(f"Job {parent.id} is part of job {parent.parent_id}, so it gets no agents of its own.")
    if not parent.is_team:
        raise JobError(f"Job {parent.id} is not done by a team.")
    if parent.state not in ("queued", "running"):
        raise JobError(f"Job {parent.id} is {parent.state}, so it gets no more agents.")
    if parent.plan_number != plan_number:
        raise JobError(f"Job {parent.id} has a newer plan.")
    if profile not in PROFILES:
        raise JobError(f"There is no profile {profile}. Use one of: {', '.join(PROFILES)}.")
    if PROFILES.index(profile) > PROFILES.index(parent.profile):
        raise JobError(
            f"Job {parent.id} has the profile {parent.profile}, so none of its agents gets {profile}."
        )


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
    if request.setup_commit is not None:
        # With its name, so that it never passes for a model.
        content.append({"setup_commit": request.setup_commit})
    if request.team:
        content.append({"team": True})
    if request.token_limit is not None:
        content.append({"token_limit": request.token_limit})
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
            elif name in JSON_FIELDS:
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
            elif item.name in JSON_FIELDS:
                value = json.loads(value)
            elif item.name == "is_team":
                value = bool(value)
        values[item.name] = value
    return Job(**values)


def _to_jobs(rows: list[sqlite3.Row]) -> list[Job]:
    result = []
    for row in rows:
        result.append(_to_job(row))
    return result
