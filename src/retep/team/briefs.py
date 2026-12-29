"""Tells an agent of a team what it has to know for its next attempt."""

from collections.abc import Sequence
from dataclasses import asdict

from retep import jobwork
from retep.gitio import GitError, run_git_write
from retep.isolation import IsolationError
from retep.models import Job
from retep.team.base import Brief, get_role
from retep.team.decide import Child

ENDED = "The last run of this agent did not count. It ended so: {}"
TAKEN_OUT = """Your changes of an earlier run clashed with those of others in the same places. So they were
taken out of this copy, and the changes of the others are in it. Make yours again so that both hold, as far as
no later run did. That they are missing does not mean that there is nothing to do. To see what you had changed:
{compare}"""
NOT_IN_COPY = """The work of piece {piece} is not in this copy, or not its last changes: they clashed with those of
others and were taken out, and its worker did not make them again. Retep found this, and not an agent. Judge
whether the task is done without them. To see them: {compare}"""
MAY_BE_MISSING = """Earlier changes of piece {piece} clashed with those of others and were taken out. Later work of
its worker is in this copy, but Retep cannot tell whether it made all of them again. Compare, and judge whether
anything that matters is missing: {compare}"""
IGNORED = """An earlier attempt of yours worked in this copy. What it changed was taken out. Files that git ignores
are still as it left them, such as .venv, caches and build folders. So rebuild those that matter for the result."""

TAKEN_OVER = """Another agent began this and had to stop, because its plan is used up. You go on in the same folder,
which holds all that it did. To see its changes: git diff {base}"""
STARTED_OVER = """Another agent began this and had to stop, because its plan is used up. Do it from the start."""
SAID_LATER = "This was worked on before. After that, the person said:"
EARLIER_PLAN = """An earlier plan for this task has ended. The work that Retep combined then is in this folder. To see it:
git diff {base}
If there are reports below, they say how that plan ended. Plan only what is still to be done."""
# Of work that is in no result. Retep's own words, for the next orchestrator and for the person.
ON_BRANCH = "Work of an earlier plan was not combined. It is on the branch {branch}{place}.{see}"
TAKEN_OUT_EARLIER = (
    "Work of an earlier plan clashed with that of others and was taken out, and its worker did not make it"
    " again. To see it: {compare}."
)
UNSAVED_EARLIER = "Work of an earlier plan could not be saved. It is in {place}."


def write(
    parent: Job,
    children: list[Child],
    role: str,
    piece: int | None,
    round: int = 0,
    reason: str | None = None,
    problems: list[dict] | None = None,
    commit: str | None = None,
    left_behind: Sequence[str] = (),
) -> str:
    """Return the task of an agent, which starts with the person's first line, as its job's name.

    commit is the combined work, if the agent starts from there. The rest is as in decide.Start
    and Again. left_behind is what left_behind() says of each earlier worker. May raise
    IsolationError, if git cannot compare the work.
    """
    plan = plan_of(children) or {"pieces": [], "done_when": []}
    own = child_for(children, role, piece)
    brief = Brief(
        task=_asked(parent),
        piece=None,
        pieces=plan["pieces"],
        done_when=plan["done_when"],
        diff="",
        reports=[],
        problems=_with_tries(children, problems or []),
        round=round,
        # Every role that needs setup has it in its own copy, and is told there if it fails.
        setup_failed=None,
    )
    if role == "worker":
        if piece <= len(plan["pieces"]):
            brief.piece = plan["pieces"][piece - 1]
        brief.base = _known_to(parent, own, reason, commit)
        brief.diff = _diff(parent, brief.base, commit or own.job.base_commit)
        if own is not None and own.job.taken_out:
            told = TAKEN_OUT.format(compare=compare(own.job.taken_out))
            brief.problems.append({"piece": piece, "what": told, "eli5": "", "tried": None})
    elif role != "orchestrator":
        brief.base = parent.base_commit
        brief.diff = _diff(parent, brief.base, commit or own.job.base_commit)
        brief.reports = [*_taken_out(children), *_reports(children, role)]
    elif parent.plan_number > 1 and parent.report is not None:
        ended = {"outcome": parent.report.outcome, "summary": parent.report.summary}
        brief.reports = [{"role": "the whole team, in its earlier plan", **ended}]
    if reason == "crash" and own.job.error is not None:
        brief.reports.append(
            {"role": role, "piece": piece, "outcome": "failed", "summary": ENDED.format(own.job.error)}
        )
    text = f"{first_line(parent)}\n\n{get_role(role).instructions(brief)}"
    if reason is not None and get_role(role).needs_setup and not get_role(role).keeps_changes:
        text += f"\n\n{IGNORED}"
    if reason == "plan":
        text = taken_over(text, own.job)
    if role == "orchestrator" and parent.plan_number > 1:
        parts = [text, EARLIER_PLAN.format(base=parent.base_commit), *left_behind]
        text = "\n\n".join(parts)
    return text


def taken_over(prompt: str, job: Job) -> str:
    """Return the task of an agent with what another one that takes over from it has to know."""
    told = STARTED_OVER
    if get_role(job.role).keeps_changes:
        told = TAKEN_OVER.format(base=job.base_commit)
    return prompt if told in prompt else f"{prompt}\n\n{told}"


def left_behind(worker: Job, tip: str | None, merged: list[str], has_copy: bool = True) -> list[str]:
    """Return sentences on the work of an earlier plan's worker that is in no result.

    tip is the last commit on its branch, or None if that cannot be read. has_copy is False if its
    copy is about to be set aside, so that only the branch is a place to look.
    """
    told = []
    if tip not in (worker.base_commit, *merged):
        place = f", in {worker.worktree}" if has_copy and worker.worktree is not None else ""
        see = "" if tip is None else f" To see it: git diff {worker.base_commit} {tip}."
        told.append(ON_BRANCH.format(branch=worker.branch, place=place, see=see))
    missing = []
    for work in worker.work_taken_out(is_older=False):
        if work["commit"] != tip:
            missing.append(work)
    if missing:
        told.append(TAKEN_OUT_EARLIER.format(compare=compare(missing)))
    if worker.worktree is not None and jobwork.NOT_SAVED in (worker.note or ""):
        told.append(UNSAVED_EARLIER.format(place=worker.worktree))
    return told


def compare(taken_out: list[dict]) -> str:
    """Return the commands that show work which was taken out."""
    commands = []
    for work in taken_out:
        commands.append(f"git diff {work['base']} {work['commit']}")
    return " and ".join(commands)


def plan_of(children: list[Child]) -> dict | None:
    """Return the plan that the orchestrator gave, or None if there is none, or not yet."""
    orchestrator = child_for(children, "orchestrator", None)
    if orchestrator is None or orchestrator.job.state != "succeeded":
        return None
    return orchestrator.result


def child_for(children: list[Child], role: str, piece: int | None) -> Child | None:
    """Return the child with this role and piece, or None."""
    for child in children:
        if child.job.role == role and child.job.piece == piece:
            return child
    return None


def _asked(parent: Job) -> str:
    """Return the task in the person's words, with what they said when they had it planned again."""
    if parent.next_message is None:
        return parent.prompt
    return f"{parent.prompt}\n\n{SAID_LATER}\n\n{parent.next_message}"


def first_line(parent: Job) -> str:
    """Return the first line of what the person asked for."""
    lines = parent.prompt.strip().splitlines()
    return lines[0].strip() if lines else ""


def _known_to(parent: Job, own: Child | None, reason: str | None, commit: str | None) -> str:
    """Return the commit up to which a worker's session knows what is in its copy."""
    if reason == "fix" and own.tip not in (None, commit):
        return own.tip
    # After a clash, its copy lacks its own work. Or Retep ended after the copy was brought to the
    # combined work, and it is not known any more what the session had seen.
    return parent.base_commit


def _diff(parent: Job, old: str, new: str) -> str:
    """Return what changed between two commits, as text. No program that git could start runs."""
    if old == new:
        return ""
    args = ["diff-tree", "-p", "--no-ext-diff", "--no-textconv", "--find-renames", old, new]
    try:
        return run_git_write(parent.git_dir, parent.worktree, args)
    except GitError as error:
        raise IsolationError(f"The combined work could not be compared: {error}") from error


def _reports(children: list[Child], reader: str) -> list[dict]:
    """Return what the agents before this one reported, in the order they work in."""
    wanted = ["worker"]
    if reader == "reviewer":
        wanted.append("tester")
    reports = []
    for role in wanted:
        for child in children:
            if child.job.role != role or child.job.state != "succeeded" or child.job.report is None:
                continue
            report = asdict(child.job.report)
            # Not the report's own result, in which a pass may stand that Retep did not see.
            reports.append({**report, "role": role, "piece": child.job.piece, "result": child.result or None})
    return reports


def _taken_out(children: list[Child]) -> list[dict]:
    """Return a report of Retep's own on work that clashed: what is missing, and what may be."""
    reports = []
    for child in children:
        job = child.job
        for text, is_older in ((NOT_IN_COPY, False), (MAY_BE_MISSING, True)):
            works = job.work_taken_out(is_older)
            if not works:
                continue
            told = text.format(piece=job.piece, compare=compare(works))
            reports.append({"role": "worker", "piece": job.piece, "outcome": "taken out", "summary": told})
    return reports


def _with_tries(children: list[Child], problems: list[dict]) -> list[dict]:
    """Return the problems, each with what its worker said that it did about problems before."""
    result = []
    for problem in problems:
        worker = child_for(children, "worker", problem["piece"])
        tried = None
        if worker is not None and worker.attempts and worker.attempts[-1].round > 0:
            if worker.job.report is not None:
                tried = worker.job.report.summary
        result.append({**problem, "tried": tried})
    return result
