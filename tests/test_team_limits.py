"""Jobs that reach their limit, and who takes a role. The copies are real, and only the agents are fake.

Each attempt says at once that it used 15 new tokens.
"""

import json
import threading
import time

import pytest
from conftest import git, make_job
from job_world import TeamWorld, World, checked, plan
from test_waiting import pass_reset

from retep import attemptfiles, copies, isolation, jobroutes, limit, notifier, paths, runner, usage, waiting
from retep.agents import base as agents_base
from retep.config import TEAM, Config
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.models import RETEP, Attempt
from retep.team import engine, plans

HOUR = 3600


@pytest.fixture(autouse=True)
def often(monkeypatch):
    """Count the tokens at each look, so that no test waits for the next count."""
    monkeypatch.setattr(runner, "TOKEN_SECONDS", 0.0)


@pytest.fixture
def running(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


@pytest.fixture
def team(tmp_path, store, jobs, fake_agent):
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


def two(team, second, after=(1,)):
    """Give a team two pieces. The second one waits for the first, unless after is empty."""
    team.agent.script("orchestrator", plan([], list(after), titles=("the export", "the colors")))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", *second)


# The limit


def test_the_limit_stops_the_job(team):
    two(team, [{"word": "edit-hang", "files": {"two.txt": "half\n"}}])
    parent = team.wait(team.team(token_limit=40).id, seconds=60)
    assert (parent.state, parent.ending) == ("failed", "limit")
    assert (parent.error, parent.error_by) == ("It stopped at your limit.", RETEP)
    assert parent.report.eli5.startswith(
        "This stopped at your limit.\n\nFinished: the export.\nNot finished: the colors.\n\n"
    )
    assert team.agent.running() == []
    assert (team.file(parent, "one.txt"), parent.changed_files) == ("one", ["one.txt"])
    assert team.launched() == [("orchestrator", None, 0, None), ("worker", 1, 0, None), ("worker", 2, 0, None)]
    stopped = team.child(parent.id, "worker", 2)
    assert (stopped.state, stopped.ending, stopped.error) == ("failed", "limit", limit.STOPPED)
    assert "The work of worker 2 is not in the result." in parent.report.eli5
    assert stopped.branch not in parent.report.eli5, "that can change"


def test_what_an_agent_had_done_when_it_was_stopped_is_saved(team, monkeypatch):
    two(team, [{"word": "edit-hang", "files": {"two.txt": "half\n"}}])
    reached = threading.Event()
    real = limit.is_reached
    monkeypatch.setattr(limit, "is_reached", lambda *args: reached.is_set() and real(*args))
    parent = team.team(token_limit=40)
    team.agent.wait_for_edits(1)
    reached.set()
    parent = team.wait(parent.id)
    stopped = team.child(parent.id, "worker", 2)
    assert (parent.ending, team.file(stopped, "two.txt")) == ("limit", "half")
    assert git(stopped.worktree, "status", "--porcelain") == ""
    assert "two.txt" not in team.files(parent)


def test_a_limit_is_checked_while_an_agent_runs(team):
    parent = team.wait(team.team("fake:wait", token_limit=10).id)
    assert (parent.state, parent.ending) == ("failed", "limit")
    assert team.launched() == [("orchestrator", None, 0, None)]
    assert "Not finished: all of it." in parent.report.eli5
    assert team.agent.running() == []


def test_agents_that_ignore_the_end_are_ended_together(team, monkeypatch):
    """Nobody waits for one of them before the next is told, and the loop waits for none."""
    team.agent.script("orchestrator", plan([], [], []))
    for piece in (1, 2, 3):
        team.agent.script(f"worker {piece}", {"word": "ignore-term"})
    waited_for = []
    real = attemptfiles.end_processes
    monkeypatch.setattr(attemptfiles, "end_processes", lambda *args: waited_for.append(args) or real(*args))
    team.config.max_jobs = 3
    parent = team.wait(team.team(token_limit=60).id, seconds=60)
    assert (parent.state, parent.ending, team.agent.running()) == ("failed", "limit", [])
    assert len(team.agent.launches()) == 4 and waited_for == []


def test_the_limit_holds_for_one_agent_too(running):
    job = running.wait(running.submit("fake:hang", token_limit=10).id)
    assert (job.state, job.ending, job.error, job.error_by) == ("failed", "limit", limit.STOPPED, RETEP)
    assert running.agent.running() == []
    assert running.runner.events(job.id)[-1].text == limit.STOPPED
    # The person allows more by going on.
    job = running.jobs.update_job(job.id, token_limit=20)
    job = running.runner.resume(job.id, "fake:nothing")
    assert (job.ending, job.error, job.limit_from) == (None, None, 2)
    assert running.wait(job.id).state == "succeeded"
    assert running.jobs.counted_tokens(job.id) == 15
    assert running.jobs.new_tokens([job.id]) == {job.id: 30}


def test_the_work_of_one_agent_is_kept_at_the_limit(running, monkeypatch):
    reached = threading.Event()
    real = limit.is_reached
    monkeypatch.setattr(limit, "is_reached", lambda *args: reached.is_set() and real(*args))
    job = running.submit("fake:edit-hang", token_limit=10)
    running.agent.wait_for_edits(1)
    reached.set()
    job = running.wait(job.id)
    assert (job.ending, job.changed_files) == ("limit", ["fake.txt"])
    assert git(running.repo, "show", f"{job.branch}:fake.txt") == "fake work"


def test_the_setting_holds_for_a_job_without_a_limit_of_its_own(running):
    running.config.job_tokens = 15
    assert running.wait(running.submit("fake:hang").id).ending == "limit"
    assert limit.of(make_job(token_limit=7), running.config) == 7


def test_what_nobody_could_count_does_not_count(running, monkeypatch):
    monkeypatch.setattr(running.agent, "tokens", lambda *args: None)
    job = running.wait(running.submit("fake:edit", token_limit=1).id)
    assert (job.state, job.ending) == ("succeeded", None)
    assert running.jobs.counted_tokens(job.id) is None


def count_at_the_end(team, monkeypatch):
    """Have an agent that says what it used only once it has ended."""
    real = team.agent.tokens
    monkeypatch.setattr(team.agent, "tokens", lambda output, session, ended: real(output, session, ended) if ended else None)


def test_without_live_numbers_the_limit_is_checked_when_an_agent_ends(team, monkeypatch):
    count_at_the_end(team, monkeypatch)
    parent = team.wait(team.team(token_limit=20).id, seconds=60)
    assert (parent.state, parent.ending) == ("failed", "limit")
    # The worker was let start below the limit, and its work is in the branch.
    assert team.launched() == [("orchestrator", None, 0, None), ("worker", 1, 0, None)]
    assert parent.changed_files == ["fake.txt"]
    assert "Finished: The work." in parent.report.eli5 and "Not finished" not in parent.report.eli5


def test_a_job_that_has_nothing_left_to_do_is_done_also_above_the_limit(team, monkeypatch):
    count_at_the_end(team, monkeypatch)
    parent = team.wait(team.team(token_limit=40).id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert team.jobs.counted_tokens(parent.id) == 45


def test_an_approval_at_the_limit_is_refused_for_one_agent_too(running):
    job = running.wait(running.submit("fake:network", token_limit=100).id)
    assert job.state == "needs_approval"
    running.jobs.update_attempt(job.id, 1, new_tokens=100)
    with pytest.raises(JobError) as refused:
        running.runner.approve(job.id)
    said = str(refused.value)
    assert "has used all the tokens it may, so no agent would start" in said
    assert f"retep approve {job.id}, type refuse" in said and f'retep resume {job.id} "<message>"' in said
    assert running.jobs.job(job.id) == job
    # What it says works, and nothing was granted.
    running.runner.refuse(job.id)
    running.runner.resume(job.id, "fake:nothing")
    assert running.wait(job.id).state == "succeeded"
    assert running.agent.launches()[1]["profile"] == "edit"


def test_an_approval_keeps_counting(running):
    job = running.wait(running.submit("fake:network", token_limit=100).id)
    running.runner.approve(job.id)
    assert running.wait(job.id).state == "succeeded"
    assert running.jobs.counted_tokens(job.id) == 30


def test_an_answer_keeps_counting_and_is_not_lost_at_the_limit(running):
    job = running.wait(running.submit("fake:person", token_limit=100).id)
    running.jobs.update_attempt(job.id, 1, new_tokens=100)
    running.runner.resume(job.id, "It is published.")
    assert running.wait(job.id).ending == "limit"
    running.runner.resume(job.id, "fake:nothing")
    assert running.wait(job.id).state == "succeeded"
    assert "It is published.\n\nfake:nothing" in running.agent.launches()[1]["prompt"]


def test_going_on_after_an_interruption_keeps_counting(running):
    job = running.submit("fake:hang", token_limit=100)
    running.agent.wait_for_launches(1)
    end = time.monotonic() + 10
    while running.jobs.counted_tokens(job.id) is None:
        assert time.monotonic() < end
        time.sleep(0.02)
    running.runner.close()
    running.agent.kill_all()
    running.restart()
    job = running.wait(job.id)
    assert running.runner.resume(job.id, None).limit_from == 1


def test_a_stop_of_the_person_goes_before_the_limit(running):
    job = running.submit("fake:hang")
    running.agent.wait_for_launches(1)
    running.runner.close()
    folder = running.folder(job.id)
    (folder / attemptfiles.LIMIT_MARK).touch()
    (folder / attemptfiles.STOP_MARK).touch()
    running.restart()
    job = running.wait(job.id)
    assert (job.state, job.ending, job.error) == ("cancelled", None, None)


def test_work_that_cannot_be_saved_at_the_limit_is_named(team, monkeypatch):
    monkeypatch.setattr(runner, "SAVE_SECONDS", 0.0)
    two(team, [{"word": "edit-hang", "files": {"two.txt": "half\n"}}])
    reached = threading.Event()
    is_reached = limit.is_reached
    monkeypatch.setattr(limit, "is_reached", lambda *args: reached.is_set() and is_reached(*args))
    real = isolation.commit

    def refuse(workspace, message, *rest):
        if workspace.branch == f"retep/{(team.child(parent.id, 'worker', 2) or parent).id}":
            raise IsolationError("Something is in the way.")
        return real(workspace, message, *rest)

    parent = team.team(token_limit=40)
    monkeypatch.setattr(isolation, "commit", refuse)
    team.agent.wait_for_edits(1)
    reached.set()
    parent = team.wait(parent.id, seconds=60)
    stopped = team.child(parent.id, "worker", 2)
    assert (parent.ending, stopped.ending) == ("limit", "limit")
    assert "The worktree has changes that are not saved: Something is in the way." in stopped.note
    assert "Some work of worker 2 could not be saved." in parent.report.eli5
    [left] = copies.not_combined(team.jobs, parent, team.store.projects()[0])
    assert left["place"] == f"in its copy, not committed: {stopped.worktree}"


def test_a_team_in_trouble_keeps_to_the_limit_too(team):
    parent = team.team("fake:hang", token_limit=100)
    team.agent.wait_for_launches(1)
    team.jobs.update_job(parent.id, error="Something is in the way.")
    team.jobs.update_job(parent.id, token_limit=10)
    parent = team.wait(parent.id)
    assert (parent.state, parent.ending, team.agent.running()) == ("failed", "stuck", [])


def test_the_notification_of_one_agent_names_the_limit(running):
    job = running.wait(running.submit("fake:hang", token_limit=10).id)
    said = []
    notifier.Notifier(running.jobs, running.config, show=lambda *words: said.append(words))._tell_job(job)
    assert "stopped at your limit" in said[0][1]


# What is left of the plans


class Reader(usage.PlanReader):
    """Says what is left, or fails with an error that names the account."""

    def __init__(self, agent, left=None, gate=None):
        self.agent = agent
        self.left = left
        self.gate = gate
        self.count = 0

    def read(self):
        self.count += 1
        if self.gate is not None:
            assert self.gate.wait(30)
        if self.left is None:
            raise usage.UsageProblem("sanjay@example.com is not signed in.")
        # A window of one model says nothing about the others.
        windows = [usage.Window("Week", 100 - self.left, None, None), usage.Window("Big", 100, None, None, general=False)]
        return usage.Plan(self.agent, windows=windows, account="sanjay@example.com")


def known(made, agents):
    """Ask until the answer is there."""
    end = time.monotonic() + 10
    while True:
        try:
            return made.left(agents)
        except plans.BeingRead:
            assert time.monotonic() < end
            time.sleep(0.01)


def test_the_plans_are_read_once_in_ten_minutes(team, monkeypatch, caplog):
    team.add_other().missing = "Other is not installed."
    readers = [Reader("fake"), Reader("other", 50)]
    monkeypatch.setattr(usage, "READERS", readers)
    made = plans.Plans()
    with pytest.raises(plans.BeingRead):
        made.left(["fake", "other"])
    # One that cannot be read counts as enough, and one that is not there is not in the answer.
    assert known(made, ["fake", "other"]) == {"fake": None}
    assert (readers[0].count, readers[1].count) == (1, 0)
    assert known(made, ["fake"]) == {"fake": None} and readers[0].count == 1
    readers[0].left = 42
    now = time.time()
    monkeypatch.setattr(plans.time, "time", lambda: now + plans.KEPT + 1)
    assert known(made, ["fake"]) == {"fake": 42}
    assert "the fake plan cannot be read: UsageProblem" in caplog.text and "sanjay" not in caplog.text


def test_a_plan_that_was_found_used_up_has_nothing_left_for_a_while(team, monkeypatch):
    monkeypatch.setattr(usage, "READERS", [Reader("fake", 80)])
    made = plans.Plans()
    made.note_used_up("fake", None)
    assert known(made, ["fake"]) == {"fake": 0.0}
    made.note_used_up("fake", time.time() - 1)
    assert known(made, ["fake"]) == {"fake": 80}


@pytest.mark.parametrize(
    "left, only, agent, words",
    [
        ({"codex": 50.0, "claude": 50.0}, None, "codex", None),
        ({"codex": None, "claude": 50.0}, None, "codex", None),
        ({"codex": 10.0, "claude": 50.0}, None, "codex", None),
        ({"codex": 9.0, "claude": None}, None, "claude", "The Codex plan has less than 10% left, so Claude took its place."),
        ({"codex": 9.0, "claude": 9.0}, None, "codex", None),
        ({"claude": 50.0}, None, "claude", "Retep cannot start Codex, so Claude took its place."),
        ({"claude": 1.0}, None, "claude", "Retep cannot start Codex, so Claude took its place."),
        ({}, None, "codex", None),
        ({"codex": 1.0, "claude": 50.0}, "codex", "codex", None),
    ],
)
def test_who_takes_a_role(left, only, agent, words):
    config = Config(roots=[], exclude=[], team=dict(TEAM))
    assert engine.agent_for("worker", only, config, left) == (agent, words)


@pytest.mark.parametrize("why", ["not installed", "nearly used up"])
def test_the_other_agent_takes_over(team, monkeypatch, why):
    other = team.add_other("worker", "checker")
    monkeypatch.setattr(usage, "READERS", [Reader("fake", 50), Reader("other", usage.LOW - 1)])
    said = "The Other plan has less than 10% left, so Fake took its place."
    if why == "not installed":
        other.missing = "Other is not installed."
        said = "Retep cannot start Other, so Fake took its place."
    parent = team.wait(team.team().id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    for role, piece in (("worker", 1), ("checker", None)):
        assert team.attempts(parent.id, role, piece) == [("fake", 0, None)]
    assert parent.report.eli5 == f"{said}\n\nIt is better now."
    assert parent.report.summary.count(said) == 1


def test_a_team_starts_also_without_the_default_agent(team):
    team.add_other("reviewer")
    team.agent.missing = "The fake agent is not installed."
    parent = team.wait(team.team().id, seconds=60)
    assert (parent.state, parent.agent) == ("succeeded", "other")
    with pytest.raises(JobError, match="not installed"):
        team.team("With it", agent="fake")


def test_agent_given_never_switches(team, monkeypatch):
    team.add_other("reviewer")
    readers = [Reader("fake", 1), Reader("other", 90)]
    monkeypatch.setattr(usage, "READERS", readers)
    team.agent.script("worker", {"word": "used-up", "resets_at": time.time() + HOUR})
    parent = team.wait(team.team(agent="fake").id, seconds=60)
    assert (parent.state, parent.ending) == ("failed", "plan_used_up")
    assert team.attempts(parent.id, "worker", 1) == [("fake", 0, None)]
    assert parent.error.startswith("The Fake plan is used up. It resets ")
    assert "You asked for Fake, so no other agent took over." in parent.report.eli5
    assert "retep resume" not in parent.report.eli5
    assert readers[0].count == readers[1].count == 0


def test_a_plan_used_up_halfway(team):
    team.add_other("worker")
    half = {"word": "used-up", "files": {"one.txt": "half\n"}, "resets_at": time.time() + HOUR}
    team.agent.script("worker", half, {"shell": 'test "$(cat one.txt)" = half && echo whole > two.txt'})
    parent = team.wait(team.team().id, seconds=60)
    assert (parent.state, parent.ending) == ("succeeded", "done")
    assert team.attempts(parent.id, "worker", 1) == [("other", 0, None), ("fake", 0, "plan")]
    first, second = team.agent.launches()[1:3]
    assert second["folder"] == first["folder"] and second["session"] != first["session"]
    assert "You go on in the same folder" in second["prompt"] and "+half" in second["prompt"]
    assert f"git diff {parent.base_commit}" in second["prompt"]
    assert parent.changed_files == ["one.txt", "two.txt"]
    assert parent.report.eli5 == "The Other plan was used up, so Fake went on in its place.\n\nIt is better now."


def test_whoever_was_used_up_gets_no_other_role(team):
    team.add_other("worker", "checker")
    team.agent.script("worker", {"word": "used-up", "resets_at": time.time() + HOUR})
    parent = team.wait(team.team().id, seconds=60)
    assert team.attempts(parent.id, "checker") == [("fake", 0, None)]
    assert parent.ending == "done"


def test_a_judge_that_takes_over_does_it_from_the_start(team):
    team.add_other("checker")
    team.agent.script("checker", {"word": "used-up", "files": {"scratch.txt": "x\n"}}, {"shell": "test ! -e scratch.txt"})
    parent = team.wait(team.team().id, seconds=60)
    assert parent.ending == "done"
    assert team.attempts(parent.id, "checker") == [("other", 0, None), ("fake", 0, "plan")]
    assert "Do it from the start." in team.agent.launches()[-1]["prompt"]


def used_up_twice(team, resets_at, other_resets_at=None, *later):
    """Let the plans of both agents end in the work of one worker, beside one that finishes."""
    team.add_other("worker")
    empty = {"word": "used-up", "shell": "echo part >> two.txt", "resets_at": resets_at}
    first = {**empty, "resets_at": other_resets_at or resets_at}
    two(team, [first, empty, *later, {"shell": "echo rest >> two.txt"}], after=())
    return team.wait(team.team().id, seconds=60)


def test_after_reset_goes_on_with_the_unfinished(team):
    resets_at = time.time() + HOUR
    parent = used_up_twice(team, resets_at)
    assert (parent.state, parent.ending) == ("failed", "plan_used_up")
    assert team.attempts(parent.id, "worker", 2) == [("other", 0, None), ("fake", 0, "plan")]
    assert parent.changed_files == ["one.txt"]
    assert waiting.told(parent).endswith(f"retep resume {parent.id} --after-reset")
    sent = jobroutes._job(team.jobs, parent, team.config)
    assert sent["used_up"]["resets_at"] == resets_at and sent["used_up"]["agent"] in ("fake", "other")
    count = len(team.agent.launches())
    queued = team.runner.resume(parent.id, None, None, after_reset=True)
    assert queued.state == "queued"
    sent = jobroutes._job(team.jobs, queued, team.config)
    assert sent["waits_until"] == pytest.approx(resets_at + waiting.MARGIN)
    team.restart()
    assert team.runner._look() is False
    assert (team.jobs.job(parent.id).state, len(team.agent.launches())) == ("queued", count)
    pass_reset(team, parent.id)
    done = team.wait(parent.id, seconds=60)
    assert (done.state, done.ending, done.error) == ("succeeded", "done", None)
    assert team.launched()[count:] == [("worker", 2, 0, None), ("tester", None, 0, None), ("reviewer", None, 0, None)]
    assert team.file(done, "two.txt") == "part\npart\nrest"


def test_a_waiting_team_can_be_stopped_or_go_on_at_once(team):
    parent = used_up_twice(team, time.time() + HOUR)
    team.runner.resume(parent.id, None, None, after_reset=True)
    with pytest.raises(JobError, match="waits for the Other plan"):
        team.runner.resume(parent.id, None, "fake", after_reset=True)
    team.runner.resume(parent.id, None)
    assert team.wait(parent.id, seconds=60).ending == "done"

    empty = {"word": "used-up", "resets_at": time.time() + HOUR}
    team.agent.script("worker 2", empty, empty)
    second = team.wait(team.team("Again").id, seconds=60)
    team.runner.resume(second.id, None, None, after_reset=True)
    assert team.runner.stop(second.id).state == "cancelled"
    assert team.child(second.id, "worker", 2).state == "cancelled"


def test_another_agent_is_only_for_a_new_plan(team):
    team.add_other("reviewer")
    two(team, [{"word": "used-up", "resets_at": time.time() + HOUR}])
    parent = team.wait(team.team(agent="fake").id, seconds=60)
    with pytest.raises(JobError, match='Say what to do next: .*"<message>" --agent other. To go on with the same'):
        team.runner.resume(parent.id, None, "other")
    team.agent.script("worker 2", {"files": {"two.txt": "two\n"}})
    team.runner.resume(parent.id, "Use the other one", "other")
    parent = team.wait(parent.id, seconds=60)
    assert (parent.ending, parent.chosen_agent, parent.plan_number) == ("done", "other", 2)
    for role, piece in (("orchestrator", None), ("worker", 2), ("tester", None)):
        assert team.attempts(parent.id, role, piece) == [("other", 0, None)]


@pytest.mark.parametrize(
    "used_up, first",
    [
        ({"codex": 9.0, "claude": 5.0}, ("claude", 5.0)),
        ({"codex": None, "claude": 9.0}, ("claude", 9.0)),
        ({"codex": None, "claude": None}, ("codex", None)),
    ],
)
def test_a_team_waits_for_the_plan_that_is_back_first(store, used_up, first):
    waiting.settle_team("p", used_up)
    known = json.loads((paths.job_folder("p") / "plan.json").read_text())
    assert (known["agent"], known["resets_at"]) == first
    waiting.settle_team("p", {})
    assert not waiting.ended_so("p")


def test_a_team_goes_on_with_the_agent_whose_plan_is_back_first(team):
    soon = time.time() + HOUR
    late = time.time() + 120 * HOUR
    again = {"word": "used-up", "shell": "echo again >> two.txt", "resets_at": soon + HOUR}
    parent = used_up_twice(team, late, soon, again)
    assert parent.ending == "plan_used_up"
    said = (
        "The Other and Fake plans are used up. Other is back first:"
        f" it resets {usage._moment(soon)}. Fake resets {usage._moment(late)}."
    )
    assert parent.error == said and said in parent.report.eli5
    sent = jobroutes._job(team.jobs, parent, team.config)
    assert sent["used_up"] == {"agent": "other", "resets_at": soon}
    queued = team.runner.resume(parent.id, None, None, after_reset=True)
    assert waiting.waits_until(queued.id) == pytest.approx(soon + waiting.MARGIN)
    team.restart()
    pass_reset(team, parent.id)
    done = team.wait(parent.id, seconds=60)
    # Only what was switched since then counts, so the other one may take over once more.
    assert done.ending == "done"
    assert team.attempts(parent.id, "worker", 2) == [
        ("other", 0, None), ("fake", 0, "plan"), ("other", 0, None), ("fake", 0, "plan"),
    ]
    assert team.file(done, "two.txt") == "part\npart\nagain\nrest"


def test_a_plan_that_somebody_else_found_used_up_counts_too(team):
    """That one is done by now, and its plan is back long before the other one."""
    team.add_other("worker")
    soon = time.time() + HOUR
    late = time.time() + 120 * HOUR
    first = {"word": "used-up", "files": {"one.txt": "half\n"}, "resets_at": soon}
    two(team, [{"word": "used-up", "files": {"two.txt": "half\n"}, "resets_at": late}, {"files": {"two.txt": "two\n"}}])
    team.agent.script("worker 1", first, {"files": {"one.txt": "one\n"}})
    parent = team.wait(team.team().id, seconds=60)
    assert parent.ending == "plan_used_up"
    assert team.attempts(parent.id, "worker", 1) == [("other", 0, None), ("fake", 0, "plan")]
    assert team.attempts(parent.id, "worker", 2) == [("fake", 0, None)]
    assert f"Other is back first: it resets {usage._moment(soon)}." in parent.error
    queued = team.runner.resume(parent.id, None, None, after_reset=True)
    assert waiting.waits_until(queued.id) == pytest.approx(soon + waiting.MARGIN)
    pass_reset(team, parent.id)
    assert team.wait(parent.id, seconds=60).ending == "done"
    assert team.attempts(parent.id, "worker", 2) == [("fake", 0, None), ("other", 0, None)]


@pytest.mark.parametrize("how", ["now", "after the reset", "while it waits"])
def test_an_agent_that_is_gone_is_not_waited_for(team, how):
    soon = time.time() + HOUR
    late = time.time() + 120 * HOUR
    parent = used_up_twice(team, late, soon)
    if how == "while it waits":
        team.runner.resume(parent.id, None, None, after_reset=True)
    agents_base.get_agent("other").missing = "Other is not installed."
    if how != "now":
        queued = team.runner.resume(parent.id, None, None, after_reset=True)
        assert waiting.waits_until(queued.id) == pytest.approx(late + waiting.MARGIN)
        assert waiting._read(queued.id)["agent"] == "fake"
        pass_reset(team, parent.id)
    else:
        team.runner.resume(parent.id, None)
    assert team.wait(parent.id, seconds=60).ending == "done"
    assert team.attempts(parent.id, "worker", 2)[2:] == [("fake", 0, None)]


def test_a_new_plan_that_waits_can_be_told_to_wait_again(team):
    """None of its own agents has found a plan used up."""
    parent = used_up_twice(team, time.time() + HOUR)
    for message in ("Do it differently", None):
        queued = team.runner.resume(parent.id, message, None, after_reset=True)
        assert (queued.state, queued.plan_number) == ("queued", 2)
        assert waiting.waits_until(queued.id) is not None


def test_a_team_is_refused_only_if_nobody_can_start(team):
    parent = used_up_twice(team, time.time() + HOUR)
    for name in ("fake", "other"):
        agents_base.get_agent(name).missing = "It is not installed."
    with pytest.raises(JobError, match="not installed"):
        team.runner.resume(parent.id, None)
    assert team.jobs.job(parent.id) == parent


def test_the_latest_attempt_says_when_a_plan_resets(monkeypatch):
    ends = {1: 5.0, 2: None, 3: 9.0, 4: 7.0}
    monkeypatch.setattr(attemptfiles, "read_report", lambda attempt, folder: None)
    monkeypatch.setattr(attemptfiles, "read_used_up", lambda attempt, folder: waiting.UsedUp(ends[attempt.number]))
    attempts = []
    for number, agent, finished_at in ((2, "other", 20.0), (1, "other", 10.0), (4, "fake", 40.0), (3, "fake", 30.0)):
        attempts.append(
            Attempt("j", number, agent, "edit", "Do it", None, "finished", finished_at - 1, finished_at)
        )
    assert attemptfiles.plans_used_up(attempts) == {"other": None, "fake": 7.0}


def test_a_reset_that_has_passed_is_not_told_as_to_come():
    said = waiting.sentences({"other": time.time() - 60, "fake": time.time() + HOUR})
    assert "Other is back by now." in said and "it resets" not in said


def test_who_goes_on_for_another_agent_is_told_so(team, tmp_path):
    """The plan that is back first was never tried for this piece."""
    team.add_other()
    team.config.team["reviewer"] = "other"
    team.config.max_jobs = 2
    soon = time.time() + HOUR
    late = {"word": "used-up", "files": {"part.txt": "part\n"}, "resets_at": soon + 99 * HOUR}
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", late, {**late, "resets_at": soon}, {"files": {"one.txt": "one\n"}})
    # It finds its plan used up only when the other one is known to be so too.
    wait = f"until test -e {tmp_path}/go; do sleep 0.1; done"
    team.agent.script("worker 2", {**late, "files": {"half.txt": "half\n"}, "shell": wait}, {"files": {"two.txt": "two\n"}})
    parent = team.team()
    end = time.monotonic() + 30
    while team.child(parent.id, "worker", 1) is None or team.child(parent.id, "worker", 1).agent != "other":
        assert time.monotonic() < end
        time.sleep(0.02)
    team.wait_for_child(parent.id, "worker", 1, "failed")
    (tmp_path / "go").touch()
    parent = team.wait(parent.id, seconds=60)
    assert parent.ending == "plan_used_up"
    assert team.attempts(parent.id, "worker", 2) == [("fake", 0, None)]
    count = len(team.agent.launches())
    team.runner.resume(parent.id, None)
    done = team.wait(parent.id, seconds=60)
    assert done.ending == "done"
    assert team.attempts(parent.id, "worker", 2) == [("fake", 0, None), ("other", 0, None)]
    for launch in team.agent.launches()[count:count + 2]:
        assert "You go on in the same folder" in launch["prompt"]
    assert "The Fake plan was used up, so Other went on in its place." in done.report.eli5


def test_reading_the_plans_holds_up_nobody(team, monkeypatch):
    gate = threading.Event()
    team.add_other("worker")
    monkeypatch.setattr(usage, "READERS", [Reader("fake", 50, gate), Reader("other", 50, gate)])
    parent = team.team()
    assert team.wait(team.submit("fake:nothing").id).state == "succeeded"
    assert team.jobs.children(parent.id) == []
    assert team.runner._lock_of(parent.id).acquire(timeout=5)
    team.runner._lock_of(parent.id).release()
    gate.set()
    done = team.wait(parent.id, seconds=60)
    assert done.ending == "done" and team.attempts(parent.id, "worker", 1) == [("other", 0, None)]


def test_an_answer_that_comes_at_the_limit_is_not_lost(team, monkeypatch):
    """A question that is out when the limit is reached is still asked. The answer is not lost."""
    count_at_the_end(team, monkeypatch)
    ask = checked("pass", "ask", question="Red or blue?")
    team.agent.script("checker", ask, checked("pass", "approve"))
    parent = team.wait(team.team(token_limit=45).id, seconds=60)
    assert parent.ending == "question"
    team.runner.resume(parent.id, "Blue")
    parent = team.wait(parent.id, seconds=60)
    assert (parent.state, parent.ending, len(team.agent.launches())) == ("failed", "limit", 3)
    team.agent.script("checker", checked("pass", "approve"))
    team.jobs.update_job(parent.id, token_limit=None)
    team.runner.resume(parent.id, "Go on")
    assert team.wait(parent.id, seconds=60).ending == "done"
    assert "The person answers: Blue\n\nGo on" in team.agent.launches()[3]["prompt"]


def test_an_attempt_that_wrote_nothing_found_no_plan_used_up(store, fake_agent, tmp_path, caplog):
    attempt = Attempt("j", 1, "fake", "edit", "Do it", None, "finished", 1.0, 2.0)
    assert attemptfiles.read_used_up(attempt, tmp_path) is None
    assert caplog.text == ""
