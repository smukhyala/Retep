"""What the person reads when a team has ended. No agent runs here."""

import pytest
from conftest import make_job
from job_world import checked, plan, problem, reviewed, tried
from test_team_decide import child

from retep import eli5
from retep.models import SETUP_ADVICE, SETUP_FAILED, SETUP_FAILED_END, Report
from retep.team import decide, recap
from retep.team.evidence import names_a_test, runs_code

PARENT = make_job("5c1e07", state="running", is_team=True, merged=["tip1"], prompt="Fix the export")
SECRET = "sk-" + "a1b2c3d4" * 4


def said(name: str, outcome: str = "done", **fields) -> Report:
    values = {"did": f"Did {name}", "eli5": f"Simply {name}", "decisions": [{"what": name, "why": "Because."}]}
    return Report(outcome, f"Exactly {name}", fields.pop("asks", None), fields.pop("reason", None), **values, **fields)


def member(role, piece=None, state="succeeded", script=None, ran=(), confirmed=False, is_unseen=False, **changes):
    changes.setdefault("report", said(role if piece is None else f"{role} {piece}"))
    result = None if script is None else script["result"]
    found = child(role, piece, state, result=result, confirmed=confirmed, base_commit="base", **changes)
    for command, ended in ran:
        kinds = {"is_test": names_a_test(command), "runs_code": runs_code(command)}
        found.ran.append({"command": command, "ended": ended, **kinds})
    found.is_unseen = is_unseen
    return found


def workers(second="succeeded", **changes):
    """Return the plan and two workers, of whom the first one's work is combined."""
    orchestrator = member("orchestrator", script=plan([], [], titles=("the export", "the colors")))
    return [orchestrator, member("worker", 1, tip="tip1"), member("worker", 2, second, **changes)]


def judged(tester, reviewer=None):
    team = [*workers(), tester]
    if reviewer is not None:
        team.append(reviewer)
    return team


PASSED = {"script": tried("pass"), "ran": [("make test", "well")], "confirmed": True}
APPROVED = member("reviewer", script=reviewed("approve", recap="Exports work again."))


def test_a_job_that_went_well_has_the_recap_of_its_reviewer():
    report = recap.of(PARENT, judged(member("tester", **PASSED), APPROVED), "done")
    assert (report.outcome, report.eli5) == ("done", "Exports work again.")
    assert report.summary == (
        "Worker 1: Exactly worker 1.\n\nWorker 2: Exactly worker 2.\n\nThe reviewer: Exactly reviewer.\n\n"
        "Test commands: make test (ended well)."
    )
    assert report.result == {"ending": "done", "commands": [{"command": "make test", "ended": "well"}]}
    assert (report.did, report.requested_profile, report.reason) == ("", None, None)
    assert report.decisions == [{"what": "worker 1", "why": "Because."}, {"what": "worker 2", "why": "Because."}]


def test_one_worker_says_what_was_done():
    team = [member("orchestrator", script=plan([])), member("worker", 1, tip="tip1")]
    team.append(member("checker", script=checked("pass", "approve"), confirmed=True))
    report = recap.of(PARENT, team, "done")
    assert report.did == "Did worker 1"
    assert report.summary.startswith("The worker: Exactly worker 1.")


@pytest.mark.parametrize(
    "tester, reason",
    [
        (member("tester", script=tried("could_not_test", why="No tests cover it")), "No tests cover it."),
        (member("tester", script=tried("could_not_test")), "nobody said why."),
        (member("tester", state="failed"), "the tester was asked, but it ended twice without a usable report."),
    ],
)
def test_what_nobody_could_test_opens_with_that(tester, reason):
    report = recap.of(PARENT, judged(tester, APPROVED), "not_tested")
    assert report.outcome == "done"
    for text in (report.eli5, report.summary):
        assert text.startswith(f"Nobody could test this: {reason}")
    assert "Exports work again." in report.eli5


DISCOVER = "python3 -m unittest discover -s tests -t ."
UNITTEST = "python3 -m unittest -v tests.test_{}"
TYPO = '! grep -i "teh" README.md'


@pytest.mark.parametrize(
    "ran, opening",
    [
        (
            [("make test", "badly"), (DISCOVER, "well"), (UNITTEST.format("a"), "well"), (UNITTEST.format("b"), "well")],
            f"Not everything was tested: `make test` did not end well.\n\nThese ended well: `{DISCOVER}` and 2 more.",
        ),
        (
            [("make test", "unseen"), ("pytest", "well")],
            "Not everything was tested: Retep did not see how `make test` ended.\n\nThis ended well: `pytest`.",
        ),
        (
            [("make test", "badly"), ("pytest", "unseen"), ("tox", "badly")],
            "Nobody could test this: `make test` and 1 more did not end well, and Retep did not see how another one ended.",
        ),
        (
            [("ruff check", "well")],
            "Nobody could test this: no command was named that runs the project's code to test it.\n\n"
            "This ended well: `ruff check`.",
        ),
        (
            [("ruff check", "well"), ("pytest", "unseen")],
            "Nobody could test this: Retep did not see how `pytest` ended.\n\nThis ended well: `ruff check`.",
        ),
        (
            [("grep -qx a README.md", "unseen"), (TYPO, "unseen")],
            "Nobody could test this: no command was named that runs the project's code to test it.",
        ),
        # What tests nothing is named only if it is what took the pass away.
        (
            [("pytest", "well"), ("cat a.txt", "unseen"), (TYPO, "badly")],
            f"Not everything was tested: `{TYPO}` did not end well.\n\nThis ended well: `pytest`.",
        ),
        ([], "Nobody could test this: no command was named that runs the project's code to test it."),
    ],
)
def test_a_pass_that_retep_did_not_see_says_what_is_missing_and_what_was_seen(ran, opening):
    tester = member("tester", script=tried("could_not_test", why="For the reviewer."), ran=ran, is_unseen=True)
    report = recap.of(PARENT, judged(tester, APPROVED), "not_tested")
    assert report.eli5 == f"{opening}\n\nExports work again."
    assert "For the reviewer" not in report.summary
    listed = report.summary.rpartition("Test commands: ")[2]
    for command, _ in ran:
        # The exact text has all that test something, each with how it ended.
        assert (f"{command} (" in listed) == names_a_test(command)
    assert len(report.result["commands"]) == len([command for command, _ in ran if names_a_test(command)])


def test_a_tester_that_could_not_test_all_still_has_what_ended_well():
    tester = member("tester", script=tried("could_not_test", why="It needs a phone"), ran=[("make test", "well")])
    text = recap.of(PARENT, judged(tester, APPROVED), "not_tested").eli5
    assert text.startswith("Not everything was tested: It needs a phone.\n\nThis ended well: `make test`.\n\n")


def test_a_check_alone_never_makes_work_tested():
    ran = [("ruff check", "well"), ("pytest", "unseen")]
    text = recap.of(PARENT, judged(member("tester", script=tried("could_not_test"), ran=ran)), "limit").eli5
    assert "It is not tested. Test commands: pytest (Retep did not see how it ended), ruff check (ended well)." in text


def test_simple_words_name_few_commands_and_cut_long_ones():
    ran = [("pytest a", "well"), ("pytest b", "well"), ("pytest c", "badly"), ("pytest " + "d" * 200, "unseen")]
    report = recap.of(PARENT, judged(member("tester", script=tried("could_not_test"), ran=ran)), "limit")
    assert "Not everything is tested. Test commands: pytest c (failed), pytest ddd" in report.eli5
    assert "d… (Retep did not see how it ended) and 2 more." in report.eli5 and "d" * 100 not in report.eli5
    assert "d" * 200 in report.summary and "pytest a (ended well), pytest b (ended well)." in report.summary


def test_the_limit_says_what_is_finished():
    team = workers("cancelled", report=None, tip="tip2", branch="retep/worker2")
    report = recap.of(PARENT, team, "limit")
    assert report.outcome == "blocked"
    assert report.eli5.startswith(
        "This stopped at your limit.\n\nFinished: the export.\nNot finished: the colors.\n\n"
    )
    assert "It is not tested." in report.eli5
    assert recap.of(PARENT, [], "limit").eli5.startswith("This stopped at your limit.\n\nNot finished: all of it.")


def test_another_agent_than_the_usual_one_is_named_once():
    team = judged(member("tester", **PASSED), APPROVED)
    for member_of_team in team[1:4]:
        member_of_team.job.switched = "Retep cannot start Codex, so Claude took its place."
    text = recap.of(PARENT, team, "done").eli5
    assert text == "Retep cannot start Codex, so Claude took its place.\n\nExports work again."


def test_work_of_earlier_plans_is_named_last():
    named = "Work of an earlier plan was not combined."
    report = recap.of(PARENT, judged(member("tester", **PASSED), APPROVED), "done", [f"{named} It is on the branch retep/a."])
    assert report.eli5.endswith(named) and report.summary.endswith(named)


def test_stuck_says_what_and_what_was_tried_and_what_to_do():
    team = judged(member("tester", script=tried("fail", problem(1)), ran=[("make test", "badly")]))
    team[1] = member("worker", 1, tip="tip1", attempts=[(0, None), (1, "fix"), (2, "fix")])
    team[3] = member("tester", script=tried("fail", problem(1)), ran=[("make test", "badly")], attempts=[(2, "fix")])
    report = recap.of(PARENT, team, "stuck")
    assert report.eli5 == (
        "This is stuck: Simply: It adds wrongly.\n\n"
        "Its agents tried to fix problems in 2 rounds.\nWorker 1 tried this last: Simply worker 1.\n\n"
        "Worker 2: Simply worker 2.\n\n"
        "The tests found problems. Test commands: make test (failed)."
    )
    assert "Simpl" not in report.summary and report.summary.count("Exactly worker 1.") == 1


def test_several_things_that_keep_a_team_stuck_have_a_line_each():
    team = judged(member("tester", script=tried("fail", problem(1), problem(2, "It is slow"))))
    assert recap.of(PARENT, team, "stuck").summary.startswith("This is stuck: It adds wrongly.\nAlso: It is slow.\n\n")


@pytest.mark.parametrize(
    "commands, words",
    [
        (["make test"], "The command ran, but the tester still found problems.\nTest commands: make test."),
        (["make test", "make lint"], "The commands ran, but the tester still found problems.\nTest commands: make test, make lint."),
    ],
)
def test_problems_that_no_command_showed_are_not_laid_to_the_tests(commands, words):
    ran = [(command, "well") for command in commands]
    report = recap.of(PARENT, judged(member("tester", script=tried("fail", problem(1)), ran=ran)), "stuck")
    for text in (report.eli5, report.summary):
        assert text.endswith(words) and "The tests found problems" not in text


def test_stuck_names_the_work_that_is_not_part_of_it():
    blocked = workers("failed", tip="tip2", branch="retep/worker2", worktree="/w/2", error="It needs a secret")
    clashed = workers(tip="tip2", branch="retep/worker2", worktree="/w/2", clashes=2)
    where = "The work of worker 2 is not in the result."
    for team, reason in [
        (blocked, "Worker 2 could not finish: It needs a secret."),
        (clashed, "Worker 2 changed the same places as others"),
    ]:
        report = recap.of(PARENT, team, "stuck")
        for text in (report.eli5, report.summary):
            assert text.startswith(f"This is stuck: {reason}") and text.endswith(where)


def test_stuck_without_a_reason_still_says_so():
    assert recap.of(PARENT, [], "stuck").eli5.startswith("This is stuck: what is stored about the team")


def test_without_a_review_the_last_reports_are_told():
    report = recap.of(PARENT, judged(member("tester", **PASSED), member("reviewer", state="failed")), "not_reviewed")
    assert report.eli5.startswith("Nobody reviewed this: the reviewer was asked, but")
    assert "Worker 1: Simply worker 1.\n\nWorker 2: Simply worker 2.\n\nThe tests pass." in report.eli5
    assert "retep " not in report.eli5, "what works later is for the screens to say"
    assert "Worker 1: Exactly worker 1." in report.summary


def test_an_older_review_and_older_tests_do_not_speak_for_newer_work():
    team = judged(member("tester", **PASSED), member("reviewer", script=reviewed("fix", problem(1), recap="Old news.")))
    team[1] = member("worker", 1, "failed", tip="tip1", attempts=[(0, None), (1, "fix")], error="Gone")
    report = recap.of(PARENT, team, "stuck")
    assert "Old news" not in report.eli5 and "It is not tested." in report.eli5


def test_who_asks_and_for_what_comes_first():
    asking = workers("needs_approval", report=said("it", "needs_approval", asks="edit+network", reason="To install"))
    report = recap.of(PARENT, asking, "approval")
    assert (report.outcome, report.requested_profile, report.reason) == ("needs_approval", "edit+network", "To install")
    assert report.eli5.startswith("Worker 2 asks for the profile edit+network: To install.")
    asking[2].job.report.requested_profile = None
    assert "asks for something only you can do" in recap.of(PARENT, asking, "approval").eli5
    question = member("reviewer", script=reviewed("ask", question="Red or blue?"))
    report = recap.of(PARENT, judged(member("tester", **PASSED), question), "question")
    assert (report.outcome, report.reason) == ("needs_approval", "Red or blue?")
    assert report.eli5.startswith("This needs your answer: Red or blue?")


@pytest.mark.parametrize("ending", ["plan_used_up", "interrupted"])
def test_one_that_can_go_on_says_why_it_stopped(ending):
    state = "failed" if ending == "plan_used_up" else "interrupted"
    team = workers(state, report=None, used_up=state == "failed", error="The Codex plan is used up.")
    assert recap.why(team, ending) == "The Codex plan is used up."
    assert recap.of(PARENT, team, ending).eli5.startswith("This is not finished. The Codex plan is used up.\n\n")


OPENINGS = {
    "limit": "This stopped at your limit",
    "not_tested": "Not everything was tested",
    "stuck": "This is stuck",
    "not_reviewed": "Nobody reviewed this",
    "done": "Exports work again.",
}


@pytest.mark.parametrize("ending, opening", OPENINGS.items())
def test_a_failed_setup_comes_before_all_else(ending, opening):
    team = judged(member("tester", **PASSED), APPROVED)
    for member_of_team in team[1:4]:  # It failed in each copy, for the same reason.
        advice = SETUP_ADVICE.format("app")
        member_of_team.job.note = f"A note. {SETUP_FAILED}no network{SETUP_FAILED_END}{advice}"
    text = recap.of(PARENT, team, ending).eli5
    assert text.startswith(f"Setup failed: no network. The agents went on without it.\n\n{opening}")
    assert text.count("Setup failed") == 1


@pytest.mark.parametrize("ending", [ending for ending, _ in decide.ENDINGS])
def test_every_ending_has_both_texts_and_nothing_secret(ending):
    script = reviewed("ask", question=f"Use {SECRET}?", recap=f"It uses {SECRET}.")
    tester = tried("fail", problem(1, f"It shows {SECRET}"), why=f"No {SECRET}")
    team = judged(member("tester", script=tester, ran=[(f"make test {SECRET}", "unseen")]), member("reviewer", script=script))
    team.append(member("worker", 3, "needs_approval", report=said(SECRET, "needs_approval", reason=SECRET)))
    team[2].job.error = f"It said {SECRET}"
    report = recap.of(PARENT, team, ending)
    simple, exact = eli5.told({"eli5": report.eli5, "summary": report.summary}, True), report.summary
    assert SECRET not in simple + exact
    assert simple and exact and "Simpl" not in exact
    if ending != "done":
        assert "(Retep did not see how it ended)" in exact
    assert recap.why(team, ending)


@pytest.mark.parametrize("ending, role", [("not_tested", "tester"), ("not_reviewed", "reviewer")])
def test_the_reason_why_nobody_looked_is_its_own_error(ending, role):
    failed = member(role, state="failed", report=None, error="The Codex CLI is not installed.")
    team = judged(failed, APPROVED) if role == "tester" else judged(member("tester", **PASSED), failed)
    report = recap.of(PARENT, team, ending)
    for text in (report.eli5, report.summary):
        assert f"the {role} was asked, but it ended so: The Codex CLI is not installed.\n\n" in text
        assert "without a usable report" not in text


MISSING = {"base": "old", "commit": "tip2", "is_older": False}


def test_work_that_may_have_been_done_again_is_said_to_be_that():
    team = judged(member("tester", **PASSED), APPROVED)
    older = {"base": "old", "commit": "first", "is_older": True}
    team[2] = member("worker", 2, tip="base", taken_out=[older, MISSING])
    report = recap.of(PARENT, team, "done")
    for text in (report.eli5, report.summary):
        assert text.startswith("The work of worker 2 is not in the result, or not its last changes: ")
        assert text.count("Earlier changes of worker 2 clashed with those of others") == 1
        assert text.count("Retep cannot tell whether") == 1
    assert report.summary.count("git diff old first.") == 1 and report.summary.count("git diff old tip2.") == 1
    # Whoever wants simple words is told by the screen where the commands are.
    assert "git diff" not in report.eli5 and "Details:" not in report.eli5


def test_work_of_earlier_plans_is_told_without_commands_in_simple_words():
    named = "Work of an earlier plan was not combined."
    left = f"{named} It is on the branch retep/a, in /w/1. To see it: git diff a b."
    report = recap.of(PARENT, judged(member("tester", **PASSED), APPROVED), "done", [left])
    assert report.eli5 == f"Exports work again.\n\n{named}"
    assert report.summary.endswith(f"{named} To see it: git diff a b.")


@pytest.mark.parametrize("ending", ["done", "not_tested", "stuck"])
def test_a_piece_whose_work_was_taken_out_is_named(ending):
    team = judged(member("tester", **PASSED), APPROVED)
    team[2] = member("worker", 2, tip="base", taken_out=[MISSING])
    report = recap.of(PARENT, team, ending)
    told = "The work of worker 2 is not in the result, or not its last changes: they clashed with those of others"
    exact = f"{told} and were taken out, and it did not make them again. To see them: git diff old tip2."
    assert exact in report.summary and f"{told}." in report.eli5
    for text in (report.eli5, report.summary):
        assert text.count(told) == 1
        assert text.startswith(told) is (ending == "done")


def test_what_clashed_last_is_named_once():
    team = [member("orchestrator", script=plan([], [])), member("worker", 1, tip="tip1")]
    team.append(member("worker", 2, tip="tip2", branch="retep/two", taken_out=[MISSING]))
    report = recap.of(PARENT, team, "stuck")
    assert "The work of worker 2 is not in the result." in report.eli5
    assert "or not its last changes" not in report.eli5 and report.eli5.count("is not in the result") == 1
