"""Runs jobs: submits, launches, follows, stops and resumes them."""

import errno
import io
import json
import logging
import shlex
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import retep.agents  # noqa: F401  (registers the built-in agents)
import retep.team  # noqa: F401  (registers the roles)
from retep import (
    attemptfiles,
    copies,
    isolation,
    jobinput,
    jobwork,
    limit,
    paths,
    processes,
    tokens,
    waiting,
)
from retep.agents import base
from retep.config import Config
from retep.gitio import GitError
from retep.inboxfile import ORIGIN as PHONE
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import (
    NOTE_APPROVED_ONCE,
    NOTE_CLEARED,
    NOTE_NEW_SESSION,
    NOTE_OTHER_MODEL,
    PROFILES,
    RETEP,
    SETUP_ADVICE,
    SETUP_FAILED,
    SETUP_FAILED_END,
    SETUP_LEFT_OUT,
    SETUP_LEFT_OUT_END,
    Attempt,
    Job,
    JobEvent,
    JobRequest,
    Project,
    Report,
)
from retep.planlimit import UsedUp
from retep.processes import ProcessRecord
from retep.redact import redact
from retep.store import Store
from retep.team import briefs
from retep.team.base import get_role
from retep.team.decide import since_resumed
from retep.team.engine import Engine
from retep.team.plans import Plans, candidates
from retep.team.resume import Resumer
from retep.tokens import Tokens

log = logging.getLogger(__name__)

POLL_SECONDS = 0.2  # between looks at the running jobs
IDLE_SECONDS = 5.0  # the same without any; a new job ends the wait at once
TOKEN_SECONDS = 3.0  # between looks at the tokens of a running attempt
MAX_FAILURES = 100  # looks in a row, about 20 s, before a job that fails in Retep is given up
LATER_SECONDS = 30.0  # before something is tried again that a git still at work in a copy refused
SAVE_SECONDS = 5.0  # the same after any other trouble with saving the work of an agent
MOST_TRIES = 5  # of either, before it counts as refused for good
RESUMABLE = ["needs_approval", "interrupted", "failed", "succeeded"]
AT_WORK = ["queued", "running"]
TEAM_OVER = ["succeeded", "cancelled"]  # The person cannot let such a team go on.
# How the submission IDs of a team's agents begin, which JobStore.add_child makes.
TEAM_PREFIX = "team:"
# Where jobs come from that start with nobody at the Mac to ask.
UNWATCHED = (PHONE, "todo", "night")
# In the job's folder while its worktree is made and not yet recorded.
COPY_MARK = "making-worktree"
COPY_SECONDS = 0.2  # to wait for another copy of the project before a job goes back to the queue
GIVEN_UP_TEAM = "What its agents had finished and Retep had combined is on the branch {}."
LEFT_RUNNING = "Some of its processes could not be stopped and may still be running."
# What the log says at the end of an attempt that has no error.
FINISHED = {
    "succeeded": "The job succeeded.",
    "failed": "The job failed.",
    "needs_approval": "The job needs your approval.",
    "cancelled": "The job was stopped.",
    "interrupted": "The job was interrupted.",
}


@dataclass
class _Following:
    """How far a running attempt has been read. All of it can be rebuilt from its files."""

    attempt: Attempt
    supervisor: ProcessRecord | None  # known here before process.json is written
    position: int  # bytes of output.jsonl that are in the events
    last_number: int  # of the job's events
    setup_noted: bool
    finish_noted: bool
    # Beside the mark in the attempt's folder, which cannot be made while the disk is full.
    stop_requested: bool = False
    limit_reached: bool = False  # the same for the limit of the job
    end_by: float | None = None  # when it is ended by force, by time.monotonic, once it was asked to
    tokens_due: float = 0.0  # when to count its tokens again, by time.monotonic
    tokens_trouble_noted: bool = False


class Runner:
    """Owns every running job. Its methods take whole job IDs, and may be called at any time.

    Whatever changes a job or its files holds that job's lock. Only the background thread
    launches, so the number of running agents cannot pass the limit.

    A job that a team does has no attempts: it is never launched or followed. The engine decides
    what its agents do, and each of them has a job of its own here, called a child. Whoever holds
    the locks of both took the parent's first.
    """

    def __init__(self, store: Store, jobs: JobStore, config: Config):
        """Prepare to run jobs. Nothing starts before start()."""
        self._store = store
        self._jobs = jobs
        self._config = config
        self._locks: dict[str, threading.RLock] = {}
        self._followings: dict[str, _Following] = {}
        self._failures: dict[str, int] = {}
        self._out_of_space: set[str] = set()  # jobs that wait for space on the disk
        self._plans = Plans()
        self._engine = Engine(
            jobs, store, config, self._start_child, self._again, self._stop_one, self._stop_at_limit, self._plans
        )
        self._resumer = Resumer(jobs, config, self._prepare_agent)
        # By job: how often its copy refused something, and when to try again.
        self._later: dict[str, tuple[int, float]] = {}
        self._put_away: set[str] = set()  # children whose copy was tried to be put away
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Settle what happened while Retep was away, then follow jobs in the background."""
        for job in self._jobs.jobs_in(["running"]):
            if not job.is_team:
                self._attend(job.id, self._follow)
        for job in self._jobs.jobs_in(AT_WORK):
            if job.is_team:
                self._attend(job.id, self._heal_team)
        self._thread = threading.Thread(target=self._loop, name="retep-runner", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop following. Running jobs continue."""
        self._closing.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()

    def submit(self, request: JobRequest) -> tuple[Job, bool]:
        """Queue a job and return it, and whether it is new. Raises ValueError if refused.

        A job whose copy of the project cannot be made is refused too, but stays on record
        as failed. A submission that was accepted before is answered with its job, whatever
        has changed since.
        """
        if (request.submission_id or "").startswith(TEAM_PREFIX):
            raise JobError(f'A submission ID cannot begin with "{TEAM_PREFIX}".')
        earlier = self._jobs.submitted(request)
        if earlier is not None:
            return earlier, False
        project = self._project_named(request.project)
        self._check_allowed(project, request.profile)
        if request.team and request.profile == "read":
            raise JobError("A job that only reads is done by one agent, not by a team.")
        agent = self._agent_asked_for(request)
        base.check_model(request.model)
        _check_fits(agent, project)
        if project.kind == "folder":
            if request.from_ref is not None:
                raise JobError(
                    f"{project.name} has no repository to start another version from. Leave out --from."
                )
            jobinput.secret_files(project.path)
        job, created = self._jobs.submit(request, project, agent.name, time.time())
        if created:
            with self._lock_of(job.id):
                job = self._jobs.job(job.id)
                if job.state == "queued":
                    try:
                        job = self._settle_start(job, project)
                        # Refuses now what a launch would refuse.
                        left_out = self._setup_command(job, project)[1]
                        job = self._note_left_out(job, left_out)
                        job = self._prepare(job, project)
                    except isolation.WorktreesBusy:
                        pass  # It waits in the queue, and its launch makes the copy of that start.
                    except Exception as error:
                        job = self._fail_queued(job, error)
                if job.state == "failed" and not self._jobs.attempts(job.id):
                    raise JobError(job.error)
        self._wake.set()
        return job, created

    def _agent_asked_for(self, request: JobRequest) -> base.Agent:
        """Return the agent for a request, or raise JobError if none can be started."""
        if request.team and request.agent is None and request.model is None:
            # Any that can be started will do: the roles are given out later, each to one that can.
            for name in [self._config.default_agent, *candidates(self._config)]:
                if base.get_agent(name).available() is None:
                    return base.get_agent(name)
        return _usable_agent(request.agent or self._config.default_agent)

    def agent_problem(self, project: Project, name: str | None) -> str | None:
        """Return why this agent, or else the default one, takes no job in a project, or None."""
        try:
            _check_fits(base.get_agent(name or self._config.default_agent), project)
        except ValueError as error:
            return str(error)
        return None

    def stop(self, job_id: str) -> Job:
        """Cancel a queued, running or interrupted job. A finished one stays as it is.

        A team is stopped as a whole, so for one of its agents this raises JobError.
        """
        job = self._jobs.job(job_id)
        _check_whole(job, "Stop that one", "stop")
        if not job.is_team:
            return self._stop_one(job_id)
        with self._lock_of(job_id):
            try:
                self._engine.stop(self._jobs.job(job_id))
            finally:
                self._wake.set()
            return self._jobs.job(job_id)

    def _stop_one(self, job_id: str) -> Job:
        """Do what stop says for a job of one agent, also if that is part of a team."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state == "queued":
                self._jobs.move(
                    job_id, ["queued"], "cancelled", finished_at=time.time(), **_nothing_next()
                )
            elif job.state == "interrupted":
                self._jobs.move(job_id, ["interrupted"], "cancelled")
            elif job.state == "running":
                self._stop_running(job)
            job = self._jobs.job(job_id)
        self._wake.set()
        return job

    def _stop_running(self, job: Job) -> None:
        following = self._following_of(job)
        folder = paths.attempt_folder(job.id, following.attempt.number)
        if not (folder / "result.json").exists():
            following.stop_requested = True
            try:
                (folder / attemptfiles.STOP_MARK).touch()
            except OSError:
                # A runaway agent may have filled the disk. All the more it has to end.
                log.exception("the stop of job %s could not be noted", job.id)
        if job.id in self._later:
            # Its work is to be saved. Whoever stops it does not want to wait for the next try.
            self._later[job.id] = (self._later[job.id][0], 0.0)
        reason = None
        try:
            self._follow(job.id)
            if job.id in self._later:
                reason = "its work could not be saved, which is tried again"
        except OSError as error:
            reason = attemptfiles.one_line(str(error))
        if reason is not None:
            raise JobError(f"Job {job.id} was told to stop, but its end cannot be recorded yet: {reason}")

    def resume(
        self,
        job_id: str,
        message: str | None,
        agent: str | None = None,
        after_reset: bool = False,
    ) -> Job:
        """Queue a finished job for another attempt.

        With after_reset, a job that failed because the plan is used up waits in the queue
        until that has reset. Resuming such a job without it lets it start at once.

        For a team, the message is the answer if it asked something, and else has it planned
        again, with this agent in every role if one is given. Without a message, its unfinished
        agents go on. One of its agents is refused.

        A message gives the job a fresh limit, unless it is an answer.
        """
        start_at = None
        asked = self._jobs.job(job_id)
        _check_whole(asked, "Resume that one", "resume")
        if after_reset:
            # Before the lock, because it may have to ask the agent's program.
            used_up = self._resumer.used_up(asked) if asked.is_team else None
            start_at = waiting.start_after_reset(asked, agent, used_up)
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if after_reset and (job.state, job.finished_at) != (asked.state, asked.finished_at):
                raise JobError(f"Job {job_id} has changed meanwhile. Look at it: retep jobs {job_id}")
            is_waiting = _is_before_reset(job)
            if is_waiting and not job.is_team:
                asked_for = _both(job.next_message, message)
                is_fresh = message is not None
                return self._queue_again(job, ["queued"], asked_for, agent, None, start_at, is_fresh=is_fresh)
            if job.state not in RESUMABLE and not is_waiting:
                hint = ""
                if job.state == "cancelled" and job.changed_files and job.branch is not None:
                    hint = (
                        " To go on from its work:"
                        f" retep run {shlex.quote(job.project_name)} <task> --from {job.branch}"
                    )
                raise JobError(f"Job {job_id} is {job.state}, so it cannot be resumed.{hint}")
            if job.is_team:
                self._check_team(job, agent)
                self._resumer.resume(job, message, agent, start_at)
                self._wake.set()
                return self._jobs.job(job_id)
            # Nobody has worked on what was asked last if the plan was used up then.
            earlier = waiting.unanswered(job_id)
            profile = None
            is_fresh = message is not None and job.state != "needs_approval"
            if job.ending == limit.ENDING:
                is_fresh = True
                if job.next_message is not None or job.next_profile is not None:
                    # It was at its limit before an agent got what the person had said or granted.
                    earlier = job.next_message
                    profile = job.next_profile
            asked_for = _both(earlier, message)
            return self._queue_again(job, RESUMABLE, asked_for, agent, profile, start_at, is_fresh=is_fresh)

    def approve(self, job_id: str) -> Job:
        """Grant the profile a job asked for to one more attempt, and queue it.

        In a team, that is the attempt of the agent that asked. The agent itself is refused.
        """
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            _check_whole(job, "Approve that one", "approve")
            if job.state != "needs_approval":
                raise JobError(f"Job {job_id} is {job.state} and asks for no approval.")
            if job.is_team:
                self._check_team(job, None)
                self._resumer.approve(job, limit.is_reached(self._jobs, job, self._config))
                self._wake.set()
                return self._jobs.job(job_id)
            if job.report is None or job.report.requested_profile is None:
                raise JobError(
                    f"Job {job_id} asks for something only you can do. Do it, then resume the job."
                )
            if limit.is_reached(self._jobs, job, self._config):
                raise JobError(limit.NO_APPROVAL.format(id=job_id))
            profile = job.report.requested_profile
            return self._queue_again(job, ["needs_approval"], None, None, profile)

    def refuse(self, job_id: str) -> Job:
        """Deny what a job asked for. It ends as failed, with its work kept."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            _check_whole(job, "Refuse that one", "refuse")
            if job.is_team and job.state == "needs_approval":
                self._resumer.refuse(job)
                return self._jobs.job(job_id)
            # What it says of setup, or of files that an agent could read, still holds.
            note = jobwork.add_note(job.note, "Approval refused.")
            if not self._jobs.move(job_id, ["needs_approval"], "failed", note=note):
                raise JobError(f"Job {job_id} is {job.state} and asks for no approval.")
            return self._jobs.job(job_id)

    def discard(self, job_id: str) -> Job:
        """Set aside the worktree and branch of a job that has ended. Its record and diff stay.

        Those of a team's agents go with it. One of them alone is refused with a JobError while
        its team can go on, which would need it.
        """
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.parent_id is not None and self._jobs.job(job.parent_id).state not in TEAM_OVER:
                raise JobError(
                    f"Job {job_id} is part of job {job.parent_id}, which can still go on."
                    f" Discard that one: retep review {job.parent_id}"
                )
            if job.state not in [*RESUMABLE, "cancelled"]:
                raise JobError(f"Job {job_id} is {job.state}. Stop it first: retep stop {job_id}")
            if job.worktree is None:
                raise JobError(f"Job {job_id} has no work of its own to discard.")
            job = self._discard_one(job_id)
            if job.is_team:
                job = self._jobs.update_job(job_id, note=jobwork.add_note(job.note, self._discard_agents(job)))
            return job

    def _discard_agents(self, parent: Job) -> str:
        """Discard what the agents of a cancelled team have, and return a sentence on it."""
        left = []
        told = []
        names = copies.worker_names(self._jobs, parent)
        for child in self._jobs.all_children(parent.id):
            try:
                with self._lock_of(child.id):
                    child = self._stop_one(child.id)
                    if child.worktree is not None or child.branch is not None:
                        only_here = None
                        if child.worktree is not None and child.worktree.is_dir():
                            only_here = self._only_here(self._find_copy(child), self._project_of(child))
                        self._discard_one(child.id, only_here)
                        if only_here is None and child.worktree is None:
                            # The copy was put away already, maybe just before. Its note says it.
                            only_here = copies.told_before(child.note)
                        if only_here is not None and only_here.startswith((copies.ONLY_HERE, copies.UNREAD)):
                            told.append(f"{names[child.id]}: {only_here.partition(' Not looked into: ')[0]}")
                        # A branch may stay without an error, such as when the project was moved.
                        if child.branch is not None and jobwork.has_branch(self._project_of(child).path, child.branch):
                            left.append(f"the branch {child.branch} of job {child.id}")
            except (IsolationError, JobError) as error:
                left.append(f"job {child.id} ({attemptfiles.one_line(str(error)).rstrip('.')})")
        said = "The copies and branches of its agents went with it."
        if left:
            said = f"Left of its agents: {', '.join(left)}."
        return " ".join([said, *told])

    def _discard_one(self, job_id: str, only_here: str | None = None) -> Job:
        """Do what discard says for one job, whatever it is part of.

        only_here is what copies.only_here says of the copy of a team's agent, for its note.
        """
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            attempts = self._jobs.attempts(job_id)
            for attempt in attempts:
                _end_earlier(job, attempt)
            job = self._find_copy(job)
            has_work = job.parent_id is None or not jobinput.needs_setup(attempts)
            told = jobwork.discard(job, self._project_of(job).path, has_work)
            if only_here is not None:
                told = f"{only_here} {told}"
            # A cancelled job cannot be resumed, which would find its work gone.
            self._jobs.move(
                job_id,
                [job.state],
                "cancelled",
                worktree=None,
                branch=None,
                changed_files=[],
                note=jobwork.add_note(job.note, told),
            )
            return self._jobs.job(job_id)

    def clear_copy(self, job_id: str) -> Job:
        """Set aside the worktree of a finished job whose work is merged. All else stays."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            target, doubt = copies.set_aside(job, self._project_of(job))
            told = f"{NOTE_CLEARED} {jobwork.ASIDE.format(target)}"
            if doubt is not None:
                told += f" It changed while it was moved: {doubt}."
            note = jobwork.add_note(job.note, told)
            landed_at = job.landed_at
            if job.changed_files and not job.has_landed():
                # landing may not find it, and nothing is left to review.
                landed_at = time.time()
            return self._jobs.update_job(job_id, worktree=None, note=note, landed_at=landed_at)

    def events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        """Return a job's events with a number above after, in order."""
        self._jobs.job(job_id)
        result = []
        for attempt in self._jobs.attempts(job_id):
            folder = paths.attempt_folder(job_id, attempt.number)
            for record in attemptfiles.read_events(folder):
                if record["number"] > after:
                    record.pop("position")
                    result.append(JobEvent(**record))
        return result

    def last_events(self, job_id: str, number: int) -> list[JobEvent]:
        """Return the latest events of one attempt, in order, at the same cost however many it has."""
        result = []
        for record in attemptfiles.read_last_events(paths.attempt_folder(job_id, number)):
            record.pop("position")
            result.append(JobEvent(**record))
        return result

    # The background thread

    def _loop(self) -> None:
        while not self._closing.is_set():
            busy = True
            try:
                busy = self._look()
            except Exception:
                log.exception("looking at the jobs failed")
            self._wake.wait(POLL_SECONDS if busy else IDLE_SECONDS)
            self._wake.clear()

    def _look(self) -> bool:
        """Follow running jobs, launch waiting ones, and say whether any are left.

        Those that wait for a plan to reset do not count: a look now and then is enough. Nor do
        those whose team ended, but can go on: they wait for the person. A team waits as a whole.
        """
        for job in self._jobs.jobs_in(["running"]):
            if not job.is_team:
                self._attend(job.id, self._follow)
        teams = {}
        for job in self._jobs.jobs_in(AT_WORK):
            if job.is_team:
                teams[job.id] = job.plan_number
                if not self._closing.is_set() and not self._has_to_wait(job):
                    self._attend(job.id, self._look_at_team)
        for job in self._jobs.jobs_in(AT_WORK):
            if job.parent_id is not None and teams.get(job.parent_id) != job.plan_number:
                self._attend(job.id, self._stop_orphan)
        waits = 0
        for job in self._jobs.jobs_in(["queued"]):
            if self._has_to_wait(job):
                waits += 1
                continue
            if job.is_team:
                continue
            if self._agents_running() < self._config.max_jobs and not self._closing.is_set():
                self._attend(job.id, self._launch)
        has_put_away = self._put_next_copy_away()
        return len(self._jobs.jobs_in(AT_WORK)) > waits or has_put_away

    def _has_to_wait(self, job: Job) -> bool:
        """Say whether a job may not start now: before a reset, or without its team at work."""
        if _is_before_reset(job):
            return True
        if job.parent_id is None:
            return False
        parent = self._jobs.job(job.parent_id)
        is_earlier = job.plan_number != parent.plan_number
        return is_earlier or parent.state not in AT_WORK or _is_before_reset(parent)

    def _agents_running(self) -> int:
        """Return how many agents run. A team's own job is not one."""
        count = 0
        for job in self._jobs.jobs_in(["running"]):
            # An agent whose work waits to be saved has ended.
            if not job.is_team and job.id not in self._later:
                count += 1
        return count

    def _attend(self, job_id: str, action: Callable[[str], None]) -> None:
        """Do something for one job, so that its trouble never reaches the others.

        What goes wrong can hold what an agent wrote, so the log only gets where it did.
        """
        lock = self._lock_of(job_id)
        if not lock.acquire(blocking=False):
            return  # A request is busy with it. The next look comes soon.
        try:
            action(job_id)
            self._failures.pop(job_id, None)
            self._out_of_space.discard(job_id)
        except Exception as error:
            if _is_out_of_space(error):
                # This passes, and giving up would lose what the agent did.
                if job_id not in self._out_of_space:
                    self._out_of_space.add(job_id)
                    log.error("job %s waits for space on the disk: %s", job_id, attemptfiles.where(error))
                return
            log.error("job %s could not be handled: %s", job_id, attemptfiles.where(error))
            count = self._failures.get(job_id, 0) + 1
            self._failures[job_id] = count
            if count >= MAX_FAILURES:
                self._give_up(job_id, error)
        finally:
            lock.release()

    def _give_up(self, job_id: str, reason: Exception) -> None:
        """Free the slot of a job that keeps failing in Retep itself."""
        try:
            job = self._jobs.job(job_id)
            said = type(reason).__name__ if job.is_team else attemptfiles.one_line(str(reason))
            error = f"Retep could not handle this job: {said}"
            files = job.changed_files
            note = job.note
            attempts = self._jobs.attempts(job_id)
            ending = None
            if job.is_team:
                ending = "stuck"
                if job.worktree is not None:
                    # What was combined so far is worth a look, though nobody finished it.
                    files, note = jobwork.keep(job)
                    note = jobwork.add_note(note, GIVEN_UP_TEAM.format(job.branch))
            if job.state == "running" and attempts:
                number = attempts[-1].number
                folder = paths.attempt_folder(job_id, number)
                following = self._followings.get(job_id)
                supervisor = None
                if following is not None:
                    supervisor = following.supervisor
                try:
                    all_gone = attemptfiles.end_processes(folder, supervisor)
                    # An agent's output file is made as it starts.
                    if (folder / "output.jsonl").exists():
                        try:
                            files, note = self._save(job)
                        except IsolationError as problem:
                            note = jobwork.add_note(note, jobwork.not_saved(job, problem))
                    if not all_gone:
                        note = jobwork.add_note(note, LEFT_RUNNING)
                except Exception as problem:
                    log.error("the processes of job %s could not be stopped: %s", job_id, attemptfiles.where(problem))
                    note = "Its processes may not all be stopped, so its changes are not saved."
                _remove_short_folder(attempts[-1])
                try:
                    self._note_finish(self._following_of(job), "failed", error)
                except Exception:
                    log.exception("the end of job %s could not be noted", job_id)
                self._jobs.update_attempt(
                    job_id, number, state="finished", finished_at=time.time()
                )
            self._jobs.move(
                job_id,
                ["queued", "running"],
                "failed",
                error=error,
                error_by=RETEP,
                note=note,
                changed_files=files,
                ending=ending,
                finished_at=time.time(),
                **_nothing_next(),
            )
            waiting.settle(job_id, job.agent, None)
            self._failures.pop(job_id, None)
            self._stop_following(job_id)
        except Exception as problem:
            log.error("job %s could not be given up: %s", job_id, attemptfiles.where(problem))

    # Teams

    def _look_at_team(self, job_id: str) -> None:
        """Have the engine do what is next for a team, once the team has its copy."""
        parent = self._jobs.job(job_id)
        if parent.state not in AT_WORK:
            return
        self._engine.keep_to_limit(parent)
        if parent.error is not None:
            self._engine.look(parent)  # It only has to end, for which its copy may be broken.
            return
        if self._is_for_later(job_id):
            return
        try:
            if parent.state == "queued":
                parent = self._prepare(parent, self._project_of(parent))
            if parent.worktree is None:
                raise JobError(f"Job {job_id} has no copy of its own, so its agents cannot start.")
            _check_worktree(parent)
            parent = self._find_copy(parent)
            _heal(parent)
            self._engine.look(parent)
        except isolation.WorktreesBusy:
            return
        except (IsolationError, JobError) as error:
            if self._try_later(job_id, error):
                return
            parent = self._jobs.job(job_id)
            if parent.state == "queued":
                self._fail_queued(parent, error)
            else:
                self._engine.note_trouble(parent, error)
        self._later.pop(job_id, None)

    def _is_for_later(self, job_id: str) -> bool:
        """Say whether it is too early to try again what _try_later put off."""
        return job_id in self._later and time.monotonic() < self._later[job_id][1]

    def _try_later(self, job_id: str, error: Exception) -> bool:
        """Put off what a busy copy refused, or return False if it is no use to try it again.

        Each try can hold up the other jobs for seconds, so there are few, and not at each look.
        """
        if type(error) is not IsolationError or not error.passes:
            return False
        return self._put_off(job_id, LATER_SECONDS)

    def _put_off(self, job_id: str, seconds: float) -> bool:
        """Have something tried again later, or return False if it was tried often enough."""
        tries = self._later.get(job_id, (0, 0.0))[0] + 1
        if tries >= MOST_TRIES:
            return False
        self._later[job_id] = (tries, time.monotonic() + seconds)
        log.info("job %s waits, because its copy refused something", job_id)
        return True

    def _start_child(self, parent: Job, **fields) -> None:
        self._jobs.add_child(parent, now=time.time(), **fields)
        self._wake.set()

    def _again(
        self,
        child_id: str,
        round: int,
        reason: str,
        prompt: str,
        commit: str | None,
        agent: str | None = None,
        switched: str | None = None,
    ) -> None:
        """Queue one more attempt of a child, unless there was one for this round and reason.

        One from before the person last had it go on does not count.

        With a commit, its copy is brought there first. With an agent, that one goes on, and
        switched says why. If no agent can be started at all, such as one that is not installed any
        more, that is a failed attempt of the child, as in _launch.
        Raises IsolationError or JobError if something is wrong with its copy.
        """
        with self._lock_of(child_id):
            attempts = self._jobs.attempts(child_id)
            for attempt in since_resumed(attempts):
                if (attempt.round, attempt.reason) == (round, reason):
                    return
            child = self._jobs.job(child_id)
            if commit is not None:
                child = self._bring_forward(child_id, commit)
            _check_worktree(child)
            message, profile = None, None
            if reason in ("crash", "plan"):
                # It makes good for an attempt that may not have done what the person said.
                message = jobinput.unanswered(child, attempts)
                profile = child.next_profile
            child = replace(self._find_copy(child), prompt=prompt, switched=switched or child.switched)
            ended = ["succeeded", "failed"]
            try:
                self._queue_again(child, ended, message, agent, profile, round=round, reason=reason)
            except JobError as error:
                # If Retep ends in between, the launch fails for the same reason.
                self._jobs.queue_child(
                    child_id, ended, prompt=prompt, next_round=round, next_reason=reason,
                    next_agent=agent, next_message=message, next_profile=profile, ending=None,
                )
                self._fail_queued(self._jobs.job(child_id), error)

    def _prepare_agent(
        self, child_id: str, message: str | None, profile: str | None, agent: str | None, switched: str | None
    ) -> tuple[str, list[str], dict]:
        """Make an agent of a team that has ended ready for another attempt in the same round.

        Returns what JobStore.set_to_work takes to queue it. Until then nothing that is stored says
        so. With an agent, that one goes on, and switched says why if it is not the same as before.
        """
        with self._lock_of(child_id):
            child = self._jobs.job(child_id)
            if child.worktree is not None and not get_role(child.role).keeps_changes:
                # Or it would look at what it had changed itself.
                child = self._bring_forward(child_id, child.base_commit)
            if switched is not None:
                child = replace(child, prompt=briefs.taken_over(child.prompt, child), switched=switched)
            return child_id, [child.state], self._next_attempt(child, message, agent, profile)

    def _check_team(self, parent: Job, agent: str | None) -> None:
        """Raise JobError unless a team can go on, with this agent if one is given."""
        self._check_allowed(self._project_of(parent), parent.profile)
        if agent is not None:
            _usable_agent(agent)
        _check_worktree(parent)

    def _stop_at_limit(self, job_id: str) -> None:
        """Have a running agent end, because its job has used all the tokens it may.

        This does not wait for it. A later look records the end and saves its work.
        """
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state != "running" or job.id in self._later:
                return  # In the second case only its work is still to be saved.
            following = self._following_of(job)
            folder = paths.attempt_folder(job_id, following.attempt.number)
            if not (folder / "result.json").exists():
                self._note_limit(following, folder)
            self._follow(job_id)

    def _note_limit(self, following: _Following, folder: Path) -> None:
        """Have an attempt end as stopped at the limit, whoever records its end."""
        following.limit_reached = True
        try:
            (folder / attemptfiles.LIMIT_MARK).touch()
        except OSError:
            log.exception("that job %s reached its limit could not be noted", following.attempt.job_id)

    def _stop_orphan(self, child_id: str) -> None:
        """End an agent whose team is over, such as when Retep ended while it stopped the team.

        The same goes for one of an earlier plan.

        One that is queued stays so if the team can go on, and is launched then.
        """
        child = self._jobs.job(child_id)
        parent = self._jobs.job(child.parent_id)
        is_earlier = child.plan_number != parent.plan_number
        if is_earlier or parent.state in TEAM_OVER or (parent.state not in AT_WORK and child.state == "running"):
            self._stop_one(child_id)

    def _heal_team(self, job_id: str) -> None:
        """Settle what was cut off in the copies of a team, but for those that are in use."""
        copies_of_team = [self._jobs.job(job_id)]
        for child in self._jobs.children(job_id):
            if child.state != "running" and not jobinput.needs_setup(self._jobs.attempts(child.id)):
                copies_of_team.append(child)
        for job in copies_of_team:
            try:
                _heal(job)
            except IsolationError:
                # Whoever needs the copy next runs into the same, and then the team ends as stuck.
                log.warning("the copy of job %s could not be settled", job.id)

    def _put_next_copy_away(self) -> bool:
        """Put one copy away that a team left behind, and say whether there was one.

        One at each look, because saving a large copy first can take seconds.
        """
        for child in self._jobs.copies_of_ended_teams():
            if child.id not in self._put_away and not self._closing.is_set():
                self._attend(child.id, self._put_copy_away)
                return True
        return False

    def _put_copy_away(self, child_id: str) -> None:
        """Set aside the copy of a child whose team cannot go on with it. Its branch stays."""
        # Once, or a copy that has to stay would be looked through again and again.
        self._put_away.add(child_id)
        job = self._jobs.job(child_id)
        attempts = self._jobs.attempts(child_id)
        for attempt in attempts:
            _end_earlier(job, attempt)
        if not job.worktree.is_dir():
            # Retep ended just after it was moved.
            note = jobwork.add_note(job.note, "Its copy was set aside.")
            self._jobs.update_job(child_id, worktree=None, note=note)
            return
        job = self._find_copy(job)
        if not jobinput.needs_setup(attempts):
            try:
                _, note = self._save(job)
            except IsolationError as error:
                note = jobwork.add_note(job.note, jobwork.not_saved(job, error))
                self._jobs.update_job(child_id, note=note)
                return
            job = self._jobs.update_job(child_id, note=note)
        project = self._project_of(job)
        only_here = self._only_here(job, project)
        try:
            target = isolation.set_aside(jobwork.workspace_of(job), project.path)
        except IsolationError as error:
            log.warning("the copy of job %s stays: %s", child_id, attemptfiles.where(error))
            return
        note = job.note
        if only_here is not None:
            note = jobwork.add_note(note, only_here)
        note = jobwork.add_note(note, jobwork.ASIDE.format(target))
        self._jobs.update_job(child_id, worktree=None, note=note)

    def _only_here(self, job: Job, project: Project) -> str | None:
        """Say what only the copy of a team's agent has, before it is moved, or return None."""
        if not get_role(job.role).keeps_changes:
            return None
        try:
            return copies.only_here(job, project)
        except (GitError, OSError) as error:
            log.warning("what git ignores in the copy of job %s is unknown: %s", job.id, attemptfiles.where(error))
            return copies.UNREAD

    # Before an attempt

    def _lock_of(self, job_id: str) -> threading.RLock:
        return self._locks.setdefault(job_id, threading.RLock())

    def _project_named(self, name: str) -> Project:
        project = jobinput.project_named(self._store.projects(), name)
        if project is None:
            raise JobError(f"There is no project named {name}.")
        return project

    def _project_of(self, job: Job) -> Project:
        for project in self._store.projects():
            if project.id == job.project_id:
                return project
        raise JobError(f"Retep no longer knows the project {job.project_name}.")

    def _check_allowed(self, project: Project, profile: str) -> None:
        """Raise JobError unless agents may work in this project with this profile."""
        if project.missing:
            raise JobError(
                f"{project.name} is missing from {project.path}. If it was moved:"
                f" retep projects relink {shlex.quote(project.name)} <new folder>"
            )
        if project.hidden:
            raise JobError(f"{project.name} is not among the projects found now.")
        if not self._jobs.permission(project.id)[0]:
            raise JobError(
                f"Agents may not run in {project.name} yet."
                f" Allow it with: retep projects allow {project.name}"
            )
        if profile not in PROFILES:
            raise JobError(f"There is no profile {profile}. Use one of: {', '.join(PROFILES)}.")
        if project.kind == "folder" and profile != "read":
            raise JobError(f"{project.name} has no repository, so it allows only the profile read.")

    def _queue_again(
        self,
        job: Job,
        from_states: list[str],
        message: str | None,
        agent_name: str | None,
        profile: str | None,
        start_at: float | None = None,
        round: int | None = None,
        reason: str | None = None,
        is_fresh: bool = False,
    ) -> Job:
        """Queue another attempt, keeping what it is to use on the job itself.

        It does not start before start_at, which is for a job whose plan is used up. round and
        reason are for an agent of a team that is at work. Without a round, it goes on with the one
        it had. With is_fresh, the tokens used so far no longer count for the limit of a job with
        one agent.
        """
        changes = self._next_attempt(job, message, agent_name, profile, round, reason, is_fresh)
        if start_at is not None:
            # First, so that the job is never in the queue without it.
            waiting.set_start(job.id, start_at)
        if job.parent_id is None:
            self._jobs.move(job.id, from_states, "queued", **changes)
        else:
            self._jobs.queue_child(job.id, from_states, **changes)
        if start_at is None:
            # Last, or a job that waits could start without the message.
            waiting.set_start(job.id, None)
        self._wake.set()
        return self._jobs.job(job.id)

    def _next_attempt(
        self,
        job: Job,
        message: str | None,
        agent_name: str | None,
        profile: str | None,
        round: int | None = None,
        reason: str | None = None,
        is_fresh: bool = False,
    ) -> dict:
        """Return what to change in a job as it is queued again. The rest is as in _queue_again."""
        project = self._project_of(job)
        self._check_allowed(project, profile or job.profile)
        agent = _usable_agent(agent_name or job.agent)
        _check_fits(agent, project)
        _check_worktree(job)
        job = self._find_copy(job)
        note = None
        attempts = self._jobs.attempts(job.id)
        if profile is None and waiting.ended_so(job.id) and attempts[-1].profile != job.profile:
            note = NOTE_APPROVED_ONCE.format(attempts[-1].profile, job.profile)
        for attempt in attempts:
            _end_earlier(job, attempt)
        if attempts and jobinput.session_to_continue(attempts, agent.name) is None:
            note = jobwork.add_note(note, NOTE_NEW_SESSION.format(agent.name))
        model = job.model
        if model is not None and agent.name != job.agent:
            note = jobwork.add_note(note, NOTE_OTHER_MODEL.format(model, job.agent, agent.name))
            model = None
        # Setup does not run a second time, so the note goes on saying that it failed or was left out.
        note = _without_setup(note, job, attempts)
        note = _with_left_out(note, jobinput.left_out_setup(attempts))
        changes = {
            "agent": agent.name,
            "model": model,
            "error": None,
            "error_by": None,
            "note": note,
            "finished_at": None,
            "next_message": message,
            "next_agent": agent.name,
            "next_profile": profile,
            "ending": None,
        }
        if is_fresh and attempts:
            changes["limit_from"] = attempts[-1].number + 1
        if job.parent_id is not None:
            if round is None:
                round = attempts[-1].round if attempts else job.next_round
            changes.update(prompt=job.prompt, next_round=round, next_reason=reason, switched=job.switched)
        return changes

    def _fail_queued(self, job: Job, error: Exception) -> Job:
        """End a job that cannot be launched. No attempt was made, but for a child it counts as one."""
        reason = attemptfiles.one_line(str(error))
        log.warning("job %s cannot start: %s", job.id, attemptfiles.where(error))
        if job.parent_id is not None:
            agent = job.next_agent or job.agent
            waiting.settle(job.id, agent, None)  # Whatever ended the attempt before, it was not this.
            self._jobs.fail_launch(job.id, agent, job.next_profile or job.profile, reason, time.time())
            self._wake.set()
            return self._jobs.job(job.id)
        self._jobs.move(
            job.id,
            ["queued"],
            "failed",
            error=reason,
            error_by=RETEP,
            finished_at=time.time(),
            **_nothing_next(),
        )
        return self._jobs.job(job.id)

    def _settle_start(self, job: Job, project: Project) -> Job:
        """Record where a new job in a repository starts, which its copy may have to wait for."""
        if project.kind == "folder":
            return job
        return self._jobs.update_job(job.id, **asdict(isolation.find_start(project, job.from_ref)))

    def _prepare(self, job: Job, project: Project) -> Job:
        """Make sure a job in a repository has its worktree.

        A child's is made where its parent started, and its own base_commit stays: that is where
        the supervisor brings the copy after setup.
        """
        if project.kind == "folder" or job.worktree is not None:
            return job
        from_ref = job.from_ref
        parent = None
        start = None
        if job.parent_id is not None:
            parent = self._parent_of(job)
            from_ref = parent.base_commit
        elif job.base_commit is not None:  # None in a job that an older Retep queued.
            start = isolation.Start(job.base_ref, job.base_commit, job.uncommitted)
        mark = paths.job_folder(job.id) / COPY_MARK
        if mark.exists():
            # Retep ended before it could record the copy, so nobody has used it.
            isolation.discard_unused(project, job.id, COPY_SECONDS, start)
        mark.touch()
        try:
            workspace = isolation.create(project, job.id, from_ref, COPY_SECONDS, start)
        except IsolationError:
            mark.unlink()  # A refused copy leaves nothing behind.
            raise
        if parent is not None:
            workspace = replace(workspace, base_ref=parent.base_ref, base_commit=job.base_commit)
        note = jobwork.warnings(workspace)
        if job.note is not None:
            note = jobwork.add_note(note, job.note)
        job = self._jobs.update_job(
            job.id,
            worktree=workspace.path,
            branch=workspace.branch,
            base_ref=workspace.base_ref,
            base_commit=workspace.base_commit,
            common_dir=workspace.common_dir,
            git_dir=workspace.git_dir,
            uncommitted=workspace.uncommitted,
            note=note,
        )
        mark.unlink()
        return job

    def _parent_of(self, child: Job) -> Job:
        """Return the job that a child belongs to, or raise JobError if none can start from it."""
        parent = self._jobs.job(child.parent_id)
        # Without it, a copy would be made of whatever is checked out now.
        if parent.base_commit is None or child.base_commit is None:
            raise JobError(f"Job {parent.id} has no copy of its own, so its agents cannot start.")
        return parent

    def _first_steps(
        self, child: Job, project: Project, attempts: list[Attempt]
    ) -> tuple[str | None, str | None, dict]:
        """Return the setup command of a child, why it is left out, and start_at of launch.json.

        For a copy in which no agent has worked. Setup sees only the commit that the parent
        started from, and may run there exactly if it may for the parent.
        """
        parent = self._parent_of(child)
        first = replace(child, base_commit=parent.base_commit, setup_commit=parent.setup_commit)
        workspace = jobwork.workspace_of(first)
        command = None
        left_out = None
        if get_role(child.role).needs_setup and not jobinput.setup_ended(attempts):
            command, left_out = self._setup_command(first, project)
        if command is not None and attempts:
            # An earlier attempt may have ended during setup, or with the team's work in place.
            aside = paths.attempt_folder(child.id, attempts[-1].number)
            try:
                isolation.bring_after_setup(workspace, workspace.base_commit, aside)
            except IsolationError as error:
                raise IsolationError(
                    f"{attemptfiles.NOT_STARTED}the copy at {workspace.path} could not be put back"
                    f" for setup. {error}"
                ) from error
        start_at = {"workspace": isolation.as_text(workspace), "commit": child.base_commit}
        return command, left_out, start_at

    def _bring_forward(self, job_id: str, commit: str) -> Job:
        """Have the next attempt of a child start at a commit, such as the newly combined work.

        Call it before the attempt is queued, and again if Retep ended meanwhile. What an
        agent did in the copy has to be committed, or this raises IsolationError. But if the
        changes of its role are dropped, all that it left is moved out of the way. If none has
        worked there yet, the copy stays as it is, because setup may still have to run in it,
        and the supervisor brings it there afterwards.
        """
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state == "running":
                raise JobError(f"Job {job_id} is running, so its copy stays as it is.")
            _check_worktree(job)
            job = self._find_copy(job)
            attempts = self._jobs.attempts(job_id)
            for attempt in attempts:
                _end_earlier(job, attempt)
            if not jobinput.needs_setup(attempts):
                made = jobinput.made_by_setup(job_id)
                aside = paths.attempt_folder(job_id, attempts[-1].number)
                bring = isolation.bring_on
                if not get_role(job.role).keeps_changes:
                    bring = isolation.bring_back
                bring(jobwork.workspace_of(job), commit, made, aside)
            return self._jobs.update_job(job_id, base_commit=commit)

    def _find_copy(self, job: Job) -> Job:
        """Return a job whose git data is where its project is now, if that was moved."""
        if job.worktree is None or job.git_dir.is_dir():
            return job
        moved = isolation.follow_move(self._project_of(job), jobwork.workspace_of(job))
        return self._jobs.update_job(job.id, common_dir=moved.common_dir, git_dir=moved.git_dir)

    def _save(self, job: Job) -> tuple[list[str], str | None]:
        """Save what an agent did, as jobwork.save, also if the project was moved meanwhile."""
        try:
            job = self._find_copy(job)
        except (IsolationError, JobError):
            pass  # Saving will fail, and says why.
        return jobwork.save(job)

    def _setup_command(self, job: Job, project: Project) -> tuple[str | None, str | None]:
        """Return the command to run before the agent, and why it is left out if it is.

        This is the only place that lets setup run. It goes by the commit that the job starts
        from. A job that nobody watches is refused instead, which raises IsolationError.
        """
        command = self._jobs.permission(project.id)[1]
        if command is None or job.base_commit is None:
            return None, None
        if job.origin in UNWATCHED:
            jobwork.check_reviewed(job, project.path)
            return command, None
        reason = jobwork.why_no_setup(job, project.path)
        if reason is not None:
            return None, reason
        return command, None

    def _note_left_out(self, job: Job, reason: str | None) -> Job:
        """Have a job's note say why setup is left out, or no longer say so."""
        note = _with_left_out(job.note, reason)
        if note == job.note:
            return job
        return self._jobs.update_job(job.id, note=note)

    def _launch(self, job_id: str) -> None:
        """Start the next attempt of a queued job. The database knows of it first."""
        job = self._jobs.job(job_id)
        if job.state != "queued" or self._has_to_wait(job):
            return
        if job.parent_id is None and limit.is_reached(self._jobs, job, self._config):
            # What the person said or granted stays on the job, for when they allow more.
            waiting.settle(job_id, job.agent, None)
            self._jobs.move(
                job_id,
                ["queued"],
                "failed",
                ending=limit.ENDING,
                error=limit.STOPPED,
                error_by=RETEP,
                finished_at=time.time(),
            )
            return
        if job.parent_id is not None:
            if self._engine.is_held(self._jobs.job(job.parent_id)):
                return  # The team was stopped just now, or waits for those that run, and then ends.
        if self._is_for_later(job_id):
            return
        profile = job.next_profile or job.profile
        try:
            # Much may have changed while the job waited.
            project = self._project_of(job)
            self._check_allowed(project, profile)
            agent = _usable_agent(job.next_agent or job.agent)
            job = self._prepare(job, project)
            _check_worktree(job)
            job = self._find_copy(job)
            folder = job.worktree
            denied = []
            if folder is None:
                folder = project.path
                denied = jobinput.secret_files(folder)
                denied.extend(jobinput.nested_projects(project, self._store.projects()))
            attempts = self._jobs.attempts(job_id)
            setup = None
            start_at = None
            # Setup would change the person's own files in a folder without a worktree.
            if job.worktree is not None and jobinput.needs_setup(attempts):
                if job.parent_id is None:
                    command, left_out = self._setup_command(job, project)
                else:
                    command, left_out, start_at = self._first_steps(job, project, attempts)
                setup = jobinput.setup_launch(command, job.worktree)
                job = self._note_left_out(job, left_out)
            else:
                left_out = jobinput.left_out_setup(attempts)
                if job.parent_id is not None:
                    _heal(job)
            session = jobinput.session_to_continue(attempts, agent.name)
            notes = self._jobs.memories_for(project.id)
            prompt = jobinput.build_prompt(job, project, folder, attempts, session, notes, left_out)
            (paths.job_folder(job_id) / "prompt.md").write_text(job.prompt, encoding="utf-8")
        except isolation.WorktreesBusy:
            return  # It stays in the queue. The next look comes soon.
        except Exception as error:
            if not self._try_later(job_id, error):
                self._later.pop(job_id, None)
                self._fail_queued(job, error)
            return
        self._later.pop(job_id, None)
        attempt = self._jobs.add_attempt(job_id, agent.name, profile, prompt, time.time())
        following = self._following_of(self._jobs.job(job_id))
        try:
            attempt_folder = paths.attempt_folder(job_id, attempt.number)
            schema = attempt_folder / "schema.json"
            result = None if job.role is None else get_role(job.role).result_schema()
            schema.write_text(json.dumps(base.report_schema(result)), encoding="utf-8")
            mark = attempt_folder / processes.SANDBOX_MARK
            mark.mkdir()
            launch = agent.launch(
                base.LaunchRequest(
                    workspace=folder,
                    temporary=_temporary_folder(agent, job_id),
                    common_dir=job.common_dir,
                    profile=profile,
                    schema=schema,
                    session_id=session,
                    denied=denied,
                    mark=mark,
                    model=job.model,
                )
            )
            contents = {
                "setup": setup, "agent": asdict(launch), "folder": str(folder), "message": job.next_message,
                "left_out": left_out,
                "tokens_before": self._tokens_before(following, attempt_folder, session),
                "start_at": start_at,
            }
            (attempt_folder / "prompt.txt").write_text(prompt, encoding="utf-8")
            (attempt_folder / "launch.json").write_text(json.dumps(contents), encoding="utf-8")
            chosen = f" ({job.model})" if job.model is not None else ""
            started = f"Attempt {attempt.number} with {agent.name}{chosen}, profile {profile}"
            begun = [(_event("started", started, {}), 0)]
            if setup is not None:
                begun.append((_event("setup_started", redact(setup["command"][-1]), {}), 0))
            self._add_events(following, begun)
            following.supervisor = processes.start_supervisor(attempt_folder)
            self._jobs.update_attempt(job_id, attempt.number, state="running", session_id=session)
        except Exception as error:
            log.exception("job %s could not be launched", job_id)
            folder = paths.attempt_folder(job_id, attempt.number)
            all_gone = attemptfiles.end_processes(folder, following.supervisor)
            reason = f"The attempt could not be started: {attemptfiles.one_line(str(error))}"
            trouble = None if all_gone else LEFT_RUNNING
            job = self._jobs.job(job_id)
            self._record_end(job, following, "failed", reason, None, False, trouble)

    # While an attempt runs

    def _following_of(self, job: Job) -> _Following:
        """Return what is known of a running job's latest attempt, from its files if need be."""
        attempts = self._jobs.attempts(job.id)
        attempt = attempts[-1]
        known = self._followings.get(job.id)
        if known is not None and known.attempt.number == attempt.number:
            return known
        latest = paths.attempt_folder(job.id, attempt.number)
        attemptfiles.drop_unfinished_line(latest / "events.jsonl")
        following = _Following(attempt, None, 0, 0, False, False)
        for earlier in attempts:
            for record in attemptfiles.read_events(paths.attempt_folder(job.id, earlier.number)):
                following.last_number = record["number"]
                if earlier.number == attempt.number:
                    following.position = record["position"]
                    if record["kind"] == "setup":
                        following.setup_noted = True
                    if record["kind"] == "finished":
                        following.finish_noted = True
        self._followings[job.id] = following
        return following

    def _follow(self, job_id: str) -> None:
        """Take in what a running attempt did since the last look, and its end."""
        job = self._jobs.job(job_id)
        if job.state != "running" or self._is_for_later(job_id):
            return
        following = self._following_of(job)
        folder = paths.attempt_folder(job_id, following.attempt.number)
        # In this order, because a supervisor records the result just before it ends.
        alive = attemptfiles.is_followed(folder, following.supervisor)
        result = attemptfiles.read_json(folder / "result.json")
        all_gone = True
        stopping = _is_stopped(following, folder) or _is_limited(following, folder)
        if result is None and alive and not stopping:
            state = attemptfiles.read_json(folder / "process.json")
            if state is not None and state["stage"] == "agent":
                self._note_setup(following, folder, 0)
                self._read_output(following, folder, False)
                self._count_tokens(following, folder, False)
            if job.parent_id is not None or not limit.is_reached(self._jobs, job, self._config):
                return
            self._note_limit(following, folder)
            stopping = True
        if result is None and alive and not _is_stopped(following, folder) and stopping:
            if self._is_ending(following, folder):
                return  # A later look finds it ended. Others that are at the limit are told meanwhile.
        if result is None and stopping:
            if following.supervisor is None:
                attemptfiles.prevent_late_start(folder)
            all_gone = attemptfiles.end_processes(folder, following.supervisor)
            result = attemptfiles.read_json(folder / "result.json")
        elif result is None:
            if following.supervisor is None and attemptfiles.prevent_late_start(folder):
                return  # It had started after all. The next look follows it.
            all_gone = attemptfiles.end_processes(folder, following.supervisor)
        self._finish(job, following, folder, result, all_gone)

    def _is_ending(self, following: _Following, folder: Path) -> bool:
        """Tell an attempt once to end, and say whether it still has time for that."""
        if following.end_by is None:
            if not attemptfiles.ask_to_end(folder, following.supervisor):
                return False
            following.end_by = time.monotonic() + attemptfiles.STOP_SECONDS
        return time.monotonic() < following.end_by

    def _note_setup(self, following: _Following, folder: Path, exit_code: int | None) -> None:
        """Add the event for the setup command, once, if there was one.

        If it failed and the agent goes on, the job's note says so from now on. exit_code counts only for a setup whose end setup.json does not tell.
        """
        if following.setup_noted:
            return
        launch = attemptfiles.read_json(folder / "launch.json")
        if launch is not None and launch["setup"] is not None:
            command = redact(launch["setup"]["command"][-1])
            ended = attemptfiles.read_json(folder / "setup.json")
            if ended is not None:
                exit_code = ended["exit_code"]
            # Before the event, which keeps this from being done again after a restart.
            self._note_without_setup(following.attempt.job_id)
            event = _event("setup", command, {"exit_code": exit_code})
            self._add_events(following, [(event, 0)])
        elif launch is not None and launch.get("start_at") is not None:
            # Setup may have failed in an earlier attempt, and this one goes on without it.
            self._note_without_setup(following.attempt.job_id)
        following.setup_noted = True

    def _note_without_setup(self, job_id: str) -> None:
        job = self._jobs.job(job_id)
        note = _without_setup(job.note, job, self._jobs.attempts(job_id))
        if note != job.note:
            self._jobs.update_job(job_id, note=note)

    def _read_output(self, following: _Following, folder: Path, ended: bool) -> None:
        """Turn new lines of output into events. The last line may be unfinished before the end."""
        attempt = following.attempt
        agent = base.get_agent(attempt.agent)
        position = following.position
        try:
            with open(folder / "output.jsonl", "rb") as handle:
                handle.seek(position)
                content = handle.read()
        except FileNotFoundError:
            return
        found = []
        # Unlike splitlines, this ends lines only at a newline.
        for line in io.BytesIO(content):
            if not line.endswith(b"\n") and not ended:
                break
            position += len(line)
            text = line.decode("utf-8", errors="replace")
            try:
                session = agent.session_id(text)
                events = agent.read_line(text)
            except Exception:
                log.exception("a line of job %s could not be read", attempt.job_id)
                continue
            if session is not None:
                self._jobs.update_attempt(attempt.job_id, attempt.number, session_id=session)
            for event in events:
                found.append((event, position))
        self._add_events(following, found)
        following.position = position

    def _tokens_before(
        self, following: _Following, folder: Path, session: str | None
    ) -> dict | None:
        """Return the total of a session that an attempt is to continue, just before it starts."""
        agent = base.get_agent(following.attempt.agent)
        if session is None or not agent.counts_whole_session:
            return None
        try:
            total = agent.tokens(folder / "output.jsonl", session, False)
        except Exception as error:
            self._note_uncounted(following, error)
            return None
        return None if total is None else asdict(total)

    def _count_tokens(self, following: _Following, folder: Path, ended: bool) -> None:
        """Store what an attempt has used so far. A count that fails never hurts the job."""
        now = time.monotonic()
        if not ended and now < following.tokens_due:
            return
        following.tokens_due = now + TOKEN_SECONDS
        # If the last look fails, the number from while it ran stays: too low, but the best known.
        try:
            is_counted = self._store_tokens(following.attempt.job_id, folder, ended)
        except Exception as error:
            # Whatever it is, also of the database: the outcome is still to be recorded.
            self._note_uncounted(following, error)
            return
        if ended and not is_counted:
            self._note_uncounted(following)

    def _store_tokens(self, job_id: str, folder: Path, ended: bool) -> bool:
        """Store what a job's last attempt has used, and say whether that could be told."""
        # Read again, because its session is known only since it runs.
        attempts = self._jobs.attempts(job_id)
        attempt = attempts[-1]
        used = _tokens_used(attempts, folder, ended)
        if used is None:
            return False
        if not ended and attempt.new_tokens is not None:
            used = Tokens(max(used.new, attempt.new_tokens), max(used.cached, attempt.cached_tokens))
        if used != Tokens(attempt.new_tokens, attempt.cached_tokens):
            self._jobs.update_attempt(
                job_id, attempt.number, new_tokens=used.new, cached_tokens=used.cached
            )
        return True

    def _note_uncounted(self, following: _Following, error: Exception | None = None) -> None:
        """Log, once for an attempt, that its tokens could not be counted, and why if it is known."""
        if not following.tokens_trouble_noted:
            following.tokens_trouble_noted = True
            log.warning(
                "the tokens of job %s could not be counted", following.attempt.job_id, exc_info=error
            )

    def _add_events(
        self, following: _Following, events: list[tuple[base.ParsedEvent, int]]
    ) -> None:
        """Append events, each with the position in the output after the line it came from.

        The position lets a restarted Retep go on without repeating or missing an event.
        """
        if not events:
            return
        attempt = following.attempt
        number = following.last_number
        lines = []
        for event, position in events:
            number += 1
            record = asdict(
                JobEvent(number, attempt.number, time.time(), event.kind, event.text, event.data)
            )
            record["position"] = position
            lines.append(json.dumps(record) + "\n")
        file = paths.attempt_folder(attempt.job_id, attempt.number) / "events.jsonl"
        with open(file, "a", encoding="utf-8") as handle:
            handle.write("".join(lines))
        following.last_number = number

    # After an attempt

    def _finish(
        self,
        job: Job,
        following: _Following,
        folder: Path,
        result: dict | None,
        all_gone: bool,
    ) -> None:
        """Record how an attempt ended. result is None if nobody saw it end.

        all_gone says whether what Retep itself had to stop has ended.

        Retep may itself end at any point in here, and then all of it is done again.
        """
        stage = None
        exit_code = None
        recorded = result or attemptfiles.read_json(folder / "process.json")
        if recorded is not None:
            stage = recorded["stage"]
        if stage == "agent":
            self._note_setup(following, folder, 0)
            job = self._jobs.job(job.id)  # Its note may be new.
            self._read_output(following, folder, True)
            self._count_tokens(following, folder, True)
        elif stage == "setup":
            if result is not None:
                exit_code = result["exit_code"]
            self._note_setup(following, folder, exit_code)
        report = None
        said = None
        used_up = None
        if stage == "agent" and result is not None:
            report = attemptfiles.read_report(following.attempt, folder)
            if report is None:
                said = attemptfiles.read_failure(following.attempt, folder)
                used_up = attemptfiles.read_used_up(following.attempt, folder)
        is_stopped = _is_stopped(following, folder)
        is_limited = _is_limited(following, folder)
        state, error, is_own = attemptfiles.outcome(folder, result, report, is_stopped or is_limited, said)
        ending = None
        if state == "cancelled" and not is_stopped:
            state = "failed"
            error = limit.STOPPED
            ending = limit.ENDING
        if state != "failed" or ending is not None:
            used_up = None  # Such as one that was stopped.
        if used_up is not None:
            error = waiting.sentence(following.attempt.agent, used_up)
            is_own = True
        trouble = None
        if not all_gone:
            trouble = LEFT_RUNNING
        elif result is not None and result["error"] is not None:
            # A failure without a report already names it.
            if report is not None or result["stopped"]:
                trouble = attemptfiles.one_line(result["error"])
        self._record_end(
            job, following, state, error, report, stage == "agent", trouble, used_up, is_own, ending
        )

    def _record_end(
        self,
        job: Job,
        following: _Following,
        state: str,
        error: str | None,
        report: Report | None,
        agent_ran: bool,
        trouble: str | None,
        used_up: UsedUp | None = None,
        is_own: bool = True,
        ending: str | None = None,
    ) -> None:
        """Save the work, then the outcome. The job's state comes last, after its events.

        If the work cannot be saved, nothing is recorded yet, and a later look does all of it
        again, from the attempt's files. After a few tries the job ends without, but not as done.
        trouble is a sentence for the job's note. is_own says that error is all Retep's words.
        """
        note = job.note
        files = job.changed_files
        if agent_ran:
            try:
                files, note = self._save(job)
            except IsolationError as problem:
                log.error("the work of job %s could not be saved: %s", job.id, attemptfiles.where(problem))
                if self._put_off(job.id, LATER_SECONDS if problem.passes else SAVE_SECONDS):
                    return
                unsaved = jobwork.not_saved(job, problem)
                note = jobwork.add_note(note, unsaved)
                if state == "succeeded" and _is_needed(job, following.attempt):
                    # It must not pass for an agent that changed nothing. The next attempt saves both.
                    state = "failed"
                    error = unsaved
                    is_own = True
            self._later.pop(job.id, None)
        if trouble is not None:
            note = jobwork.add_note(note, trouble)
        if report is not None:
            file = paths.job_folder(job.id) / "report.json"
            try:
                file.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
            except OSError:
                # Only a copy: the database gets the report too.
                log.exception("the report of job %s could not be copied", job.id)
        message = None
        if used_up is not None:
            launch = attemptfiles.read_json(paths.attempt_folder(job.id, following.attempt.number) / "launch.json")
            message = None if launch is None else launch.get("message")
            self._plans.note_used_up(following.attempt.agent, used_up.resets_at)
        waiting.settle(job.id, following.attempt.agent, used_up, message)
        self._note_finish(following, state, error)
        error_by = None
        if error is not None:
            error_by = RETEP if is_own else following.attempt.agent
        # While the job still counts as running, so that this is done again if Retep ends here.
        _remove_short_folder(following.attempt)
        now = time.time()
        self._jobs.update_attempt(
            job.id, following.attempt.number, state="finished", finished_at=now
        )
        self._jobs.move(
            job.id,
            ["running"],
            state,
            ending=ending,
            report=report,
            error=error,
            error_by=error_by,
            note=note,
            changed_files=files,
            finished_at=now,
        )
        self._stop_following(job.id)
        self._wake.set()

    def _stop_following(self, job_id: str) -> None:
        """Drop all that was only known while an attempt ran."""
        following = self._followings.pop(job_id, None)
        if following is not None:
            attempt = following.attempt
            output = paths.attempt_folder(job_id, attempt.number) / "output.jsonl"
            base.get_agent(attempt.agent).forget(output)

    def _note_finish(self, following: _Following, state: str, error: str | None) -> None:
        """Add the event for the end of the attempt, once."""
        if following.finish_noted:
            return
        event = _event("finished", error or FINISHED[state], {"state": state})
        self._add_events(following, [(event, following.position)])
        following.finish_noted = True


def _needs_short_folder(agent: base.Agent, job_id: str) -> bool:
    """Say whether the usual temporary folder of a job has too long a path for an agent."""
    longest = agent.longest_temporary
    return longest is not None and paths.temporary_length(job_id) > longest


def _temporary_folder(agent: base.Agent, job_id: str) -> Path:
    """Return the temporary folder for the next attempt of a job, creating it."""
    if _needs_short_folder(agent, job_id):
        return paths.short_temporary_folder(job_id)
    return paths.temporary_folder(job_id)


def _remove_short_folder(attempt: Attempt) -> None:
    """Remove the short temporary folder of an attempt that is over, if it had one."""
    try:
        if _needs_short_folder(base.get_agent(attempt.agent), attempt.job_id):
            paths.remove_short_temporary_folder(attempt.job_id)
    except (OSError, RuntimeError, ValueError) as error:
        # The result matters more, and macOS clears old files there.
        where = attemptfiles.where(error)
        log.error("the temporary folder of job %s could not be removed: %s", attempt.job_id, where)


def _heal(job: Job) -> None:
    """Settle a move of files in a job's copy that was cut off, or raise IsolationError."""
    if job.worktree is not None:
        isolation.heal(jobwork.workspace_of(job))


def _is_stopped(following: _Following, folder: Path) -> bool:
    """Say whether the person asked for an attempt to end."""
    return following.stop_requested or (folder / attemptfiles.STOP_MARK).exists()


def _is_limited(following: _Following, folder: Path) -> bool:
    """Say whether Retep asked for an attempt to end, because its job was at its limit."""
    return following.limit_reached or (folder / attemptfiles.LIMIT_MARK).exists()


def _is_needed(job: Job, attempt: Attempt) -> bool:
    """Say whether an agent may have changed something that is not to be lost."""
    if job.role is not None:
        return get_role(job.role).keeps_changes
    return attempt.profile != "read"


def _tokens_used(attempts: list[Attempt], folder: Path, ended: bool) -> Tokens | None:
    """Return what the last of a job's attempts has used, or None if that cannot be told."""
    attempt = attempts[-1]
    agent = base.get_agent(attempt.agent)
    total = agent.tokens(folder / "output.jsonl", attempt.session_id, ended)
    if total is None:
        return None
    if agent.counts_whole_session:
        earlier = _tokens_earlier(attempts, folder)
        if earlier is None:
            return None
        total = tokens.minus(total, earlier)
    if total == Tokens():
        return None  # The vendor has said nothing of this attempt yet.
    return total


def _tokens_earlier(attempts: list[Attempt], folder: Path) -> Tokens | None:
    """Return what the session of the last attempt had used before it, or None if nobody knows."""
    attempt = attempts[-1]
    same_session = []
    for earlier in attempts[:-1]:
        if earlier.session_id is not None and earlier.session_id == attempt.session_id:
            same_session.append(earlier)
    if not same_session:
        return Tokens()
    launch = attemptfiles.read_json(folder / "launch.json") or {}
    before = launch.get("tokens_before")
    if before is not None:
        # This also has what the person did in the session by hand.
        return Tokens(**before)
    counts = []
    for earlier in same_session:
        if earlier.new_tokens is None:
            return None
        counts.append(Tokens(earlier.new_tokens, earlier.cached_tokens))
    return tokens.add(counts)


def _without_setup(note: str | None, job: Job, attempts: list[Attempt]) -> str | None:
    """Return a job's note, saying once if an agent of the job has worked without setup."""
    if note is not None and SETUP_FAILED in note:
        return note
    # A child's setup may have failed in an attempt before the one that reached the agent.
    runs_once = job.parent_id is not None and not jobinput.needs_setup(attempts)
    failure = jobinput.failed_setup(attempts, runs_once)
    if failure is None:
        return note
    sentence = (
        f"{SETUP_FAILED}{failure.rstrip('.')}{SETUP_FAILED_END}"
        + SETUP_ADVICE.format(shlex.quote(job.project_name))
    )
    return jobwork.add_note(note, sentence)


def _with_left_out(note: str | None, reason: str | None) -> str | None:
    """Return a job's note, saying once why setup is left out, or not at all without a reason."""
    if note is not None and SETUP_LEFT_OUT in note:
        before, _, rest = note.partition(SETUP_LEFT_OUT)
        after = rest.partition(SETUP_LEFT_OUT_END)[2]
        note = f"{before.strip()} {after.strip()}".strip() or None
    if reason is None:
        return note
    return jobwork.add_note(note, f"{SETUP_LEFT_OUT}{reason}{SETUP_LEFT_OUT_END}")


def _nothing_next() -> dict:
    """Return the changes that clear what a next attempt was to use."""
    return {"next_message": None, "next_agent": None, "next_profile": None}


def _both(earlier: str | None, message: str | None) -> str | None:
    """Join what the person asked before, which no attempt has worked on, and what they ask now."""
    if earlier is None or message is None:
        return message or earlier
    return f"{earlier}\n\n{message}"


def _event(kind: str, text: str, data: dict) -> base.ParsedEvent:
    return base.ParsedEvent(kind, text, data)


def _is_before_reset(job: Job) -> bool:
    """Say whether a queued job waits for its plan. A time left behind by one at work says nothing."""
    return job.state == "queued" and waiting.waits_until(job.id) is not None


def _usable_agent(name: str) -> base.Agent:
    agent = base.get_agent(name)
    missing = agent.available()
    if missing is not None:
        raise JobError(missing)
    return agent


def _check_whole(job: Job, what: str, command: str) -> None:
    """Raise JobError for an agent of a team, of which the person can only act on the whole."""
    if job.parent_id is not None:
        raise JobError(
            f"Job {job.id} is part of job {job.parent_id}. {what}: retep {command} {job.parent_id}"
        )


def _check_fits(agent: base.Agent, project: Project) -> None:
    if project.kind == "folder" and agent.needs_repository:
        raise JobError(
            f"{agent.name} takes no jobs in {project.name}, which has no repository."
            " Use another agent: --agent codex"
        )


def _check_worktree(job: Job) -> None:
    if job.is_cleared():
        raise JobError(
            f"The copy of job {job.id} was cleared, because its work is merged. To go on,"
            f" start a new one: retep run {shlex.quote(job.project_name)} <task>"
        )
    if job.worktree is None:
        return
    if not job.worktree.is_dir():
        raise JobError(f"The worktree of job {job.id} is gone, so it cannot go on.")
    if job.worktree.is_symlink():
        # An agent may have put it there, to be let into the folder it leads to.
        raise JobError(f"The worktree of job {job.id} is now a link, so it cannot go on.")


def _end_earlier(job: Job, attempt: Attempt) -> None:
    """Make sure nothing of an earlier attempt still works in the job's folder."""
    folder = paths.attempt_folder(job.id, attempt.number)
    if attemptfiles.is_running(folder):
        attemptfiles.end_processes(folder, None)
        if attemptfiles.is_running(folder):
            raise JobError(f"Processes of job {job.id} are still running, so it cannot go on.")


def _is_out_of_space(error: Exception) -> bool:
    if getattr(error, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
        return True
    return getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
