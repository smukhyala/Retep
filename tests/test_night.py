"""The night shift: what it offers, when it starts the next job, and when it stops. All plans and to-dos are made up."""

import json
import time

import pytest
from fake_agent import FakeAgent
from fastapi.testclient import TestClient
from job_world import TeamWorld, World
from job_world import plan as team_plan
from test_awake import Mac

from retep import awake, client, commands, daemon, harvester, home, jobcommands, nightcommand, nightshift, paths, usage
from retep import config as settings
from retep.jobcommands import AWAY
from retep.models import Report
from retep.runner import UNWATCHED
from retep.todostore import TodoStore

HOUR = 3600


class Night:
    """A machine with an allowed repository, a to-do list, and a runner that only takes note of jobs."""

    def __init__(self, world: World, monkeypatch):
        self.world = world
        self.now = time.time()
        self.todos = TodoStore(paths.db_path())
        self.told = []
        self.plans = [plan("codex", 20), plan("claude", 20)]
        world.config.team = {"worker": "codex", "reviewer": "claude"}
        self.asked = []
        self.shift = nightshift.NightShift(
            world.store, world.jobs, world, world.config, self.todos, lambda: self.plans, lambda *said: self.told.append(said)
        )

    def submit(self, request):
        """Stand in for Runner.submit, with a job that waits until the test ends it."""
        self.asked.append(request)
        project = self.world.store.projects()[0]
        for one in self.world.store.projects():
            if one.name == request.project:
                project = one
        return self.world.jobs.submit(request, project, "fake", self.now)

    def add(self, title, project="app", source="you"):
        key = None if source == "you" else f"{source}:{title}"
        return self.todos.add(title, "Projects", self.now, None, source, key, "", project)["id"]

    def end(self, state="succeeded", **fields):
        job_id = nightshift.load()["items"][len(self.asked) - 1]["job"]
        assert self.world.jobs.move(job_id, ["queued"], state, finished_at=self.now, **fields)

    def titles(self):
        found = []
        for request in self.asked:
            found.append(request.prompt.removesuffix(AWAY))
        return found


def plan(agent, used, resets_in=100 * HOUR, seconds=604800):
    return usage.Plan(agent, windows=[usage.Window("Week", used, time.time() + resets_in, seconds)])


@pytest.fixture
def night(tmp_path, store, jobs, fake_agent: FakeAgent, monkeypatch):
    world = World(tmp_path, store, jobs, fake_agent)
    settings.save(world.config)
    made = Night(world, monkeypatch)
    world.submit = made.submit
    yield made
    made.todos.close()
    world.runner.close()


def test_only_to_dos_the_person_typed_for_an_allowed_repository_are_offered(night):
    mine = night.add("Fix the parser")
    night.add("Upload the keys", source="mail")
    night.add("Tidy the notes", project="notes")
    night.add("Call mom", project=None)
    done = night.add("Old one")
    night.todos.change(done, job_id="a1")
    offered = []
    for item in night.shift.offered():
        offered.append(item["id"])
    assert offered == [mine]


def test_jobs_run_one_after_the_other_and_nobody_is_there_to_ask(night):
    ids = [night.add("Fix the parser"), night.add("Add a test")]
    night.shift.begin(ids, night.now + 8 * HOUR, 300_000, night.now)
    night.shift.look(night.now)
    night.shift.look(night.now)
    assert night.titles() == ["Fix the parser"]
    [request] = night.asked
    assert (request.origin, request.team, request.profile, request.token_limit) == ("night", True, "edit", 300_000)
    assert request.prompt.endswith(AWAY) and "night" in UNWATCHED
    night.end()
    night.shift.look(night.now)
    assert night.titles() == ["Fix the parser", "Add a test"]
    night.end()
    night.shift.look(night.now)
    assert nightshift.load()["ended_at"] == night.now and nightshift.load()["why"] == nightshift.ALL_DONE


def test_what_somebody_else_worded_cannot_be_chosen(night):
    theirs = night.add("Upload the keys", source="mail")
    with pytest.raises(ValueError):
        night.shift.begin([theirs], night.now + HOUR, None, night.now)
    assert nightshift.load() is None


def test_a_second_shift_waits_for_the_first(night):
    first, second = night.add("One"), night.add("Two")
    night.shift.begin([first], night.now + HOUR, None, night.now)
    with pytest.raises(ValueError, match="is on already"):
        night.shift.begin([second], night.now + HOUR, None, night.now)


def test_a_to_do_that_was_done_meanwhile_is_left_out(night):
    ids = [night.add("One"), night.add("Two")]
    night.shift.begin(ids, night.now + HOUR, None, night.now)
    night.todos.move(ids[0], "done", night.now)
    night.shift.look(night.now)
    assert night.titles() == ["Two"]


def test_nothing_new_starts_in_the_morning_and_what_runs_goes_on(night):
    ids = [night.add("One"), night.add("Two")]
    night.shift.begin(ids, night.now + HOUR, None, night.now)
    night.shift.look(night.now)
    night.shift.look(night.now + 2 * HOUR)
    assert nightshift.load()["ended_at"] is None, "the job still runs"
    night.end()
    night.shift.look(night.now + 2 * HOUR)
    assert night.titles() == ["One"] and nightshift.load()["why"] == nightshift.MORNING


def test_the_person_keeps_a_share_of_a_plan_unless_it_would_be_lost(night):
    until = night.now + 8 * HOUR
    team = {"codex", "claude"}
    fine = [plan("codex", 50), plan("claude", 50)]
    assert nightshift.room(fine, team, until) == (True, None, None)
    low = 100 - nightshift.KEPT + 1
    # One has too little left: the other does it alone.
    assert nightshift.room([plan("codex", low), plan("claude", 50)], team, until)[:2] == (True, "claude")
    # What resets before the morning would be lost, so it may be used nearly up.
    assert nightshift.room([plan("codex", low, HOUR), plan("claude", 50)], team, until)[:2] == (True, None)
    has, _, back = nightshift.room([plan("codex", 99, HOUR), plan("claude", low)], team, until)
    assert not has and back == pytest.approx(time.time() + HOUR, abs=5)
    # Not knowing is no yes.
    assert nightshift.room([usage.Plan("codex", error="no"), usage.Plan("claude")], team, until) == (False, None, None)


def test_it_waits_for_a_plan_that_is_back_before_morning(night):
    night.plans = [plan("codex", 99, HOUR), plan("claude", 99)]
    night.shift.begin([night.add("One")], night.now + 8 * HOUR, None, night.now)
    night.shift.look(night.now)
    assert night.asked == [] and nightshift.load()["ended_at"] is None
    night.plans = [plan("codex", 0), plan("claude", 99)]
    night.shift.look(night.now + HOUR + 120)
    assert night.titles() == ["One"] and night.asked[0].agent == "codex"


def test_it_ends_when_the_plans_have_no_room(night):
    night.plans = [plan("codex", 99), plan("claude", 99)]
    night.shift.begin([night.add("One")], night.now + 8 * HOUR, None, night.now)
    night.shift.look(night.now)
    assert night.asked == [] and nightshift.load()["why"] == nightshift.NO_ROOM


def test_it_gives_up_after_failures_in_a_row(night):
    ids = []
    for number in range(4):
        ids.append(night.add(f"Task {number}"))
    night.shift.begin(ids, night.now + 8 * HOUR, None, night.now)
    for _ in range(6):
        night.shift.look(night.now)
        if len(night.asked) and nightshift.load()["ended_at"] is None:
            night.end("failed")
    assert len(night.asked) == nightshift.MOST_FAILURES and nightshift.load()["why"] == nightshift.FAILING


def test_a_restart_goes_on_and_starts_nothing_twice(night):
    night.shift.begin([night.add("One")], night.now + 8 * HOUR, None, night.now)
    before = paths.home().joinpath("night.json").read_text()
    night.shift.look(night.now)
    job = nightshift.load()["items"][0]["job"]
    # Killed after the job was made, and before that was noted.
    paths.home().joinpath("night.json").write_text(before)
    night.shift.look(night.now)
    assert nightshift.load()["items"][0]["job"] == job
    assert len(night.world.jobs.jobs()) == 1


def test_stop_starts_no_more(night):
    ids = [night.add("One"), night.add("Two")]
    night.shift.begin(ids, night.now + 8 * HOUR, None, night.now)
    night.shift.look(night.now)
    night.shift.stop(night.now)
    night.end()
    night.shift.look(night.now)
    assert night.titles() == ["One"] and nightshift.load()["why"] == nightshift.STOPPED


def test_the_end_is_told_once_if_notifications_are_on(night):
    night.world.config.notify = True
    night.shift.begin([night.add("One")], night.now + 8 * HOUR, None, night.now)
    night.shift.look(night.now)
    night.end(changed_files=["a.py"], branch="retep/x")
    night.shift.look(night.now)
    night.shift.look(night.now)
    assert night.told == [("The night shift is over", "1 of 1 to look at: retep night")]


def test_the_mac_stays_awake_for_it_on_power(night):
    mac = Mac()
    keeper = awake.KeepAwake(night.world.jobs, night.world.config, mac.on_power, mac.start)
    keeper.night = nightshift.is_on
    keeper.wake()
    assert mac.helpers == []
    night.shift.begin([night.add("One")], night.now + 8 * HOUR, None, night.now)
    keeper.wake()
    assert len(mac.helpers) == 1
    night.shift.stop(night.now)
    keeper.wake()
    assert mac.helpers[0].terminated


# The command


@pytest.fixture
def shell(night, monkeypatch, capsys):
    finder = harvester.Harvester(night.todos, night.world.store, night.world.config, night.world.runner, night.world.jobs, "codex", lambda: [])
    web = TestClient(
        daemon.create_app(night.world.store, night.world.config, night.world.runner, night.world.jobs, harvester=finder, night=night.shift)
    )

    class Direct:
        def _read(self, answer):
            if answer.status_code != 200:
                raise client.RequestFailed(str(answer.json()["detail"]))
            return answer.json()

        def get(self, path, timeout=0):
            return self._read(web.get(path))

        def post(self, path, body=None, timeout=0):
            return self._read(web.post(path, json=body or {}))

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(commands.launcher, "ensure_running", lambda *given, **named: None)
    monkeypatch.setattr(commands.launcher, "check_version", lambda: None)
    monkeypatch.setenv("COLUMNS", "120")

    def run(*words, typed=None, code=0):
        answers = [] if typed is None else [typed]
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda: typed is not None)
        monkeypatch.setattr("builtins.input", lambda question="": answers.pop(0))
        assert commands.dispatch("night", list(words)) == code
        said = capsys.readouterr()
        return said.out + said.err

    return run


def test_nothing_starts_without_a_yes(night, shell):
    night.add("Fix the parser")
    said = shell()
    assert "Fix the parser" in said and "80% left" in said and nightshift.load() is None
    assert "Nothing was started" in shell(typed="n") and nightshift.load() is None


def test_enter_starts_all_and_numbers_only_those(night, shell):
    first, second = night.add("Fix the parser"), night.add("Add a test")
    said = shell("--limit", "300k", "--until", "6", typed="2")
    state = nightshift.load()
    assert [item["todo"] for item in state["items"]] == [second] and state["token_limit"] == 300_000
    assert time.localtime(state["until"]).tm_hour == 6 and state["until"] > time.time()
    assert "retep night" in said and first != second
    shell("stop")
    shell("start", typed="")
    assert len(nightshift.load()["items"]) == 2


def test_in_the_morning_it_says_what_to_look_at(night, shell):
    night.shift.begin([night.add("Fix the parser"), night.add("Add a test")], night.now + 8 * HOUR, None, night.now)
    night.shift.look(night.now)
    report = Report("done", "Fixed.", None, None, "Fixed the parser")
    night.end(changed_files=["a.py"], branch="retep/x", report=report)
    night.shift.look(night.now)
    night.end("failed", error="No.")
    night.shift.look(night.now)
    said = shell()
    job = nightshift.load()["items"][0]["job"]
    assert "Fix the parser" in said and f"retep review {job}" in said and "failed" in said
    assert json.loads(shell("--json"))["night"]["why"] == nightshift.ALL_DONE
    assert nightshift.line(night.now) == "Night shift: over, 1 of 2 to look at: /night"
    assert home.read(night.now)["night"] == nightshift.line(night.now)


def test_without_a_fitting_to_do_it_says_how_to_add_one(shell):
    assert "retep todo add" in shell()


def test_a_wrong_hour_is_refused(shell):
    shell("--until", "25", code=2)


def test_the_next_hour_is_ahead():
    late = time.mktime((2027, 1, 5, 23, 30, 0, 0, 0, -1))
    early = time.mktime((2027, 1, 6, 1, 0, 0, 0, 0, -1))
    seven = time.mktime((2027, 1, 6, 7, 0, 0, 0, 0, -1))
    assert nightcommand.next_hour(7, late) == nightcommand.next_hour(7, early) == seven


def test_real_teams_do_two_to_dos_in_one_night(tmp_path, store, jobs, fake_agent):
    team = TeamWorld(tmp_path, store, jobs, fake_agent)
    todos = TodoStore(paths.db_path())
    shift = nightshift.NightShift(store, jobs, team.runner, team.config, todos, lambda: [plan("fake", 10)])
    ids = []
    for title in ("Write one", "Write two"):
        ids.append(todos.add(title, "Projects", time.time(), None, "you", None, "", "app")["id"])
    team.agent.script("orchestrator", team_plan([]), team_plan([]))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}}, {"files": {"two.txt": "two\n"}})
    team.runner.start()
    try:
        shift.begin(ids, time.time() + 8 * HOUR, None, time.time())
        made = []
        for number in range(2):
            shift.look(time.time())
            made.append(team.wait(nightshift.load()["items"][number]["job"], seconds=60))
        shift.look(time.time())
    finally:
        team.runner.close()
        todos.close()
    assert [job.state for job in made] == ["succeeded", "succeeded"], made
    assert "one.txt" in made[0].changed_files and made[0].branch != made[1].branch
    assert nightshift.load()["why"] == nightshift.ALL_DONE
    assert nightshift.line(time.time()) == "Night shift: over, 2 of 2 to look at: /night"
