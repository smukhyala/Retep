"""Records shared by every module."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Checkout:
    """One working folder of a project. Times everywhere are Unix seconds."""

    path: Path
    is_main: bool
    last_active: float
    # When work last happened, if last_active is not proof of it: merely looking at a
    # repository can change last_active. None means the same as last_active.
    last_work: float | None = None


@dataclass
class FoundProject:
    """A project as discovery sees it, before it has a Retep ID."""

    local_key: str
    kind: str  # "git" or "folder"
    path: Path
    remote_hint: str | None
    checkouts: list[Checkout]


@dataclass
class Project:
    """A project with its permanent Retep ID and unique display name."""

    id: str
    name: str
    kind: str  # "git" or "folder"
    path: Path
    remote_hint: str | None
    checkouts: list[Checkout]
    missing: bool
    # No longer found, though its folder is still there, as when it was excluded.
    hidden: bool = False


@dataclass
class Fact:
    """One observed thing. IDs are "<kind>:<project id or 'machine'>:<n>"."""

    id: str
    project_id: str | None
    collector: str
    kind: str
    value: dict
    source: str
    observed_at: float


@dataclass
class CollectorError:
    """The latest failure of one collector, for one project or the machine."""

    collector: str
    project_id: str | None
    message: str
    at: float


# What an agent may do, from least to most. "edit" writes only in the job's own copy.
PROFILES = ["read", "edit", "edit+network"]
STATES = [
    "queued",
    "running",
    "succeeded",
    "failed",
    "needs_approval",
    "cancelled",
    "interrupted",
]


@dataclass
class JobRequest:
    """What was asked for. The same submission_id never makes a second job."""

    project: str  # the project's name
    prompt: str
    profile: str = "edit"
    agent: str | None = None  # None means the default agent
    from_ref: str | None = None  # None means the commit checked out in the main folder
    origin: str = "cli"
    submission_id: str | None = None
    model: str | None = None  # in the agent's own words; None means the agent's default


@dataclass
class Report:
    """How an agent says its work ended."""

    outcome: str  # "done", "blocked" or "needs_approval"
    summary: str
    requested_profile: str | None  # None with "needs_approval" means only the person can do it
    reason: str | None


@dataclass
class Job:
    """One piece of work for an agent, whatever number of attempts it takes."""

    id: str
    project_id: str
    project_name: str  # as it was when the job was submitted
    prompt: str
    agent: str
    profile: str  # an approval grants another profile to one attempt, and does not change this
    origin: str
    machine: str
    state: str  # one of STATES
    created_at: float
    finished_at: float | None = None
    base_ref: str | None = None
    base_commit: str | None = None
    branch: str | None = None
    worktree: Path | None = None
    report: Report | None = None
    error: str | None = None
    note: str | None = None
    # Saved when the worktree is made, because the agent may replace the worktree's .git file.
    common_dir: Path | None = None
    git_dir: Path | None = None
    from_ref: str | None = None  # the ref that was asked for; base_ref is the one used
    uncommitted: int = 0  # changes in the main folder that were left out of the worktree
    changed_files: list[str] = field(default_factory=list)
    # What the next attempt is to use, set by resume and approve while the job is queued.
    next_message: str | None = None
    next_agent: str | None = None
    next_profile: str | None = None
    pull_request: str | None = None  # the address of the one made of its work
    landed_at: float | None = None  # when its work was seen to be taken over
    model: str | None = None  # the one that was asked for; None means the agent's default

    def has_landed(self) -> bool:
        """Say whether all its work was taken over. What a later attempt did was not."""
        return self.landed_at is not None and self.landed_at >= (self.finished_at or 0)

    def is_cleared(self) -> bool:
        """Say whether its worktree was removed because its work is merged. The branch stays."""
        return self.worktree is None and self.branch is not None


@dataclass
class Attempt:
    """One run of an agent for a job. It is never started twice."""

    job_id: str
    number: int  # from 1
    agent: str
    profile: str
    prompt: str
    session_id: str | None  # the vendor's, used only for resuming
    state: str  # "starting", "running" or "finished"
    started_at: float
    finished_at: float | None


@dataclass
class JobEvent:
    """One thing that happened in a job. Numbers count from 1 through all its attempts.

    kind       text                        data
    started    one line                    {}
    setup_started  the setup command       {}
    setup      the setup command, ended    {"exit_code": int | null}
    message    what the agent said         {}
    command    the command that ended      {"exit_code": int | null, "output": str}
    file       the changed file's path     {"change": "add" | "update" | "delete"}
    usage      one line                    {"input_tokens": int, "output_tokens": int}
    finished   one line                    {"state": the job's state}
    """

    number: int
    attempt: int
    at: float
    kind: str
    text: str
    data: dict
