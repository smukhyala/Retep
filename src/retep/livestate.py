"""Follows jobs and projects in the background while the interface is open."""

import threading
import time
from collections.abc import Callable

from retep import client, launcher
from retep.jobrender import NEXT, next_command
from retep.render import clean, first_line, job_state

JOBS_SECONDS = 2.0
# Projects change seldom: every so many looks at the jobs.
PROJECTS_EVERY = 15


class LiveState:
    """What the daemon last said. A thread asks it, so that the prompt never waits.

    It never starts the daemon: somebody who has just stopped it should find it stopped.
    announce receives one line for each job that ends or needs a person. changed is called
    after every look that found something new.
    """

    def __init__(self, announce: Callable[[str], None], changed: Callable[[], None]):
        self._announce = announce
        self._changed = changed
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._follow, daemon=True)
        self._running = False
        self._jobs: list[dict] | None = None
        self._projects: list[str] = []

    def begin(self, jobs: list[dict], projects: list[str], running: bool) -> None:
        """Take what is stored as what was last seen, until the daemon has answered."""
        with self._lock:
            if self._jobs is not None:
                return  # Or what ended since would not be told.
            self._jobs = jobs
            self._projects = projects
            self._running = running

    def start(self) -> None:
        """Begin to follow."""
        self._thread.start()

    def close(self) -> None:
        """Stop following. A request under way is left to end by itself."""
        self._stop.set()

    def running(self) -> bool:
        """Say whether the daemon answered the last time."""
        with self._lock:
            return self._running

    def jobs(self) -> list[dict]:
        """Return the jobs last seen, newest first."""
        with self._lock:
            return list(self._jobs or [])

    def projects(self) -> list[str]:
        """Return the names of the projects last seen that are still there."""
        with self._lock:
            return list(self._projects)

    def look(self, with_projects: bool) -> None:
        """Ask the daemon once and tell about what changed."""
        try:
            if not launcher.is_running():
                raise client.DaemonUnavailable
            daemon_client = client.Client()
            jobs = daemon_client.get("/jobs")["jobs"]
            names = None
            if with_projects:
                names = []
                for project in daemon_client.get("/projects")["projects"]:
                    if not project["missing"]:
                        names.append(project["name"])
        except client.NoAnswer:
            return  # It is busy, not gone.
        except (client.DaemonUnavailable, client.RequestFailed, OSError):
            with self._lock:
                differs = self._running
                self._running = False
            if differs:
                self._changed()
            return
        with self._lock:
            earlier = self._jobs
            differs = not self._running or jobs != earlier
            self._running = True
            self._jobs = jobs
            if names is not None:
                differs = differs or names != self._projects
                self._projects = names
        if earlier is not None:
            for line in news(earlier, jobs):
                self._announce(line)
        if differs:
            self._changed()

    def _follow(self) -> None:
        count = 0
        while not self._stop.is_set():
            self.look(with_projects=count % PROJECTS_EVERY == 0 or not self.projects())
            count += 1
            self._stop.wait(JOBS_SECONDS)


def news(earlier: list[dict], jobs: list[dict]) -> list[str]:
    """Return a line for each job that has ended or stopped since, oldest first."""
    known = {}
    for job in earlier:
        known[job["id"]] = (job["state"], job["finished_at"])
    oldest = None
    if earlier:
        oldest = earlier[-1]["created_at"]
    lines = []
    for job in reversed(jobs):
        # Someone who cancelled a job knows.
        if job["state"] not in NEXT or known.get(job["id"]) == (job["state"], job["finished_at"]):
            continue
        # The list has an end, and a job from before it can move into view.
        if job["id"] not in known and oldest is not None and job["created_at"] < oldest:
            continue
        job_id = clean(job["id"])
        parts = [f"Job {job_id} {_ending(job)}", clean(job["project_name"])]
        # What the agent says it did, or else the task, as for jobs from before it said.
        # Only of work that succeeded: beside "failed", "Fixed the export" would mislead.
        did = ""
        if job["state"] == "succeeded":
            report = job.get("report") or {}
            did = first_line(report.get("did") or "", 50)
        parts.append(did or first_line(job["prompt"], 50))
        lines.append(" · ".join(parts) + f"   /{next_command(job["state"], job.get("ending"))[1]} {job_id}")
    return lines


def _ending(job: dict) -> str:
    if job["state"] == "interrupted":
        return "was interrupted"
    return job_state(job, time.time())
