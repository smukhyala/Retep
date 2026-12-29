"""What the person reads when a team has ended, made from what its agents reported.

Retep's own words come first, because they say how much the rest is worth. Nothing here asks a
model. The report has the simple texts in eli5 and the others in summary, so that eli5.told gives
the ones the person wants. Both are short paragraphs with an empty line between them. Commits and
git commands are only in the summary.

A report is stored, and the job goes on: it can be merged, cleared or discarded. So the report says
only what happened. What to do next, and where work is that was left, each screen says from the
state that the job has by then: see jobrender.next_steps and copies.not_combined.
"""

from collections.abc import Sequence

from retep import jobwork, limit, waiting
from retep.agents.output import MOST_DECISIONS, clean
from retep.models import SETUP_FAILED, SETUP_FAILED_END, Attempt, Job, Report
from retep.team import evidence
from retep.team.briefs import child_for, compare, plan_of
from retep.team.decide import MOST_CLASHES_FORGIVEN, Child

# In the order in which they matter.
ENDED = {"badly": "failed", "unseen": "Retep did not see how it ended", "well": "ended well"}
OUTCOMES = {"done": "done", "not_tested": "done", "question": "needs_approval", "approval": "needs_approval"}
# What the job's error says, where no agent's own error is the reason.
WHY = {
    "stuck": "The team is stuck.",
    "not_reviewed": "Nobody reviewed the work.",
    "limit": limit.STOPPED,
}
NO_REPORT = "it ended twice without a usable report"
NOT_IN_IT = "is not in the result"
# Before the place, and before the git command, in what briefs.left_behind says.
PLACE = " It is "
SEE = " To see it: "
CLASHED = "The work of {name} is not in the result, or not its last changes: they clashed with those of others."
MOST_IN_SIMPLE = 2  # test commands
LONGEST_IN_SIMPLE = 80  # characters of one
MAY_LACK = (
    "Earlier changes of {name} clashed with those of others, and Retep cannot tell whether all of them are in"
    " the result."
)
MISSING = (
    "The work of {name} is not in the result, or not its last changes: they clashed with those of others"
    " and were taken out, and it did not make them again. To see them: {compare}."
)
MAY_BE_MISSING = (
    "Earlier changes of {name} clashed with those of others and were taken out. Later work of it is in the"
    " result, but Retep cannot tell whether it made all of them again. To compare: {compare}."
)


def of(
    parent: Job,
    children: list[Child],
    ending: str,
    left_behind: Sequence[str] = (),
    used_up: dict[str, float | None] | None = None,
) -> Report:
    """Return the report of a team that ended so: one of decide.ENDINGS.

    children are those of its last plan. left_behind has what briefs.left_behind says of the workers
    of earlier ones, and used_up is as plans.used_up returns it.
    result has the ending, and each test command with how it ended. What tests nothing is not in it.
    """
    opening = {
        "not_tested": _not_tested,
        "stuck": _stuck,
        "limit": _limit,
        "not_reviewed": _not_reviewed,
        "question": _question,
        "approval": _approval,
    }.get(ending)
    ran = _commands(children)
    texts = []
    for is_simple in (True, False):
        parts = [*_setup(children), *_switched(children)]
        if ending == "done":
            for child in children:
                parts.extend(_missing(child, children, is_simple))
        if opening is not None:
            parts.extend(opening(parent, children, is_simple))
        elif ending in ("plan_used_up", "interrupted"):
            parts.extend(_stopped(parent, children, used_up))
        # The opening of a stuck team has the words of these already.
        quoted = _tried_last(children) if ending == "stuck" else []
        parts.extend(_work(children, is_simple, quoted))
        if ending not in ("done", "not_tested"):
            parts.append(_tested(children, is_simple))
        # The simple text of a job that went well is the reviewer's recap, and nothing else. That of
        # one that was not tested began with what matters.
        elif ran and not is_simple:
            parts.append(tests_told(ran, is_simple))
        parts.extend(_elsewhere(parent, children, ending == "done", is_simple))
        for text in left_behind:
            told, _, command = text.partition(SEE)
            told = told.partition(PLACE)[0].removesuffix(".") + "."
            parts.append(f"{told}{SEE}{command}" if command and not is_simple else told)
        texts.append(clean("\n\n".join(parts)))
    simple, summary = texts
    outcome = OUTCOMES.get(ending, "blocked")
    asked, reason = None, None
    if ending == "approval":
        report = _asking(children).job.report
        asked, reason = report.requested_profile, report.reason
    elif ending == "question":
        reason = _last_look(children).result["question"]
    return Report(
        outcome=outcome,
        summary=summary,
        requested_profile=asked,
        reason=reason,
        did=_did(children),
        eli5=simple,
        decisions=_decisions(children),
        result={"ending": ending, "commands": ran},
    )


def why(children: list[Child], ending: str, used_up: dict[str, float | None] | None = None) -> str:
    """Return the error of a job that ended so, in Retep's own words."""
    if ending == "plan_used_up" and used_up:
        return waiting.sentences(used_up)
    for child in children:
        is_reason = child.used_up if ending == "plan_used_up" else child.job.state == "interrupted"
        if ending in ("plan_used_up", "interrupted") and is_reason and child.job.error is not None:
            return child.job.error
    return WHY.get(ending, "An agent of the team was stopped before it was done.")


def names_left_work(summary: str) -> bool:
    """Say whether the summary of a report names work that is not in the result."""
    return NOT_IN_IT in summary or "Work of an earlier plan" in summary


# How it begins


def _setup(children: list[Child]) -> list[str]:
    """Return each reason why setup failed, once, whichever copies it failed in."""
    found = []
    for child in children:
        _, failed, after = (child.job.note or "").partition(SETUP_FAILED)
        reason = after.partition(SETUP_FAILED_END)[0]
        sentence = f"{SETUP_FAILED}{reason}. The agents went on without it."
        if failed and sentence not in found:
            found.append(sentence)
    return found


def _switched(children: list[Child]) -> list[str]:
    """Return each reason why another agent than the usual one had a role, once."""
    found = []
    for child in children:
        told = switched(child.job, child.attempts)
        if told is not None and told not in found:
            found.append(told)
    return found


def switched(job: Job, attempts: Sequence[Attempt]) -> str | None:
    """Return why a team's agent is not the usual one, or None, also while it has yet to start."""
    if not attempts or attempts[-1].agent != job.agent:
        return None
    return job.switched


def _not_tested(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    """Say what is missing, and then what was seen to end well, if anything was."""
    tester = _tester(children)
    reason = "nobody said why"
    if tester is not None and tester.result is None:
        reason = _why_no_report(tester, children)
    elif tester is not None and tester.is_unseen:
        reason = _what_is_missing(tester.ran, is_simple)
    elif tester is not None and tester.result["why"]:
        reason = tester.result["why"]
    well = _that_ended(_commands(children), "well")
    opening = "Not everything was tested" if _is_partly_tested(children) else "Nobody could test this"
    parts = [_sentence(f"{opening}: {reason}")]
    if well:
        began = "This ended well" if len(well) == 1 else "These ended well"
        parts.append(f"{began}: {_some(well, is_simple)}.")
    return parts


def _what_is_missing(ran: list[dict], is_simple: bool) -> str:
    """Say why a pass that an agent told is not confirmed."""
    missing = evidence.missing(ran)
    failed = _that_ended(missing, "badly")
    unseen = _that_ended(missing, "unseen")
    if failed and unseen:
        others = "another one" if len(unseen) == 1 else f"{len(unseen)} others"
        return f"{_some(failed, is_simple)} did not end well, and Retep did not see how {others} ended"
    if failed:
        return f"{_some(failed, is_simple)} did not end well"
    if unseen:
        return f"Retep did not see how {_some(unseen, is_simple)} ended"
    return "no command was named that runs the project's code to test it"


def _stuck(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    if parent.error is not None:
        reasons = [_sentence(parent.error)]
    else:
        reasons = _obstacles(children, is_simple) or ["what is stored about the team does not fit together."]
    lines = [f"This is stuck: {reasons[0]}"]
    for reason in reasons[1:]:
        lines.append(f"Also: {reason}")
    parts = ["\n".join(lines)]
    rounds = _round(children)
    if rounds:
        lines = [f"Its agents tried to fix problems in {_count(rounds, 'round')}."]
        for child in _tried_last(children):
            said = _said(child, is_simple)
            if said:
                lines.append(f"{_name(child, children)} tried this last: {said}")
        parts.append("\n".join(lines))
    return parts


def _tried_last(children: list[Child]) -> list[Child]:
    """Return the workers that worked in the last round of fixes, if there was any."""
    rounds = _round(children)
    found = []
    for child in children:
        if rounds and child.job.role == "worker" and child.attempts and child.attempts[-1].round == rounds:
            found.append(child)
    return found


def _limit(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    finished = []
    unfinished = []
    plan = plan_of(children)
    for number, piece in enumerate(plan["pieces"] if plan is not None else [], start=1):
        worker = child_for(children, "worker", number)
        title = piece["title"] or f"piece {number}"
        if worker is not None and worker.job.state == "succeeded" and not _is_left_out(parent, worker):
            finished.append(title)
        else:
            unfinished.append(title)
    lines = []
    if finished:
        lines.append(_sentence(f"Finished: {', '.join(finished)}"))
    if unfinished or not finished:
        lines.append(_sentence(f"Not finished: {', '.join(unfinished) or 'all of it'}"))
    return ["This stopped at your limit.", "\n".join(lines)]


def _not_reviewed(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    judge = child_for(children, "reviewer", None) or child_for(children, "checker", None)
    return [_sentence(f"Nobody reviewed this: {_why_no_report(judge, children)}")]


def _question(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    return [_sentence(f"This needs your answer: {_last_look(children).result['question']}")]


def _approval(parent: Job, children: list[Child], is_simple: bool) -> list[str]:
    asking = _asking(children)
    report = asking.job.report
    wanted = "something only you can do"
    if report.requested_profile is not None:
        wanted = f"the profile {report.requested_profile}"
    text = f"{_name(asking, children)} asks for {wanted}"
    if report.reason:
        text += f": {report.reason}"
    return [_sentence(text)]


def who_asks(children: list[Child], ending: str) -> str | None:
    """Return the ID of the agent whose words the report of a job that ended so shows, or None."""
    if ending == "approval":
        return _asking(children).job.id
    return _last_look(children).job.id if ending == "question" else None


def _stopped(parent: Job, children: list[Child], used_up: dict[str, float | None] | None) -> list[str]:
    """Begin the recap of a team that can go on, once its plan has reset or the person says so."""
    ending = "interrupted"
    for child in children:
        if child.used_up:
            ending = "plan_used_up"
    text = f"This is not finished. {_sentence(why(children, ending, used_up))}"
    if ending == "plan_used_up" and parent.chosen_agent is not None:
        text += f" You asked for {waiting.title(parent.chosen_agent)}, so no other agent took over."
    return [text]


# What was done


def _work(children: list[Child], is_simple: bool, quoted: list[Child]) -> list[str]:
    """Return what is different now: the reviewer's words, or else what the workers reported.

    quoted are those whose words the person has read by then.
    """
    parts = []
    judge = _last_look(children)
    if is_simple and judge is not None and judge.result["recap"]:
        return [judge.result["recap"]]
    for child in children:
        if child.job.role == "worker" and child.job.state == "succeeded" and child not in quoted:
            said = _said(child, is_simple)
            if said:
                parts.append(f"{_name(child, children)}: {said}")
    if judge is not None and not is_simple:
        said = _said(judge, is_simple)
        if said:
            parts.append(f"{_name(judge, children)}: {said}")
    return parts


def _tested(children: list[Child], is_simple: bool) -> str:
    """Say whether the work as it is now was tested, and by which commands.

    Whatever Retep did not see counts as no.
    """
    tester = _tester(children)
    ran = _commands(children)
    told = f" {tests_told(ran, is_simple)}" if ran else ""
    well = _that_ended(ran, "well")
    if tester is None or tester.result is None or tester.attempts[-1].round < _round(children):
        return f"It is not tested.{told}"
    verdict = tester.result.get("tests", tester.result["verdict"])
    if verdict == "fail":
        if not ran or len(well) < len(ran):
            return f"The tests found problems.{told}"
        words = "The command ran" if len(ran) == 1 else "The commands ran"
        found = f"{words}, but {_name(tester, children).lower()} still found problems."
        return f"{found}\nTest commands: {_listed(well, is_simple)}."
    if verdict == "pass" and tester.confirmed:
        return f"The tests pass.{told}"
    return f"{'Not everything is tested.' if _is_partly_tested(children) else 'It is not tested.'}{told}"


def _why_no_report(child: Child, children: list[Child]) -> str:
    """Say why an agent that was asked to look did not. It may never have started."""
    why = NO_REPORT if child.job.error is None else f"it ended so: {child.job.error}"
    return f"{_name(child, children).lower()} was asked, but {why}"


def _missing(child: Child, children: list[Child], is_simple: bool) -> list[str]:
    """Return a sentence on work that was taken out after a clash, if none came after it."""
    works = child.job.work_taken_out(is_older=False)
    if not works:
        return []
    template = CLASHED if is_simple else MISSING
    return [template.format(name=_name(child, children).lower(), compare=compare(works))]


def _elsewhere(parent: Job, children: list[Child], is_told: bool, is_simple: bool) -> list[str]:
    """Name the work of agents that is not part of the combined work, or may not be.

    is_told is for a report that began with what is missing.
    """
    parts = []
    for child in children:
        if child.job.role != "worker":
            continue
        name = _name(child, children).lower()
        is_left_out = child.job.branch is not None and _is_left_out(parent, child)
        # What clashed last may still be in its copy. Else the sentence on the clash says it all.
        missing = child.job.work_taken_out(is_older=False)
        is_named = is_left_out and len(missing) == 1 and missing[0]["commit"] == child.tip
        if is_left_out and (is_named or not missing):
            parts.append(f"The work of {name} {NOT_IN_IT}.")
        elif child.job.worktree is not None and jobwork.NOT_SAVED in (child.job.note or ""):
            # Else the opening says it, with the error.
            if jobwork.NOT_SAVED not in (child.job.error or ""):
                parts.append(f"Some work of {name} could not be saved.")
        if not is_told and not is_named:
            parts.extend(_missing(child, children, is_simple))
        older = child.job.work_taken_out(is_older=True)
        if older:
            template = MAY_LACK if is_simple else MAY_BE_MISSING
            parts.append(template.format(name=name, compare=compare(older)))
    return parts


def _is_left_out(parent: Job, worker: Child) -> bool:
    """Say whether a worker has work that was not combined."""
    return worker.tip not in (None, worker.job.base_commit, *parent.merged)


def _obstacles(children: list[Child], is_simple: bool) -> list[str]:
    """Return what keeps the agents from finishing, each as a sentence."""
    found = []
    for child in children:
        name = _name(child, children)
        if child.job.role != "worker":
            continue
        if child.clashes > MOST_CLASHES_FORGIVEN:
            found.append(f"{name} changed the same places as others, also when it did its work again.")
        elif child.job.state == "failed":
            found.append(_sentence(f"{name} could not finish: {child.job.error or 'it did not say why'}"))
    judge = None
    for role in ("checker", "reviewer", "tester"):
        child = child_for(children, role, None)
        if child is not None and child.job.state == "succeeded" and child.result is not None:
            if child.result["problems"] and child.attempts[-1].round == _round(children):
                judge = child
    if judge is not None:
        for problem in judge.result["problems"]:
            found.append(_sentence((is_simple and problem["eli5"]) or problem["what"]))
    return found


def _commands(children: list[Child]) -> list[dict]:
    """Return the test commands that were named, each with how it ended."""
    tester = _tester(children)
    found = []
    for entry in [] if tester is None else tester.ran:
        if entry["is_test"]:
            found.append({"command": entry["command"], "ended": entry["ended"]})
    return found


def _is_partly_tested(children: list[Child]) -> bool:
    """Say whether a command that runs the project's code ended well. A check alone tests nothing."""
    tester = _tester(children)
    for entry in [] if tester is None else tester.ran:
        if entry["runs_code"] and entry["ended"] == "well":
            return True
    return False


def _that_ended(ran: list[dict], ended: str) -> list[str]:
    commands = []
    for entry in ran:
        if entry["ended"] == ended:
            commands.append(entry["command"])
    return commands


def tests_told(ran: list[dict], is_simple: bool) -> str:
    """Return the test commands with how they ended, first those that did not end well.

    ran is as in the result of a report. In simple words, there are only a few of them.
    """
    texts = []
    for ended, words in ENDED.items():
        for entry in ran:
            if entry["ended"] == ended:
                command = _short(entry["command"]) if is_simple else entry["command"]
                texts.append(f"{command} ({words})")
    return f"Test commands: {_listed(texts, is_simple)}."


def _listed(texts: list[str], is_simple: bool) -> str:
    """Return all of them, or in simple words the first ones and how many more there are."""
    if not is_simple or len(texts) <= MOST_IN_SIMPLE:
        return ", ".join(texts)
    return f"{', '.join(texts[:MOST_IN_SIMPLE])} and {len(texts) - MOST_IN_SIMPLE} more"


def _some(commands: list[str], is_simple: bool) -> str:
    """Return all commands, or in simple words the first one and how many more there are."""
    if not is_simple:
        quoted = []
        for command in commands:
            quoted.append(f"`{command}`")
        return ", ".join(quoted)
    others = f" and {len(commands) - 1} more" if len(commands) > 1 else ""
    return f"`{_short(commands[0])}`{others}"


def _short(command: str) -> str:
    """Return a command on one line, cut if it is long."""
    # Cleaned first, because half a secret is not recognised as one.
    text = clean(" ".join(command.split()))
    return text if len(text) <= LONGEST_IN_SIMPLE else text[:LONGEST_IN_SIMPLE].rstrip() + "…"


# Who did what


def _tester(children: list[Child]) -> Child | None:
    return child_for(children, "tester", None) or child_for(children, "checker", None)


def _last_look(children: list[Child]) -> Child | None:
    """Return who reviewed the work as it is now, or None if nobody did."""
    judge = child_for(children, "reviewer", None) or child_for(children, "checker", None)
    if judge is None or judge.job.state != "succeeded" or judge.result is None:
        return None
    return judge if judge.attempts[-1].round == _round(children) else None


def _asking(children: list[Child]) -> Child:
    for child in children:
        if child.job.state == "needs_approval":
            return child
    raise ValueError("No agent asks for anything.")


def _round(children: list[Child]) -> int:
    """Return how many rounds of fixes there were."""
    latest = 0
    for child in children:
        for attempt in child.attempts:
            latest = max(latest, attempt.round)
    return latest


def _name(child: Child, children: list[Child]) -> str:
    """Return what to call an agent. Workers have a number if there are several."""
    if child.job.role != "worker":
        return f"The {child.job.role}"
    count = 0
    for other in children:
        if other.job.role == "worker":
            count += 1
    return "The worker" if count == 1 else f"Worker {child.job.piece}"


def _said(child: Child, is_simple: bool) -> str:
    report = child.job.report
    if report is None:
        return ""
    text = (report.eli5.strip() if is_simple else "") or report.summary.strip()
    return _sentence(text) if text else ""


def _did(children: list[Child]) -> str:
    """Return the few words for what was done, if one worker did it all."""
    workers = []
    for child in children:
        if child.job.role == "worker" and child.job.report is not None:
            workers.append(child)
    return workers[0].job.report.did if len(workers) == 1 else ""


def _decisions(children: list[Child]) -> list[dict]:
    decisions = []
    for child in children:
        if child.job.role == "worker" and child.job.report is not None:
            decisions.extend(child.job.report.decisions)
    return decisions[:MOST_DECISIONS]


def _count(number: int, word: str) -> str:
    return f"1 {word}" if number == 1 else f"{number} {word}s"


def _sentence(text: str) -> str:
    """Return a text that ends as a sentence does, so that the next one does not run into it."""
    text = text.strip()
    return text if text.endswith((".", "!", "?", "…")) else text + "."
