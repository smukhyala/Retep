"""Runs jobs: submits, launches, follows, stops and resumes them."""

import io
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import retep.agents  # noqa: F401  (registers the built-in agents)
from retep import isolation, paths, processes
from retep.agents import base
from retep.collectors.docs import KNOWN_NAMES
from retep.config import Config
from retep.gitio import GitError
from retep.isolation import IsolationError, Workspace
from retep.jobstore import JobStore
from retep.models import PROFILES, Attempt, Job, JobEvent, JobRequest, Project, Report
from retep.processes import ProcessRecord
from retep.redact import is_secret_name, redact
from retep.store import Store

log = logging.getLogger(__name__)

POLL_SECONDS = 0.2  # between looks at the running jobs
IDLE_SECONDS = 5.0  # the same without any; a new job ends the wait at once
STOP_SECONDS = 10.0  # longer than a supervisor needs to stop its agent and record that
LATE_SECONDS = 1.0  # for a supervisor that was started just before Retep itself ended
MAX_FAILURES = 100  # looks in a row, about 20 s, before a job that fails in Retep is given up
MAX_SCANNED = 20_000  # entries of a folder project searched for secret files
MAX_DIFF = 20_000  # characters of earlier changes given to a new session
MAX_LINE = 300  # characters of an error
RESUMABLE = ["needs_approval", "interrupted", "failed", "succeeded"]
# In an attempt's folder: the person asked for it to end. Without it, an attempt that was
# ended from outside, as when the Mac shuts down, is interrupted and can be resumed.
STOP_MARK = "stop-requested"


class JobError(ValueError):
    """A request about a job cannot be done. The message is one line, fit to show."""


@dataclass
class _Following:
    """How far a running attempt has been read. All of it can be rebuilt from its files."""

    attempt: Attempt
    supervisor: ProcessRecord | None  # known here before process.json is written
    position: int  # bytes of output.jsonl that are in the events
    last_number: int  # of the job's events
    setup_noted: bool
    finish_noted: bool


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
        as failed.
        """
        project = self._project_named(request.project)
        self._check_allowed(project, request.profile)
        agent = _usable_agent(request.agent or self._config.default_agent)
        if project.kind == "folder":
            if request.from_ref is not None:
                raise JobError(f"{project.name} has no repository to start another version from.")
            _secret_files(project.path)
        job, created = self._jobs.submit(request, project, agent.name, time.time())
        if created:
            with self._lock_of(job.id):
                job = self._jobs.job(job.id)
                if job.state == "queued":
                    try:
                        job = self._prepare(job, project)
                    except Exception as error:
                        job = self._fail_queued(job, error)
                if job.state == "failed" and not self._jobs.attempts(job.id):
                    raise JobError(job.error)
        self._wake.set()
        return job, created

    def stop(self, job_id: str) -> Job:
        """Cancel a queued or running job. A finished one stays as it is."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state == "queued":
                self._jobs.move(
                    job_id, ["queued"], "cancelled", finished_at=time.time(), **_nothing_next()
                )
            elif job.state == "running":
                attempt = self._following_of(job).attempt
                folder = paths.attempt_folder(job_id, attempt.number)
                if not (folder / "result.json").exists():
                    (folder / STOP_MARK).touch()
                self._follow(job_id)
            job = self._jobs.job(job_id)
        self._wake.set()
        return job

    def resume(self, job_id: str, message: str | None, agent: str | None = None) -> Job:
        """Queue a finished job for another attempt."""
        with self._lock_of(job_id):
            job = self._jobs.job(job_id)
            if job.state not in RESUMABLE:
                raise JobError(f"Job {job_id} is {job.state}, so it cannot be resumed.")
            return self._queue_again(job, RESUMABLE, message, agent, None)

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

    def events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        """Return a job's events with a number above after, in order."""
        self._jobs.job(job_id)
        result = []
        for attempt in self._jobs.attempts(job_id):
            for record in _read_events(paths.attempt_folder(job_id, attempt.number)):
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
        """Follow running jobs, launch waiting ones, and say whether any are left."""
        for job in self._jobs.jobs_in(["running"]):
            self._attend(job.id, self._follow)
        for job in self._jobs.jobs_in(["queued"]):
            running = len(self._jobs.jobs_in(["running"]))
            if running < self._config.max_jobs and not self._closing.is_set():
                self._attend(job.id, self._launch)
        return len(self._jobs.jobs_in(["queued", "running"])) > 0

    def _attend(self, job_id: str, action: Callable[[str], None]) -> None:
        """Do something for one job, so that its trouble never reaches the others."""
        lock = self._lock_of(job_id)
        if not lock.acquire(blocking=False):
            return  # A request is busy with it. The next look comes soon.
        try:
            action(job_id)
            self._failures.pop(job_id, None)
        except Exception as error:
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
            attempts = self._jobs.attempts(job_id)
            if attempts:
                number = attempts[-1].number
                following = self._followings.get(job_id)
                supervisor = None
                if following is not None:
                    supervisor = following.supervisor
                try:
                    _end_processes(paths.attempt_folder(job_id, number), supervisor)
                except Exception:
                    log.exception("the processes of job %s could not be stopped", job_id)
                self._jobs.update_attempt(
                    job_id, number, state="finished", finished_at=time.time()
                )
            self._jobs.move(
                job_id,
                ["queued", "running"],
                "failed",
                error=f"Retep could not handle this job: {_one_line(str(reason))}",
                finished_at=time.time(),
                **_nothing_next(),
            )
            self._followings.pop(job_id, None)
            self._failures.pop(job_id, None)
        except Exception:
            log.exception("job %s could not be given up", job_id)

    # Before an attempt

    def _lock_of(self, job_id: str) -> threading.RLock:
        return self._locks.setdefault(job_id, threading.RLock())

    def _project_named(self, name: str) -> Project:
        for project in self._store.projects():
            if project.name == name:
                return project
        raise JobError(f"There is no project named {name}.")

    def _project_of(self, job: Job) -> Project:
        for project in self._store.projects():
            if project.id == job.project_id:
                return project
        raise JobError(f"Retep no longer knows the project {job.project_name}.")

    def _check_allowed(self, project: Project, profile: str) -> None:
        """Raise JobError unless agents may work in this project with this profile."""
        if project.missing or project.hidden:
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
    ) -> Job:
        """Queue another attempt, keeping what it is to use on the job itself."""
        self._check_allowed(self._project_of(job), profile or job.profile)
        agent = _usable_agent(agent_name or job.agent)
        _check_worktree(job)
        note = None
        attempts = self._jobs.attempts(job.id)
        if attempts and _session_to_continue(attempts, agent.name) is None:
            note = (
                f"There was no {agent.name} session to continue, so a new one starts from the"
                " task, the last report and the changes."
            )
        self._jobs.move(
            job.id,
            from_states,
            "queued",
            agent=agent.name,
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
        log.warning("job %s cannot start", job.id, exc_info=error)
        self._jobs.move(
            job.id,
            ["queued"],
            "failed",
            error=_one_line(str(error)),
            finished_at=time.time(),
            **_nothing_next(),
        )
        return self._jobs.job(job.id)

    def _prepare(self, job: Job, project: Project) -> Job:
        """Make sure a job in a repository has its worktree."""
        if project.kind == "folder" or job.worktree is not None:
            return job
        workspace = isolation.create(project, job.id, job.from_ref)
        return self._jobs.update_job(
            job.id,
            worktree=workspace.path,
            branch=workspace.branch,
            base_ref=workspace.base_ref,
            base_commit=workspace.base_commit,
            common_dir=workspace.common_dir,
            git_dir=workspace.git_dir,
            uncommitted=workspace.uncommitted,
        )

    def _launch(self, job_id: str) -> None:
        """Start the next attempt of a queued job. The database knows of it first."""
        job = self._jobs.job(job_id)
        if job.state != "queued":
            return
        profile = job.next_profile or job.profile
        try:
            # Much may have changed while the job waited.
            project = self._project_of(job)
            self._check_allowed(project, profile)
            agent = _usable_agent(job.next_agent or job.agent)
            job = self._prepare(job, project)
            _check_worktree(job)
            folder = job.worktree
            denied = []
            if folder is None:
                folder = project.path
                denied = _secret_files(folder)
            attempts = self._jobs.attempts(job_id)
            session = _session_to_continue(attempts, agent.name)
            prompt = _prompt(job, project, folder, attempts, session)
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
            launch = agent.launch(
                base.LaunchRequest(
                    workspace=folder,
                    temporary=paths.temporary_folder(job_id),
                    common_dir=job.common_dir,
                    profile=profile,
                    schema=schema,
                    session_id=session,
                    denied=denied,
                )
            )
            setup = None
            # Setup would change the person's own files in a folder without a worktree.
            if attempt.number == 1 and job.worktree is not None:
                setup = _setup_launch(self._jobs.permission(project.id)[1])
            contents = {"setup": setup, "agent": asdict(launch), "folder": str(folder)}
            (attempt_folder / "prompt.txt").write_text(prompt, encoding="utf-8")
            (attempt_folder / "launch.json").write_text(json.dumps(contents), encoding="utf-8")
            started = f"Attempt {attempt.number} with {agent.name}, profile {profile}"
            self._add_events(following, [(_event("started", started, {}), 0)])
            following.supervisor = processes.start_supervisor(attempt_folder)
            self._jobs.update_attempt(job_id, attempt.number, state="running", session_id=session)
        except Exception as error:
            log.exception("job %s could not be launched", job_id)
            _end_processes(paths.attempt_folder(job_id, attempt.number), following.supervisor)
            reason = f"The attempt could not be started: {_one_line(str(error))}"
            self._record_end(self._jobs.job(job_id), following, "failed", reason, None, False)

    # While an attempt runs

    def _following_of(self, job: Job) -> _Following:
        """Return what is known of a running job's latest attempt, from its files if need be."""
        attempts = self._jobs.attempts(job.id)
        attempt = attempts[-1]
        known = self._followings.get(job.id)
        if known is not None and known.attempt.number == attempt.number:
            return known
        _drop_unfinished_line(paths.attempt_folder(job.id, attempt.number) / "events.jsonl")
        following = _Following(attempt, None, 0, 0, False, False)
        for earlier in attempts:
            for record in _read_events(paths.attempt_folder(job.id, earlier.number)):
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
        alive = _is_followed(folder, following.supervisor)
        result = _read_json(folder / "result.json")
        if result is None and (folder / STOP_MARK).exists():
            if following.supervisor is None:
                _prevent_late_start(folder)
            _end_processes(folder, following.supervisor)
            result = _read_json(folder / "result.json")
        elif result is None and alive:
            state = _read_json(folder / "process.json")
            if state is not None and state["stage"] == "agent":
                self._note_setup(following, folder, 0)
                self._read_output(following, folder, False)
            return
        elif result is None:
            if following.supervisor is None and _prevent_late_start(folder):
                return  # It had started after all. The next look follows it.
            _end_processes(folder, following.supervisor)
        self._finish(job, following, folder, result)

    def _note_setup(self, following: _Following, folder: Path, exit_code: int | None) -> None:
        """Add the event for the setup command, once, if there was one."""
        if following.setup_noted:
            return
        launch = _read_json(folder / "launch.json")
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
        self, job: Job, following: _Following, folder: Path, result: dict | None
    ) -> None:
        """Record how an attempt ended. result is None if nobody saw it end.

        Retep may itself end at any point in here, and then all of it is done again.
        """
        stage = None
        exit_code = None
        recorded = result or _read_json(folder / "process.json")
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
        if stage == "agent" and result is not None:
            report = _report(following.attempt, folder)
        state, error = _outcome(folder, result, report)
        self._record_end(job, following, state, error, report, stage == "agent")

    def _record_end(
        self,
        job: Job,
        following: _Following,
        state: str,
        error: str | None,
        report: Report | None,
        agent_ran: bool,
    ) -> None:
        """Save the work, then the outcome. The job's state comes last, after its events."""
        note = job.note
        files = job.changed_files
        if agent_ran and job.worktree is not None:
            try:
                files = _save_work(job)
            except (IsolationError, GitError, OSError) as problem:
                log.exception("the work of job %s could not be saved", job.id)
                trouble = f"The worktree has changes that are not saved: {_one_line(str(problem))}"
                note = f"{note} {trouble}" if note else trouble
        if report is not None:
            file = paths.job_folder(job.id) / "report.json"
            file.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
        if not following.finish_noted:
            event = _event("finished", error or f"The job is {state}", {"state": state})
            self._add_events(following, [(event, following.position)])
            following.finish_noted = True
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


def _nothing_next() -> dict:
    """Return the changes that clear what a next attempt was to use."""
    return {"next_message": None, "next_agent": None, "next_profile": None}


def _event(kind: str, text: str, data: dict) -> base.ParsedEvent:
    return base.ParsedEvent(kind, text, data)


def _usable_agent(name: str) -> base.Agent:
    agent = base.get_agent(name)
    missing = agent.available()
    if missing is not None:
        raise JobError(missing)
    return agent


def _check_worktree(job: Job) -> None:
    if job.worktree is not None and not job.worktree.is_dir():
        raise JobError(f"The worktree of job {job.id} is gone, so it cannot go on.")


def _setup_launch(command: str | None) -> dict | None:
    if command is None:
        return None
    return asdict(base.Launch(["/bin/sh", "-c", command], base.base_environment()))


def _secret_files(folder: Path) -> list[Path]:
    """Return every file in a folder whose name, or whose folder's name, looks secret."""
    found = []
    waiting = [(folder, False)]
    count = 0
    while waiting:
        current, inside_secret = waiting.pop()
        try:
            entries = list(os.scandir(current))
        except (FileNotFoundError, NotADirectoryError):
            continue  # It went away during the search.
        except PermissionError:
            continue  # The agent runs as the same person, so it cannot look either.
        count += len(entries)
        if count > MAX_SCANNED:
            raise JobError(f"{folder} has too many files to check for secrets.")
        for entry in entries:
            secret = inside_secret or is_secret_name(entry.name)
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                waiting.append((path, secret))
            elif secret:
                found.append(path)
                if entry.is_symlink():
                    # The same content is also readable under its own, harmless name.
                    target = path.resolve()
                    if target != folder.resolve() and target.is_relative_to(folder.resolve()):
                        found.append(target)
    return found


def _session_to_continue(attempts: list[Attempt], agent: str) -> str | None:
    """Return the last session, if it is this agent's."""
    for attempt in reversed(attempts):
        if attempt.session_id is not None:
            if attempt.agent == agent:
                return attempt.session_id
            return None
    return None


def _prompt(
    job: Job, project: Project, folder: Path, attempts: list[Attempt], session: str | None
) -> str:
    """Return what the next attempt is told."""
    parts = []
    if session is None:
        documents = []
        for name in KNOWN_NAMES:
            if (folder / name).is_file():
                documents.append(name)
        parts.append(base.build_prompt(job.prompt, project, documents))
        if attempts:
            parts.extend(_earlier_work(job))
    if job.next_profile is not None:
        parts.append(f"Your request was approved. This run has the profile {job.next_profile}.")
    if job.next_message is not None:
        parts.append(job.next_message)
    elif session is not None:
        parts.append("Go on with the task from where you stopped.")
    if session is not None:
        parts.append("The same rules apply, and the same kind of report ends your work.")
    return "\n\n".join(parts)


def _earlier_work(job: Job) -> list[str]:
    """Describe what earlier attempts left, for a session that knows nothing of them."""
    parts = []
    folder = paths.job_folder(job.id)
    report = _read_json(folder / "report.json")
    if report is not None:
        text = json.dumps(report, indent=2, ensure_ascii=False)
        parts.append(f"An earlier run of this task ended with this report:\n\n{text}")
    try:
        diff = (folder / "diff.patch").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        diff = ""
    if diff:
        shown = redact(diff[:MAX_DIFF])
        if len(diff) > MAX_DIFF:
            shown += "\n[the rest is left out]"
        parts.append(f"Its changes are already in this folder. For information:\n\n{shown}")
    return parts


def _processes(folder: Path) -> tuple[ProcessRecord | None, ProcessRecord | None]:
    """Return the supervisor and the running program that process.json names."""
    state = _read_json(folder / "process.json")
    if state is None:
        return None, None
    program = None
    if state["agent"] is not None:
        program = ProcessRecord(**state["agent"])
    return ProcessRecord(**state["supervisor"]), program


def _is_followed(folder: Path, supervisor: ProcessRecord | None) -> bool:
    """Say whether the attempt's supervisor is alive."""
    if supervisor is None:
        supervisor = _processes(folder)[0]
    return supervisor is not None and processes.is_alive(supervisor)


def _prevent_late_start(folder: Path) -> bool:
    """Keep a supervisor nobody has heard of from starting the agent.

    Returns whether it turns out to have started before that.
    """
    process = folder / "process.json"
    launch = folder / "launch.json"
    if process.exists() or not launch.exists():
        return False
    launch.unlink()
    end = time.monotonic() + LATE_SECONDS
    while time.monotonic() < end:
        if process.exists():
            return True
        time.sleep(0.05)
    return False


def _end_processes(folder: Path, supervisor: ProcessRecord | None) -> None:
    """Stop whatever still runs of an attempt.

    stop_tree is also called for a process that has ended, because it may have left others.
    """
    if supervisor is None:
        supervisor = _processes(folder)[0]
    if supervisor is not None:
        processes.stop_tree(supervisor, STOP_SECONDS)
    program = _processes(folder)[1]
    if program is not None:
        processes.stop_tree(program)


def _report(attempt: Attempt, folder: Path) -> Report | None:
    """Return the agent's final report, or None without a valid one."""
    output = folder / "output.jsonl"
    if not output.exists():
        return None
    try:
        return base.get_agent(attempt.agent).report(output)
    except Exception:
        log.exception("the report of job %s could not be read", attempt.job_id)
        return None


def _outcome(folder: Path, result: dict | None, report: Report | None) -> tuple[str, str | None]:
    """Return the job's state after an attempt, and what went wrong."""
    if (folder / STOP_MARK).exists():
        # An agent may still have finished first, and then its report counts.
        if result is None or result["stopped"] or report is None:
            return "cancelled", None
    if result is None:
        return "interrupted", "Retep lost this attempt before it ended."
    if result["stopped"]:
        return "interrupted", "Something other than Retep ended this attempt."
    if result["stage"] == "setup":
        return "failed", _failure("The setup command failed", result, folder / "setup.log")
    if report is None:
        reason = "The agent ended without a valid report"
        return "failed", _failure(reason, result, folder / "errors.log")
    if report.outcome == "done":
        return "succeeded", None
    if report.outcome == "needs_approval":
        return "needs_approval", None
    return "failed", _one_line(report.reason or report.summary)


def _failure(text: str, result: dict, output: Path) -> str:
    """Add the exit code, and the error or the last line of output, to a sentence."""
    if result["exit_code"] is not None:
        text = f"{text} (exit code {result['exit_code']})"
    detail = result["error"]
    if detail is None and output.exists():
        lines = output.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if lines:
            detail = lines[-1]
    if detail:
        text = f"{text}: {detail}"
    return _one_line(text)


def _save_work(job: Job) -> list[str]:
    """Commit what an agent did, write the diff, and return the names of changed files."""
    workspace = Workspace(
        path=job.worktree,
        branch=job.branch,
        base_ref=job.base_ref,
        base_commit=job.base_commit,
        common_dir=job.common_dir,
        git_dir=job.git_dir,
        uncommitted=job.uncommitted,
    )
    title = ""
    lines = job.prompt.strip().splitlines()
    if lines:
        title = lines[0][:60]
    isolation.commit(workspace, f"Retep job {job.id}: {title}")
    return isolation.write_diff(workspace, paths.job_folder(job.id) / "diff.patch")


def _one_line(text: str) -> str:
    """Return the first line of a text, fit to show."""
    lines = redact(text).strip().splitlines()
    if not lines:
        return "unknown error"
    return lines[0][:MAX_LINE]


def _read_json(file: Path) -> dict | None:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _read_events(folder: Path) -> list[dict]:
    """Return the events of an attempt as they were stored, without an unfinished last one."""
    try:
        content = (folder / "events.jsonl").read_bytes()
    except FileNotFoundError:
        return []
    result = []
    # Not splitlines, which would hide whether the last line is complete.
    for line in content.split(b"\n")[:-1]:
        result.append(json.loads(line))
    return result


def _drop_unfinished_line(file: Path) -> None:
    """Remove what a write that was cut off left at the end of a file."""
    try:
        content = file.read_bytes()
    except FileNotFoundError:
        return
    if content and not content.endswith(b"\n"):
        os.truncate(file, content.rfind(b"\n") + 1)
