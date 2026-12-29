"""What a team does next, decided from what is stored and from nothing else."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from retep.models import Attempt, Job

MOST_ROUNDS = 2  # of fixes in a job, which tester and reviewer share
MOST_CRASHES_FORGIVEN = 1  # for each child and round
MOST_SWITCHES = 1  # to the other agent, for each child and round, and anew once it is resumed
MOST_CLASHES_FORGIVEN = 1  # for each piece, each time that work is combined

# How a job can end, and the state it then has. If several hold, the first one counts.
ENDINGS = (
    # Whatever else is so: agents were stopped for it, and only the person can allow more.
    ("limit", "failed"),
    # Going on with the interrupted agent may still save its work. Any other end gives it up.
    ("interrupted", "interrupted"),
    # Neither an answer nor a new plan limit would help, so the person is not asked for one.
    ("stuck", "failed"),
    # The work is there, but no agent is left to judge it.
    ("not_reviewed", "failed"),
    # It could go on after the reset, but an approval would not bring that about.
    ("plan_used_up", "failed"),
    # From here on nothing is lost. The person comes last, after all that can go on without them.
    ("question", "needs_approval"),
    ("approval", "needs_approval"),
    ("done", "succeeded"),
    ("not_tested", "succeeded"),
)
# With one of these in sight the team is held: no agent starts any more, also none that is queued
# already. Those that run end, and are merged. "approval" is none of them: while one agent waits for
# the person, the pieces that do not wait for its work go on.
HOLDING = ("limit", "interrupted", "stuck", "not_reviewed", "plan_used_up")

# The plan if the orchestrator gives none: one piece, which is the whole task.
WHOLE_TASK = {"size": "small", "pieces": [{"after": []}]}


@dataclass
class Child:
    """The job of one agent of a team, with what the engine knows of it from the store and git.

    The engine guarantees that
    - each attempt has its round and reason from the moment it exists, also one whose launch
      failed. Otherwise a relaunch that keeps failing would never end.
    - a worker whose work could not be saved has failed. With its old tip and state "succeeded" it
      would pass for one without changes.
    - job.base_commit is where the branch was last brought, so that the same tip means no changes.
    - clashes is set to 0 in the step that queues the tester or checker, and at no other time.
    - a queued child is not launched while is_held. It stays queued when the team ends, and starts
      once the person lets the team go on. Were it cancelled, it would count as lost then.
    """

    job: Job
    attempts: list[Attempt]  # first to last
    result: dict | None  # what Role.read made of its last report
    tip: str | None  # the last commit on its branch; None or its base_commit means no changes
    # Whether Retep saw the tests pass that it says have passed. The engine turns a pass that it
    # did not see into "could_not_test" in result, before anybody reads it.
    confirmed: bool
    clashes: int  # of its work, since the last time that all work was combined
    used_up: bool  # whether its last attempt ended because its agent's plan is used up
    # Each command that a tester or checker named, as {"command", "ended", "is_test",
    # "runs_code"}, for the recap. The last three are as evidence.how_it_ended, names_a_test and
    # runs_code return them: a check of types or form is a test that runs no code.
    ran: list[dict] = field(default_factory=list)
    is_unseen: bool = False  # whether it said that the tests pass, and confirmed is False


@dataclass
class Start:
    """Make the child for this role and piece."""

    role: str
    piece: int | None
    round: int = 0  # for its first attempt; only a reviewer can come in later than round 0


@dataclass
class Again:
    """Give a child another attempt."""

    child_id: str
    round: int
    reason: str  # "crash", "fix", "clash" or "plan"
    problems: list[dict]  # those to fix, or for a tester or reviewer, those that were fixed


@dataclass
class Merge:
    """Merge a commit of a child into the parent's branch."""

    child_id: str
    commit: str


@dataclass
class End:
    """End the parent."""

    state: str
    ending: str  # one of ENDINGS


Step = Start | Again | Merge | End


@dataclass
class _Team:
    """What next_steps works out once, for the helpers below."""

    merged: list[str]  # commits
    children: list[Child]  # of the present plan
    orchestrator: Child | None
    after: dict[int, list[int]]  # for each piece, those it waits for; empty without a plan
    workers: dict[int, Child]  # by piece
    judges: dict[str, Child | None]  # who looks at the combined work, by role and in this order
    standings: dict[str, str]  # by the child's ID, as _standing says
    round: int
    # What has to be fixed, for each piece, and the round in which it was found.
    problems: dict[int, list[dict]]
    found_in: int


def next_steps(
    parent: Job, children: list[Child], agents_left: Sequence[str] = (), is_at_limit: bool = False
) -> list[Step]:
    """Return what to do now, in this order. An empty list means to wait, or that all is over.

    agents_left names the agents that may take over from one whose plan is used up, so none if
    the person chose the agent. is_at_limit says that the team has used all the tokens it may.
    Then nobody starts any more, and the engine has already stopped those that ran. What they had
    finished is still merged, and a job for which nobody has to start any more ends as it would.
    All else is what is stored, so the same state has the same answer.

    The engine carries the steps out in this order, and asks again later. It may stop after any of
    them, and be asked to do one again whose result was not stored. One that cannot be done has
    to change what is stored, or it would come back for ever. Before every Again of a role whose
    changes are dropped, whatever the reason, its copy is brought to the combined work, without
    what it left there, or it would look at its own changes. The same goes for "fix" and "clash" of
    a worker, whose work is saved. Only a worker's "crash" and "plan" leave the copy as it is,
    because the unfinished work is in it.

    A child that is queued while the team is held waits for the person, not to be launched. So it
    does not keep the team from ending, and only those that run do.

    A Merge always comes alone. What starts after it can then begin with the work it adds, and
    the next one may clash or not because of it.

    Stored state that makes no sense never raises. Nothing starts because of it, and once nobody
    works any more, the job ends as stuck. Foreseen are: a child without an orchestrator, in a
    role or piece that the plan does not have, or there twice; one that was cancelled, or has a
    state unknown here; a tester, reviewer or checker before every piece has its worker; pieces
    that wait for each other, or for one that is not there; and a verdict that is missing, or asks
    for a fix without a problem. Results are taken to be what Role.read returns.
    """
    if parent.state not in ("queued", "running"):
        return []
    present = []
    for child in children:
        if child.job.plan_number == parent.plan_number:
            present.append(child)
    if not present:
        return [Start("orchestrator", None)]
    team = _look_at(parent, present, agents_left)
    merge = _merge(team)
    if merge is not None:
        return [merge]
    endings = _endings(team)
    if not _holds(endings):
        steps = _attempts(team)
        is_unfinished = bool(steps) or "queued" in team.standings.values()
        if is_unfinished and not is_at_limit:
            return steps
        if is_unfinished:
            endings.append("limit")
    if "works" in team.standings.values():
        return []
    for ending, state in ENDINGS:
        if ending in endings:
            return [End(state, ending)]
    return [End("failed", "stuck")]


def is_held(
    parent: Job, children: list[Child], agents_left: Sequence[str] = (), is_at_limit: bool = False
) -> bool:
    """Say whether nobody may start in a team, because it can only end or wait for the person."""
    if is_at_limit:
        return True
    present = []
    for child in children:
        if child.job.plan_number == parent.plan_number:
            present.append(child)
    return _holds(_endings(_look_at(parent, present, agents_left)))


# What is the case


def _look_at(parent: Job, children: list[Child], agents_left: Sequence[str]) -> _Team:
    standings = {}
    last_round = 0
    for child in children:
        standings[child.job.id] = _standing(child, agents_left)
        for attempt in child.attempts:
            last_round = max(last_round, attempt.round)
    orchestrator = _child_for(children, "orchestrator", None)
    plan = None
    if orchestrator is not None and standings[orchestrator.job.id] == "done":
        plan = orchestrator.result
    elif orchestrator is not None and standings[orchestrator.job.id] == "failed":
        plan = WHOLE_TASK
    after = {}
    workers = {}
    judges = {}
    if plan is not None:
        for piece, planned in enumerate(plan["pieces"], start=1):
            after[piece] = planned["after"]
            worker = _child_for(children, "worker", piece)
            if worker is not None:
                workers[piece] = worker
        for role in ("checker",) if plan["size"] == "small" else ("tester", "reviewer"):
            judges[role] = _child_for(children, role, None)
    team = _Team(
        merged=parent.merged,
        children=children,
        orchestrator=orchestrator,
        after=after,
        workers=workers,
        judges=judges,
        standings=standings,
        round=last_round,
        problems={},
        found_in=0,
    )
    _find_problems(team)
    return team


def _child_for(children: list[Child], role: str, piece: int | None) -> Child | None:
    for child in children:
        if child.job.role == role and child.job.piece == piece:
            return child
    return None


def _standing(child: Child, agents_left: Sequence[str]) -> str:
    """Say in one word how a child stands.

    queued       it waits to be launched, which nobody is while the team is held
    works        it runs
    done         it ended, with a result if its role has one
    crashed      it ended without a usable report, and may try again
    switches     its agent's plan is used up, and the other agent may go on
    used up      the same, and no other may
    failed       it is blocked, or crashed too often
    stopped      Retep stopped it, because the team had used all the tokens it may
    asks         it waits for the person's approval
    interrupted  the Mac or the daemon stopped it
    lost         it has a state that it cannot have in a running team
    """
    state = child.job.state
    if state == "queued":
        return "queued"
    if state == "running":
        return "works"
    if state == "interrupted":
        return "interrupted"
    if state == "needs_approval":
        return "asks"
    if state == "succeeded" and (child.job.role == "worker" or child.result is not None):
        return "done"
    if state not in ("succeeded", "failed"):
        return "lost"
    if child.job.ending == "limit":
        return "stopped"
    if not child.attempts:
        return "failed"  # It could not even be launched, and nothing would count another try.
    if child.used_up:
        return "switches" if _can_switch(child, agents_left) else "used up"
    if child.job.role == "worker" and _is_blocked(child.job):
        return "failed"
    if _count(child, "crash") < MOST_CRASHES_FORGIVEN:
        return "crashed"
    return "failed"


def _is_blocked(job: Job) -> bool:
    """Say whether the agent itself says that it cannot do it, so that a second try is no use."""
    return job.report is not None and job.report.outcome == "blocked"


def _can_switch(child: Child, agents_left: Sequence[str]) -> bool:
    switches = 0
    for attempt in since_resumed(child.attempts):
        if attempt.round == _round_of(child) and attempt.reason == "plan":
            switches += 1
    if switches >= MOST_SWITCHES:
        return False
    for agent in agents_left:
        if agent != child.attempts[-1].agent:
            return True
    return False


def since_resumed(attempts: list[Attempt]) -> list[Attempt]:
    """Return the attempts since the person last had this agent go on, or else all, last first.

    Only the first of them has no reason.
    """
    found = []
    for attempt in reversed(attempts):
        found.append(attempt)
        if attempt.reason is None:
            return found
    return found


def _round_of(child: Child) -> int:
    """Return the round of a child's last attempt."""
    return child.attempts[-1].round if child.attempts else 0


def _count(child: Child, reason: str) -> int:
    """Return how many attempts of a child's last round were made for this reason."""
    count = 0
    for attempt in child.attempts:
        if attempt.round == _round_of(child) and attempt.reason == reason:
            count += 1
    return count


def _stands(team: _Team, child: Child | None, *standings: str) -> bool:
    return child is not None and team.standings[child.job.id] in standings


def _find_problems(team: _Team) -> None:
    """Note what the last look at the combined work found, and in which round that was."""
    found_by = None
    for judge in team.judges.values():
        if _stands(team, judge, "done") and judge.result.get("verdict") in ("fail", "fix"):
            found_by = judge
            # What the tester finds is always newer: a reviewer looks only once the tester is done
            # with a round, and that is without a problem, or having failed twice.
            break
    if found_by is None:
        return
    team.found_in = _round_of(found_by)
    for problem in found_by.result["problems"]:
        piece = problem["piece"]
        if piece not in team.after:
            piece = _last_piece(team)
        team.problems.setdefault(piece, []).append(problem)


def _last_piece(team: _Team) -> int:
    """Return the piece that ran last before the problems were found.

    That is the one whose last attempt began last, of those in the latest round until then, so one
    that waits for others comes after them. The fixes themselves do not count, or the answer would
    change as soon as one of them starts.
    """
    last = 0
    last_begun = (-1, 0.0)
    for piece in team.after:
        if piece not in team.workers:
            continue
        for attempt in team.workers[piece].attempts:
            begun = (attempt.round, attempt.started_at)
            if attempt.round <= team.found_in and begun >= last_begun:
                last = piece
                last_begun = begun
    return last


def _has_to_fix(team: _Team, piece: int) -> bool:
    """Say whether a piece has problems that its worker was not yet asked to fix."""
    return piece in team.problems and _round_of(team.workers[piece]) <= team.found_in


def _has_new_work(team: _Team, worker: Child) -> bool:
    return worker.tip not in (None, worker.job.base_commit, *team.merged)


def _has_to_redo(worker: Child) -> bool:
    """Say whether a worker's last work clashed, and it was not yet asked to do it again.

    Its branch does not tell: it may have been brought to the combined work already.
    """
    return worker.clashes > 0 and _count(worker, "clash") == 0


def _is_settled(team: _Team, piece: int) -> bool:
    """Say whether a piece is done and merged, and nothing more is known to be wrong with it."""
    worker = team.workers.get(piece)
    return (
        _stands(team, worker, "done")
        and not _has_new_work(team, worker)
        and not _has_to_redo(worker)
        and not _has_to_fix(team, piece)
    )


def _is_combined(team: _Team) -> bool:
    """Say whether there is a plan and every piece of it is settled."""
    for piece in team.after:
        if not _is_settled(team, piece):
            return False
    return bool(team.after)


def _is_ready(team: _Team, piece: int) -> bool:
    """Say whether all that a piece waits for is settled, also what it waits for through others."""
    seen = []
    waiting = list(team.after[piece])
    while waiting:
        other = waiting.pop()
        if other in seen:
            continue
        seen.append(other)
        if not _is_settled(team, other):
            return False
        waiting.extend(team.after[other])
    return True


# What to do


def _merge(team: _Team) -> Merge | None:
    """Return the next merge: of the first piece whose work is done and not combined yet."""
    for piece in team.after:
        worker = team.workers.get(piece)
        if not _stands(team, worker, "done") or not _has_new_work(team, worker):
            continue
        if not _has_to_redo(worker) and worker.clashes <= MOST_CLASHES_FORGIVEN:
            return Merge(worker.job.id, worker.tip)
    return None


def _attempts(team: _Team) -> list[Step]:
    """Return the attempts that can start now, in the order of the pieces."""
    retry = _retry(team, team.orchestrator)
    if retry is not None:
        return [retry]
    steps = []
    for piece in team.after:
        step = _step_of_worker(team, piece)
        if step is not None:
            steps.append(step)
    if not _is_combined(team):
        return steps
    for role, judge in team.judges.items():
        step = _step_of_judge(team, role)
        if step is not None:
            return [step]
        if not _stands(team, judge, "done", "failed"):
            return []  # The next one waits for what this one finds.
    return []


def _step_of_worker(team: _Team, piece: int) -> Step | None:
    worker = team.workers.get(piece)
    if worker is None:
        return Start("worker", piece) if _is_ready(team, piece) else None
    if not _stands(team, worker, "done"):
        return _retry(team, worker)
    if _has_to_redo(worker):
        return Again(worker.job.id, _round_of(worker), "clash", _problems_of(team, worker))
    if _has_to_fix(team, piece) and _is_ready(team, piece):
        return Again(worker.job.id, team.found_in + 1, "fix", team.problems[piece])
    return None


def _step_of_judge(team: _Team, role: str) -> Step | None:
    judge = team.judges[role]
    if judge is None:
        return Start(role, None, team.round)
    if _stands(team, judge, "done", "failed") and _round_of(judge) < team.round:
        problems = []
        for piece in team.after:
            problems.extend(team.problems.get(piece, []))
        return Again(judge.job.id, team.round, "fix", problems)
    return _retry(team, judge)


def _retry(team: _Team, child: Child | None) -> Again | None:
    """Return the attempt that makes good for one that came to nothing, if there may be one."""
    if _stands(team, child, "crashed"):
        return Again(child.job.id, _round_of(child), "crash", _problems_of(team, child))
    if _stands(team, child, "switches"):
        return Again(child.job.id, _round_of(child), "plan", _problems_of(team, child))
    return None


def _problems_of(team: _Team, child: Child) -> list[dict]:
    """Return what a worker was fixing in its last attempt. The next one has to know it too."""
    if child.job.role != "worker":
        return []
    return team.problems.get(child.job.piece, [])


# How it ends


def _holds(endings: list[str]) -> bool:
    for ending in endings:
        if ending in HOLDING:
            return True
    return False


def _endings(team: _Team) -> list[str]:
    """Return every ending that holds as things are. The job may still have something to do.

    Such as to have the reviewer look again, whose approval of an earlier round then goes.
    """
    found = []
    standings = team.standings.values()
    if "stopped" in standings:
        found.append("limit")
    if "interrupted" in standings:
        found.append("interrupted")
    if _is_stuck(team) or _makes_no_sense(team):
        found.append("stuck")
    if "used up" in standings:
        found.append("plan_used_up")
    if "asks" in standings:
        found.append("approval")
    if not _is_combined(team):
        return found
    last = list(team.judges.values())[-1]
    if _stands(team, last, "failed"):
        found.append("not_reviewed")
    if _stands(team, last, "done"):
        verdict = last.result.get("verdict")
        if verdict == "ask":
            found.append("question")
        elif verdict == "approve":
            found.append("done" if _is_tested(team) else "not_tested")
    return found


def _is_stuck(team: _Team) -> bool:
    """Say whether the agents cannot get the work done."""
    for piece, worker in team.workers.items():
        if _stands(team, worker, "failed") or worker.clashes > MOST_CLASHES_FORGIVEN:
            return True
        if _has_to_fix(team, piece) and team.found_in >= MOST_ROUNDS:
            return True
    return False


def _makes_no_sense(team: _Team) -> bool:
    """Say whether there is a child that should not be there, or not yet."""
    if "lost" in team.standings.values():
        return True
    expected = [team.orchestrator, *team.workers.values(), *team.judges.values()]
    for child in team.children:
        is_expected = False
        for other in expected:
            if child is other:
                is_expected = True
        if not is_expected:
            return True
    for judge in team.judges.values():
        if judge is not None and len(team.workers) < len(team.after):
            return True
    return False


def _is_tested(team: _Team) -> bool:
    """Say whether the tests passed, and Retep saw it."""
    first = list(team.judges.values())[0]
    if not _stands(team, first, "done"):
        return False
    # A checker's verdict is that of its review. What its tests showed has a field of its own.
    name = "tests" if first.job.role == "checker" else "verdict"
    return first.result.get(name) == "pass" and first.confirmed
