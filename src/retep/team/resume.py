"""Lets a team go on that has ended or waits: with an answer, an approval, a new plan, or as it was.

Each of these is one transaction, for the team and all agents it is about. So if Retep is killed in
the middle, the job still shows how it had ended, nobody was told or granted anything, and asked for
again, all of it comes to the same. The copies are made ready before, which can be done again. A time
to wait for is noted before, and forgotten after, so a team never starts too early.

answer, approve   the agent whose request the job shows is queued, and no other: Job.asking.
go on             every unfinished agent is queued. One that is queued already stays so.
plan again        a new plan number, and with it no agent yet. Those of the earlier plan that are
                  still queued are cancelled.
refuse            the team and who asked have failed, and those that are queued are cancelled.

What a queued agent was told or granted ends with its plan and with its team.
"""

import time
from collections.abc import Callable

from retep import jobinput, jobwork, limit, waiting
from retep.config import Config
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import Job
from retep.team import plans

ASKING = ("question", "approval")  # endings
CAN_GO_ON = ("interrupted", "plan_used_up")  # endings after which only agents are unfinished
ANSWERED = "You asked: {asked}\n\nThe person answers: {answer}"
GO_AHEAD = "Go on."
REFUSED = "Approval refused."
UNFINISHED = ("queued", "interrupted", "failed")  # states of agents that may not have done what was said
# What a team no longer has once it goes on.
AT_WORK_AGAIN = {"ending": None, "asking": None, "error": None, "error_by": None, "finished_at": None}


class Resumer:
    """Does what the person says about a team. The caller holds the lock of the parent.

    prepare(child_id, message, profile, agent, switched) makes an agent ready for another attempt in
    its round, and returns what JobStore.set_to_work takes to queue it.
    Everything raises JobError if it is refused, and then the team stays as it is.
    """

    def __init__(self, jobs: JobStore, config: Config, prepare: Callable):
        self._jobs = jobs
        self._config = config
        self._prepare = prepare

    def resume(self, parent: Job, message: str | None, agent: str | None, start_at: float | None) -> None:
        """Have a team go on, at start_at if there is one.

        An agent is only for a new plan, in which it has every role. The others keep theirs.
        """
        children = self._jobs.children(parent.id)
        if agent is not None and parent.ending in ASKING:
            raise JobError("Your answer goes to the agent that asked, so leave out --agent.")
        if agent is not None and message is None:
            raise JobError(
                f"Only a new plan can use another agent. Say what to do next: retep resume {parent.id}"
                f' "<message>" --agent {agent}. To go on with the same agents, leave out --agent.'
            )
        if parent.ending in ASKING:
            self._answer(parent, message)
        elif message is not None:
            self._plan_again(parent, children, message, agent, start_at)
        elif _can_go_on(parent, children):
            # A team without its own copy gets that in the queue.
            state = "running" if children and start_at is None else "queued"
            self._set_to_work(parent, state, self._unfinished(children), start_at)
        else:
            raise JobError(
                f"The agents of job {parent.id} have nothing left to go on with. Say what to do next:"
                f' retep resume {parent.id} "<message>"'
            )

    def approve(self, parent: Job, is_at_limit: bool) -> None:
        """Grant the agent that asked the profile it asked for, for one attempt."""
        if parent.ending == "question":
            raise JobError(f'Job {parent.id} has a question. Answer it: retep resume {parent.id} "<answer>"')
        asking = self._who_asks(parent)
        profile = None if asking.report is None else asking.report.requested_profile
        if profile is None:
            raise JobError(f"Job {parent.id} asks for something only you can do. Do it, then resume the job.")
        if is_at_limit:
            raise JobError(limit.NO_APPROVAL.format(id=parent.id))
        self._set_to_work(parent, "running", [self._prepare(asking.id, None, profile, None, None)], None)

    def refuse(self, parent: Job) -> None:
        """End a team that asks. Its work is kept, and a message can have it planned again."""
        note = jobwork.add_note(parent.note, REFUSED)
        self._jobs.end_team(
            parent.id, ["needs_approval"], "failed", time.time(), parent.asking, note=note, ending=None, asking=None
        )

    def _who_asks(self, parent: Job) -> Job:
        """Return the agent whose request the job shows. Nobody else gets what the person says."""
        if parent.asking is None:
            raise JobError(f"No agent of job {parent.id} asks for anything.")
        return self._jobs.job(parent.asking)

    def _answer(self, parent: Job, message: str | None) -> None:
        asking = self._who_asks(parent)
        if message is None and parent.ending == "question":
            raise JobError(f'Job {parent.id} has a question. Answer it: retep resume {parent.id} "<answer>"')
        told = ANSWERED.format(asked=_asked(asking), answer=message or GO_AHEAD)
        self._set_to_work(parent, "running", [self._prepare(asking.id, told, None, None, None)], None)

    def used_up(self, parent: Job) -> dict[str, float | None]:
        """Return the plans that the agents of a team found used up, as plans.used_up."""
        return self._used_up_by(self._jobs.children(parent.id))

    def _used_up_by(self, children: list[Job]) -> dict[str, float | None]:
        attempts = []
        for child in children:
            attempts.extend(self._jobs.attempts(child.id))
        return plans.used_up(attempts)

    def _unfinished(self, children: list[Job]) -> list[tuple]:
        """Make each agent ready that was interrupted or found its plan used up."""
        used_up = self._used_up_by(children)
        ready = []
        for child in children:
            attempts = self._jobs.attempts(child.id)
            is_used_up = child.state == "failed" and waiting.ended_so(child.id)
            if child.state == "queued" and used_up and waiting.ended_so(child.id):
                # It waits for a reset, and by now its agent may be gone.
                is_used_up = not plans.can_start(child.next_agent or child.agent)
            if child.state != "interrupted" and not is_used_up:
                continue
            agent, switched = None, None
            if is_used_up and used_up:
                agent = plans.who_goes_on(child.role, self._config, used_up, time.time())
                before = attempts[-1].agent
                if agent != before:
                    switched = plans.went_on(before, agent, child.switched)
            message = jobinput.unanswered(child, attempts)
            ready.append(self._prepare(child.id, message, None, agent, switched))
        return ready

    def _plan_again(
        self, parent: Job, children: list[Job], message: str, agent: str | None, start_at: float | None
    ) -> None:
        said = [parent.next_message]
        for child in children:
            if child.state in UNFINISHED:
                # Such as an answer that nobody could act on before the limit was reached.
                said.append(jobinput.unanswered(child, self._jobs.attempts(child.id)))
        said.append(message)
        told = []
        for text in said:
            if text is not None:
                told.append(text)
        # What earlier agents left stays theirs. merged stays too, to tell what of it is combined.
        changes = {"plan_number": parent.plan_number + 1, "plan": None, "next_message": "\n\n".join(told)}
        changes["note"] = _without_refusal(parent.note)
        if agent is not None:
            changes["chosen_agent"] = agent
        self._note_wait(parent, start_at)
        self._jobs.end_team(parent.id, [parent.state], "queued", time.time(), **AT_WORK_AGAIN, **changes)
        self._forget_wait(parent, start_at)

    def _set_to_work(self, parent: Job, state: str, agents: list[tuple], start_at: float | None) -> None:
        self._note_wait(parent, start_at)
        note = _without_refusal(parent.note)
        self._jobs.set_to_work(parent.id, parent.state, state, agents, note=note, **AT_WORK_AGAIN)
        self._forget_wait(parent, start_at)

    def _note_wait(self, parent: Job, start_at: float | None) -> None:
        """Note a time to wait for, before the team is queued, or it could start at once."""
        if start_at is None:
            return
        used_up = self.used_up(parent)
        if used_up:
            waiting.settle_team(parent.id, used_up, start_at)
        else:
            waiting.set_start(parent.id, start_at)  # A new plan that waits has no attempts of its own.

    def _forget_wait(self, parent: Job, start_at: float | None) -> None:
        """Let a team start that waited, once what the person said is stored, or it would miss that."""
        if start_at is None:
            waiting.set_start(parent.id, None)


def _without_refusal(note: str | None) -> str | None:
    """Return a team's note as it goes on, when what the person refused is over."""
    return " ".join((note or "").replace(REFUSED, "").split()) or None


def _can_go_on(parent: Job, children: list[Job]) -> bool:
    """Say whether a team has something to do without a word from the person."""
    if not children or parent.state == "queued" or parent.ending in CAN_GO_ON:
        return True
    if parent.ending is not None:
        return False
    for child in children:
        if child.state == "queued":
            return True  # The team was to go on, and could not begin.
    return False


def _question(child: Job) -> str | None:
    """Return what a reviewer or checker wants the person to decide, or None."""
    result = None if child.report is None else child.report.result
    if type(result) is not dict or result.get("verdict") != "ask":
        return None
    return str(result.get("question"))


def _asked(child: Job) -> str:
    """Return what an agent asked, in its own words."""
    if child.report is None:
        return "something of the person"
    return _question(child) or child.report.reason or child.report.summary
