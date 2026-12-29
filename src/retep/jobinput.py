"""What an attempt is given: its prompt, session and setup, and the files closed to it."""

import json
import os
from dataclasses import asdict
from pathlib import Path

from retep import attemptfiles, memory, paths
from retep.agents import base
from retep.collectors.docs import KNOWN_NAMES
from retep.models import Attempt, Job, Project
from retep.redact import is_secret_name, redact

# How a refusal begins that may be over in a moment.
STILL_LOOKING = "Retep is still looking for your projects"
MAX_SCANNED = 20_000  # entries of a folder project searched for secret files
MAX_DIFF = 20_000  # characters of earlier changes given to a new session


class JobError(ValueError):
    """A request about a job cannot be done. The message is one line, fit to show."""


def project_named(projects: list[Project], name: str) -> Project | None:
    """Return the project with this name. Upper and lower case count only if two differ in it."""
    close = []
    for project in projects:
        if project.name == name:
            return project
        if project.name.casefold() == name.casefold():
            close.append(project)
    if len(close) == 1:
        return close[0]
    return None


def session_to_continue(attempts: list[Attempt], agent: str) -> str | None:
    """Return the last session, if it is this agent's and could still be opened."""
    for attempt in reversed(attempts):
        if attempt.session_id is not None:
            if attempt.agent != agent:
                return None
            folder = paths.attempt_folder(attempt.job_id, attempt.number)
            if attemptfiles.lost_session(attempt, folder):
                return None
            return attempt.session_id
    return None


def build_prompt(
    job: Job,
    project: Project,
    folder: Path,
    attempts: list[Attempt],
    session: str | None,
    notes: list[dict] | None = None,
    left_out: str | None = None,
) -> str:
    """Return what the next attempt is told.

    notes are those of jobstore.memories_for. left_out says why the job goes without setup.
    """
    parts = []
    if session is None:
        documents = []
        for name in KNOWN_NAMES:
            if (folder / name).is_file():
                documents.append(name)
        parts.append(base.build_prompt(job.prompt, project, documents))
        kept = memory.told(notes or [])
        if kept is not None:
            parts.append(kept)
        if attempts:
            if _has_earlier_work(job):
                parts.extend(_earlier_work(job))
            failure = failed_setup(attempts, job.parent_id is not None)
            if failure is not None:
                parts.append(attemptfiles.SETUP_TOLD.format(cause=failure))
        if left_out is not None:
            parts.append(attemptfiles.LEFT_OUT_TOLD.format(cause=left_out))
    elif job.parent_id is not None:
        # What an agent of a team is to do changes from attempt to attempt.
        parts.append(job.prompt)
    if job.next_profile is not None:
        parts.append(f"Your request was approved. This run has the profile {job.next_profile}.")
    if job.next_message is not None:
        parts.append(job.next_message)
    elif session is not None and job.parent_id is None:
        parts.append("Go on with the task from where you stopped.")
    if session is not None:
        parts.append("The same rules apply, and the same kind of report ends your work.")
    return "\n\n".join(parts)


def _has_earlier_work(job: Job) -> bool:
    """Say whether what earlier attempts changed is in the folder as they left it.

    In a team, only a worker that goes on where it stopped has it. For any other attempt the copy
    was brought to the combined work, which lacks what clashed.
    """
    if job.parent_id is None:
        return True
    return job.role == "worker" and job.next_reason not in ("fix", "clash") and not job.is_missing_work()


def _earlier_work(job: Job) -> list[str]:
    """Describe what earlier attempts left, for a session that knows nothing of them."""
    parts = []
    folder = paths.job_folder(job.id)
    report = attemptfiles.read_json(folder / "report.json")
    if report is not None:
        text = json.dumps(report, indent=2, ensure_ascii=False)
        parts.append(f"An earlier run of this task ended with this report:\n\n{text}")
    try:
        diff = (folder / "diff.patch").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        diff = ""
    if diff:
        shown = redact(diff)[:MAX_DIFF]
        if len(diff) > MAX_DIFF:
            shown += "\n[the rest is left out]"
        parts.append(f"Its changes are already in this folder. For information:\n\n{shown}")
    return parts


def secret_files(folder: Path) -> list[Path]:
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


def nested_projects(project: Project, projects: list[Project]) -> list[Path]:
    """Return the folders of other projects that lie inside this one."""
    folder = paths.true_path(project.path)
    found = []
    for other in projects:
        if other.id == project.id:
            continue
        places = [other.path]
        for checkout in other.checkouts:
            places.append(checkout.path)
        for place in places:
            place = paths.true_path(place)
            if place in found or place == folder or not place.exists():
                continue
            if paths.is_inside(place, folder):
                found.append(place)
    return found


def needs_setup(attempts: list[Attempt]) -> bool:
    """Say whether no agent has worked for a job yet. After one has, setup never runs."""
    for attempt in attempts:
        folder = paths.attempt_folder(attempt.job_id, attempt.number)
        if attemptfiles.reached_agent(attempt, folder):
            return False
    return True


def setup_ended(attempts: list[Attempt]) -> bool:
    """Say whether setup ran to its end in any of these attempts."""
    for attempt in attempts:
        if attemptfiles.setup_ended(paths.attempt_folder(attempt.job_id, attempt.number)):
            return True
    return False


def made_by_setup(job_id: str) -> dict[str, str]:
    """Return what setup had made when the first agent of a job began, as isolation.commit takes it.

    Only the copies of a team have a note of it. A later one is of an attempt after which still
    no agent had worked.
    """
    latest = 0
    made = {}
    for note in (paths.job_folder(job_id) / "attempts").glob(f"*/{attemptfiles.MADE_BY_SETUP}"):
        number = int(note.parent.name)
        if number > latest:
            latest = number
            made = attemptfiles.read_json(note)
    return made


def failed_setup(attempts: list[Attempt], runs_once: bool = False) -> str | None:
    """Return why setup failed, if an agent of this job has worked without it.

    With runs_once, as in a team, setup that ended is not run again. Then its failure also
    counts if no agent came after it.
    """
    for attempt in attempts:
        folder = paths.attempt_folder(attempt.job_id, attempt.number)
        failure = attemptfiles.setup_failure(folder)
        if failure is None:
            continue
        if attemptfiles.reached_agent(attempt, folder) or (runs_once and attemptfiles.setup_ended(folder)):
            return failure
    return None


def unanswered(job: Job, attempts: list[Attempt]) -> str | None:
    """Return what the person said last to a team's agent, if its last attempt may not have done it.

    For one that has to be made good. Ask only then.
    """
    if job.next_message is not None or not attempts:
        return job.next_message
    launch = attemptfiles.read_json(paths.attempt_folder(job.id, attempts[-1].number) / "launch.json")
    return None if launch is None else launch.get("message")


def left_out_setup(attempts: list[Attempt]) -> str | None:
    """Return why setup was left out, if an agent of this job has worked without it."""
    for attempt in attempts:
        folder = paths.attempt_folder(attempt.job_id, attempt.number)
        launch = attemptfiles.read_json(folder / "launch.json")
        if launch is not None and attemptfiles.reached_agent(attempt, folder):
            reason = launch.get("left_out")  # Not in one from before there was a question.
            if reason is not None:
                return reason
    return None


def setup_launch(command: str | None, folder: Path) -> dict | None:
    if command is None:
        return None
    return asdict(base.Launch(["/bin/sh", "-c", command], base.base_environment(folder)))
