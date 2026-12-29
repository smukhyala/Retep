"""Runs a team for one job: does what decide.next_steps says, and stores what came of it.

Retep may be killed at any moment. So each step is done again until its result is stored, and
doing it twice has to come to the same. What a kill leaves, before, in and after each step:

begin    the job is queued, then running, in one transaction. Nothing else hangs on it.
Start    no child, or a whole one, in the queue with its round. Its submission ID is made of the
         plan, the role and the piece, so asked for again it is the same one.
Again    first the copy is brought to the combined work, which can be done again. Then the child is
         queued with its round and reason, in one transaction, and next_steps sees it at work.
launch   the attempt gets its round and reason as it is made, so it is never asked for twice. A
         launch that fails is an attempt too. Runner tells what a kill within it leaves.
plan     as Again. The child gets its new agent in the same transaction, so it has the old one or
         the new one. What is left of the plans is only in memory, and is read again.
limit    each agent that runs has a mark in its attempt's folder and is told to end, all in one
         look. Later looks record their ends, or end by force who takes too long. The count is stored,
         so the next Retep finds the limit reached and ends the others. An agent that ended for it says
         so, and then the job does too.
Merge    the commit is in the parent's branch or not; what was cut off is healed. Merged again, it
         changes nothing. Then it is noted in parent.merged, or the clash is counted.
busy     a git that outlived Retep is still at work in a copy. Nothing is stored, and the runner
         asks for the same step a few times more before that is trouble (Runner._try_later).
unsaved  while the work of an agent cannot be saved, its end is not recorded, so its child still
         runs. The next Retep reads the end from the attempt's files (Runner._record_end).
trouble  a step that git refuses is noted as the parent's error. From then on nothing starts, and
         the job ends as stuck once nobody runs any more.
held     by trouble, or by one of decide.HOLDING. A child that is queued then is not launched, and
         stays queued also when the job ends, so that it starts if the person lets the job go on.
End      the parent has its state, report and ending in one transaction. Before that, all of it is
         worked out again. The copies are put away later, one by one (Runner._put_copy_away).
stop     the parent and who is queued are cancelled in one transaction. Then each child that runs
         is ended, also by the next Retep, which ends every agent whose team is over
         (Runner._stop_orphan).
resume   resume.py tells what a kill leaves of what the person says about a team that has ended.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import replace

from retep import attemptfiles, isolation, jobwork, limit, paths, waiting
from retep.config import Config
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import RETEP, Attempt, Job, JobEvent
from retep.redact import redact
from retep.store import Store
from retep.team import briefs, decide, evidence, plans, recap
from retep.team.base import MOST_PIECES, get_role
from retep.team.decide import Again, Child, End, Merge, Start, Step
from retep.team.plans import BeingRead, Plans, agent_for, candidates, went_on, with_enough

log = logging.getLogger(__name__)

CLASHED = "Its work clashed with that of others in: {}."
MOST_NAMED = 5  # files of a clash
TITLE = 60  # characters in a commit's message


class Engine:
    """Decides and does what is next for each team. The caller holds the lock of the parent.

    start(parent, **fields) makes a child, with the fields of JobStore.add_child but the time.
    again(child_id, round, reason, prompt, commit, agent, switched) brings its copy to the commit,
    if there is one, and queues it, for another agent if one is given. stop(child_id) ends it,
    whatever it is doing. stop_at_limit(child_id) ends it because the team has used all it may.
    """

    def __init__(
        self,
        jobs: JobStore,
        store: Store,
        config: Config,
        start: Callable,
        again: Callable,
        stop: Callable,
        stop_at_limit: Callable,
        plans: Plans,
    ):
        self._jobs = jobs
        self._store = store
        self._config = config
        self._start = start
        self._again = again
        self._stop = stop
        self._stop_at_limit = stop_at_limit
        self._plans = plans
        # By child: what its tip, evidence and commands were read for, and what they are. A look
        # comes several times a second, and they change only with an attempt or a new start.
        self._known: dict[str, tuple] = {}

    def look(self, parent: Job) -> None:
        """Do what is next for a team, if anything is.

        Raises IsolationError if a copy is busy for now, so the same is to be asked for later.
        """
        if parent.state == "queued":
            if not self._jobs.move(parent.id, ["queued"], "running"):
                return
            parent = self._jobs.job(parent.id)
        if parent.state != "running":
            return
        if parent.error is not None:
            self._wind_up(parent)
            return
        try:
            children = self._children(parent)
            agents_left = self._agents_left(parent, children)
            for step in decide.next_steps(parent, children, agents_left, self._is_at_limit(parent)):
                self._do(parent, children, step, agents_left)
        except BeingRead:
            return  # The next look comes soon, and does what is left to do.
        except IsolationError as error:
            if error.passes:
                raise
            self.note_trouble(parent, error)
        except JobError as error:
            self.note_trouble(parent, error)

    def keep_to_limit(self, parent: Job) -> None:
        """Have the agents of a team end that has used all the tokens it may. Their work is saved.

        All are told at once, and later looks find them ended. Do this before each look, also at a
        team in trouble or one whose copy is busy.
        """
        if not self._is_at_limit(parent):
            return
        for job in self._jobs.children(parent.id):
            if job.state == "running":
                self._stop_at_limit(job.id)

    def stop(self, parent: Job) -> None:
        """End a team that is queued, at work or interrupted, with every agent of it.

        Raises JobError if the end of one cannot be recorded yet. The next look sees to that.
        """
        files, note = jobwork.keep(parent)
        changes = {"note": note, "changed_files": files, "error": None, "error_by": None}
        if parent.state != "interrupted":
            changes["finished_at"] = time.time()
        states = ["queued", "running", "interrupted"]
        changes.update(ending=None, asking=None)
        if not self._jobs.end_team(parent.id, states, "cancelled", time.time(), **changes):
            return
        refusal = None
        for job in self._jobs.all_children(parent.id):
            try:
                self._stop(job.id)
            except JobError as error:
                refusal = error
        self._forget(parent)
        if refusal is not None:
            raise refusal

    def is_held(self, parent: Job) -> bool:
        """Say whether nobody may start in a team now, also nobody who is queued."""
        if parent.error is not None:
            return True
        children = self._children(parent, is_strict=False)
        try:
            agents_left = self._agents_left(parent, children)
        except BeingRead:
            return True
        return decide.is_held(parent, children, agents_left, self._is_at_limit(parent))

    def note_trouble(self, parent: Job, error: Exception) -> None:
        """See to it that a team starts nothing more, and ends as stuck for this reason."""
        reason = attemptfiles.one_line(str(error))
        log.warning("team %s cannot go on", parent.id)
        self._jobs.update_job(parent.id, error=reason, error_by=RETEP)

    # What is so

    def _children(self, parent: Job, is_strict: bool = True) -> list[Child]:
        """Return the children of the present plan. Without is_strict, a branch may be unreadable."""
        found = []
        pieces = MOST_PIECES
        for job in self._jobs.children(parent.id):
            child = self._child(job, pieces, is_strict)
            found.append(child)
            # It is the oldest, so the pieces are known before anybody can name one.
            if job.role == "orchestrator" and job.state == "succeeded" and child.result is not None:
                pieces = len(child.result["pieces"])
            elif job.role == "orchestrator" and job.state == "failed":
                pieces = len(decide.WHOLE_TASK["pieces"])
        return found

    def _child(self, job: Job, pieces: int, is_strict: bool) -> Child:
        attempts = self._jobs.attempts(job.id)
        result = None
        if job.state == "succeeded" and job.report is not None:
            result = get_role(job.role).read(job.report.result, pieces)
        tip, confirmed, ran = self._work_of(job, attempts, result, is_strict)
        is_unseen = result is not None and not confirmed and "pass" in (result.get("verdict"), result.get("tests"))
        if is_unseen:
            result = _without_claim(result, ran)
        used_up = job.state == "failed" and waiting.ended_so(job.id)
        return Child(job, attempts, result, tip, confirmed, job.clashes, used_up, ran, is_unseen)

    def _work_of(
        self, job: Job, attempts: list[Attempt], result: dict | None, is_strict: bool
    ) -> tuple[str | None, bool, list[dict]]:
        """Return the tip of a child, whether its tests are confirmed, and how they ended."""
        if job.state in ("queued", "running") or not attempts:
            return None, False, []
        key = (len(attempts), job.state, job.finished_at, job.base_commit)
        known = self._known.get(job.id)
        if known is not None and known[0] == key:
            return known[1]
        tip = None
        if job.role == "worker" and job.worktree is not None:
            try:
                tip = isolation.tip(jobwork.workspace_of(job))
            except IsolationError as error:
                if is_strict:
                    raise _in_copy(job, error) from error
                return None, False, []  # Not kept, because a strict look has to find it too.
        confirmed = False
        ran = []
        if result is not None and "commands" in result:
            events = _events(attempts[-1])
            confirmed = evidence.confirmed(result["commands"], events)
            for command in result["commands"]:
                if not command.strip():
                    continue
                ended = evidence.how_it_ended(command, events)
                kinds = {"is_test": evidence.names_a_test(command), "runs_code": evidence.runs_code(command)}
                ran.append({"command": command, "ended": ended, **kinds})
        found = (tip, confirmed, ran)
        self._known[job.id] = (key, found)
        return found

    def _is_at_limit(self, parent: Job) -> bool:
        return limit.is_reached(self._jobs, parent, self._config)

    def _left(self) -> dict[str, float | None]:
        """Return what is left of each plan, as Plans.left, which can raise BeingRead."""
        agents = candidates(self._config)
        if len(agents) == 1:
            return {agents[0]: None}  # There is no choice, so nobody is asked.
        return self._plans.left(agents)

    def _agents_left(self, parent: Job, children: list[Child]) -> list[str]:
        """Return who may take over from an agent whose plan is used up, if that is asked for."""
        if parent.chosen_agent is not None:
            return []
        for child in children:
            if child.used_up:
                return with_enough(self._config, self._left())
        return []

    def _left_behind(self, parent: Job, have_copies: bool = True) -> list[str]:
        """Return sentences on the work of earlier plans that is not part of the combined work.

        have_copies is False for a team whose copies are now set aside.
        """
        told = []
        for job in self._jobs.all_children(parent.id):
            if job.plan_number == parent.plan_number or job.role != "worker" or job.branch is None:
                continue
            tip = None
            try:
                # From the team's own copy, because that of the worker may be put away.
                tip = isolation.tip(replace(jobwork.workspace_of(parent), branch=job.branch))
            except IsolationError:
                if not jobwork.has_branch(parent.worktree, job.branch):
                    continue
            told.extend(briefs.left_behind(job, tip, parent.merged, have_copies))
        return told

    # What to do

    def _do(self, parent: Job, children: list[Child], step: Step, agents_left: list[str]) -> None:
        if type(step) is Start:
            self._start_child(parent, children, step)
        elif type(step) is Again:
            self._start_again(parent, children, step, agents_left)
        elif type(step) is Merge:
            self._merge(parent, children, step)
        elif type(step) is End:
            self._end(parent, children, step)

    def _start_child(self, parent: Job, children: list[Child], step: Start) -> None:
        plan = briefs.plan_of(children)
        if plan is not None and parent.plan != plan:
            parent = self._jobs.update_job(parent.id, plan=plan)
        commit = self._combined(parent)
        # First, because it may not be known yet.
        agent, switched = parent.chosen_agent, None
        if agent is None:
            agent, switched = agent_for(step.role, None, self._config, self._left())
        left_behind = self._left_behind(parent)
        prompt = briefs.write(
            parent, children, step.role, step.piece, step.round, commit=commit, left_behind=left_behind
        )
        self._start(
            parent,
            role=step.role,
            piece=step.piece,
            agent=agent,
            profile=get_role(step.role).profile(parent.profile),
            prompt=prompt,
            base_commit=commit,
            round=step.round,
            switched=switched,
        )

    def _start_again(
        self, parent: Job, children: list[Child], step: Again, agents_left: list[str]
    ) -> None:
        child = _by_id(children, step.child_id)
        commit = None
        is_dropped = not get_role(child.job.role).keeps_changes
        if is_dropped or step.reason in ("fix", "clash"):
            # Else a worker crashed or its plan is used up, and its unfinished work has to stay.
            commit = self._combined(parent)
        prompt = briefs.write(
            parent,
            children,
            child.job.role,
            child.job.piece,
            step.round,
            step.reason,
            step.problems,
            commit,
            self._left_behind(parent),
        )
        agent, switched = None, None
        if step.reason == "plan":
            before = child.attempts[-1].agent
            for other in agents_left:
                if agent is None and other != before:
                    agent = other
            switched = went_on(before, agent, child.job.switched)
        try:
            self._again(step.child_id, step.round, step.reason, prompt, commit, agent, switched)
        except (IsolationError, JobError) as error:
            raise _in_copy(child.job, error) from error

    def _merge(self, parent: Job, children: list[Child], step: Merge) -> None:
        child = _by_id(children, step.child_id)
        if step.commit == self._combined(parent):
            # Its copy was brought to the combined work, and Retep ended before that was noted.
            self._jobs.update_job(step.child_id, base_commit=step.commit)
            return
        name = briefs.first_line(parent)
        plan = briefs.plan_of(children)
        if plan is not None and len(plan["pieces"]) > 1:
            name = plan["pieces"][child.job.piece - 1]["title"]
        # A pull request makes it public.
        message = f"Retep job {parent.id}: {' '.join(redact(name).split())[:TITLE]}"
        try:
            clashing = isolation.merge(jobwork.workspace_of(parent), step.commit, message)
        except IsolationError as error:
            raise _in_copy(parent, error) from error
        if clashing:
            named = redact(", ".join(clashing[:MOST_NAMED]))
            if len(clashing) > MOST_NAMED:
                named += f" and {len(clashing) - MOST_NAMED} more"
            clashed = {"base": child.job.base_commit, "commit": step.commit, "is_older": False}
            self._jobs.update_job(
                step.child_id,
                clashes=child.clashes + 1,
                taken_out=[*child.job.taken_out, clashed],
                note=jobwork.add_note(child.job.note, CLASHED.format(named)),
            )
        else:
            # First, because once the commit is noted as merged, nobody comes back to this.
            if child.job.taken_out:
                taken_out = []
                for work in child.job.taken_out:
                    taken_out.append({**work, "is_older": True})
                self._jobs.update_job(step.child_id, taken_out=taken_out)
            self._jobs.update_job(parent.id, merged=[*parent.merged, step.commit])

    def _combined(self, parent: Job) -> str:
        """Return the commit with all the work that is combined so far."""
        try:
            return isolation.tip(jobwork.workspace_of(parent))
        except IsolationError as error:
            raise _in_copy(parent, error) from error

    def _wind_up(self, parent: Job) -> None:
        """End a team that cannot go on, once those of its agents that work have ended."""
        is_over = True
        for job in self._jobs.children(parent.id):
            if job.state == "running":
                is_over = False
        if is_over:
            self._end(parent, self._children(parent, is_strict=False), End("failed", "stuck"))

    def _end(self, parent: Job, children: list[Child], step: End) -> None:
        if parent.error is None:
            try:
                files, note = jobwork.save(parent)
            except IsolationError as error:
                # All agents are done, so it costs little to try again whatever is wrong.
                found = _in_copy(parent, error)
                found.passes = True
                raise found from error
        else:
            files, note = jobwork.keep(parent)
        attempts = []
        if step.ending == "plan_used_up":
            for child in children:
                attempts.extend(child.attempts)  # Also of one that is done: another agent went on.
        used_up = plans.used_up(attempts)
        error = parent.error
        if step.state in ("failed", "interrupted") and error is None:
            error = recap.why(children, step.ending, used_up)
        left_behind = self._left_behind(parent, have_copies=step.state != "succeeded")
        # First, so that the job never says that its plan is used up without it.
        waiting.settle_team(parent.id, used_up)
        self._jobs.move(
            parent.id,
            ["running"],
            step.state,
            ending=step.ending,
            asking=recap.who_asks(children, step.ending),
            report=recap.of(parent, children, step.ending, left_behind, used_up),
            error=error,
            error_by=None if error is None else RETEP,
            note=note,
            changed_files=files,
            finished_at=time.time(),
        )
        self._forget(parent)

    def _forget(self, parent: Job) -> None:
        for job in self._jobs.all_children(parent.id):
            self._known.pop(job.id, None)


def _by_id(children: list[Child], job_id: str) -> Child:
    for child in children:
        if child.job.id == job_id:
            return child
    raise JobError(f"There is no agent {job_id} in this team.")


def _in_copy(job: Job, error: Exception) -> IsolationError:
    """Return an error that also names the copy it is about."""
    text = str(error)
    if job.worktree is not None:
        text = f"In the copy at {job.worktree}: {text}"
    found = IsolationError(text)
    if type(error) is IsolationError:
        found.passes = error.passes
    return found


def _without_claim(result: dict, ran: list[dict]) -> dict:
    """Return a tester's or checker's result, in which a pass that Retep did not see is none."""
    for name in ("verdict", "tests"):
        if result.get(name) == "pass":
            return {**result, name: "could_not_test", "why": evidence.what_was_seen(ran)}
    return result


def _events(attempt: Attempt) -> list[JobEvent]:
    events = []
    for record in attemptfiles.read_events(paths.attempt_folder(attempt.job_id, attempt.number)):
        record.pop("position")
        events.append(JobEvent(**record))
    return events
