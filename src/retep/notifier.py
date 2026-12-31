"""Tells the person on the Mac's screen when an agent or a plan needs them, if they turned it on.

config.notify is read at every look. What was already so when Retep started, or when this was
turned on, is not told: only changes are.
"""

import logging
import subprocess
import threading
import time
from collections.abc import Callable

from retep import agentsview, usage, waiting
from retep.config import Config
from retep.evening import Evening
from retep.jobstore import JobStore
from retep.models import Job
from retep.render import clean, first_line, telling_ending

LOOK_SECONDS = 5.0
SESSIONS_SECONDS = 120.0
PLANS_SECONDS = 1800.0
CLOSE_SECONDS = 2.0
SEND_SECONDS = 10
# The text goes in as arguments, so nothing in it is ever run as a script.
SCRIPT = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
TOLD = {
    "succeeded": "is finished. Look at it: retep review {id}",
    "failed": "failed. See why: retep jobs {id}",
    "needs_approval": "needs your approval: retep approve {id}",
    "interrupted": "was interrupted. Go on with it: retep resume {id}",
}
# For how a job or its team ended, where that says more than the state.
TOLD_OF_TEAM = {
    "not_tested": "is finished, but it counts as not tested. Look at it: retep review {id}",
    "stuck": "is stuck. See why: retep jobs {id}",
    "not_reviewed": "is not finished, because nobody reviewed it. See it: retep jobs {id}",
    "limit": "stopped at your limit. See what is done: retep jobs {id}",
    "plan_used_up": "stopped, because an agent's plan is used up. See more: retep jobs {id}",
    "question": "has a question for you: retep jobs {id}",
}

log = logging.getLogger(__name__)


def send(title: str, text: str) -> None:
    """Show one notification. Raises OSError or subprocess.SubprocessError if that fails."""
    subprocess.run(
        ["/usr/bin/osascript", "-e", SCRIPT, title, text],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=SEND_SECONDS, check=True,
    )


class Notifier:
    """Looks for changes in the background, and tells each once."""

    def __init__(
        self,
        jobs: JobStore,
        config: Config,
        show: Callable[[str, str], None] = send,
        sessions: Callable[[], list[dict] | None] = agentsview.claude_sessions,
        plans: Callable[[], list[usage.Plan]] = usage.read_plans,
        evening: Evening | None = None,
    ):
        """Take note of how the jobs are now. Make it before the runner settles what it missed."""
        self._jobs = jobs
        self._config = config
        self._show = show
        self._sessions = sessions
        self._plans = plans
        self.evening = evening  # may also be given later, as what is due comes from elsewhere
        self.meetings = None  # a meeting.Reminder, given later for the same reason
        self.later = None  # a later.Later, whose reminders come also with notifications off
        self._known_jobs = self._job_states()
        self._was_on = config.notify
        self._known_sessions: set[str] | None = None
        self._low_plans: set[tuple[str, str]] | None = None
        self._next_sessions = 0.0
        self._next_plans = 0.0
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None

    def start(self) -> None:
        """Begin looking, in the background."""
        self._thread = threading.Thread(target=self._loop, name="retep-notifier", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop looking. A slow look is left to end with the process."""
        self._closing.set()
        if self._thread is not None:
            self._thread.join(CLOSE_SECONDS)

    def tell(self, title: str, text: str) -> bool:
        """Show one notification, and keep what went wrong for `notify` to say. Return whether it was shown."""
        try:
            self._show(first_line(title, 60), first_line(text, 180))
            self.error = None
            return True
        except (OSError, subprocess.SubprocessError) as error:
            self.error = f"macOS did not take the last notification ({type(error).__name__})."
            log.warning(self.error)
            return False

    def look(self, now: float) -> None:
        """Tell what changed since the last look."""
        if self.later is not None:
            try:
                self.later.look(now, self.tell)
            except (ValueError, OSError):
                log.warning("the reminders could not be read or changed")
        states = self._job_states()
        if not self._config.notify:
            self._known_jobs = states
            self._was_on = False
            return
        if not self._was_on:
            self._was_on = True
            self._known_jobs = states
            self._known_sessions = None
            self._low_plans = None
            self._next_sessions = 0.0
            self._next_plans = 0.0
        for job_id, state in states.items():
            if self._known_jobs.get(job_id) != state and state[0] in TOLD:
                self._tell_job(self._jobs.job(job_id))
        self._known_jobs = states
        if now >= self._next_sessions:
            self._next_sessions = now + SESSIONS_SECONDS
            self._look_at_sessions()
        if now >= self._next_plans:
            self._next_plans = now + PLANS_SECONDS
            self._look_at_plans()
        if self.meetings is not None:
            for title, text in self.meetings.look(now):
                self.tell(title, text)
        if self.evening is not None:
            said = self.evening.look(now, self._config.evening)
            if said is not None:
                self.tell(*said)

    def _loop(self) -> None:
        while not self._closing.wait(LOOK_SECONDS):
            try:
                self.look(time.time())
            except Exception:
                log.exception("looking for something to tell failed")

    def _job_states(self) -> dict[str, tuple]:
        states = {}
        for job in self._jobs.jobs():
            states[job.id] = (job.state, job.finished_at)
        return states

    def _tell_job(self, job: Job) -> None:
        if job.state in TOLD:
            told = TOLD_OF_TEAM.get(telling_ending(job.state, job.ending)) or TOLD[job.state]
            said = waiting.told(job) or told.format(id=job.id)
            text = f"{first_line(job.prompt, 60)}: {said}"
            self.tell(f"Retep · {clean(job.project_name)}", text)

    def _look_at_sessions(self) -> None:
        """Tell of Claude sessions outside Retep that have come to need the person."""
        sessions = self._sessions()
        if sessions is None:
            return
        waiting = {}
        for session in sessions:
            if session["pid"] is not None and session["state"] == "needs you":
                waiting[session["id"]] = session
        if self._known_sessions is not None:
            for session_id, session in waiting.items():
                if session_id not in self._known_sessions:
                    folder = session["folder"].rstrip("/").rpartition("/")[2]
                    self.tell(f"Claude · {clean(folder)}", "A session needs you. See it: retep agents")
        self._known_sessions = set(waiting)

    def _look_at_plans(self) -> None:
        """Tell of allowances that have come to be nearly used up."""
        low = set()
        for plan in self._plans():
            if plan.error is not None:
                # Not knowing is no change.
                for known in self._low_plans or set():
                    if known[0] == plan.agent:
                        low.add(known)
            for window in plan.windows:
                if window.general and 100 - window.used < usage.LOW:
                    low.add((plan.agent, window.name))
        if self._low_plans is not None:
            for agent, name in sorted(low - self._low_plans):
                text = f"Less than {usage.LOW}% is left ({name}). See: retep usage"
                self.tell(f"{agent.capitalize()} plan is running low", text)
        self._low_plans = low
