"""What a team does next. Nothing runs here: the stored state is made by hand."""

import copy
import random

import pytest

from retep.models import Attempt, Job, Report
from retep.team.decide import HOLDING, MOST_ROUNDS, Again, Child, End, Merge, Start, is_held, next_steps

BASE = "base"
BOTH = ("claude", "codex")
PASS = {"verdict": "pass", "commands": ["pytest"], "problems": [], "why": None}
UNTESTED = {"verdict": "could_not_test", "commands": [], "problems": [], "why": "No tests."}
APPROVE = {"verdict": "approve", "problems": [], "question": None, "recap": "It works."}
ASK = {"verdict": "ask", "problems": [], "question": "Red or blue?", "recap": "It waits."}


def problem(piece: int | None, what: str = "It fails.") -> dict:
    return {"piece": piece, "what": what, "eli5": "It is broken."}


def fail(*pieces) -> dict:
    problems = []
    for piece in pieces:
        problems.append(problem(piece))
    return {"verdict": "fail", "commands": ["pytest"], "problems": problems, "why": None}


def fix(*pieces) -> dict:
    return {**APPROVE, "verdict": "fix", "problems": fail(*pieces)["problems"]}


def checked(tests: str, review: dict) -> dict:
    return {"tests": tests, "commands": ["pytest"], "why": None, **review}


def plan(*after: list[int]) -> dict:
    """Return a plan with one piece for each list of the pieces that it waits for."""
    pieces = []
    for others in after:
        pieces.append({"title": "A piece", "task": "Do it.", "files": [], "after": others})
    return {"size": "small" if len(after) == 1 else "team", "done_when": [], "pieces": pieces}


def make_job(job_id: str, state: str, **changes) -> Job:
    values = {
        "id": job_id,
        "project_id": "p",
        "project_name": "shop",
        "prompt": "Do it.",
        "agent": "codex",
        "profile": "edit",
        "origin": "cli",
        "machine": "local",
        "state": state,
        "created_at": 1.0,
        "base_commit": BASE,
    }
    values.update(changes)
    return Job(**values)


def make_attempt(job_id: str, number: int, round: int, reason: str | None, agent: str) -> Attempt:
    return Attempt(
        job_id=job_id,
        number=number,
        agent=agent,
        profile="edit",
        prompt="",
        session_id=None,
        state="finished",
        started_at=float(number),
        finished_at=float(number),
        round=round,
        reason=reason,
    )


def parent(*merged: str, **changes) -> Job:
    state = changes.pop("state", "running")
    return make_job("parent", state, is_team=True, merged=list(merged), **changes)


def child(role: str, piece: int | None = None, state: str = "succeeded", **changes) -> Child:
    """Return a child whose ID is its role and piece. attempts are pairs of round and reason."""
    job_id = role if piece is None else f"{role}{piece}"
    attempts = []
    for number, (round, reason) in enumerate(changes.pop("attempts", [(0, None)]), start=1):
        attempts.append(make_attempt(job_id, number, round, reason, changes.get("agent", "codex")))
    outcome = changes.pop("outcome", None)
    values = {
        "attempts": attempts,
        "result": None,
        "tip": None,
        "confirmed": False,
        "clashes": 0,
        "used_up": False,
    }
    for name in list(changes):
        if name in values:
            values[name] = changes.pop(name)
    job = make_job(job_id, state, role=role, piece=piece, parent_id="parent", **changes)
    if outcome is not None:
        job.report = Report(outcome, "What happened.", None, None)
    return Child(job=job, **values)


def planned(*after: list[int]) -> Child:
    return child("orchestrator", result=plan(*after))


def worker(piece: int, state: str = "succeeded", **changes) -> Child:
    """Return a worker, whose work is a commit named after its piece if it is done."""
    if state == "succeeded":
        changes.setdefault("tip", f"tip{piece}")
    return child("worker", piece, state, **changes)


def two_done() -> list[Child]:
    """Return a team of two whose work is merged, given parent("tip1", "tip2")."""
    return [planned([], []), worker(1), worker(2)]


def from_tester(result: dict | None, state: str = "succeeded", **changes) -> Child:
    return child("tester", None, state, result=result, **changes)


def from_reviewer(result: dict | None, state: str = "succeeded", **changes) -> Child:
    return child("reviewer", None, state, result=result, **changes)


def from_checker(result: dict | None, state: str = "succeeded", **changes) -> Child:
    return child("checker", None, state, result=result, **changes)


FIXED = [(0, None), (1, "fix")]
FIXED_TWICE = [(0, None), (1, "fix"), (2, "fix")]
CRASHED_TWICE = [(0, None), (0, "crash")]


# The plan


def test_without_children_the_orchestrator_starts():
    assert next_steps(parent(), []) == [Start("orchestrator", None)]


def test_a_queued_parent_is_as_good_as_a_running_one():
    assert next_steps(parent(state="queued"), []) == [Start("orchestrator", None)]


def test_a_small_plan_starts_its_worker():
    assert next_steps(parent(), [planned([])]) == [Start("worker", 1)]


def test_the_pieces_that_wait_for_nothing_start():
    children = [planned([], [], [1])]
    assert next_steps(parent(), children) == [Start("worker", 1), Start("worker", 2)]


def test_an_unusable_plan_is_asked_for_once_more():
    children = [child("orchestrator", result=None)]
    assert next_steps(parent(), children) == [Again("orchestrator", 0, "crash", [])]


def test_after_two_unusable_plans_one_worker_gets_the_whole_task():
    orchestrator = child("orchestrator", result=None, attempts=CRASHED_TWICE)
    assert next_steps(parent(), [orchestrator]) == [Start("worker", 1)]
    done = [orchestrator, worker(1)]
    assert next_steps(parent("tip1"), done) == [Start("checker", None)]


# Combining


def test_finished_work_is_merged():
    children = [planned([], []), worker(1), worker(2, "running")]
    assert next_steps(parent(), children) == [Merge("worker1", "tip1")]


def test_one_merge_at_a_time_in_the_order_of_the_pieces_and_nothing_beside_it():
    children = [planned([], [], []), worker(2), worker(1)]
    assert next_steps(parent(), children) == [Merge("worker1", "tip1")]
    assert next_steps(parent("tip1"), children) == [Merge("worker2", "tip2")]
    assert next_steps(parent("tip1", "tip2"), children) == [Start("worker", 3)]


def test_a_piece_starts_once_the_one_before_it_is_merged():
    children = [planned([], [], [1]), worker(1), worker(2, "running")]
    assert next_steps(parent("tip1"), children) == [Start("worker", 3)]


def test_a_piece_does_not_start_when_the_one_before_it_only_runs():
    children = [planned([], [], [1]), worker(1, "running"), worker(2)]
    assert next_steps(parent("tip2"), children) == []


@pytest.mark.parametrize("tip", [None, BASE])
def test_a_worker_without_changes_counts_as_merged(tip):
    children = [planned([], [1]), worker(1, tip=tip)]
    assert next_steps(parent(), children) == [Start("worker", 2)]


def test_when_all_is_merged_a_team_gets_its_tester():
    assert next_steps(parent("tip1", "tip2"), two_done()) == [Start("tester", None)]


def test_when_all_is_merged_a_small_job_gets_its_checker():
    children = [planned([]), worker(1)]
    assert next_steps(parent("tip1"), children) == [Start("checker", None)]


def test_after_its_first_clash_a_piece_is_done_again():
    children = [planned([], []), worker(1), worker(2, clashes=1)]
    assert next_steps(parent("tip1"), children) == [Again("worker2", 0, "clash", [])]


def test_a_clash_is_not_forgotten_when_the_copy_was_already_brought_forward():
    # Retep ended after that and before it queued the attempt. The branch looks unchanged.
    children = [planned([], []), worker(1), worker(2, clashes=1, tip="both", base_commit="both")]
    assert next_steps(parent("tip1"), children) == [Again("worker2", 0, "clash", [])]


def test_what_was_done_again_after_a_clash_is_merged():
    again = worker(2, clashes=1, tip="new", attempts=[(0, None), (0, "clash")])
    children = [planned([], []), worker(1), again]
    assert next_steps(parent("tip1"), children) == [Merge("worker2", "new")]


def test_a_second_clash_ends_the_job():
    again = worker(2, clashes=2, attempts=[(0, None), (0, "clash")])
    children = [planned([], []), worker(1), again]
    assert next_steps(parent("tip1"), children) == [End("failed", "stuck")]


def test_a_clash_among_fixes_belongs_to_their_round():
    clashed = worker(2, clashes=1, tip="new", attempts=FIXED)
    children = [planned([], []), worker(1), clashed, from_tester(fail(2))]
    expected = [Again("worker2", 1, "clash", [problem(2)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


# Tests, review and fixes


@pytest.mark.parametrize("confirmed", [True, False])
def test_after_a_pass_the_reviewer_starts(confirmed):
    children = [*two_done(), from_tester(PASS, confirmed=confirmed)]
    assert next_steps(parent("tip1", "tip2"), children) == [Start("reviewer", None)]


def test_the_reviewer_looks_also_at_what_nobody_could_test():
    children = [*two_done(), from_tester(UNTESTED)]
    assert next_steps(parent("tip1", "tip2"), children) == [Start("reviewer", None)]


@pytest.mark.parametrize(
    ("tests", "ending"),
    [
        (from_tester(PASS, confirmed=True), "done"),
        (from_tester(PASS, confirmed=False), "not_tested"),
        (from_tester(UNTESTED), "not_tested"),
        (from_tester(None, "failed", attempts=CRASHED_TWICE), "not_tested"),
    ],
)
def test_an_approval_ends_the_job(tests, ending):
    children = [*two_done(), tests, from_reviewer(APPROVE)]
    assert next_steps(parent("tip1", "tip2"), children) == [End("succeeded", ending)]


@pytest.mark.parametrize(
    ("tests", "confirmed", "ending"),
    [
        ("pass", True, "done"),
        ("pass", False, "not_tested"),
        ("could_not_test", False, "not_tested"),
    ],
)
def test_an_approval_of_the_checker_ends_a_small_job(tests, confirmed, ending):
    looked = from_checker(checked(tests, APPROVE), confirmed=confirmed)
    children = [planned([]), worker(1), looked]
    assert next_steps(parent("tip1"), children) == [End("succeeded", ending)]


def test_a_problem_of_the_tester_is_fixed_before_anybody_reviews():
    children = [*two_done(), from_tester(fail(2))]
    expected = [Again("worker2", 1, "fix", [problem(2)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_only_the_workers_with_problems_fix_each_its_own():
    children = [planned([], [], []), worker(1), worker(2), worker(3), from_tester(fail(3, 1, 3))]
    assert next_steps(parent("tip1", "tip2", "tip3"), children) == [
        Again("worker1", 1, "fix", [problem(1)]),
        Again("worker3", 1, "fix", [problem(3), problem(3)]),
    ]


def test_a_fix_that_already_waits_or_runs_is_not_asked_for_again():
    children = [planned([], []), worker(1, "queued"), worker(2), from_tester(fail(1, 2))]
    expected = [Again("worker2", 1, "fix", [problem(2)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected
    children[1] = worker(1, "running", attempts=FIXED)
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_fixes_of_pieces_that_depend_on_each_other_follow_each_other():
    # Piece 3 waits for 1 only by way of 2, which has no problem.
    children = [planned([], [1], [2]), worker(1), worker(2), worker(3), from_tester(fail(1, 3))]
    merged = ["tip1", "tip2", "tip3"]
    assert next_steps(parent(*merged), children) == [Again("worker1", 1, "fix", [problem(1)])]
    children[1] = worker(1, tip="fixed", attempts=FIXED)
    assert next_steps(parent(*merged), children) == [Merge("worker1", "fixed")]
    expected = [Again("worker3", 1, "fix", [problem(3)])]
    assert next_steps(parent(*merged, "fixed"), children) == expected


@pytest.mark.parametrize("piece", [None, 7, 0])
def test_a_problem_without_a_piece_goes_to_the_last_that_ran(piece):
    children = [*two_done(), from_tester(fail(piece))]
    expected = [Again("worker2", 1, "fix", [problem(piece)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_the_last_that_ran_is_one_of_the_round_that_was_looked_at():
    # In round 1 only the first piece ran. As it fixes again, it still is the one.
    first = worker(1, tip="fixed", attempts=FIXED)
    children = [planned([], []), first, worker(2), from_tester(fail(None), attempts=FIXED)]
    merged = parent("tip1", "tip2", "fixed")
    assert next_steps(merged, children) == [Again("worker1", 2, "fix", [problem(None)])]
    children[1] = worker(1, "running", attempts=FIXED_TWICE)
    assert next_steps(merged, children) == []


def test_a_piece_that_waited_for_a_later_one_ran_last():
    first = worker(1)
    first.attempts[0].started_at = 5.0  # The second was finished by then.
    children = [planned([2], []), first, worker(2), from_tester(fail(None))]
    assert next_steps(parent("tip1", "tip2"), children) == [Again("worker1", 1, "fix", [problem(None)])]


def test_what_the_tester_finds_after_a_fix_counts_and_not_the_older_review():
    fixed = worker(2, attempts=FIXED)
    looked = [from_tester(fail(1), attempts=FIXED), from_reviewer(fix(2))]
    children = [planned([], []), worker(1), fixed, *looked]
    expected = [Again("worker1", 2, "fix", [problem(1)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_a_fix_that_began_does_not_change_whose_the_other_problems_are():
    children = [planned([], []), worker(1, "running", attempts=FIXED), worker(2)]
    children.append(from_tester(fail(1, None)))
    expected = [Again("worker2", 1, "fix", [problem(None)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_after_a_fix_tester_and_reviewer_look_again():
    fixed = worker(2, tip="fixed", attempts=FIXED)
    children = [planned([], []), worker(1), fixed, from_tester(PASS), from_reviewer(fix(2))]
    assert next_steps(parent("tip1", "tip2"), children) == [Merge("worker2", "fixed")]
    merged = parent("tip1", "tip2", "fixed")
    assert next_steps(merged, children) == [Again("tester", 1, "fix", [problem(2)])]
    children[3] = from_tester(PASS, "running", attempts=FIXED)
    assert next_steps(merged, children) == []
    children[3] = from_tester(PASS, attempts=FIXED)
    assert next_steps(merged, children) == [Again("reviewer", 1, "fix", [problem(2)])]


def test_a_fix_without_changes_is_looked_at_too():
    fixed = worker(2, tip="both", base_commit="both", attempts=FIXED)
    children = [planned([], []), worker(1), fixed, from_tester(fail(2))]
    expected = [Again("tester", 1, "fix", [problem(2)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_a_reviewer_who_starts_after_a_fix_starts_in_its_round():
    fixed = worker(2, attempts=FIXED)
    children = [planned([], []), worker(1), fixed, from_tester(PASS, attempts=FIXED)]
    assert next_steps(parent("tip1", "tip2"), children) == [Start("reviewer", None, 1)]


def test_tester_and_reviewer_share_the_rounds():
    fixed = worker(2, attempts=FIXED)
    looked = [from_tester(PASS, attempts=FIXED), from_reviewer(fix(1), attempts=[(1, None)])]
    children = [planned([], []), worker(1), fixed, *looked]
    expected = [Again("worker1", 2, "fix", [problem(1)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


@pytest.mark.parametrize(
    "looked",
    [
        [from_tester(fail(1), attempts=FIXED_TWICE)],
        [from_tester(PASS, attempts=FIXED_TWICE), from_reviewer(fix(1), attempts=[(2, None)])],
    ],
)
def test_a_problem_after_the_last_round_ends_the_job(looked):
    children = [planned([], []), worker(1, attempts=FIXED_TWICE), worker(2), *looked]
    assert next_steps(parent("tip1", "tip2"), children) == [End("failed", "stuck")]


def test_a_small_job_has_the_same_rounds():
    children = [planned([]), worker(1), from_checker(checked("fail", fix(1)))]
    assert next_steps(parent("tip1"), children) == [Again("worker1", 1, "fix", [problem(1)])]
    children[1] = worker(1, attempts=FIXED)
    assert next_steps(parent("tip1"), children) == [Again("checker", 1, "fix", [problem(1)])]
    children[1] = worker(1, attempts=FIXED_TWICE)
    children[2] = from_checker(checked("pass", fix(1)), attempts=FIXED_TWICE)
    assert next_steps(parent("tip1"), children) == [End("failed", "stuck")]


def test_a_question_of_the_reviewer_goes_to_the_person():
    children = [*two_done(), from_tester(PASS, confirmed=True), from_reviewer(ASK)]
    assert next_steps(parent("tip1", "tip2"), children) == [End("needs_approval", "question")]
    asked = checked("fail", {**ASK, "problems": [problem(1)]})
    children = [planned([]), worker(1), from_checker(asked)]
    assert next_steps(parent("tip1"), children) == [End("needs_approval", "question")]


# Agents that do not finish


@pytest.mark.parametrize(
    "children",
    [
        [child("orchestrator", state="failed")],
        [planned([]), worker(1, "failed")],
        [planned([]), worker(1), from_checker(None)],
        [*two_done(), from_tester(None)],
        [*two_done(), from_tester(None, "failed")],
        [*two_done(), from_tester(PASS), from_reviewer(None)],
        # What it returned in an earlier round does not count for one that failed.
        [*two_done(), from_tester(PASS), from_reviewer(APPROVE, "failed")],
    ],
)
def test_a_crashed_child_gets_one_more_attempt(children):
    expected = [Again(children[-1].job.id, 0, "crash", [])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_a_crash_is_allowed_once_in_each_round():
    crashed = worker(2, "failed", attempts=[*CRASHED_TWICE, (1, "fix")])
    children = [planned([], []), worker(1), crashed, from_tester(fail(2))]
    expected = [Again("worker2", 1, "crash", [problem(2)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected
    children[2] = worker(2, "failed", attempts=[*CRASHED_TWICE, (1, "fix"), (1, "crash")])
    assert next_steps(parent("tip1", "tip2"), children) == [End("failed", "stuck")]


@pytest.mark.parametrize(
    "failed",
    [worker(1, "failed", outcome="blocked"), worker(1, "failed", attempts=CRASHED_TWICE)],
)
def test_after_a_failed_piece_no_other_starts_but_running_work_is_merged(failed):
    children = [planned([], [], []), failed, worker(2, "running")]
    assert next_steps(parent(), children) == []
    children[2] = worker(2)
    assert next_steps(parent(), children) == [Merge("worker2", "tip2")]
    assert next_steps(parent("tip2"), children) == [End("failed", "stuck")]


def test_a_job_bound_to_fail_does_nothing_again():
    blocked = worker(1, "failed", outcome="blocked")
    for other in [worker(2, "failed"), worker(2, clashes=1)]:
        assert next_steps(parent(), [planned([], []), blocked, other]) == [End("failed", "stuck")]


def test_a_child_that_never_got_an_attempt_is_not_tried_for_ever():
    children = [planned([]), worker(1, "failed", attempts=[])]
    assert next_steps(parent(), children) == [End("failed", "stuck")]


def test_the_reviewer_goes_on_without_a_tester():
    children = [*two_done(), from_tester(None, "failed", attempts=CRASHED_TWICE)]
    assert next_steps(parent("tip1", "tip2"), children) == [Start("reviewer", None)]


def test_a_tester_who_failed_before_is_asked_again_after_a_fix():
    fixed = worker(1, attempts=FIXED)
    looked = [from_tester(None, "failed", attempts=CRASHED_TWICE), from_reviewer(fix(1))]
    children = [planned([], []), fixed, worker(2), *looked]
    expected = [Again("tester", 1, "fix", [problem(1)])]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_without_a_review_the_job_fails():
    failed = from_reviewer(None, "failed", attempts=CRASHED_TWICE)
    children = [*two_done(), from_tester(PASS, confirmed=True), failed]
    assert next_steps(parent("tip1", "tip2"), children) == [End("failed", "not_reviewed")]
    children = [planned([]), worker(1), from_checker(None, "failed", attempts=CRASHED_TWICE)]
    assert next_steps(parent("tip1"), children) == [End("failed", "not_reviewed")]


@pytest.mark.parametrize(
    ("first", "ending"),
    [
        (worker(1, "failed", outcome="blocked"), End("failed", "stuck")),
        (worker(1, "failed", attempts=CRASHED_TWICE), End("failed", "stuck")),
        (worker(1, "interrupted"), End("interrupted", "interrupted")),
        (worker(1, "failed", used_up=True), End("failed", "plan_used_up")),
    ],
)
def test_who_is_queued_in_a_held_team_does_not_keep_it_from_ending(first, ending):
    children = [planned([], [], [], []), first, worker(2, "queued"), worker(3, "running")]
    assert is_held(parent(), children)
    assert next_steps(parent(), children) == []
    children[3] = worker(3)
    assert next_steps(parent(), children) == [Merge("worker3", "tip3")]
    assert next_steps(parent("tip3"), children) == [ending]


def test_a_team_at_work_is_not_held():
    children = [planned([], []), worker(1, "queued"), worker(2, "running")]
    assert not is_held(parent(), children) and not is_held(parent(), [])
    assert next_steps(parent(), children) == []
    # What went wrong may still be made good.
    assert not is_held(parent(), [planned([], []), worker(1, "failed"), worker(2, "queued")])
    assert not is_held(parent(), [planned([]), worker(1, "failed", used_up=True)], ["claude"])


def test_while_one_waits_for_approval_the_independent_pieces_go_on():
    children = [planned([], [], [1]), worker(1, "needs_approval")]
    assert next_steps(parent(), children) == [Start("worker", 2)]
    # One that is queued already is launched, and the team waits for it.
    children.append(worker(2, "queued"))
    assert not is_held(parent(), children) and next_steps(parent(), children) == []
    children[2] = worker(2, "running")
    assert next_steps(parent(), children) == []
    children[2] = worker(2)
    assert next_steps(parent(), children) == [Merge("worker2", "tip2")]
    assert next_steps(parent("tip2"), children) == [End("needs_approval", "approval")]


@pytest.mark.parametrize("role", ["orchestrator", "tester", "reviewer"])
def test_any_agent_may_wait_for_approval(role):
    children = []
    if role != "orchestrator":
        children.extend(two_done())
    if role == "reviewer":
        children.append(from_tester(PASS))
    children.append(child(role, state="needs_approval"))
    expected = [End("needs_approval", "approval")]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_the_other_agent_goes_on_when_a_plan_is_used_up():
    children = [planned([]), worker(1, "failed", used_up=True)]
    assert next_steps(parent(), children, ["claude"]) == [Again("worker1", 0, "plan", [])]


@pytest.mark.parametrize("left", [[], ["codex"]])
def test_without_another_agent_a_used_up_plan_ends_the_job(left):
    # With --agent the engine names none. That the same one has some left again is no other.
    children = [planned([], []), worker(1, "failed", used_up=True), worker(2, "running")]
    assert next_steps(parent(), children, left) == []
    children[2] = worker(2)
    assert next_steps(parent("tip2"), children, left) == [End("failed", "plan_used_up")]


def test_the_agents_do_not_take_turns_for_ever():
    twice = worker(1, "failed", used_up=True, attempts=[(0, None), (0, "plan")])
    children = [planned([]), twice]
    assert next_steps(parent(), children, BOTH) == [End("failed", "plan_used_up")]


def test_a_used_up_plan_of_the_tester_is_not_taken_for_a_crash():
    children = [*two_done(), from_tester(None, "failed", used_up=True)]
    expected = [End("failed", "plan_used_up")]
    assert next_steps(parent("tip1", "tip2"), children) == expected


def test_an_interrupted_job_ends_after_its_other_agents():
    children = [planned([], [], []), worker(1, "interrupted"), worker(2, "running")]
    assert next_steps(parent(), children) == []
    children[2] = worker(2)
    assert next_steps(parent(), children) == [Merge("worker2", "tip2")]
    assert next_steps(parent("tip2"), children) == [End("interrupted", "interrupted")]


def test_a_resumed_job_waits_for_the_child_that_was_queued_again():
    children = [planned([], []), worker(1, "queued"), worker(2)]
    assert next_steps(parent("tip2"), children) == []


# Several at once, and what should not be


def test_which_ending_goes_first():
    interrupted = worker(1, "interrupted")
    blocked = worker(2, "failed", outcome="blocked")
    used_up = worker(3, "failed", used_up=True)
    asks = worker(4, "needs_approval")
    children = [planned([], [], [], []), interrupted, blocked, used_up, asks]
    assert next_steps(parent(), children) == [End("interrupted", "interrupted")]
    children[1] = worker(1, tip=None)
    assert next_steps(parent(), children) == [End("failed", "stuck")]
    children[2] = worker(2, tip=None)
    assert next_steps(parent(), children) == [End("failed", "plan_used_up")]
    children[3] = worker(3, tip=None)
    assert next_steps(parent(), children) == [End("needs_approval", "approval")]


@pytest.mark.parametrize(
    "state", ["succeeded", "failed", "needs_approval", "cancelled", "interrupted"]
)
def test_an_ended_job_does_nothing_more(state):
    assert next_steps(parent(state=state), []) == []
    assert next_steps(parent(state=state), [planned([]), worker(1)]) == []


def test_only_the_present_plan_counts():
    old = [planned([]), worker(1), from_checker(checked("pass", ASK))]
    second = parent("tip1", plan_number=2)
    assert next_steps(second, old) == [Start("orchestrator", None)]
    new = child("orchestrator", result=plan([], []), plan_number=2)
    assert next_steps(second, [*old, new]) == [Start("worker", 1), Start("worker", 2)]


@pytest.mark.parametrize(
    "children",
    [
        [worker(1, tip=None)],  # nobody planned it
        [planned([]), worker(1, tip=None), worker(2, tip=None)],  # not in the plan
        [planned([]), worker(1, tip=None), from_tester(PASS)],  # a small job has none
        [planned([]), worker(1, tip=None), worker(1, tip=None)],  # two for one piece
        [planned([]), from_checker(checked("pass", APPROVE), confirmed=True)],  # of no work
        [planned([]), child("painter")],
        [planned([]), worker(1, "cancelled")],
        [planned([]), worker(1, "lost in space")],
        [planned([2], [1])],
        [planned([], [9]), worker(1, tip=None)],
        [planned([]), worker(1, tip=None), from_checker(checked("fail", fix()))],  # of what?
        [planned([]), worker(1, tip=None), from_checker({})],
        # An approval does not count while a problem is left that nobody can be asked to fix.
        [
            planned([2], [1]), worker(1, tip=None), worker(2, tip=None), from_tester(fail(1, 2)),
            from_reviewer(APPROVE),
        ],
    ],
)
def test_what_should_not_be_ends_the_job_once_nobody_works(children):
    assert next_steps(parent(), children) == [End("failed", "stuck")]
    last = copy.deepcopy(children[-1])
    last.job.state = "running"
    assert next_steps(parent(), [*children[:-1], last]) == []


def test_no_stored_state_raises():
    rng = random.Random(180)
    roles = ["orchestrator", "worker", "worker", "tester", "reviewer", "checker", None]
    states = [
        "queued", "running", "succeeded", "failed", "needs_approval", "cancelled", "interrupted",
        "unknown",
    ]
    results = [None, PASS, APPROVE, ASK, fail(None, 1), fix(2, 8), checked("fail", fix(1))]
    for _ in range(3000):
        children = [planned([], [1])]
        for _ in range(rng.randint(0, 6)):
            attempts = []
            for _ in range(rng.randint(0, 4)):
                reason = rng.choice([None, "crash", "fix", "clash", "plan"])
                attempts.append((rng.randint(0, 3), reason))
            made = child(
                rng.choice(roles),
                rng.choice([None, 1, 2, 5]),
                rng.choice(states),
                attempts=attempts,
                result=rng.choice(results),
                tip=rng.choice([None, BASE, "tip1", "tip2"]),
                clashes=rng.randint(0, 3),
                used_up=rng.random() < 0.2,
                confirmed=rng.random() < 0.5,
            )
            if made.job.role == "orchestrator":
                made.result = rng.choice([None, plan([]), plan([2], [1])])
            made.job.id = f"{len(children)}"
            children.append(made)
        steps = next_steps(parent("tip1"), children, BOTH)
        assert next_steps(parent("tip1"), children, BOTH) == steps
        working = []
        for one in children:
            if one.job.state in ("queued", "running"):
                working.append(one)
        assert steps or working


# At the limit


def test_at_the_limit_nobody_starts_and_what_is_finished_is_merged():
    begun = [planned([], [1]), worker(1), worker(2, "queued", attempts=[])]
    assert next_steps(parent(), begun, is_at_limit=True) == [Merge("worker1", "tip1")]
    assert next_steps(parent("tip1"), begun, is_at_limit=True) == [End("failed", "limit")]
    assert next_steps(parent("tip1"), begun[:2], is_at_limit=True) == [End("failed", "limit")]
    assert is_held(parent("tip1"), begun, is_at_limit=True) and not is_held(parent("tip1"), begun)
    # Who runs is stopped first, and that may take more than one look.
    begun[2].job.state = "running"
    assert next_steps(parent("tip1"), begun, is_at_limit=True) == []


@pytest.mark.parametrize("attempts", [[(0, None)], [(0, None), (0, "crash")]])
def test_an_agent_that_was_stopped_at_the_limit_ends_the_job_so_also_if_more_is_allowed_by_then(attempts):
    team = [planned([]), worker(1, "failed", ending="limit", attempts=attempts, tip="tip1")]
    for is_at_limit in (True, False):
        assert next_steps(parent(), team, BOTH, is_at_limit) == [End("failed", "limit")]


def test_a_job_with_nothing_left_to_do_ends_as_it_would():
    done = [planned([]), worker(1), child("checker", result=checked("pass", APPROVE), confirmed=True)]
    assert next_steps(parent("tip1"), done, is_at_limit=True) == [End("succeeded", "done")]
    done[2].result = checked("pass", ASK)
    assert next_steps(parent("tip1"), done, is_at_limit=True) == [End("needs_approval", "question")]
    done[2].result = checked("fail", fix(1))
    assert next_steps(parent("tip1"), done, is_at_limit=True) == [End("failed", "limit")]


# Whole jobs


class World:
    """A store and git in small: it carries out steps as the engine is to do."""

    def __init__(self, left=BOTH):
        self.parent = parent()
        self.children: list[Child] = []
        self.left = left
        self.tip = BASE  # of the parent's branch
        self.commits = 0
        self.pending: dict[str, tuple[int, str | None]] = {}  # round and reason of who is queued
        self.launched: list[tuple] = []  # child, round and reason of all that a step started
        self.saw: dict[str, str] = {}  # the combined state that tester and reviewer looked at
        self.steps = 0

    def ask(self) -> list:
        """Ask twice, check what holds at every point, and return the answer."""
        before = repr((self.parent, self.children))
        steps = next_steps(self.parent, self.children, self.left)
        assert next_steps(self.parent, self.children, self.left) == steps
        turned = list(reversed(self.children))
        assert next_steps(self.parent, turned, self.left) == steps
        assert repr((self.parent, self.children)) == before
        for step in steps:
            if type(step) in (Merge, End):
                assert len(steps) == 1
            if type(step) is End:
                for found in self.working():
                    # It goes on once the team does.
                    assert found.job.state == "queued" and step.ending in HOLDING
        assert len(steps) == len({repr(step) for step in steps})
        return steps

    def find(self, child_id: str) -> Child:
        for found in self.children:
            if found.job.id == child_id:
                return found
        raise AssertionError(f"There is no child {child_id}.")

    def working(self) -> list[Child]:
        result = []
        for found in self.children:
            if found.job.state in ("queued", "running"):
                result.append(found)
        return result

    def able(self) -> list[Child]:
        """Return those that something can happen to: nobody starts in a held team."""
        result = []
        for found in self.working():
            if found.job.state == "running" or not is_held(self.parent, self.children, self.left):
                result.append(found)
        return result

    def commit(self) -> str:
        self.commits += 1
        return f"commit{self.commits}"

    def apply(self, step, clashes: bool = False, cut_off: bool = False) -> None:
        """Carry out a step. cut_off ends Retep after an Again has moved the copy."""
        self.steps += 1
        if type(step) is Start:
            made = child(step.role, step.piece, "queued", attempts=[], base_commit=self.tip)
            made.tip = self.tip
            assert made.job.id not in [other.job.id for other in self.children]
            self.children.append(made)
            self.queue(made, step.round, None)
            self.launched.append((made.job.id, step.round, None))
            if step.role == "worker":
                self.check_before(step.piece)
        elif type(step) is Again:
            again = self.find(step.child_id)
            assert again not in self.working()
            if step.reason in ("fix", "clash"):
                again.tip = self.tip
                again.job.base_commit = self.tip
            if cut_off:
                return
            if step.reason == "plan":
                again.job.agent = "claude" if again.job.agent == "codex" else "codex"
            self.queue(again, step.round, step.reason)
            self.launched.append((again.job.id, step.round, step.reason))
            if again.job.role == "worker":
                self.check_before(again.job.piece)
        elif type(step) is Merge:
            merged = self.find(step.child_id)
            assert merged.tip == step.commit and step.commit not in self.parent.merged
            if clashes:
                merged.clashes += 1
            else:
                self.parent.merged.append(step.commit)
                self.tip = self.commit()
        else:
            self.end(step)

    def queue(self, queued: Child, round: int, reason: str | None) -> None:
        assert 0 <= round <= MOST_ROUNDS
        queued.job.state = "queued"
        self.pending[queued.job.id] = (round, reason)
        if queued.job.role in ("tester", "reviewer", "checker"):
            self.check_combined()
            self.saw[queued.job.id] = self.tip
            for other in self.children:
                other.clashes = 0  # All work is combined.
        if queued.job.role == "reviewer":
            tests = self.find("tester")
            assert self.saw["tester"] == self.tip
            assert (tests.result or {}).get("verdict") != "fail"

    def check_before(self, piece: int) -> None:
        """Check that all that a piece depends on is merged."""
        waiting = list(self.pieces()[piece - 1]["after"])
        while waiting:
            other = waiting.pop()
            waiting.extend(self.pieces()[other - 1]["after"])
            self.check_merged(self.find(f"worker{other}"))

    def pieces(self) -> list[dict]:
        found = self.find("orchestrator").result
        return plan([])["pieces"] if found is None else found["pieces"]

    def check_merged(self, other: Child) -> None:
        assert other.job.state == "succeeded"
        assert other.tip in self.parent.merged or other.tip == other.job.base_commit

    def check_combined(self) -> None:
        for piece in range(1, len(self.pieces()) + 1):
            self.check_merged(self.find(f"worker{piece}"))

    def launch(self, queued: Child) -> None:
        round, reason = self.pending.pop(queued.job.id)
        number = len(queued.attempts) + 1
        made = make_attempt(queued.job.id, number, round, reason, queued.job.agent)
        queued.attempts.append(made)
        queued.job.state = "running"

    def finish(self, running: Child, state: str, result=None, outcome=None, **changes) -> None:
        running.job.state = state
        running.result = result
        running.job.report = None
        if outcome is not None:
            running.job.report = Report(outcome, "What happened.", None, None)
        running.used_up = changes.get("used_up", False)
        running.confirmed = changes.get("confirmed", False)
        if changes.get("works", False):
            running.tip = self.commit()

    def end(self, step: End) -> None:
        self.parent.state = step.state
        states = {found.job.state for found in self.children}
        if step.ending in ("done", "not_tested"):
            assert step.state == "succeeded"
            self.check_combined()
            last = self.find("checker" if len(self.pieces()) == 1 else "reviewer")
            tests = last if last.job.role == "checker" else self.find("tester")
            assert last.job.state == "succeeded" and last.result["verdict"] == "approve"
            assert self.saw[last.job.id] == self.saw[tests.job.id] == self.tip
            verdict = None
            if tests.job.state == "succeeded" and tests.result is not None:
                verdict = tests.result.get("tests", tests.result["verdict"])
            assert (step.ending == "done") == (verdict == "pass" and tests.confirmed)
        elif step.ending == "question":
            assert step.state == "needs_approval"
        elif step.ending == "approval":
            assert step.state == "needs_approval" and "needs_approval" in states
        elif step.ending == "interrupted":
            assert step.state == "interrupted" and "interrupted" in states
        else:
            assert step.state == "failed"
            assert step.ending in ("stuck", "not_reviewed", "plan_used_up")

    def resume(self) -> bool:
        """Do what the person's resume, answer or approval does. Say whether a child goes on."""
        resumed = False
        for found in self.children:
            waits = found.job.state in ("interrupted", "needs_approval")
            asks = found.job.state == "succeeded" and (found.result or {}).get("verdict") == "ask"
            if waits or asks:
                self.queue(found, found.attempts[-1].round, None)
                resumed = True
        if resumed:
            self.parent.state = "running"
        return resumed


def test_the_same_answer_twice():
    """Three pieces, two fixes and a clash, from the first step to the last."""
    world = World()
    looks = {
        "orchestrator": [plan([], [], [1])],
        "tester": [fail(2), PASS, PASS],
        "reviewer": [fix(3), APPROVE],
    }
    clashed = False
    while world.parent.state == "running":
        steps = world.ask()
        for step in steps:
            clashes = type(step) is Merge and step.child_id == "worker2" and not clashed
            clashed = clashed or clashes
            world.apply(step, clashes)
        assert world.steps <= 40
        if steps:
            continue
        busy = world.working()[0]
        if busy.job.state == "queued":
            world.launch(busy)
        elif busy.job.role == "worker":
            world.finish(busy, "succeeded", outcome="done", works=True)
        else:
            result = looks[busy.job.role].pop(0)
            world.finish(busy, "succeeded", result, "done", confirmed=True)
    assert world.parent.state == "succeeded"
    assert world.launched == [
        ("orchestrator", 0, None),
        ("worker1", 0, None),
        ("worker2", 0, None),
        ("worker3", 0, None),
        ("worker2", 0, "clash"),
        ("tester", 0, None),
        ("worker2", 1, "fix"),
        ("tester", 1, "fix"),
        ("reviewer", 1, None),
        ("worker3", 2, "fix"),
        ("tester", 2, "fix"),
        ("reviewer", 2, "fix"),
    ]


def random_plan(rng: random.Random) -> dict:
    after = []
    for number in range(1, rng.randint(1, 4) + 1):
        others = []
        for other in range(1, number):
            if rng.random() < 0.3:
                others.append(other)
        after.append(others)
    return plan(*after)


def random_end(rng: random.Random, world: World, running: Child, trouble: float) -> None:
    """End an agent in one of the ways it can."""
    role = running.job.role
    if rng.random() < trouble:
        kinds = ["crash", "crash", "unusable", "blocked", "approval", "plan", "interrupted"]
        kind = rng.choice(kinds)
        works = role == "worker" and rng.random() < 0.5
        if kind == "unusable" and role != "worker":
            world.finish(running, "succeeded", None, "done")
        elif kind == "blocked":
            world.finish(running, "failed", None, "blocked", works=works)
        elif kind == "approval":
            world.finish(running, "needs_approval", None, "needs_approval", works=works)
        elif kind == "plan":
            world.finish(running, "failed", used_up=True, works=works)
        elif kind == "interrupted":
            world.finish(running, "interrupted", works=works)
        else:
            world.finish(running, "failed", works=works)
        return
    if role == "orchestrator":
        world.finish(running, "succeeded", random_plan(rng), "done")
        return
    if role == "worker":
        world.finish(running, "succeeded", {}, "done", works=rng.random() < 0.8)
        return
    pieces = []
    for _ in range(rng.randint(1, 3)):
        pieces.append(rng.choice([None, 1, 2, 3, 4, 9]))
    tests = rng.choice([PASS, PASS, fail(*pieces), UNTESTED])
    review = rng.choice([APPROVE, APPROVE, fix(*pieces), ASK])
    if role == "tester":
        result = tests
    elif role == "reviewer":
        result = review
    elif tests["verdict"] == "fail":
        result = checked("fail", fix(*pieces))
    else:
        result = checked(tests["verdict"], review)
    world.finish(running, "succeeded", result, "done", confirmed=rng.random() < 0.7)


def walk(seed: int) -> list[str]:
    """Take one team through random events, and return how it ended, each time that it did."""
    rng = random.Random(seed)
    world = World(rng.choice([BOTH, ("claude",), ()]))
    trouble = rng.choice([0.0, 0.1, 0.3])
    endings = []
    resumes = rng.randint(0, 3)
    while True:
        steps = world.ask()
        # Retep may end after any step, and then only what is stored is left.
        done = rng.randint(1, len(steps)) if steps else 0
        for step in steps[:done]:
            clashes = type(step) is Merge and rng.random() < 0.15
            world.apply(step, clashes, cut_off=rng.random() < 0.1)
            if type(step) is End:
                endings.append(step.ending)
        assert world.steps <= 200, f"seed {seed} has no end"
        if world.parent.state != "running":
            assert world.ask() == []
            if resumes == 0 or not world.resume():
                break
            resumes -= 1
            continue
        # An agent may change its state between two steps, or not.
        if steps and (rng.random() < 0.5 or not world.able()):
            continue
        assert world.able(), f"seed {seed} waits for nobody"
        busy = rng.choice(world.able())
        if busy.job.state == "queued":
            world.launch(busy)
        else:
            random_end(rng, world, busy, trouble)
    assert len(world.launched) == len(set(world.launched)), f"seed {seed} starts one twice"
    return endings


def test_random_teams_keep_every_rule_and_end():
    seen = set()
    for seed in range(2500):
        seen.update(walk(seed))
    assert seen == {
        "done", "not_tested", "stuck", "not_reviewed", "question", "approval", "plan_used_up",
        "interrupted",
    }
