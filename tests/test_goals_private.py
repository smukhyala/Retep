"""Who never sees a goal: no agent, not `context`, the phone or the daemon's log. A model does only when asked.

Each test keeps a goal, a step and an entry with a marker word, takes one way out, and looks for
the marker. That something else does get out that way shows that the test would see a goal there.
Every goal here is made up.
"""

import json
import logging
import time
from datetime import date, datetime

import pytest
from conftest import git
from fake_agent import FakeAgent
from fastapi.testclient import TestClient
from job_world import World
from machine import wait_until

from retep import context, daemon, harvester, paths, usage
from retep import config as settings
from retep import inbox as inboxes
from retep.channel.folder import FolderChannel
from retep.goalstore import GoalStore
from retep.reasoner import base as reasoners
from retep.todostore import TodoStore

MARKER = "Zebrafinch"
NUMBER = 73519.25  # logged for a goal, and in no other place
CONTROL = "Marmalade"  # in what may go out


@pytest.fixture
def goal_store(retep_home):
    """Goals with the marker in a title, a step and an entry."""
    made = GoalStore(paths.db_path())
    today = date.today()
    now = time.time()
    made.add(goal(f"{MARKER} practice daily", "habit", 7), now)
    made.add(goal(f"Collect {MARKER} feathers", "count", 100000, "feathers"), now)
    made.add(goal(f"Learn about {MARKER} nests", "steps", None, steps=[f"Draw a {MARKER} nest"]), now)
    made.log(1, today, 1, now)
    made.log(2, today, NUMBER, now)
    yield made
    made.close()


def goal(title, kind, target, unit="", steps=()):
    return {"title": title, "kind": kind, "target": target, "unit": unit, "due": None, "steps": list(steps)}


def private(sent) -> None:
    """Fail if anything of a goal is in what went out."""
    text = sent if type(sent) is str else json.dumps(sent, default=str, ensure_ascii=False)
    assert MARKER.casefold() not in text.casefold()
    assert str(NUMBER) not in text and "73,519" not in text


class Model(reasoners.Reasoner):
    """Stands in for the model, under both of its names, and keeps all that it is sent."""

    def __init__(self, name):
        self.name = name
        self.sent = []

    def explain(self, facts, project_names):
        self.sent.append(json.dumps([[fact.__dict__ for fact in facts], project_names], default=str))
        return []

    def ask(self, question, facts, project_names):
        self.sent.append(json.dumps([question, [fact.__dict__ for fact in facts], project_names], default=str))
        return []

    def extract(self, prompt, schema):
        self.sent.append(json.dumps([prompt, schema]))
        return {"items": []}


class Desk:
    """A daemon with all of its parts, a project, a to-do and a note, and goals in the same database."""

    def __init__(self, world: World, goal_store: GoalStore, model: Model):
        self.world = world
        self.model = model
        self.todos = TodoStore(paths.db_path())
        self.todos.add(f"{CONTROL} to-do", "Projects", time.time(), None, "you", None, "", "app")
        world.jobs.remember(None, f"{CONTROL} note", time.time())
        roomy = [usage.Plan("fake", windows=[usage.Window("week", 0, None, None)])]
        self.finder = harvester.Harvester(
            self.todos, world.store, world.config, world.runner, world.jobs, "codex", lambda: roomy
        )
        app = daemon.create_app(
            world.store, world.config, world.runner, world.jobs, harvester=self.finder, goals=goal_store
        )
        self.web = TestClient(app)

    def answered(self, path, body=None):
        answer = self.web.post(path, json=body)
        assert answer.status_code == 200 and answer.json().get("error") is None, answer.text
        return self.model.sent[-1]


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent: FakeAgent):
    fake_agent.confined = True
    made = World(tmp_path, store, jobs, fake_agent)
    settings.save(made.config)
    yield made
    made.runner.close()


@pytest.fixture
def desk(world, goal_store, monkeypatch):
    model = Model("codex")
    monkeypatch.setitem(reasoners._reasoners, "codex", model)
    made = Desk(world, goal_store, model)
    yield made
    made.todos.close()


def test_the_daemon_has_the_goals(desk):
    assert MARKER in desk.web.get("/goals").text, "else the tests below show nothing"


@pytest.mark.parametrize("personal", [False, True])
def test_a_question_takes_goals_to_the_model_only_with_personal(desk, personal):
    sent = desk.answered("/ask", {"question": "What are my goals and habits in app?", "personal": personal})
    if personal:
        assert MARKER in sent, "the person let their own things go along"
    else:
        private(sent)
    assert f"{CONTROL} note" in sent
    assert (f"{CONTROL} to-do" in sent) == personal


def test_explaining_the_status_takes_no_goal_to_the_model(desk):
    desk.world.config.extra = [desk.world.repo]
    git(desk.world.repo, "commit", "--allow-empty", "-m", f"{CONTROL} commit")
    assert desk.web.post("/refresh").status_code == 200
    sent = desk.answered("/explain")
    private(sent)
    assert f"{CONTROL} commit" in sent


def test_work_takes_no_goal_to_the_model(desk):
    sent = desk.answered("/todos/work", {"text": "Water the plants"})
    private(sent)
    assert f"{CONTROL} to-do" in sent and "Water the plants" in sent


def test_looking_for_to_dos_takes_no_goal_to_the_model(desk):
    desk.finder.harvest([{"id": "mail:1", "kind": "mail", "about": "Ann", "text": "Lunch?"}], time.time())
    private(desk.model.sent[-1])
    assert f"{CONTROL} to-do" in desk.model.sent[-1]


def test_no_goal_is_in_the_instructions_of_a_job(desk):
    world = desk.world
    world.runner.start()
    job = world.submit("Look at the goals and habits")
    world.wait(job.id)
    world.config.todo_jobs = True
    desk.todos.add(f"{CONTROL} research", "Projects", time.time(), None, "you", None, "", "app", True)
    (started,) = desk.finder.start_jobs(time.time())
    world.wait(started)
    launches = world.agent.launches()
    assert len(launches) == 2
    for launch in launches:
        private(launch["prompt"])
    assert f"{CONTROL} note" in launches[0]["prompt"] and f"{CONTROL} research" in launches[1]["prompt"]


def test_context_tells_no_goal(desk, monkeypatch, capsys):
    monkeypatch.chdir(desk.world.repo)
    monkeypatch.delenv("RETEP_JOB", raising=False)
    for args, as_json in (([], False), ([], True), (["app"], False)):
        assert context.run_context(args, as_json) == 0
        said = capsys.readouterr().out
        private(said)
        assert f"{CONTROL} to-do" in said and f"{CONTROL} note" in said


def test_nothing_of_a_goal_is_written_for_the_phone(desk, tmp_path, monkeypatch):
    monkeypatch.setattr(inboxes, "LOOK_SECONDS", 0.02)
    monkeypatch.setattr(inboxes, "UNREADABLE_SECONDS", 0.0)
    world = desk.world
    folder = tmp_path / "cloud" / "Retep"
    folder.parent.mkdir()
    world.config.inbox = folder
    inbox = inboxes.Inbox(world.runner, world.jobs, world.store, world.config, FolderChannel)
    world.runner.start()
    try:
        inbox.start()
        wait_until(lambda: (folder / "inbox").is_dir())
        orders = (
            ("submit-0001", "app", f"{CONTROL} task about goals and habits"),
            ("submit-0002", "nowhere", "What are my goals?"),  # refused
        )
        for file_id, project, prompt in orders:
            order = {"version": "1", "id": file_id, "action": "submit", "project": project, "prompt": prompt}
            (folder / "inbox" / f"job-{file_id}.json").write_text(json.dumps(order))
        (folder / "inbox" / "job-broken.json").write_text("goals?")

        def results() -> str:
            texts = []
            for file in sorted(folder.rglob("*")):
                if file.is_file():
                    texts.append(f"{file.name}\n{file.read_text()}")
            return "\n".join(texts)

        wait_until(lambda: ": done" in results() and "Refused" in results() and "could not be read" in results())
        written = results()
    finally:
        inbox.close()
    private(written)
    assert f"{CONTROL} task" in written and "projects.txt" in written


def evening_look(goal_store, at: datetime):
    evening = daemon.Evening(lambda now: [], lambda now: daemon._open_habits(goal_store, now))
    return evening.look(at.timestamp(), 19)


def test_nothing_of_a_goal_gets_into_the_daemons_log(desk, goal_store, caplog):
    caplog.set_level(logging.DEBUG)
    web = desk.web
    refused = (
        ("/goals", {"text": f"{MARKER} " * 20_000}),
        ("/goals", {"text": [f"{MARKER}"]}),
        ("/goals/1/log", {"value": f"{MARKER}", "day": str(date.today())}),
        ("/goals/1/log", {"value": 1, "day": f"{MARKER}"}),
        ("/goals/2/log", {"value": -NUMBER * 10, "day": str(date.today())}),
        ("/goals/2/edit", {"text": f"{MARKER} daily"}),
        ("/goals/3/step", {"title": ""}),
        ("/goals/99/move", {"state": "done"}),
    )
    for path, body in refused:
        assert web.post(path, json=body).status_code == 400, path
    private(caplog.text)
    # All goes well, with the goals read and written.
    day = str(date.today())
    for method, path, body in (
        ("GET", "/goals", None), ("POST", "/goals", {"text": f"Water the {MARKER} daily"}),
        ("POST", "/goals/2/log", {"value": 1, "day": day}),
        ("POST", "/goals/2/edit", {"text": f"Gather 90000 {MARKER} feathers"}), ("POST", "/goals/undo", None),
    ):
        answer = web.request(method, path, json=body)
        assert answer.status_code == 200 and MARKER in answer.text, (path, answer.text)
    said = evening_look(goal_store, datetime(2031, 3, 5, 19))
    assert MARKER in said[1], "the evening read them, and habits were open"
    private(caplog.text)
    # What SQLite says of a text that is no UTF-8 has the text in it.
    goal_store._connection.execute(
        "UPDATE goals SET title = CAST(? AS TEXT) WHERE id = 1", (MARKER.encode() + b"\xff",)
    )
    goal_store._connection.commit()
    for method, path, body in (
        ("GET", "/goals", None), ("GET", "/goals/1", None),
        ("POST", "/goals/1/log", {"value": 1, "day": str(date.today())}), ("POST", "/goals", {"text": "Swim daily"}),
    ):
        answer = web.request(method, path, json=body)
        assert answer.status_code == 400 and answer.json()["detail"] == "The goals could not be read.", path
    assert evening_look(goal_store, datetime(2031, 3, 6, 19)) is None
    private(caplog.text)
    assert "a request about goals failed: OperationalError" in caplog.text
    assert "the goals could not be read for the evening" in caplog.text
