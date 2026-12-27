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
from dataclasses import asdict, dataclass
from pathlib import Path

import retep.agents  # noqa: F401  (registers the built-in agents)
from retep import attemptfiles, copies, isolation, jobinput, jobwork, paths, processes, waiting
from retep.agents import base
from retep.config import Config
from retep.inboxfile import ORIGIN as PHONE
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import PROFILES, Attempt, Job, JobEvent, JobRequest, Project, Report
from retep.planlimit import UsedUp
from retep.processes import ProcessRecord
from retep.redact import redact
from retep.store import Store

log = logging.getLogger(__name__)

POLL_SECONDS = 0.2  # between looks at the running jobs
IDLE_SECONDS = 5.0  # the same without any; a new job ends the wait at once
MAX_FAILURES = 100  # looks in a row, about 20 s, before a job that fails in Retep is given up
RESUMABLE = ["needs_approval", "interrupted", "failed", "succeeded"]
# Where jobs come from that start with nobody at the Mac to read a warning.
UNWATCHED = (PHONE, "todo")
# In the job's folder while its worktree is made and not yet recorded.
COPY_MARK = "making-worktree"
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


class Runner:
    """Owns every running job. Its methods take whole job IDs, and may be called at any time.

    Whatever changes a job or its files holds that job's lock. Only the background thread
    launches, so the number of running jobs cannot pass the limit.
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
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Settle what happened while Retep was away, then follow jobs in the background."""
        for job in self._jobs.jobs_in(["running"]):
            self._attend(job.id, self._follow)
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
        earlier = self._jobs.submitted(request)
        if earlier is not None:
            return earlier, False
        project = self._project_named(request.project)
        self._check_allowed(project, request.profile)
        agent = _usable_agent(request.agent or self._config.default_agent)
        base.check_model(request.model)
        if project.kind == "folder":
            if request.from_ref is not None:
                raise JobError(f"{project.name} has no repository to start another version from.")
            jobinput.secret_files(project.path)
        job, created = self._jobs.submit(request, project, agent.name, time.time())
        if created:
            with self._lock_of(job.id):
                job = self._jobs.job(job.id)
                if job.state == "queued":
                    try:
                        job = self._prepare(job, project)
                        self._setup_command(job)  # Refuses now what a launch would refuse.
                    except Exception as error:
                        job = self._fail_queued(job, error)
                if job.state == "failed" and not self._jobs.attempts(job.id):
                    raise JobError(job.error)
        self._wake.set()
        return job, created

    def stop(self, job_id: str) -> Job:
        """Cancel a queued, running or interrupted job. A finished one stays as it is."""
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
        try:
            self._follow(job.id)
        except OSError as error:
            reason = attemptfiles.one_line(str(error))
            raise JobError(
                f"Job {job.id} was told to stop, but its end cannot be recorded yet: {reason}"
            ) from error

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
        """
        start_at = None
        if after_reset:
            # Before the lock, because it may have to ask the agent's program.
            asked = self._jobs.job(job_id)
            start_at = waiting.start_after_reset(asked, agent)
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if after_reset and (job.state, job.finished_at) != (asked.state, asked.finished_at):
                raise JobError(f"Job {job_id} has changed meanwhile. Look at it: retep jobs {job_id}")
            if job.state == "queued" and waiting.waits_until(job_id) is not None:
                asked_for = _both(job.next_message, message)
                return self._queue_again(job, ["queued"], asked_for, agent, None, start_at)
            if job.state not in RESUMABLE:
                hint = ""
                if job.state == "cancelled" and job.changed_files and job.branch is not None:
                    hint = (
                        " To go on from its work:"
                        f" retep run {shlex.quote(job.project_name)} <task> --from {job.branch}"
                    )
                raise JobError(f"Job {job_id} is {job.state}, so it cannot be resumed.{hint}")
            # Nobody has worked on what was asked last if the plan was used up then.
            asked_for = _both(waiting.unanswered(job_id), message)
            return self._queue_again(job, RESUMABLE, asked_for, agent, None, start_at)

    def approve(self, job_id: str) -> Job:
        """Grant the profile a job asked for to one more attempt, and queue it."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state != "needs_approval":
                raise JobError(f"Job {job_id} is {job.state} and asks for no approval.")
            if job.report is None or job.report.requested_profile is None:
                raise JobError(
                    f"Job {job_id} asks for something only you can do. Do it, then resume the job."
                )
            profile = job.report.requested_profile
            return self._queue_again(job, ["needs_approval"], None, None, profile)

    def refuse(self, job_id: str) -> Job:
        """Deny what a job asked for. It ends as failed, with its work kept."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if not self._jobs.move(job_id, ["needs_approval"], "failed", note="approval refused"):
                raise JobError(f"Job {job_id} is {job.state} and asks for no approval.")
            return self._jobs.job(job_id)

    def discard(self, job_id: str) -> Job:
        """Set aside the worktree and branch of a job that has ended. Its record and diff stay."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state not in [*RESUMABLE, "cancelled"]:
                raise JobError(f"Job {job_id} is {job.state}. Stop it first: retep stop {job_id}")
            if job.worktree is None:
                raise JobError(f"Job {job_id} has no work of its own to discard.")
            for attempt in self._jobs.attempts(job_id):
                _end_earlier(job, attempt)
            job = self._find_copy(job)
            told = jobwork.discard(job, self._project_of(job).path)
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
            told = f"Its copy of the project was cleared, because its work is merged. {jobwork.ASIDE.format(target)}"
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

        Those that wait for a plan to reset do not count: a look now and then is enough.
        """
        for job in self._jobs.jobs_in(["running"]):
            self._attend(job.id, self._follow)
        waits = 0
        for job in self._jobs.jobs_in(["queued"]):
            if waiting.waits_until(job.id) is not None:
                waits += 1
                continue
            running = len(self._jobs.jobs_in(["running"]))
            if running < self._config.max_jobs and not self._closing.is_set():
                self._attend(job.id, self._launch)
        return len(self._jobs.jobs_in(["queued", "running"])) > waits

    def _attend(self, job_id: str, action: Callable[[str], None]) -> None:
        """Do something for one job, so that its trouble never reaches the others."""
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
                    log.exception("job %s waits for space on the disk", job_id)
                return
            log.exception("job %s could not be handled", job_id)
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
            error = f"Retep could not handle this job: {attemptfiles.one_line(str(reason))}"
            files = job.changed_files
            note = job.note
            attempts = self._jobs.attempts(job_id)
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
                        files, note = self._keep(job)
                    if not all_gone:
                        note = jobwork.add_note(note, LEFT_RUNNING)
                except Exception:
                    log.exception("the processes of job %s could not be stopped", job_id)
                    note = "Its processes may not all be stopped, so its changes are not saved."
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
                note=note,
                changed_files=files,
                finished_at=time.time(),
                **_nothing_next(),
            )
            waiting.settle(job_id, job.agent, None)
            self._followings.pop(job_id, None)
            self._failures.pop(job_id, None)
        except Exception:
            log.exception("job %s could not be given up", job_id)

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
    ) -> Job:
        """Queue another attempt, keeping what it is to use on the job itself.

        It does not start before start_at, which is for a job whose plan is used up.
        """
        self._check_allowed(self._project_of(job), profile or job.profile)
        agent = _usable_agent(agent_name or job.agent)
        _check_worktree(job)
        job = self._find_copy(job)
        note = None
        attempts = self._jobs.attempts(job.id)
        if profile is None and waiting.ended_so(job.id) and attempts[-1].profile != job.profile:
            note = (
                f"You had approved {attempts[-1].profile} for the last run only. This one has the"
                f" profile {job.profile} again, so it may stop and ask."
            )
        for attempt in attempts:
            _end_earlier(job, attempt)
        if attempts and jobinput.session_to_continue(attempts, agent.name) is None:
            note = jobwork.add_note(
                note,
                f"There was no {agent.name} session to continue, so a new one starts from the"
                " task, the last report and the changes.",
            )
        model = job.model
        if model is not None and agent.name != job.agent:
            note = jobwork.add_note(note, f"The model {model} was for {job.agent}, so {agent.name} uses its default.")
            model = None
        # First, so that the job is never in the queue without it.
        waiting.set_start(job.id, start_at)
        self._jobs.move(
            job.id,
            from_states,
            "queued",
            agent=agent.name,
            model=model,
            error=None,
            note=note,
            finished_at=None,
            next_message=message,
            next_agent=agent.name,
            next_profile=profile,
        )
        self._wake.set()
        return self._jobs.job(job.id)

    def _fail_queued(self, job: Job, error: Exception) -> Job:
        """End a job that cannot be launched. No attempt was made."""
        reason = attemptfiles.one_line(str(error))
        trace = error
        if type(error) in (IsolationError, JobError):
            trace = None  # A refusal, and its message says all there is.
        log.warning("job %s cannot start: %s", job.id, reason, exc_info=trace)
        self._jobs.move(
            job.id,
            ["queued"],
            "failed",
            error=reason,
            finished_at=time.time(),
            **_nothing_next(),
        )
        return self._jobs.job(job.id)

    def _prepare(self, job: Job, project: Project) -> Job:
        """Make sure a job in a repository has its worktree."""
        if project.kind == "folder" or job.worktree is not None:
            return job
        mark = paths.job_folder(job.id) / COPY_MARK
        if mark.exists():
            # Retep ended before it could record the copy, so nobody has used it.
            isolation.discard_unused(project, job.id)
        mark.touch()
        warned_command = None
        if job.origin not in UNWATCHED:  # Those are refused instead of warned about.
            warned_command = self._jobs.permission(project.id)[1]
        try:
            workspace = isolation.create(project, job.id, job.from_ref)
        except IsolationError:
            mark.unlink()  # A refused copy leaves nothing behind.
            raise
        job = self._jobs.update_job(
            job.id,
            worktree=workspace.path,
            branch=workspace.branch,
            base_ref=workspace.base_ref,
            base_commit=workspace.base_commit,
            common_dir=workspace.common_dir,
            git_dir=workspace.git_dir,
            uncommitted=workspace.uncommitted,
            note=jobwork.warnings(workspace, warned_command),
        )
        mark.unlink()
        return job

    def _find_copy(self, job: Job) -> Job:
        """Return a job whose git data is where its project is now, if that was moved."""
        if job.worktree is None or job.git_dir.is_dir():
            return job
        moved = isolation.follow_move(self._project_of(job), jobwork.workspace_of(job))
        return self._jobs.update_job(job.id, common_dir=moved.common_dir, git_dir=moved.git_dir)

    def _keep(self, job: Job) -> tuple[list[str], str | None]:
        """Save what an agent did, also if the project was moved meanwhile."""
        try:
            job = self._find_copy(job)
        except (IsolationError, JobError):
            pass  # The job's note will say that nothing was saved, and why.
        return jobwork.keep(job)

    def _setup_command(self, job: Job) -> str | None:
        """Return the command to run before the agent, or raise if this job may not have it."""
        command = self._jobs.permission(job.project_id)[1]
        if command is not None and job.worktree is not None and job.origin in UNWATCHED:
            jobwork.check_reviewed(job)
        return command

    def _launch(self, job_id: str) -> None:
        """Start the next attempt of a queued job. The database knows of it first."""
        job = self._jobs.job(job_id)
        if job.state != "queued" or waiting.waits_until(job_id) is not None:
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
            # Setup would change the person's own files in a folder without a worktree.
            if job.worktree is not None and jobinput.needs_setup(attempts):
                setup = jobinput.setup_launch(self._setup_command(job))
            session = jobinput.session_to_continue(attempts, agent.name)
            notes = self._jobs.memories_for(project.id)
            prompt = jobinput.build_prompt(job, project, folder, attempts, session, notes)
            (paths.job_folder(job_id) / "prompt.md").write_text(job.prompt, encoding="utf-8")
        except Exception as error:
            self._fail_queued(job, error)
            return
        attempt = self._jobs.add_attempt(job_id, agent.name, profile, prompt, time.time())
        following = self._following_of(self._jobs.job(job_id))
        try:
            attempt_folder = paths.attempt_folder(job_id, attempt.number)
            schema = attempt_folder / "schema.json"
            schema.write_text(json.dumps(base.REPORT_SCHEMA), encoding="utf-8")
            mark = attempt_folder / processes.SANDBOX_MARK
            mark.mkdir()
            launch = agent.launch(
                base.LaunchRequest(
                    workspace=folder,
                    temporary=paths.temporary_folder(job_id),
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
        if job.state != "running":
            return
        following = self._following_of(job)
        folder = paths.attempt_folder(job_id, following.attempt.number)
        # In this order, because a supervisor records the result just before it ends.
        alive = attemptfiles.is_followed(folder, following.supervisor)
        result = attemptfiles.read_json(folder / "result.json")
        all_gone = True
        stopping = following.stop_requested or (folder / attemptfiles.STOP_MARK).exists()
        if result is None and stopping:
            if following.supervisor is None:
                attemptfiles.prevent_late_start(folder)
            all_gone = attemptfiles.end_processes(folder, following.supervisor)
            result = attemptfiles.read_json(folder / "result.json")
        elif result is None and alive:
            state = attemptfiles.read_json(folder / "process.json")
            if state is not None and state["stage"] == "agent":
                self._note_setup(following, folder, 0)
                self._read_output(following, folder, False)
            return
        elif result is None:
            if following.supervisor is None and attemptfiles.prevent_late_start(folder):
                return  # It had started after all. The next look follows it.
            all_gone = attemptfiles.end_processes(folder, following.supervisor)
        self._finish(job, following, folder, result, all_gone)

    def _note_setup(self, following: _Following, folder: Path, exit_code: int | None) -> None:
        """Add the event for the setup command, once, if there was one."""
        if following.setup_noted:
            return
        launch = attemptfiles.read_json(folder / "launch.json")
        if launch is not None and launch["setup"] is not None:
            command = redact(launch["setup"]["command"][-1])
            event = _event("setup", command, {"exit_code": exit_code})
            self._add_events(following, [(event, 0)])
        following.setup_noted = True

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
            self._read_output(following, folder, True)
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
        state, error = attemptfiles.outcome(
            folder, result, report, following.stop_requested, said
        )
        if state != "failed":
            used_up = None  # Such as one that the person stopped.
        if used_up is not None:
            error = waiting.sentence(following.attempt.agent, used_up)
        trouble = None
        if not all_gone:
            trouble = LEFT_RUNNING
        elif result is not None and result["error"] is not None:
            # A failure without a report already names it.
            if report is not None or result["stopped"]:
                trouble = attemptfiles.one_line(result["error"])
        self._record_end(
            job, following, state, error, report, stage == "agent", trouble, used_up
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
    ) -> None:
        """Save the work, then the outcome. The job's state comes last, after its events.

        trouble is a sentence for the job's note.
        """
        note = job.note
        files = job.changed_files
        if agent_ran:
            files, note = self._keep(job)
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
        waiting.settle(job.id, following.attempt.agent, used_up, message)
        self._note_finish(following, state, error)
        now = time.time()
        self._jobs.update_attempt(
            job.id, following.attempt.number, state="finished", finished_at=now
        )
        self._jobs.move(
            job.id,
            ["running"],
            state,
            report=report,
            error=error,
            note=note,
            changed_files=files,
            finished_at=now,
        )
        self._followings.pop(job.id, None)
        self._wake.set()

    def _note_finish(self, following: _Following, state: str, error: str | None) -> None:
        """Add the event for the end of the attempt, once."""
        if following.finish_noted:
            return
        event = _event("finished", error or FINISHED[state], {"state": state})
        self._add_events(following, [(event, following.position)])
        following.finish_noted = True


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


def _usable_agent(name: str) -> base.Agent:
    agent = base.get_agent(name)
    missing = agent.available()
    if missing is not None:
        raise JobError(missing)
    return agent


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
