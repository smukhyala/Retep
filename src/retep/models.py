"""Records shared by every module."""

from dataclasses import dataclass, field
from pathlib import Path

# How the note of a job begins to say that its agent worked without setup.
SETUP_FAILED = "Setup failed: "
# What follows the reason. What comes after it in the note is what to do about it.
SETUP_FAILED_END = ". The agent went on without it."
# What a note says to do about a failed setup. {} is the project's name, as a shell takes it.
SETUP_ADVICE = (
    " Once setup is repaired, a new job runs it again. (To try it: retep projects check {})"
)
# How the sentence begins and ends that says why setup was left out.
SETUP_LEFT_OUT = "Setup was not run: "
SETUP_LEFT_OUT_END = ". The agent works without it. A new retep run in a terminal asks about it."
# What a note says that is no trouble, only how things went. /watch leaves these out.
NOTE_APPROVED_ONCE = (
    "You had approved {} for the last run only. This one has the profile {} again, so it may stop"
    " and ask."
)
NOTE_NEW_SESSION = (
    "There was no {} session to continue, so a new one starts from the task, the last report and"
    " the changes."
)
NOTE_OTHER_MODEL = "The model {} was for {}, so {} uses its default."
NOTE_CLEARED = "Its copy of the project was cleared, because no work was only there."
NOTE_MADE_BY_SETUP = "Not part of its work: {}. Setup made this, and the agent did not change it."
# Who wrote a job's error, where that is no agent.
RETEP = "retep"
# Where `do` keeps what it fetched of pull requests, by number. Outside refs/remotes, because
# what is there can make a commit count as the person's own.
PULL_REFS = "refs/retep/pulls/"


def pull_number(ref: str | None) -> int | None:
    """Return the number of the pull request that a ref of PULL_REFS is about, or None."""
    number = (ref or "").removeprefix(PULL_REFS)
    if number == ref or not (number.isascii() and number.isdigit()):
        return None
    return int(number)


def start_name(ref: str) -> str:
    """Return what to call the ref that a job starts from. It still has to be cleaned."""
    number = pull_number(ref)
    return ref if number is None else f"pull request #{number}"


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
    # The full ID of the commit that the person agreed to run setup on, though it is not their own.
    setup_commit: str | None = None
    team: bool = False  # whether a team does it
    token_limit: int | None = None  # new tokens for all its agents together; None means the setting


@dataclass
class Report:
    """How an agent says its work ended."""

    outcome: str  # "done", "blocked" or "needs_approval"
    summary: str
    requested_profile: str | None  # None with "needs_approval" means only the person can do it
    reason: str | None
    # The work in words for a person who is no engineer. Empty in reports from before.
    did: str = ""  # at most five words
    eli5: str = ""
    decisions: list[dict] = field(default_factory=list)  # each {"what": str, "why": str}
    result: dict | None = None  # what only some kinds of work report


@dataclass
class Job:
    """One piece of work for an agent, whatever number of attempts it takes.

    A job that a team does has no attempts of its own. Each of its agents has a job with
    parent_id, called a child, which the person sees only as a part of theirs.
    """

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
    # Where its agent's work starts. A child's copy is made at its parent's, where setup runs, and
    # is brought to this one, which may hold the work of other agents, before the agent starts.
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
    setup_commit: str | None = None  # the one the person agreed to run setup on
    is_team: bool = False
    parent_id: str | None = None
    role: str | None = None  # a child's, one of those in config.TEAM
    piece: int | None = None  # of the plan, from 1; None for a role that has no piece
    plan: dict | None = None  # what a team's orchestrator returned
    plan_number: int = 1  # the current one of a team, and the one that a child belongs to
    token_limit: int | None = None  # as in JobRequest
    merged: list[str] = field(default_factory=list)  # commits of children already combined
    # RETEP if all of error is Retep's own words, or else the agent whose words it is or may hold.
    # None without an error, and where nobody recorded it.
    error_by: str | None = None
    # For a child in the queue: what its next attempt gets as its round and reason.
    next_round: int = 0
    next_reason: str | None = None
    # Of a child's work, since the last time that all work was combined.
    clashes: int = 0
    # How a team ended: one of decide.ENDINGS. None if it was stopped or refused. A job of one agent,
    # also of one in a team, has only "limit", if it was stopped for that.
    ending: str | None = None
    # The one the person asked for, which then has every role in a team; None means the settings.
    chosen_agent: str | None = None
    # Of a team's worker: its work that clashed, the oldest first, each {"base", "commit", "is_older"}.
    # base is where the work started from. is_older says that later work of the same worker was
    # combined. Until then it is missing in the result, and afterwards it may be, or parts of it.
    taken_out: list[dict] = field(default_factory=list)
    # The number of the first attempt that counts for the limit. For a team, its plan_number says
    # which of its agents do.
    limit_from: int = 1
    # Of a team's agent: a sentence on why it is not the usual one for its role, if so.
    switched: str | None = None
    # Of a team that ended with "question" or "approval": the ID of the agent whose words it shows.
    # An answer, an approval and a refusal are for that one only.
    asking: str | None = None

    def is_missing_work(self) -> bool:
        """Say whether work of this agent clashed, and nothing that it did later was combined."""
        return bool(self.work_taken_out(is_older=False))

    def work_taken_out(self, is_older: bool) -> list[dict]:
        """Return the entries of taken_out with this is_older."""
        result = []
        for work in self.taken_out:
            if work["is_older"] is is_older:
                result.append(work)
        return result

    def has_landed(self) -> bool:
        """Say whether all its work was taken over. What a later attempt did was not."""
        return self.landed_at is not None and self.landed_at >= (self.finished_at or 0)

    def done_by(self) -> str:
        """Return the name of its agent, or "team" if several do it."""
        return "team" if self.is_team else self.agent

    def is_cleared(self) -> bool:
        """Say whether its worktree was set aside because no work was only there. The branch stays."""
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
    # As in tokens.Tokens, also while it runs. None means not counted, which is not 0.
    new_tokens: int | None = None
    cached_tokens: int | None = None
    round: int = 0  # of fixes, in a team; 0 is the work itself
    reason: str | None = None  # why a team started it again; None for the first


@dataclass
class JobEvent:
    """One thing that happened in a job. Numbers count from 1 through all its attempts.

    kind       text                        data
    started    one line                    {}
    setup_started  the setup command       {}
    setup      the setup command, ended    {"exit_code": int | null}
    message    what the agent said         {}
    command    the command that ended      {"exit_code": int | null, "output": str}
               or, with "id", that began   {"exit_code": null, "output": "", "id": str}
    command_end    empty                   {"id": of its command, "exit_code": int | null}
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
