"""The thread that reads job files, submits and cancels jobs, and publishes results.

config.inbox is read only by start(). After that use() decides, and it leaves config alone:
whoever calls it saves the setting. use() prepares the new channel first. If that fails or
takes longer than 60 seconds, it raises ChannelError and goes on with what it had.

Retep may end between any two steps here. A file is therefore removed last, once the database
holds its outcome, and doing every step again for the same file changes nothing.

Any call of a channel may hang for good. So each channel has its own thread, which is left
behind when it does not end. If its call returns after all, it only records what that call
published, so that the thread that took over sees it and writes the current text again.
"""

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from retep import inboxfile, resultfile
from retep.agents import base
from retep.attemptfiles import one_line
from retep.channel.base import Channel, ChannelError, EntryError, Message
from retep.config import Config
from retep.inboxfile import (
    ID_PATTERN,
    ORIGIN,
    PHONE_PROFILES,
    SUBMISSION_PREFIX,
    Cancel,
    InboxFileError,
    Submit,
)
from retep.jobstore import DuplicateSubmission, JobStore, SubmissionCancelled
from retep.models import Job, JobRequest
from retep.runner import Runner
from retep.store import Store

log = logging.getLogger(__name__)

LOOK_SECONDS = 5.0
RETRY_SECONDS = [5.0, 10.0, 20.0, 60.0]  # after a failure; the last one repeats
UNREADABLE_SECONDS = 600.0  # iCloud may still be bringing the rest of a file
SLOW_SECONDS = 15.0  # a call that takes longer is shown as an error
PREPARE_SECONDS = 60.0  # macOS may be asking the person for permission
CLOSE_SECONDS = 4.0
MOST_WAITING = 20  # phone jobs queued or running; each has a copy of its project
CANCELLED = "It was cancelled before it started."
# Recorded under the ID of a cancel that was carried out, so that the same file does nothing
# when it comes back after the job was resumed. It names the target, because the same ID with
# another target is another order, and must be reported.
USED_BY_CANCEL = "This ID was already used to cancel {target}."


class _Stopped(BaseException):
    """The channel is no longer in use. No handler for trouble may catch this."""


class _Session:
    """One channel in use, with what its thread remembers."""

    def __init__(self, folder: Path, channel: Channel | None):
        self.folder = folder
        self.channel = channel  # None: not opened yet
        self.prepared = channel is not None
        self.thread: threading.Thread | None = None
        self.stopped = threading.Event()
        self.wake = threading.Event()
        self.error: str | None = None
        self.failures = 0  # looks in a row that did not reach the channel
        self.asked_at: float | None = None  # when the call that is under way began
        # Files that make no sense, by name: which file it was, and since when.
        self.first_seen: dict[str, tuple[Message, float]] = {}
        self.shown: dict[str, tuple[Job, str]] = {}  # by ID, with the digest of the result
        self.troubles: dict[str, str] = {}  # what was logged, so that it is logged once

    def check(self) -> None:
        if self.stopped.is_set():
            raise _Stopped

    def stop(self) -> None:
        self.stopped.set()
        self.wake.set()

    def ask(self, call: Callable, *values):
        """Call the channel. Whatever goes wrong there is a ChannelError."""
        self.check()
        self.asked_at = time.monotonic()
        try:
            return call(*values)
        except ChannelError:
            raise
        except Exception as error:
            raise ChannelError(_line(error)) from error
        finally:
            self.asked_at = None

    def move(self, call: Callable, message: Message) -> None:
        """Remove a file or set it aside. Raises EntryError if that fails."""
        try:
            self.ask(call, message)
        except ChannelError as error:
            raise EntryError(_line(error)) from error

    def note_trouble(self, about: str, error: Exception) -> str:
        """Log an error, unless it is the same as at the last look. Returns a line to show."""
        self.check()  # Once Retep is closing, errors are to be expected.
        text = repr(error)
        if self.troubles.get(about) != text:
            self.troubles[about] = text
            log.error("%s failed, and is tried again", about, exc_info=error)
        return _line(f"{about} failed: {_line(error)}")


class Inbox:
    """Owns the channel that phone jobs come through. Off while it has no folder."""

    def __init__(
        self,
        runner: Runner,
        jobs: JobStore,
        store: Store,
        config: Config,
        open_channel: Callable[[Path], Channel],
    ):
        """Prepare to read the channel that open_channel makes of a folder."""
        self._runner = runner
        self._jobs = jobs
        self._store = store
        self._config = config
        self._open_channel = open_channel
        self._session: _Session | None = None
        # The folder and the names that projects.txt was last written with, by any session.
        self._projects: tuple[Path, list[str]] | None = None
        self._lock = threading.Lock()  # for _session and closing; never held for long
        self._switching = threading.Lock()  # one use() at a time
        self._closing = threading.Event()

    def start(self) -> None:
        """Begin looking in config.inbox, in the background. Never raises for a bad folder.

        Called again, it leaves whatever use() chose and goes back to config.inbox.
        """
        if self._config.inbox is not None:
            self._switch(_Session(self._config.inbox, None))

    def close(self) -> None:
        """Stop looking, within 5 seconds even if a file operation hangs."""
        with self._lock:
            self._closing.set()
            session = self._session
            self._session = None
        _end(session)

    def wake(self) -> None:
        """Look again now."""
        session = self._session
        if session is not None:
            session.wake.set()

    def state(self) -> dict:
        """Return {"on": bool, "folder": str | None, "error": str | None}, without waiting."""
        session = self._session
        if session is None:
            return {"on": False, "folder": None, "error": None}
        error = session.error
        asked_at = session.asked_at
        if asked_at is not None and time.monotonic() - asked_at > SLOW_SECONDS:
            error = f"{session.folder} does not answer."
        return {"on": True, "folder": str(session.folder), "error": error}

    def use(self, folder: Path | None) -> None:
        """Prepare this folder and switch to it, or raise ChannelError. None turns it off."""
        with self._switching:
            if folder is None:
                self._switch(None)
            else:
                self._switch(_Session(folder, self._prepared(folder)))

    def _prepared(self, folder: Path) -> Channel:
        """Open and prepare a channel in a thread of its own, because that may hang."""
        done = threading.Event()
        channels = []
        errors = []

        def work() -> None:
            try:
                channel = self._open_channel(folder)
                channel.prepare()
                channels.append(channel)
            except Exception as error:
                errors.append(error)
            finally:
                done.set()

        threading.Thread(target=work, name="retep-inbox-prepare", daemon=True).start()
        deadline = time.monotonic() + PREPARE_SECONDS
        while not done.wait(0.1):
            if self._closing.is_set():
                raise ChannelError("Retep is closing.")
            if time.monotonic() >= deadline:
                raise ChannelError(f"{folder} did not answer within {PREPARE_SECONDS:.0f} seconds.")
        if errors:
            raise ChannelError(_line(errors[0])) from errors[0]
        return channels[0]

    def _switch(self, session: _Session | None) -> None:
        """Stop looking in the old channel and begin with another one, or with none."""
        with self._lock:
            if self._closing.is_set():
                if session is None:
                    return
                raise ChannelError("Retep is closing.")
            earlier = self._session
            self._session = session
            self._projects = None  # The folder may have been made anew.
            if session is not None:
                session.thread = threading.Thread(
                    target=self._loop, args=(session,), name="retep-inbox", daemon=True
                )
                session.thread.start()
        _end(earlier)

    # The background thread

    def _loop(self, session: _Session) -> None:
        try:
            while True:
                session.wake.wait(self._visit(session))
                session.wake.clear()
                session.check()
        except _Stopped:
            pass

    def _visit(self, session: _Session) -> float:
        """Look once, and return the seconds until the next look."""
        try:
            problem = self._look(session)
        except ChannelError as error:
            session.check()
            if session.failures == 0:
                log.warning("the inbox %s cannot be reached: %s", session.folder, error)
            session.error = _line(error)
            session.prepared = False
            delay = RETRY_SECONDS[min(session.failures, len(RETRY_SECONDS) - 1)]
            session.failures += 1
            return delay
        except Exception as error:
            session.error = session.note_trouble("looking at the inbox", error)
            return LOOK_SECONDS
        if session.failures > 0:
            log.info("the inbox %s can be reached again", session.folder)
        session.error = problem
        session.failures = 0
        return LOOK_SECONDS

    def _look(self, session: _Session) -> str | None:
        """Do all there is to do. Returns a line about what failed for only one file or job."""
        if not session.prepared:
            if session.channel is None:
                session.channel = session.ask(self._open_channel, session.folder)
            session.ask(session.channel.prepare)
            session.prepared = True
            self._projects = None  # The folder may be a new one.
        messages = session.ask(session.channel.messages)
        failure, problem = self._take_messages(session, messages)
        try:
            self._publish_projects(session)
        except EntryError as error:
            session.note_trouble("publishing the list of projects", error)
            problem = problem or _line(error)
        job_problem = self._publish_jobs(session)
        if failure is not None:
            raise failure
        return problem or job_problem

    def _take_messages(
        self, session: _Session, messages: list[Message]
    ) -> tuple[ChannelError | None, str | None]:
        """Do what every message says. One that cannot be dealt with does not stop the others.

        Returns the first failure of the channel, and a line about the first one that concerns
        only one file.
        """
        unreadable = {}
        cancels = []
        submits = []
        failure = None
        trouble = None
        for message in messages:
            about = f"handling {message.name!r}"
            try:
                problem = self._sort(session, message, cancels, submits)
                if problem is not None:
                    file = _file_of(message)
                    known, since = session.first_seen.get(message.name, (None, 0.0))
                    if known != file:
                        since = time.monotonic()  # Another file may have taken the name.
                    unreadable[message.name] = (file, since)
                    if time.monotonic() - since >= UNREADABLE_SECONDS:
                        self._set_aside(session, message, problem)
                        del unreadable[message.name]
            except EntryError as error:
                session.note_trouble(about, error)
                trouble = trouble or _line(error)
            except ChannelError as error:
                failure = failure or error
            except Exception as error:
                line = session.note_trouble(about, error)
                trouble = trouble or line
        session.first_seen = unreadable
        # Cancels go first, so that a job that arrives together with its cancel never starts.
        # If one fails, the job it names waits for the next look as well.
        held = set()
        for action, orders in [(self._cancel, cancels), (self._submit, submits)]:
            for message, order in orders:
                session.check()
                if type(order) is Submit and order.id in held:
                    continue
                about = f"handling {message.name!r}"
                try:
                    action(session, order)
                    session.move(session.channel.remove, message)
                except EntryError as error:
                    session.note_trouble(about, error)
                    trouble = trouble or _line(error)
                except ChannelError as error:
                    failure = failure or error
                except Exception as error:
                    if type(order) is Cancel:
                        held.add(order.target)
                    line = session.note_trouble(about, error)
                    trouble = trouble or line
        return failure, trouble

    def _sort(
        self, session: _Session, message: Message, cancels: list, submits: list
    ) -> str | None:
        """Put a message with what it asks for on its list, or return why it makes no sense.

        One that has an ID but makes no sense otherwise is refused at once.
        """
        if message.text is None:
            return message.problem or "It cannot be read."
        try:
            order = inboxfile.parse(message.text)
        except InboxFileError as error:
            if error.id is None:
                return _line(error)
            self._refuse(session, error.id, _line(error))
            session.move(session.channel.remove, message)
            return None
        if type(order) is Cancel:
            cancels.append((message, order))
        else:
            submits.append((message, order))
        return None

    def _set_aside(self, session: _Session, message: Message, problem: str) -> None:
        digest = _digest(message.name)[:8]
        text = resultfile.render_unreadable(message.name, problem)
        # Reported first: once the file is away, nothing would bring a missing report back.
        # Another file with this name and problem gets a report of its own.
        version = _digest(text + repr(_file_of(message)))
        self._publish(session, f"unreadable-{digest}.md", text, version)
        session.move(session.channel.set_aside, message)

    # What a message asks for

    def _submit(self, session: _Session, order: Submit) -> None:
        reason = self._jobs.refusal(order.request.submission_id)
        if reason is None:
            reason = self._start_job(order.request)
        if reason is not None:
            self._refuse(session, order.id, reason)

    def _start_job(self, request: JobRequest) -> str | None:
        """Submit a job, and return why there is none. Without a reason, there is a job."""
        try:
            if self._jobs.submitted(request) is None:
                self._check_phone_may(request)
                self._check_room()
                self._runner.submit(request)
            return None
        except SubmissionCancelled:
            return CANCELLED
        except DuplicateSubmission as error:
            return _line(error)
        except ValueError as error:
            # A job that failed at once is on record, and its own result says why.
            if self._jobs.submitted(request) is not None:
                return None
            return _line(error)

    def _check_phone_may(self, request: JobRequest) -> None:
        """Raise ValueError for what no phone job may use. The runner checks the project."""
        if request.profile not in PHONE_PROFILES:
            raise ValueError(f"A job from the phone cannot have the profile {request.profile}.")
        agent = base.get_agent(request.agent or self._config.default_agent)
        if not agent.confined:
            raise ValueError(
                f"{agent.name} can read outside its project, so it takes no jobs from the phone."
            )

    def _check_room(self) -> None:
        """Raise EntryError, which leaves the file for a later look, if too many jobs wait."""
        unfinished = 0
        for job in self._jobs.own_jobs_in(["queued", "running"]):
            if job.origin == ORIGIN:
                unfinished += 1
        if unfinished >= MOST_WAITING:
            raise EntryError(
                f"{unfinished} phone jobs are queued or running."
                " Further ones stay in the inbox until one ends."
            )

    def _cancel(self, session: _Session, order: Cancel) -> None:
        own_id = SUBMISSION_PREFIX + order.id
        earlier = self._jobs.job_of(own_id)
        if earlier is not None:
            self._refuse(session, order.id, f"This ID was already used for job {earlier.id}.")
            return
        used = USED_BY_CANCEL.format(target=order.target)
        reason = self._jobs.refusal(own_id)
        if reason is None:
            reason = self._stop_target(order.target)
            self._jobs.refuse_submission(own_id, reason or used, time.time())
        if reason is not None and reason != used:
            self._refuse(session, order.id, reason)

    def _stop_target(self, target: str) -> str | None:
        """Stop the job, or see to it that it never starts. Returns why neither is possible."""
        unknown = _line(f"There is no job {target} from the phone.")
        try:
            job = self._jobs.job(target)
        except ValueError:
            job = None
        # The store also finds a job by the start of its ID.
        if job is None or job.id != target:
            if ID_PATTERN.fullmatch(target) is None:
                return unknown
            job = self._jobs.cancel_submission(SUBMISSION_PREFIX + target, time.time())
            if job is None:
                return None
        if job.origin != ORIGIN:
            return unknown
        self._runner.stop(job.id)
        return None

    def _refuse(self, session: _Session, file_id: str, reason: str) -> None:
        """Record that this ID makes no job, and publish the first reason."""
        submission_id = SUBMISSION_PREFIX + file_id
        self._jobs.refuse_submission(submission_id, reason, time.time())
        # There is none on record if the ID made a job before, or was cancelled.
        kept = self._jobs.refusal(submission_id) or reason
        text = resultfile.render_refusal(file_id, kept)
        self._publish(session, f"refused-{file_id}.md", text)

    # Results

    def _publish_projects(self, session: _Session) -> None:
        names = []
        for project in self._store.projects():
            if project.missing or project.hidden:
                continue
            if self._jobs.permission(project.id)[0]:
                names.append(project.name)
        if self._projects != (session.folder, names):
            session.ask(session.channel.publish_projects, names)
            self._projects = (session.folder, names)

    def _publish_jobs(self, session: _Session) -> str | None:
        """Write the results that changed. Returns a line about the first job that failed."""
        trouble = None
        for job in self._jobs.jobs_from(ORIGIN):
            session.check()
            name = f"{job.id}.md"
            # What is on record may be from a channel left behind, whose call returned late.
            if session.shown.get(job.id) == (job, self._jobs.published(name)):
                continue
            try:
                # Told apart by the text in UTC, so that a journey does not change every result.
                digest = _digest(resultfile.render(job, time.gmtime))
                self._publish(session, name, resultfile.render(job), digest)
                session.shown[job.id] = (job, digest)
            except EntryError as error:
                session.note_trouble(f"publishing job {job.id}", error)
                trouble = trouble or _line(error)
            except ChannelError:
                raise
            except Exception as error:
                line = session.note_trouble(f"publishing job {job.id}", error)
                trouble = trouble or line
        return trouble

    def _publish(
        self, session: _Session, name: str, text: str, digest: str | None = None
    ) -> None:
        """Write a result, unless it was written before: the person may have deleted it.

        The digest tells results apart. Without one, it is that of the text.
        """
        if digest is None:
            digest = _digest(text)
        if self._jobs.published(name) != digest:
            session.ask(session.channel.publish, name, text)
            self._jobs.note_published(name, digest)


def _end(session: _Session | None) -> None:
    """Stop a session. Its thread is left behind if it hangs."""
    if session is not None:
        session.stop()
        session.thread.join(CLOSE_SECONDS)


def _file_of(message: Message) -> Message:
    """Return what tells this file from another one of its name.

    What is wrong with it does not: that may change from one try to the next.
    """
    return replace(message, problem=None)


def _digest(text: str) -> str:
    # A file's name can hold bytes that are not text.
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _line(reason: Exception | str) -> str:
    """Return one line that is fit to show and that the database takes."""
    return one_line(str(reason).encode("utf-8", errors="replace").decode("utf-8"))
