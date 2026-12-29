"""One job as /watch shows it: who works on it, how that stands, and a recap without a model.

A job with one agent has that as its only member. For a team, members_of makes one of each agent,
also of those that have no job yet.

build only reads what it is given: no store, no files, no clock. What it returns is the answer
of GET /jobs/{id}/watch, described in jobroutes.

Texts are stored redacted already. They are not cleaned here: whatever prints them does that.
"""

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

from retep import attemptfiles, copies, eli5, jobrender, jobwork, render
from retep.models import (
    NOTE_APPROVED_ONCE,
    NOTE_CLEARED,
    NOTE_MADE_BY_SETUP,
    NOTE_NEW_SESSION,
    NOTE_OTHER_MODEL,
    RETEP,
    SETUP_ADVICE,
    SETUP_FAILED,
    SETUP_FAILED_END,
    SETUP_LEFT_OUT,
    SETUP_LEFT_OUT_END,
    Attempt,
    Job,
    Report,
)
from retep.team import decide, recap
from retep.team.base import get_role
from retep.team.engine import CLASHED

# What an agent is doing, by the state of its job.
AGENT_STATES = {
    "queued": "waiting",
    "running": "working",
    "succeeded": "done",
    "failed": "failed",
    "needs_approval": "needs_you",
    "cancelled": "failed",
    "interrupted": "failed",
}
# How a job that did not succeed ended, where no error says it.
ENDINGS = {
    "failed": "The job failed.",
    "interrupted": "The job was interrupted.",
    "cancelled": "The job was stopped.",
}
# What joins the word for a state to a length of time in the headline.
TIMED = {"running": "for", "succeeded": "in", "failed": "after", "cancelled": "after"}
# Which of the steps that `jobs <id>` lists comes first in these states. In others, review does.
DECIDING = {"needs_approval": ("approve", "resume"), "interrupted": ("resume",)}
UNFINISHED = ("plan_used_up", "stuck", "limit")  # endings after which going on comes first
STARTS_LATER = "It starts by itself after the plan resets, at {}."
TEAM = "team"  # by whom a team's report is, which has the words of several agents
# The sentence of waiting.sentence, which an agent's reason cannot take the place of unseen.
USED_UP = re.compile(r"The \w+ plan is used up\.")


def _as_written(template: str) -> re.Pattern:
    """Return what finds a sentence in a note that was made from a template."""
    return re.compile(re.escape(template).replace(re.escape("{}"), ".+?"))


# What a note says that is left out. Whatever else it says stands, so nothing new gets lost.
INFORMATION = [
    _as_written(NOTE_APPROVED_ONCE),
    _as_written(NOTE_NEW_SESSION),
    _as_written(NOTE_OTHER_MODEL),
    _as_written(NOTE_MADE_BY_SETUP),
    _as_written(NOTE_CLEARED),
    _as_written("Its copy of the project was cleared, because its work is merged."),  # of an older Retep
    # A team's copies are put away once it is over.
    _as_written(jobwork.ASIDE),
    _as_written("Its copy was set aside."),
    _as_written(SETUP_ADVICE.strip()),
    # The notes of a team's agents have this too, with the folder.
    re.compile(copies.OF_WORKER + r".*?\.(?=\s|$)"),
]


# Folders of tools are in nearly every copy, so this says nothing about the job.
NOT_LOOKED_INTO = re.compile(r"Not looked into: .+?\.(?=\s|$)")

# What jobwork.discard notes. A branch or copy that stays is no part of it.
DISCARDED = [
    _as_written("Its work was discarded. A copy of the changes is in diff.patch."),
    _as_written("It was discarded before an agent worked in its copy."),
    _as_written("Its commits are on the branch {}."),
]

# What each role of a team does: to follow "is", to stand by itself, and what it is for in both
# kinds of words. A worker has its piece of the plan instead.
TEAM_ROLES = {
    "orchestrator": (
        "planning the work", "plans the work", "It looks at the project and splits your task into parts.",
        "Reads the project and returns the plan: the pieces, their files and their order.",
    ),
    "tester": (
        "testing the work", "tests all of it together", "It tries out the work of all the others together.",
        "Runs the project's tests on the combined work, in a copy of its own.",
    ),
    "reviewer": (
        "reviewing the work", "reviews all of it", "It reads every change and says if it is good enough.",
        "Reads the diff of the combined work, and approves it or asks for fixes.",
    ),
    "checker": (
        "checking the work", "tests and reviews it", "It tries out the work, and says if it is good enough.",
        "Runs the project's tests on the work and reviews its diff.",
    ),
}
MAX_PHRASE = 60  # characters of what a plan says that a worker is doing
# Where a phrase of an agent's ends, so that it cannot go on as a sentence of Retep's.
PHRASE_END = re.compile(r"[.!?:;](\s|$)")


@dataclass
class Member:
    """One agent of a job. A job with a single agent is its own only member."""

    job: Job | None  # None while a team has not made it yet
    attempts: list[Attempt]
    name: str
    doing: str  # what it does, to follow "is", such as "fixing the export", or ""
    about: str  # what it is for, to show until it has said so itself, or ""
    activity: str = ""  # what it did last, or what a queued job waits for
    sent: dict | None = None  # the job as the daemon sends it, as for build
    # The rest is for the agents of a team.
    id: str = ""  # that of its job, or a name for its place while it has none
    agent: str = ""
    role: str | None = None
    piece: int | None = None
    after: list[int] = field(default_factory=list)  # the pieces that its own waits for
    label: str = ""  # its part of the work, in place of the job's task
    detail: str = ""  # about in technical words
    fix: int = 0  # the round of fixes it is in
    looks_again: bool = False  # it has looked at the work, and will again after the fixes
    is_over: bool = False  # whether its team starts nobody any more
    has_no_plan: bool = False  # it was to plan, gave no usable plan, and its team goes on without

    def state(self) -> str:
        """Return one of the values of AGENT_STATES."""
        if self.has_no_plan:
            return "done"  # Its failure is not the job's.
        if self.job is None or self.looks_again:
            return "waiting"
        return AGENT_STATES[self.job.state]


def members_of(
    parent: Job, children: list[tuple[Job, list[Attempt]]], agents: dict[str, str] | None = None
) -> list[Member]:
    """Return the agents of a team in the order in which they work, also those still to come.

    children are the jobs of the present plan with their attempts, and agents the agent for each
    role, as in the settings.
    """
    found = {}
    latest = 0
    for child, attempts in children:
        found[child.role, child.piece] = (child, attempts)
        latest = max(latest, _round_of(child, attempts))
    plan = _plan(parent, found)
    is_whole = plan is decide.WHOLE_TASK
    places = [("orchestrator", None)]
    if plan is not None:
        for number in range(1, len(plan["pieces"]) + 1):
            places.append(("worker", number))
        judges = ("checker",) if plan["size"] == "small" else ("tester", "reviewer")
        for role in judges:
            places.append((role, None))
    for place in found:
        if place not in places:
            places.append(place)
    workers = 0
    for role, _ in places:
        if role == "worker":
            workers += 1
    members = []
    for role, piece in places:
        child, attempts = found.get((role, piece), (None, []))
        name = get_role(role).title
        if role == "worker":
            doing, label, about, detail, after = _part(plan, piece)
            name = f"{name} {piece}" if workers > 1 else name
        else:
            doing, label, about, detail = TEAM_ROLES[role]
            after = []
        agent = parent.chosen_agent or (agents or {}).get(role, parent.agent)
        members.append(
            Member(
                child, attempts, name, doing, about,
                id=child.id if child is not None else f"{role}-{piece}" if piece else role,
                agent=child.agent if child is not None else agent,
                role=role, piece=piece, after=after, label=label, detail=detail,
                is_over=AGENT_STATES[parent.state] in ("done", "failed"),
            )
        )
        members[-1].has_no_plan = is_whole and role == "orchestrator"
        if child is not None and role == "worker":
            members[-1].fix = _round_of(child, attempts)
        elif child is not None and parent.state == "running" and role != "orchestrator":
            members[-1].looks_again = child.state == "succeeded" and _round_of(child, attempts) < latest
    return members


def _plan(parent: Job, found: dict) -> dict | None:
    """Return a team's plan, or None while there is none. Until then, the one before is stored.

    found has each child with its attempts, by role and piece. A worker that is there although
    the orchestrator gave no usable plan shows that the team goes on with decide.WHOLE_TASK.
    """
    orchestrator, _ = found.get(("orchestrator", None), (None, []))
    if orchestrator is None or orchestrator.state in ("queued", "running"):
        return None
    is_unusable = orchestrator.state == "failed"
    # In a report without a result there is nothing to judge it by.
    if orchestrator.state == "succeeded" and orchestrator.report is not None and orchestrator.report.result is not None:
        is_unusable = get_role("orchestrator").read(orchestrator.report.result) is None
    if is_unusable:
        return decide.WHOLE_TASK if ("worker", 1) in found else None
    # Discarding a team sets all its agents to cancelled. One stopped before it gave a plan has no workers.
    if orchestrator.state != "succeeded" and ("worker", 1) not in found:
        return None
    return parent.plan


def _part(plan: dict | None, piece: int) -> tuple[str, str, str, str, list[int]]:
    """Return what a worker does, its part of the work, about in both kinds of words, and after."""
    if plan is None or piece > len(plan["pieces"]):
        return "working on its part", "", "", "", []
    if plan is decide.WHOLE_TASK:
        return "working on the whole task", "the whole task", "It does all of your task.", "Does the whole task.", []
    known = plan["pieces"][piece - 1]
    phrase = render.first_line(PHRASE_END.split(known["doing"].strip() + " ")[0], MAX_PHRASE)
    return phrase or "working on its part", known["title"], known["eli5"], known["task"], known["after"]


def _round_of(child: Job, attempts: list[Attempt]) -> int:
    """Return the round of fixes that an agent is in, or was in last."""
    latest = child.next_round if child.state == "queued" else 0
    for attempt in attempts:
        latest = max(latest, attempt.round)
    return latest


def build(
    job: Job,
    members: list[Member],
    limit: int | None,
    simple: bool,
    now: float,
    sent: dict | None = None,
    earlier: Sequence[Attempt] = (),
    not_combined: Sequence[dict] = (),
    counted: int | None = None,
) -> dict:
    """Return the snapshot of a job. limit is the most new tokens it may use, or None.

    counted are those that count for it, or None if all do. earlier are the attempts of a team's
    plans before this one, whose tokens are in the sum but do not count for the limit.

    not_combined is what copies.not_combined returns, for a team that has ended.

    sent is the job as the daemon sends it. Only that says whether its plan is used up, or
    whether it waits for one.
    """
    state = AGENT_STATES[job.state]
    attempts = []
    for member in members:
        if member.job is not None and member.job.id == job.id:
            attempts = member.attempts
    last = attempts[-1] if attempts else None
    if job.is_team:
        parts = _recap_of_team(job, members, simple, not_combined, (sent or {}).get("waits_until"), now)
    else:
        parts = _recap(job, members, last, simple)
    texts = []
    for part in parts:
        texts.append(part["text"])
    agents = []
    for member in members:
        agents.append(_agent(member, simple, now))
    values = sent or asdict(job)
    return {
        "id": job.id,
        "project_name": job.project_name,
        "state": state,
        "headline": f"{job.project_name} · {_progress(values, last, now)}",
        "recap": " ".join(texts),
        "recap_parts": parts,
        "started_at": last.started_at if last is not None else job.created_at,
        "finished_at": job.finished_at,
        "agents": agents,
        "links": _links(members),
        "tokens": _tokens(members, earlier, limit, counted),
        "next": next_step(values, now),
    }


def next_step(job: dict, now: float) -> dict | None:
    """Return the step to take with a job, as {"words", "command"}, or None.

    job is as the daemon sends it, or as asdict gives it, which lacks what is known of a
    used-up plan. The command is one of those that `jobs <id>` lists, without "retep".
    If the work is not finished, going on comes before looking at it.
    """
    state = job["state"]
    if state == "running" or (state == "queued" and not job.get("waits_until")):
        return None
    commands = []
    for label, command in jobrender.next_steps(job, now):
        # To watch this job is what the person does already.
        if command.startswith("retep ") and command != f"retep watch {render.clean(job['id'])}":
            commands.append((label, command.removeprefix("retep ")))
    if not commands:
        return None
    is_unfinished = job.get("used_up") or render.telling_ending(state, job.get("ending")) in UNFINISHED
    wanted = ("resume",) if is_unfinished else DECIDING.get(state, ("review",))
    chosen = commands[0]
    for label, command in commands:
        if command.split()[0] in wanted:
            chosen = (label, command)
            break
    label, command = chosen
    words = label.rstrip(":")
    if command.startswith("review "):
        words = "Look at the changes"
    return {"words": words, "command": command}


def report_is_earlier(job: Job, ended_at: float | None) -> bool:
    """Say whether a job's report is of a run before the one that its state tells of.

    ended_at is when its last attempt ended, or None. While a job waits or works, its report
    is of an earlier run, and could read as this one's. So it is where a resumed job ended
    before an attempt did: an attempt that ends stores its report, or that there is none, with
    the same time for the job as for itself. A team has no attempts of its own to tell it by, but
    its report names the ending that it is about.
    """
    if job.report is None:
        return False
    if AGENT_STATES[job.state] in ("waiting", "working"):
        return True
    if job.is_team:
        return (job.report.result or {}).get("ending") != job.ending
    return ended_at is None or ended_at != job.finished_at


def _report(job: Job, attempts: list[Attempt]) -> Report | None:
    """Return what the agent said of the job as it stands."""
    ended_at = attempts[-1].finished_at if attempts else None
    return None if report_is_earlier(job, ended_at) else job.report


def _recap(job: Job, members: list[Member], last: Attempt | None, simple: bool) -> list[dict]:
    """Return how the job stands, as {"text", "by"} in reading order.

    by is None for Retep's own words, and else names the agent whose words the text is or may
    hold. What went wrong beside the job comes before anything an agent said.
    """
    state = AGENT_STATES[job.state]
    report = _report(job, [] if last is None else [last])
    agent = last.agent if last is not None else job.agent
    said = ""
    if report is not None:
        said = eli5.told(asdict(report), simple).strip()
    setup, notes = _notes(job.note)
    parts = []
    _add(parts, setup)
    if state == "waiting":
        _add(parts, "It waits to start.")
        _add(parts, notes)
        for member in members:
            if member.activity:
                _add(parts, member.activity)
                break
    elif state == "working":
        _add(parts, "The agent is working on it.")
        _add(parts, notes)
        for member in members:
            if AGENT_STATES[member.job.state] == "working" and member.activity:
                _add(parts, "Last:")
                _add(parts, member.activity, member.attempts[-1].agent)
                break
    elif state == "done":
        if not said:
            _add(parts, "The job is done.")
        _add(parts, notes)
        _add(parts, said, agent)
    elif state == "needs_you":
        _add(parts, notes)
        if report is None or not (report.reason or "").strip():
            _add(parts, "It needs you.")
        elif report.requested_profile is None:
            _add_asked(parts, "Only you can do this", report, agent)
        else:
            _add_asked(parts, f"It asks for {report.requested_profile}", report, agent)
        _add(parts, said, agent)
    else:
        error = (job.error or "").strip()
        writer = _error_by(job, last)
        if error and writer == RETEP:
            _add(parts, _sentence(error))
        else:
            # Never the agent's words alone, which could read as if all were well.
            _add(parts, ENDINGS[job.state])
        _add(parts, notes)
        if report is not None and report.outcome == "needs_approval":
            # The person refused it, or dropped the job.
            wanted = report.requested_profile or "something only you can do"
            _add_asked(parts, f"It had asked for {wanted}", report, agent)
        # A blocked agent's error can be the start of what it said, which is not told twice.
        if error and writer != RETEP and not said.startswith(error):
            _add(parts, _sentence(error), writer)
        _add(parts, said, agent)
    return parts


def _recap_of_team(
    job: Job, members: list[Member], simple: bool, not_combined: Sequence[dict], waits_until: float | None, now: float
) -> list[dict]:
    """Return how a team's job stands, as _recap does. An agent's words are by its name."""
    state = AGENT_STATES[job.state]
    report = _report(job, [])
    said = eli5.told(asdict(report), simple).strip() if report is not None else ""
    setup, notes = _notes_of_team(members)
    parts = []
    for reason in setup:
        if reason.removesuffix(SETUP_FAILED_END) not in said:  # Which can begin with it.
            _add(parts, reason)
    for member in members:
        switched = recap.switched(member.job, member.attempts) if member.job is not None else None
        # Each can have the same reason.
        if switched is not None and switched not in said and {"text": switched, "by": None} not in parts:
            _add(parts, switched)
    if waits_until is not None:
        _add(parts, STARTS_LATER.format(render.when(waits_until, now)))
    elif state == "waiting":
        _add(parts, "It waits to start.")
    elif state == "working":
        _add_work(parts, members, simple)
    elif not said:
        _add(parts, ENDINGS.get(job.state) or {"done": "The job is done.", "needs_you": "It needs you."}[state])
    error = (job.error or "").strip()
    # What the report begins with says this better.
    if error and state != "working" and not jobrender.is_covered(error, said):
        _add(parts, _sentence(error), None if _error_by(job, None) == RETEP else TEAM)
    _add(parts, _notes(job.note)[1])
    _add(parts, said, TEAM)
    if job.ending == "done" and report is not None and simple:
        # The one text that does not have them.
        ran = (report.result or {}).get("commands")
        if ran:
            _add(parts, recap.tests_told(ran, simple), TEAM)
    summary = report.summary if report is not None else ""
    # The simple words leave out commits, and say where they are.
    has_details = simple and "git diff " in summary and "git diff " not in said
    for entry in not_combined:
        if jobrender.is_named(entry, f"{said} {summary}"):
            continue
        work = f"The work of {entry['name']}"
        if simple and entry["commit"] is not None:
            has_details = True
            _add(parts, f"{work} was taken out after it clashed with that of others.")
        elif _is_said_to_be_left(entry["name"], said):
            _add(parts, f"{work} is {entry['place']}.")
        else:
            _add(parts, f"{work} is not in the result. It is {entry['place']}.")
    for note in notes:
        _add(parts, note)
    if has_details:
        _add(parts, f"\nDetails: retep jobs {job.id}")  # on a line of its own, so that it can be copied
    return parts


def _is_said_to_be_left(name: str, said: str) -> bool:
    """Say whether a team's report says of this worker that its work is not in the result."""
    for called in (name.lower(), f"the {name.lower()}"):
        if f"The work of {called} {recap.NOT_IN_IT}" in said:
            return True
    return False


def _add_work(parts: list[dict], members: list[Member], simple: bool) -> None:
    """Add what each agent does now, or how it ended, and who comes next."""
    is_held = False
    coming = ""
    is_whole = members[0].has_no_plan
    if is_whole:
        _add(parts, "There was no usable plan, so one worker does the whole task.")
    for member in members:
        if member.has_no_plan:
            continue
        if member.state() == "waiting" and (member.job is None or member.looks_again):
            coming = coming or member.name
        elif member.job.state == "running" and is_whole and member.role == "worker" and not member.fix:
            continue  # That is said already.
        elif member.job.state == "running":
            fix = f" (fix {member.fix} of {decide.MOST_ROUNDS})" if member.fix else ""
            _add(parts, f"{member.name} is {member.doing}{fix}.")
            _add_found(parts, member, members, simple)
        elif member.job.state == "queued":
            waits = f"{member.name}: {member.activity}" if member.activity else f"{member.name} is waiting for its turn."
            _add(parts, waits)
        elif member.job.state == "succeeded":
            if member.role != "orchestrator":  # That there is a plan shows by the others.
                _add(parts, f"{member.name} is finished.")
        else:
            is_held = True
            _add_trouble(parts, member)
    if len(members) == 1:
        coming = "the workers"
    if coming and not is_held:
        _add(parts, f"Next: {coming}.")


def _add_found(parts: list[dict], worker: Member, members: list[Member], simple: bool) -> None:
    """Add what a worker fixes now: the first problem that was found for its piece."""
    if worker.role != "worker" or not worker.fix:
        return
    for judge in members:
        if judge.role in ("orchestrator", "worker") or judge.job is None or judge.job.report is None:
            continue
        if _round_of(judge.job, judge.attempts) != worker.fix - 1:
            continue
        result = get_role(judge.role).read(judge.job.report.result)
        for problem in result["problems"] if result is not None else []:
            if problem["piece"] in (None, worker.piece):
                words = (simple and problem["eli5"].strip()) or problem["what"].strip()
                _add(parts, "What was found:")
                _add(parts, _sentence(words), judge.name)
                return


def _add_trouble(parts: list[dict], member: Member) -> None:
    """Add why an agent of a team did not finish, in its own words where it has said it."""
    job = member.job
    if job.state == "needs_approval" and job.report is not None:
        wanted = job.report.requested_profile or "something only you can do"
        _add_asked(parts, f"{member.name} asks for {wanted}", job.report, member.name)
        return
    words = {"failed": "failed", "interrupted": "was interrupted", "cancelled": "was stopped"}
    told = f"{member.name} {words.get(job.state, 'needs you')}"
    error = (job.error or "").strip()
    _add(parts, f"{told}:" if error else f"{told}.")
    if error:
        last = member.attempts[-1] if member.attempts else None
        _add(parts, _sentence(error), None if _error_by(job, last) == RETEP else member.name)


def _notes_of_team(members: list[Member]) -> tuple[list[str], list[str]]:
    """Return why setup failed, and what else went wrong with whom, each once.

    That an agent's work was discarded is left out: the note of the whole job says so.
    """
    setup = []
    told = {}
    for member in members:
        if member.job is None:
            continue
        reason, note = _notes(member.job.note)
        if reason and reason not in setup:
            setup.append(reason)
        if member.job.state == "cancelled" and member.job.branch is None:
            for pattern in DISCARDED:
                note = " ".join(pattern.sub("", note).split())
        if not copies.taken_out(member.job):
            # It has done its work again since.
            note = " ".join(_as_written(CLASHED).sub("", note).split())
        note = " ".join(NOT_LOOKED_INTO.sub("", note).split())
        aside = _as_written(jobwork.ASIDE).search(member.job.note or "")
        if aside is not None and (copies.ONLY_HERE in note or copies.UNREAD in note):
            note += f" {aside.group()}"  # Or nothing would say where to look.
        if note:
            told.setdefault(note, []).append(member.name)
    notes = []
    for note, names in told.items():
        notes.append(f"{', '.join(names)}: {note}")
    return setup, notes


def _add(parts: list[dict], text: str, by: str | None = None) -> None:
    if text:
        parts.append({"text": text, "by": by})


def _add_asked(parts: list[dict], words: str, report: Report, agent: str) -> None:
    """Add what an agent asked for in Retep's words, and in its own why."""
    reason = (report.reason or "").strip()
    _add(parts, f"{words}:" if reason else f"{words}.")
    if reason:
        _add(parts, _sentence(reason), agent)


def _error_by(job: Job, last: Attempt | None) -> str:
    """Return RETEP if a job's error is all its own words, or else the agent it may quote."""
    if job.error_by is not None:
        return job.error_by
    if _is_reteps(job, last):
        return RETEP
    return job.agent if last is None else last.agent


def _is_reteps(job: Job, last: Attempt | None) -> bool:
    """Say of an error from before its writer was recorded whether it is surely all Retep's.

    Where that cannot be told, the answer is no.
    """
    if job.error is None:
        return False
    report = job.report
    # As attemptfiles.outcome makes the error from a report.
    if report is not None and job.error == attemptfiles.one_line(report.reason or report.summary):
        return False
    if last is None:
        return not job.is_team  # No agent has run, unless in a job of its own.
    if job.error in (attemptfiles.LOST, attemptfiles.ENDED_OUTSIDE):
        return True
    return job.error.startswith(attemptfiles.SETUP_ERROR) or USED_UP.match(job.error) is not None


def _notes(note: str | None) -> tuple[str, str]:
    """Return what a job's note says of setup, and what else went wrong, each "" if nothing."""
    rest = note or ""
    setup = ""
    for start, end in [(SETUP_FAILED, SETUP_FAILED_END), (SETUP_LEFT_OUT, SETUP_LEFT_OUT_END)]:
        _, found, after = rest.partition(start)
        if found:
            reason, ended, _ = after.partition(end)
            setup = found + reason + ended
            rest = rest.replace(setup, "")
            break
    for pattern in INFORMATION:
        rest = pattern.sub("", rest)
    rest = " ".join(rest.split())
    if rest:
        rest = _sentence(rest)
    return setup, rest


def _sentence(text: str) -> str:
    """Return a text that ends as a sentence does, so that the next one does not run into it."""
    if text.endswith((".", "!", "?", "…")):
        return text
    return text + "."


def _progress(job: dict, last: Attempt | None, now: float) -> str:
    """Say in a few words how far a job is, with how long its last attempt or its team ran.

    The words are those of the other screens, but for what reads badly in a sentence.
    """
    state = job["state"]
    extra = ""
    word = render.job_state(job, now)
    if state == "queued":
        return word if job.get("waits_until") else "waiting to start"
    if state == "interrupted":
        return f"was {word}"  # When it stopped working is not known.
    if state == "succeeded":
        ending = render.telling_ending(state, job.get("ending"))
        extra = ", not tested" if ending == "not_tested" else ""
        word = "finished"
    if state not in TIMED or (last is None and not job["is_team"]):
        return word
    # A team's own job has no attempts, so all of it counts.
    started, finished = job["created_at"], job["finished_at"]
    if last is not None:
        started, finished = last.started_at, last.finished_at
    end = finished if finished is not None else now
    return f"{word} {TIMED[state]} {_lasted(end - started)}{extra}"


def _lasted(seconds: float) -> str:
    """Spell a length of time, to the minute up to a day."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return _count(minutes, "minute")
    if minutes >= 24 * 60:
        return _count(minutes // (24 * 60), "day")
    words = _count(minutes // 60, "hour")
    if minutes % 60:
        words += " " + _count(minutes % 60, "minute")
    return words


def _count(number: int, word: str) -> str:
    if number == 1:
        return f"1 {word}"
    return f"{number} {word}s"


def _agent(member: Member, simple: bool, now: float) -> dict:
    """Return one member as the diagram and its details show it."""
    job = member.job
    state = member.state()
    word = render.state_name(state)
    if state == "failed":  # Which stands for more than one state of a job.
        word = render.job_state(member.sent or asdict(job), now)
    report = None
    if job is not None and not member.looks_again:
        report = _report(job, member.attempts)
    label = member.label
    if job is not None and job.parent_id is None:
        label = job.prompt.strip().split("\n")[0].strip()
    if state == "waiting" and member.is_over:
        word = "not started"
        label = ""
    is_stopping = state == "working" and member.is_over
    if is_stopping:
        word = "stopping"
        label = ""
    if member.has_no_plan:
        word = "no usable plan"
        label = ""
    is_doing = bool(member.doing) and state != "done"
    if member.role is not None:
        is_doing = state == "working" and not is_stopping
    if is_doing:
        label = member.doing
    about = member.about
    if not simple and member.detail:
        about = member.detail
    summary = ""
    explanation = ""
    decisions = []
    if report is not None:
        # Beside a job that did not succeed, "Fixed the export" would mislead.
        if state == "done" and report.did.strip():
            label = report.did.strip()
        about = eli5.told(asdict(report), simple)
        summary = report.summary
        explanation = report.eli5
        for decision in report.decisions:
            decisions.append(dict(decision))
    new, cached = _counted(member.attempts)
    if not member.attempts and state != "waiting":
        new, cached = 0, 0  # It ended before any agent ran.
    return {
        "id": job.id if job is not None else member.id,
        "name": member.name,
        "role": member.role,
        "piece": member.piece,
        "agent": job.agent if job is not None else member.agent,
        "programs": _programs(member),
        "state": state,
        "word": word,
        "label": label,
        "doing": is_doing,
        "about": about,
        "activity": member.activity if state == "working" else "",
        "decisions": decisions,
        "summary": summary,
        "eli5": explanation,
        "new_tokens": new,
        "cached_tokens": cached,
        "fix": member.fix,
        "has_log": bool(member.attempts),
    }


def _links(members: list[Member]) -> list[list[str]]:
    """Return who hands work to whom in a team, by their IDs."""
    ids = {}
    waited_for = set()
    workers = []
    judges = []
    for member in members:
        ids[member.role, member.piece] = member.job.id if member.job is not None else member.id
        if member.role == "worker":
            workers.append(member)
            waited_for.update(member.after)
        elif member.role not in (None, "orchestrator"):
            judges.append(ids[member.role, None])
    links = []
    for member in workers:
        for piece in member.after:
            links.append([ids["worker", piece], ids["worker", member.piece]])
        if not member.after:
            links.append([ids["orchestrator", None], ids["worker", member.piece]])
    for member in workers:
        if judges and member.piece not in waited_for:
            links.append([ids["worker", member.piece], judges[0]])
    for before, after in zip(judges, judges[1:]):
        links.append([before, after])
    return links


def _programs(member: Member) -> list[str]:
    """Return the agents that worked on a member's job, in that order, each once."""
    found = []
    for attempt in member.attempts:
        if attempt.agent not in found:
            found.append(attempt.agent)
    return found or [member.agent if member.job is None else member.job.agent]


def _counted(attempts: list[Attempt]) -> tuple[int | None, int | None]:
    """Return the new and cached tokens of those attempts that were counted, or None for none."""
    new = None
    cached = None
    for attempt in attempts:
        if attempt.new_tokens is not None:
            new = (new or 0) + attempt.new_tokens
        if attempt.cached_tokens is not None:
            cached = (cached or 0) + attempt.cached_tokens
    return new, cached


def _tokens(members: list[Member], earlier: Sequence[Attempt], limit: int | None, counted: int | None) -> dict:
    """Return the new tokens of all members and those of earlier plans, also by agent."""
    attempts = list(earlier)
    for member in members:
        attempts.extend(member.attempts)
    total = 0
    by_agent = {}
    complete = True
    for attempt in attempts:
        if attempt.new_tokens is not None:
            total += attempt.new_tokens
            by_agent[attempt.agent] = by_agent.get(attempt.agent, 0) + attempt.new_tokens
        elif attempt.state != "starting":  # One that is starting has used nothing.
            complete = False
    counted = total if counted is None else counted
    return {"new": total, "by_agent": by_agent, "limit": limit, "counted": counted, "complete": complete}
