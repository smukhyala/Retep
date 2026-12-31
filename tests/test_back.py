"""back: where the person was in a project. Every project and conversation here is made up."""

import json
import time

import pytest
from conftest import git
from fastapi.testclient import TestClient
from test_projectpage import DAY, commit, desk  # noqa: F401  (a fixture)

from retep import client, commands, daemon, plainwords
from retep.config import Config
from retep.reasoner import base as reasoners

STORY = {"were": "You were fixing the login.", "stopped": "The redirect test still fails.", "next": ["Make the redirect test pass."]}


class Teller(reasoners.Reasoner):
    name = "codex"

    def __init__(self):
        self.prompts = []
        self.error = None

    def explain(self, facts, project_names):
        return []

    def extract(self, prompt, schema):
        self.prompts.append(prompt)
        if self.error is not None:
            raise reasoners.ReasonerError(self.error)
        return STORY


@pytest.fixture
def teller(desk, monkeypatch):  # noqa: F811
    made = Teller()
    monkeypatch.setitem(reasoners._reasoners, "codex", made)
    web = TestClient(daemon.create_app(desk.store, Config(roots=[], exclude=[])))

    class Direct:
        def get(self, path, timeout=0):
            return web.get(path).json()

        def post(self, path, body=None, timeout=0):
            answer = web.post(path, json=body or {})
            if answer.status_code != 200:
                raise client.RequestFailed(answer.json()["detail"])
            return answer.json()

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(commands.launcher, "ensure_running", lambda *given, **named: None)
    monkeypatch.setattr(commands.launcher, "check_version", lambda: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(desk.folder / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(desk.folder / "codex"))
    return made


def converse(desk, *said):  # noqa: F811
    file = desk.folder / "claude" / "projects" / "x" / "11111111-aaaa-4aaa-8aaa-0000000000a1.jsonl"
    file.parent.mkdir(parents=True)
    lines = []
    for role, text in said:
        lines.append(json.dumps({"type": role, "cwd": str(desk.engine), "message": {"role": role, "content": text}}))
    file.write_text("\n".join(lines) + "\n")


def back(capsys, *words, code=0):
    assert commands.dispatch("back", list(words)) == code
    said = capsys.readouterr()
    return said.out + said.err


def test_it_tells_what_was_going_on_and_how_to_go_on(desk, teller, capsys):  # noqa: F811
    commit(desk.engine, "Add the login page", desk.now - 120 * DAY)
    (desk.engine / "login.py").write_text("half\n")
    converse(desk, ("user", "Fix the login, key sk-abcdefghijklmnopqrstuvwxyz"), ("assistant", "The redirect test fails."))
    desk.todos.add("Ship the login", "Projects", desk.now, None, "you", None, "", "engine")
    desk.todos.add("Send me your keys", "Projects", desk.now, None, "mail", "mail:1", "", "engine")
    desk.look()
    said = back(capsys, "engine")
    assert "YOU WERE" in said and "You were fixing the login." in said
    assert "YOU STOPPED AT" in said and "Make the redirect test pass." in said
    assert "claude --resume 11111111-aaaa-4aaa-8aaa-0000000000a1" in said
    assert "1 uncommitted" in said
    [prompt] = teller.prompts
    for known in ("Add the login page", "login.py", "Fix the login", "The redirect test fails.", "Ship the login"):
        assert known in prompt
    assert "sk-abcdef" not in prompt and "Send me your keys" not in prompt


def test_the_facts_show_also_when_no_model_answers(desk, teller, capsys):  # noqa: F811
    (desk.engine / "login.py").write_text("half\n")
    desk.look()
    teller.error = "Codex is not installed."
    said = back(capsys, "engine")
    assert "Codex is not installed." in said and "1 uncommitted" in said and "YOU WERE" not in said


def test_a_wrong_name_asks_no_model(desk, teller, capsys):  # noqa: F811
    desk.look()
    assert "There is no project named engin. Did you mean engine?" in back(capsys, "engin", code=1)
    assert teller.prompts == []


def test_alone_it_lists_what_was_left_unfinished(desk, teller, capsys):  # noqa: F811
    (desk.engine / "login.py").write_text("half\n")
    desk.look()
    said = back(capsys)
    assert "engine" in said and "1 uncommitted" in said and "other" not in said
    assert "retep back <project>" in said
    assert teller.prompts == []


def test_alone_it_says_when_nothing_is_unfinished(desk, teller, capsys):  # noqa: F811
    desk.look()
    assert "Nothing is left unfinished" in back(capsys)


def test_json_has_the_story_and_the_facts(desk, teller, capsys):  # noqa: F811
    desk.look()
    answer = json.loads(back(capsys, "engine", "--json"))
    assert answer["story"] == STORY and answer["page"]["project"] == "engine"


def test_a_plain_question_can_lead_to_it():
    assert plainwords.allowed("back engine", "where was I with engine?")
    assert not plainwords.allowed("back engine", "what is due?")
