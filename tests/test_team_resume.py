"""What the person can say to a team that has ended. The copies are real, and only the agent is fake."""

import pytest
from conftest import git
from job_world import TeamWorld, checked, kill_supervisor, plan, problem, reviewed

from retep import runner
from retep.jobinput import JobError

ASK = checked("pass", "ask", question="Red or blue?")


@pytest.fixture
def team(tmp_path, store, jobs, fake_agent):
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


def finish(team, task="Fix it", **fields):
    return team.wait(team.team(task, **fields).id, seconds=60)


def go_on(team, parent, message=None, **how):
    """Resume a team and wait until it has ended again."""
    now = team.runner.resume(parent.id, message, **how)
    assert (now.ending, now.error, now.finished_at) == (None, None, None)
    assert now.plan is None or now.plan_number == parent.plan_number
    return team.wait(parent.id, seconds=60)


def two(team, first, second):
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", *first)
    team.agent.script("worker 2", *second)


def held(team):
    """Leave a team stuck, with worker 1 blocked over saved work and worker 2 still in the queue."""
    team.config.max_jobs = 1
    blocked = {"files": {"one.txt": "half\n"}, "report": {"outcome": "blocked", "reason": "It needs a secret."}}
    two(team, [blocked], [{"files": {"two.txt": "two\n"}}])
    parent = finish(team)
    assert parent.ending == "stuck" and team.child(parent.id, "worker", 2).state == "queued"
    return parent


# Answers and approvals


def test_an_answer_goes_to_who_asked(team):
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("reviewer", reviewed("fix", problem(1)), reviewed("ask", question="Red or blue?"), reviewed("approve"))
    parent = finish(team)
    assert (parent.state, parent.ending) == ("needs_approval", "question")
    before = team.launched()
    parent = go_on(team, parent, "Blue")
    assert (parent.state, parent.ending) == ("succeeded", "done")
    # One launch, in the same round and session.
    assert team.launched() == [*before, ("reviewer", None, 1, None)]
    launches = team.agent.launches()
    assert "You asked: Red or blue?\n\nThe person answers: Blue" in launches[-1]["prompt"]
    assert launches[-1]["session"] == launches[-2]["session"]
    assert (parent.plan_number, parent.next_message) == (1, None)


def test_a_question_has_to_be_answered(team):
    team.agent.script("checker", ASK)
    parent = finish(team)
    with pytest.raises(JobError, match=f'Answer it: retep resume {parent.id} "<answer>"'):
        team.runner.resume(parent.id, None)
    with pytest.raises(JobError, match="has a question"):
        team.runner.approve(parent.id)
    with pytest.raises(JobError, match="leave out --agent"):
        team.runner.resume(parent.id, "Blue", "fake")
    assert team.jobs.job(parent.id) == parent


def test_an_answer_can_lead_to_a_fix_in_the_next_round(team):
    team.agent.script("worker", {"files": {"a.txt": "red\n"}}, {"files": {"a.txt": "blue\n"}})
    team.agent.script("checker", ASK, checked("fail", "fix", problem(1, "It is red")), checked("pass", "approve"))
    parent = go_on(team, finish(team), "Blue")
    assert (parent.ending, team.file(parent, "a.txt")) == ("done", "blue")
    assert team.launched()[3:] == [("checker", None, 0, None), ("worker", 1, 1, "fix"), ("checker", None, 1, "fix")]


def test_who_is_answered_does_not_look_at_its_own_changes(team):
    team.agent.script("checker", {**ASK, "files": {"scratch.txt": "x\n"}}, {"shell": "test ! -e scratch.txt"})
    assert go_on(team, finish(team), "Blue").ending == "done"


@pytest.mark.parametrize("ended", ["crash", "used-up"])
def test_an_answer_is_told_again_if_its_attempt_came_to_nothing(team, ended):
    team.add_other("checker")
    team.agent.script("checker", ASK, {"word": ended})
    assert go_on(team, finish(team), "Blue").ending == "done"
    assert "The person answers: Blue" in team.agent.launches()[-1]["prompt"]


def test_approve_grants_the_child_that_asked(team):
    two(team, [{"word": "network"}, {"word": "network", "files": {"one.txt": "one\n"}}], [{"files": {"two.txt": "two\n"}}])
    parent = finish(team)
    assert (parent.state, parent.ending) == ("needs_approval", "approval")
    before = len(team.agent.launches())
    team.runner.approve(parent.id)
    parent = team.wait(parent.id, seconds=60)
    assert (parent.ending, parent.changed_files) == ("done", ["one.txt", "two.txt"])
    launches = team.agent.launches()[before:]
    assert team.launched()[before:][0] == ("worker", 1, 0, None)
    assert launches[0]["profile"] == "edit+network"
    for launch in launches[1:]:
        assert launch["profile"] in ("edit", "read")  # It was for one attempt.


def test_something_only_the_person_can_do_is_done(team):
    team.agent.script("worker", {"word": "person"}, {"word": "edit"})
    parent = finish(team)
    with pytest.raises(JobError, match="only you can do"):
        team.runner.approve(parent.id)
    assert go_on(team, parent).ending == "done"
    assert "You asked: Only you can publish it.\n\nThe person answers: Go on." in team.agent.launches()[2]["prompt"]


def test_refuse_ends_the_job(team):
    two(team, [{"word": "network"}], [{"files": {"two.txt": "two\n"}}])
    parent = finish(team)
    count = len(team.agent.launches())
    refused = team.runner.refuse(parent.id)
    assert (refused.state, refused.ending) == ("failed", None)
    assert refused.note.endswith("Approval refused.")
    assert team.child(parent.id, "worker", 1).state == "failed"
    assert team.file(refused, "two.txt") == "two"
    team.restart()
    team.runner._look()
    assert (team.jobs.job(parent.id).state, len(team.agent.launches())) == ("failed", count)
    with pytest.raises(JobError, match="nothing left to go on with"):
        team.runner.resume(parent.id, None)
    assert "Approval refused." not in (go_on(team, refused, "Do it without").note or "")


@pytest.mark.parametrize("ended", [False, True])
def test_an_agent_alone_cannot_be_acted_on(team, ended):
    if ended:
        # It asks, while its team is at work.
        two(team, [{"word": "network"}], [{"word": "hang"}])
        parent = team.team()
        child = team.wait_for_child(parent.id, "worker", 1, "needs_approval")
    else:
        parent = team.team("fake:hang")
        child = team.wait_for_child(parent.id, "orchestrator", None, "running")
    actions = {
        "resume": lambda: team.runner.resume(child.id, "Go on"),
        "approve": lambda: team.runner.approve(child.id),
        "refuse": lambda: team.runner.refuse(child.id),
        "stop": lambda: team.runner.stop(child.id),
    }
    for name, act in actions.items():
        with pytest.raises(JobError, match=f"is part of job {parent.id}.*retep {name} {parent.id}"):
            act()
    assert team.jobs.job(child.id).state == child.state
    team.runner.stop(parent.id)


def test_an_approval_at_the_limit_is_refused(team):
    two(team, [{"word": "network"}], [{"files": {"two.txt": "two\n"}}])
    parent = finish(team, token_limit=100)
    assert parent.ending == "approval"
    team.jobs.update_attempt(team.child(parent.id, "worker", 1).id, 1, new_tokens=100)
    with pytest.raises(JobError) as refused:
        team.runner.approve(parent.id)
    said = str(refused.value)
    assert "has used all the tokens it may, so no agent would start" in said
    assert f"retep approve {parent.id}, type refuse" in said and f'retep resume {parent.id} "<message>"' in said
    assert team.jobs.job(parent.id) == parent
    # What it says works.
    team.runner.refuse(parent.id)
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    assert go_on(team, parent, "Do it without the network").ending == "done"


# A new plan


def test_an_answer_that_was_cut_off_by_the_limit_is_in_the_next_plan(team, monkeypatch):
    monkeypatch.setattr(runner, "TOKEN_SECONDS", 0.0)
    team.agent.script("checker", ASK, {"word": "hang"})
    parent = go_on(team, finish(team, token_limit=50), "Blue")
    assert (parent.ending, len(team.agent.launches())) == ("limit", 4)
    team.agent.script("checker", checked("pass", "approve"))
    assert go_on(team, parent, "Go on").ending == "done"
    assert "The person answers: Blue\n\nGo on" in team.agent.launches()[4]["prompt"]


def test_resume_with_a_message_plans_again(team):
    parent = held(team)
    first, second = team.child(parent.id, "worker", 1), team.child(parent.id, "worker", 2)
    team.agent.script("orchestrator", plan([]))
    team.agent.script("worker 1", {"files": {"new.txt": "new\n"}}, {"files": {"new.txt": "newer\n"}})
    team.agent.script("checker", checked("fail", "fix", problem(1)), checked("pass", "approve"))
    team.config.job_tokens = 80  # Enough for one plan, but not for both.
    count = len(team.agent.launches())
    done = go_on(team, parent, "Do it without the secret")
    assert (done.state, done.ending, done.error, done.plan_number) == ("succeeded", "done", None, 2)
    # Fresh rounds, and nobody of the earlier plan starts.
    assert team.launched()[count:] == [
        ("orchestrator", None, 0, None),
        ("worker", 1, 0, None),
        ("checker", None, 0, None),
        ("worker", 1, 1, "fix"),
        ("checker", None, 1, "fix"),
    ]
    assert done.changed_files == ["new.txt"]
    assert team.jobs.counted_tokens(parent.id) == 75
    assert team.jobs.new_tokens([parent.id]) == {parent.id: 75 + 15 * count}
    assert (team.jobs.job(first.id).state, team.jobs.job(second.id).state) == ("failed", "cancelled")
    # What the blocked one had done is named to who plans and to the person.
    tip = git(team.repo, "rev-parse", first.branch)
    named = f"It is on the branch {first.branch}, in {first.worktree}. To see it: git diff {first.base_commit} {tip}."
    told = team.agent.launches()[count]["prompt"]
    assert named in told
    # Where it is can change, so the report has only what does not.
    named = "Work of an earlier plan was not combined."
    assert f"{named} To see it: git diff {first.base_commit} {tip}." in done.report.summary
    assert named in done.report.eli5 and tip not in done.report.eli5
    assert first.branch not in done.report.summary
    assert "This is stuck" in told and f"git diff {parent.base_commit}\n" in told
    for launch in team.agent.launches()[count:]:
        assert "After that, the person said:\n\nDo it without the secret" in launch["prompt"]


def test_a_new_plan_begins_with_the_combined_work(team):
    parent = finish(team)
    assert parent.changed_files == ["fake.txt"]
    team.agent.script("worker", {"shell": 'test "$(cat fake.txt)" = "fake work" && echo more > more.txt'})
    again = go_on(team, parent, "And more")
    assert (again.ending, again.changed_files) == ("done", ["fake.txt", "more.txt"])
    assert len(again.merged) == 2 and again.merged[0] == parent.merged[0]
    assert again.report.eli5 == "It is better now."
    third = go_on(team, again, "And again")
    assert (third.ending, third.plan_number, third.next_message) == ("done", 3, "And more\n\nAnd again")


def test_after_the_limit_a_message_gives_a_fresh_one(team, monkeypatch):
    real = team.agent.tokens
    monkeypatch.setattr(team.agent, "tokens", lambda output, session, ended: real(output, session, ended) if ended else None)
    parent = finish(team, token_limit=30)
    assert (parent.ending, len(team.agent.launches())) == ("limit", 2)
    with pytest.raises(JobError, match="Say what to do next"):
        team.runner.resume(parent.id, None)
    parent = go_on(team, parent, "Go on")
    assert (parent.ending, len(team.agent.launches())) == ("limit", 4)
    assert team.jobs.counted_tokens(parent.id) == 30


def test_work_that_clashed_in_an_earlier_plan_is_named(team):
    def write(text):
        return {"files": {"same.txt": text}}

    two(team, [write("one\n")], [write("two\n"), write("three\n")])
    team.agent.script("worker 2", {"shell": "sleep 1; echo two > same.txt"}, {"word": "block"})
    parent = finish(team)
    clashed = team.child(parent.id, "worker", 2).taken_out[0]
    team.agent.script("orchestrator", plan([]))
    assert parent.ending == "stuck"
    parent = go_on(team, parent, "Leave it at one")
    assert parent.ending == "done"
    assert f"To see it: git diff {clashed['base']} {clashed['commit']}." in parent.report.summary


def test_nobody_of_an_earlier_plan_is_launched(team):
    parent = held(team)
    second = team.child(parent.id, "worker", 2)
    team.runner.close()
    # Normally the new plan cancels it at once, so this is made by hand.
    team.jobs.move(parent.id, ["failed"], "queued", plan_number=2, ending=None, error=None)
    count = len(team.agent.launches())
    team.runner._launch(second.id)
    assert team.jobs.job(second.id).state == "queued" and len(team.agent.launches()) == count
    team.runner._stop_orphan(second.id)
    assert team.jobs.job(second.id).state == "cancelled"


# As it was


def test_resume_after_an_interruption(team):
    team.config.max_jobs = 3
    team.agent.script("orchestrator", plan([], [], [2]))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", {"word": "hang"}, {"files": {"two.txt": "two\n"}})
    team.agent.script("worker 3", {"files": {"three.txt": "three\n"}})
    parent = team.team()
    team.wait_for_child(parent.id, "worker", 1, "succeeded")
    kill_supervisor(team, team.wait_for_child(parent.id, "worker", 2, "running").id)
    parent = team.wait(parent.id, seconds=60)
    assert (parent.state, parent.ending) == ("interrupted", "interrupted")
    assert "retep resume" not in parent.report.eli5 + parent.report.summary
    count = len(team.agent.launches())
    done = go_on(team, parent)
    assert (done.ending, done.plan_number) == ("done", 1)
    assert done.changed_files == ["one.txt", "three.txt", "two.txt"]
    assert team.launched()[count:] == [
        ("worker", 2, 0, None), ("worker", 3, 0, None), ("tester", None, 0, None), ("reviewer", None, 0, None),
    ]


def test_an_interrupted_fix_stays_in_its_round(team):
    team.agent.script("worker", {"files": {"a.txt": "1\n"}}, {"word": "hang"}, {"files": {"a.txt": "2\n"}})
    team.agent.script("checker", checked("fail", "fix", problem(1)), checked("pass", "approve"))
    parent = team.team()
    team.agent.wait_for_launches(4, seconds=30)
    worker = team.child(parent.id, "worker", 1)
    kill_supervisor(team, worker.id, 2)
    assert team.wait(parent.id, seconds=60).ending == "interrupted"
    done = go_on(team, parent)
    assert done.ending == "done"
    rounds = []
    for attempt in team.jobs.attempts(worker.id):
        rounds.append((attempt.round, attempt.reason))
    assert rounds == [(0, None), (1, "fix"), (1, None)]


def test_a_team_that_never_got_its_copy_can_be_tried_again(team, monkeypatch):
    team.runner.close()
    parent = team.team()
    team.jobs.move(parent.id, ["queued"], "failed", error="There is no room.")
    team.restart()
    assert go_on(team, parent).ending == "done"


def test_a_team_that_goes_on_is_checked_like_a_new_one(team):
    parent = finish(team)
    with pytest.raises(JobError, match="nothing left"):
        team.runner.resume(parent.id, None)
    with pytest.raises(ValueError, match="nobody"):
        team.runner.resume(parent.id, "More", "nobody")
    team.jobs.disallow(team.ids["app"])
    with pytest.raises(JobError, match="may not run"):
        team.runner.resume(parent.id, "More")
    assert team.jobs.job(parent.id).state == "succeeded"
