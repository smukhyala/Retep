"""Jobs whose agent's plan is used up: what is known of the reset, and which jobs wait for it.

plan.json in the job's folder holds {"agent": str, "resets_at": float | null,
"continue_at": float | null, "message": str | null}. It is written when an attempt ends because the plan is used up,
and removed when a later one ends in another way. continue_at is set only when the person asks
for that. message is what the person asked of the attempt that found the plan used up, so that
the next one gets it too. The job is then queued like any other, but the runner leaves it alone until that time.
So stopping it, a restart, and never running it twice work as for every queued job.
"""

import json
import logging
import os
import time

from retep import paths, usage
from retep.jobinput import JobError
from retep.models import Job
from retep.planlimit import UsedUp

MARGIN = 60  # seconds after a reset, because agents leave out the seconds of its time

log = logging.getLogger(__name__)


def _file(job_id: str):
    return paths.job_folder(job_id) / "plan.json"


def _read(job_id: str) -> dict | None:
    try:
        found = json.loads(_file(job_id).read_text(encoding="utf-8"))
        return {
            "agent": found["agent"],
            "resets_at": found["resets_at"],
            "continue_at": found["continue_at"],
            "message": found.get("message"),
        }
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        # One damaged file must not keep the other jobs from running.
        log.warning("what is known of the plan for job %s cannot be read", job_id)
        return None


def _write(job_id: str, known: dict) -> None:
    file = _file(job_id)
    new = file.with_suffix(".new")
    new.write_text(json.dumps(known), encoding="utf-8")
    os.replace(new, file)


def settle(job_id: str, agent: str, used_up: UsedUp | None, message: str | None = None) -> None:
    """Keep how an attempt ended: with a used-up plan, or with None in any other way.

    message is what the person had asked of that attempt.
    """
    if used_up is None:
        _file(job_id).unlink(missing_ok=True)
    else:
        known = {"agent": agent, "resets_at": used_up.resets_at, "continue_at": None, "message": message}
        _write(job_id, known)


def settle_team(job_id: str, used_up: dict[str, float | None], continue_at: float | None = None) -> None:
    """Keep for a team which plan it can wait for, like a job with one agent: the one back first.

    used_up is as plans.used_up returns it. If it is empty, nothing is kept. continue_at is when
    the team may start once it is queued, if the person asked it to wait.
    """
    if not used_up:
        _file(job_id).unlink(missing_ok=True)
        return
    agent = back_first(used_up)
    resets_at = used_up[agent]
    if continue_at is not None:
        resets_at = continue_at - MARGIN  # The agent may not have said it.
    _write(job_id, {"agent": agent, "resets_at": resets_at, "continue_at": continue_at, "message": None})


def back_first(used_up: dict[str, float | None]) -> str:
    """Return the agent whose plan resets first, as far as that is known."""
    first = None
    for agent, resets_at in used_up.items():
        if first is None:
            first = agent
        elif resets_at is not None and (used_up[first] is None or resets_at < used_up[first]):
            first = agent
    return first


def ended_so(job_id: str) -> bool:
    """Say whether a job's last attempt ended because the plan was used up."""
    return _read(job_id) is not None


def unanswered(job_id: str) -> str | None:
    """Return what the person asked of an attempt that ended because the plan was used up."""
    known = _read(job_id)
    return None if known is None else known["message"]


def set_start(job_id: str, continue_at: float | None) -> None:
    """Choose when the job may start once it is queued. None means at once."""
    known = _read(job_id)
    if known is not None and known["continue_at"] != continue_at:
        known["continue_at"] = continue_at
        if continue_at is not None:
            known["resets_at"] = continue_at - MARGIN  # The agent may not have said it.
        _write(job_id, known)


def waits_until(job_id: str) -> float | None:
    """Return when a queued job may start, or None if it need not wait any longer."""
    known = _read(job_id)
    if known is None or known["continue_at"] is None or known["continue_at"] <= time.time():
        return None
    return known["continue_at"]


def start_after_reset(
    job: Job, agent: str | None, used_up: dict[str, float | None] | None = None
) -> float:
    """Return when a job can go on because its plan has reset. Raises JobError if nobody knows.

    used_up is for a team, as plans.used_up returns it now. It waits for the one that is back first.
    This can take a while: where the agent did not say it, its program is asked.
    """
    known = _read(job.id)
    waits = job.state == "queued" and waits_until(job.id) is not None
    if known is None or not (job.state == "failed" or waits):
        raise JobError(f"Job {job.id} did not stop because a plan is used up, so there is no reset to wait for.")
    if used_up:
        first = back_first(used_up)
        known = {**known, "agent": first, "resets_at": used_up[first]}
    if agent is not None and agent != known["agent"]:
        raise JobError(f"--after-reset waits for the {title(known['agent'])} plan. To use {agent} now, leave it out.")
    resets_at = known["resets_at"]
    if resets_at is None:
        resets_at = _ask(job.id, known["agent"])
    return resets_at + MARGIN


def _ask(job_id: str, agent: str) -> float:
    """Ask the agent's program when its plan resets."""
    unknown = (
        f"Retep cannot tell when the {title(agent)} plan resets. Look with: retep usage."
        f" After the reset: retep resume {job_id}"
    )
    for reader in usage.READERS:
        if reader.agent != agent:
            continue
        try:
            plan = reader.read()
        except usage.UsageProblem as problem:
            raise JobError(f"{unknown} ({problem})") from problem
        times = []
        full = False
        for window in plan.windows:
            if window.used >= 100:
                full = True
                if window.resets_at is not None:
                    times.append(window.resets_at)
        if times:
            return max(times)
        if plan.windows and not full:
            raise JobError(f"The {title(agent)} plan has something left again. Go on now: retep resume {job_id}")
    raise JobError(unknown)


def sentence(agent: str, used_up: UsedUp) -> str:
    """Say plainly why the job stopped."""
    text = f"The {title(agent)} plan is used up."
    if used_up.resets_at is not None:
        text += f" It resets {usage._moment(used_up.resets_at)}."
    return text


def sentences(used_up: dict[str, float | None]) -> str:
    """Say plainly why a team stopped, and which plan is back first."""
    first = back_first(used_up)
    if len(used_up) == 1:
        return sentence(first, UsedUp(used_up[first]))
    names = []
    others = []
    for agent, resets_at in used_up.items():
        names.append(title(agent))
        if agent != first and resets_at is not None:
            others.append(f" {title(agent)} resets {usage._moment(resets_at)}.")
    text = f"The {' and '.join(names)} plans are used up."
    if used_up[first] is not None and used_up[first] <= time.time():
        text += f" {title(first)} is back by now."
    elif used_up[first] is not None:
        text += f" {title(first)} is back first: it resets {usage._moment(used_up[first])}."
    return text + "".join(others)


def _offered(job_id: str) -> dict | None:
    """Return what is known of a failed job's plan, if there is still a reset to wait for."""
    known = _read(job_id)
    if known is None or (known["resets_at"] is not None and known["resets_at"] <= time.time()):
        return None
    return known


def told(job: Job) -> str | None:
    """Return the end of a notification about a job that failed for this reason, or None."""
    if job.state != "failed":
        return None
    known = _offered(job.id)
    if known is None:
        return None
    return f"the {title(known['agent'])} plan is used up. Continue after the reset: retep resume {job.id} --after-reset"


def add_to(values: dict) -> dict:
    """Add to a job, as the daemon sends it, "waits_until" and "used_up", and return it.

    waits_until is set while the job is queued for after a reset. used_up is {"agent",
    "resets_at"} while a failed job could still wait for one.
    """
    values["waits_until"] = None
    values["used_up"] = None
    if values["state"] == "queued":
        values["waits_until"] = waits_until(values["id"])
    elif values["state"] == "failed":
        known = _offered(values["id"])
        if known is not None:
            values["used_up"] = {"agent": known["agent"], "resets_at": known["resets_at"]}
    return values


def title(agent: str) -> str:
    return agent.capitalize()
