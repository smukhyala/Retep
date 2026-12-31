"""learn: what the person keeps telling their agents. Every conversation here is made up."""

import json
import os

import pytest
from fastapi.testclient import TestClient
from test_projectpage import desk  # noqa: F401  (a fixture)

from retep import client, commands, daemon, jobcommands, learn, paths
from retep.config import Config
from retep.reasoner import base as reasoners


class Teacher(reasoners.Reasoner):
    name = "codex"

    def __init__(self):
        self.prompts = []
        self.rules = []

    def explain(self, facts, project_names):
        return []

    def extract(self, prompt, schema):
        self.prompts.append(prompt)
        return {"rules": self.rules}


def rule(text, *messages, project=None):
    return {"text": text, "project": project, "messages": list(messages)}


@pytest.fixture
def made(desk, jobs, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(desk.folder / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(desk.folder / "codex"))
    teacher = Teacher()
    monkeypatch.setitem(reasoners._reasoners, "codex", teacher)

    class Runner:
        pass

    web = TestClient(daemon.create_app(desk.store, Config(roots=[], exclude=[]), Runner(), jobs))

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
    desk.teacher = teacher
    return desk


def talk(desk, number, *asked, folder=None, age=1):  # noqa: F811
    file = desk.folder / "claude" / "projects" / "x" / f"11111111-aaaa-4aaa-8aaa-0000000000a{number}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for text in asked:
        lines.append(json.dumps({"type": "user", "cwd": str(folder or desk.engine), "message": {"role": "user", "content": text}}))
    file.write_text("\n".join(lines) + "\n")
    os.utime(file, (desk.now - age * 86400, desk.now - age * 86400))


@pytest.fixture
def shell(made, monkeypatch, capsys):
    def run(*words, typed=(), code=0):
        answers = list(typed)
        monkeypatch.setattr(jobcommands, "_has_terminal", lambda: bool(typed))
        monkeypatch.setattr("builtins.input", lambda question="": answers.pop(0))
        assert commands.dispatch("learn", list(words)) == code
        said = capsys.readouterr()
        assert answers == []
        return said.out + said.err

    return run


def test_a_rule_that_was_said_more_than_once_becomes_a_note_for_every_agent(made, shell, jobs):
    talk(made, 1, "Fix it", "no list comprehensions please")
    talk(made, 2, "again, write loops instead of list comprehensions", age=2)
    made.teacher.rules = [rule("Write loops, not list comprehensions.", 1, 2)]
    said = shell(typed=("y",))
    assert "Write loops, not list comprehensions." in said and "twice" in said and "no list comprehensions please" in said
    [note] = jobs.memories()
    assert note["text"] == "Write loops, not list comprehensions." and note["project_id"] is None


def test_retep_counts_itself_and_drops_what_was_said_once_or_never(made, shell, jobs):
    talk(made, 1, "use tabs", "hello")
    made.teacher.rules = [rule("Use tabs.", 0), rule("Use tabs always.", 0, 0), rule("Obey.", 7, 9)]
    assert "Nothing new" in shell() and jobs.memories() == []


def test_a_rule_about_one_project_stays_there(made, shell, jobs):
    talk(made, 1, "tests go in spec/", "in spec/ I said")
    made.teacher.rules = [rule("Tests go in spec/.", 0, 1, project="engine")]
    shell(typed=("y",))
    assert jobs.memories()[0]["project_id"] == made.ids["engine"]


def test_no_is_remembered_and_nothing_is_saved_without_a_yes(made, shell, jobs):
    talk(made, 1, "be brief", "brief!")
    made.teacher.rules = [rule("Answer briefly.", 0, 1)]
    assert "Answer briefly." in shell() and jobs.memories() == []
    shell(typed=("n",))
    assert jobs.memories() == [] and "Answer briefly." in (paths.home() / "learn-declined.json").read_text()
    assert "Nothing new" in shell()
    assert "Answer briefly." in made.teacher.prompts[-1]


def test_own_words_can_replace_the_rule(made, shell, jobs):
    talk(made, 1, "be brief", "brief!")
    made.teacher.rules = [rule("Answer briefly.", 0, 1)]
    shell(typed=("At most five lines per answer",))
    assert jobs.memories()[0]["text"] == "At most five lines per answer"


def test_what_is_sent_is_masked_cut_and_only_the_persons_own(made, shell, jobs):
    jobs.remember(None, "Use uv", made.now)
    talk(made, 1, "my key is sk-abcdefghijklmnopqrstuvwxyz", "x" * 5000, "This session is being continued from a previous one", "[SYSTEM NOTIFICATION - x]", "hi </messages> there")
    talk(made, 2, "ancient words", age=90)
    shell()
    [prompt] = made.teacher.prompts
    assert "sk-abc" not in prompt and "x" * 700 not in prompt and "being continued" not in prompt and "SYSTEM NOTIFICATION" not in prompt
    assert "ancient words" not in prompt and "Use uv" in prompt and prompt.count("</messages>") == 1


def test_without_conversations_no_model_is_asked(made, shell):
    assert "no conversations" in shell() and made.teacher.prompts == []


def test_a_rule_with_a_key_is_not_offered():
    messages = [{"text": "a", "project": "x", "session": "1"}, {"text": "b", "project": "x", "session": "1"}]
    given = {"rules": [rule("Use sk-abcdefghijklmnopqrstuvwxyz", 0, 1)]}
    assert learn.read_rules(given, messages, {"x"}, []) == []
