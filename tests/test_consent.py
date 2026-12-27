"""A yes to sending text to a model ends with the connection it was given for. All accounts and notes are made up."""

import threading
import time

import pytest
from fastapi.testclient import TestClient
from test_today import KEY, notes_api  # noqa: F401

from retep import daemon, google, harvester, keychain, liveconfig
from retep import config as settings
from retep.config import Config
from retep.googleroutes import secret_name
from retep.paths import db_path
from retep.reasoner import base as reasoners
from retep.todostore import TodoStore


class Thinker(reasoners.Reasoner):
    """Keeps what it was sent."""

    name = "thinker"

    def __init__(self):
        self.prompts = []
        self.sent = threading.Event()  # a batch has begun
        self.go_on = threading.Event()  # and may end
        self.go_on.set()

    def explain(self, facts, project_names):
        return []

    def extract(self, prompt, schema):
        self.prompts.append(prompt)
        self.sent.set()
        assert self.go_on.wait(20)
        return {"items": []}


@pytest.fixture
def desk(store, jobs, isolated_registries, notes_api):  # noqa: F811
    """A daemon with a stand-in for Granola and for the model."""
    class Desk:
        pass

    made = Desk()
    made.config = Config(roots=[], exclude=[])
    settings.save(made.config)
    made.thinker = Thinker()
    reasoners.register(made.thinker)
    made.todos = TodoStore(db_path())
    made.finder = harvester.Harvester(made.todos, store, made.config, None, jobs, "thinker", list)
    made.web = TestClient(daemon.create_app(store, made.config, harvester=made.finder))
    yield made
    made.todos.close()


def allow(desk, name, on=True):
    return desk.web.post("/todos/settings", json={"name": name, "on": on})


def test_connecting_granola_alone_sends_nothing(desk):
    assert desk.web.post("/granola", json={"key": KEY}).status_code == 200
    assert not desk.config.todo_granola
    desk.finder.read_new(time.time())
    assert desk.thinker.prompts == []


def test_disconnecting_granola_takes_the_yes_back(desk):
    assert allow(desk, "granola").status_code == 400, "there is nothing to say yes to yet"
    desk.web.post("/granola", json={"key": KEY})
    assert allow(desk, "granola").status_code == 200 and settings.load().todo_granola
    # A new key for the same connection is no new connection.
    desk.web.post("/granola", json={"key": KEY})
    assert settings.load().todo_granola
    assert desk.web.post("/granola/off").status_code == 200
    assert not desk.config.todo_granola and not settings.load().todo_granola
    desk.web.post("/granola", json={"key": KEY})
    assert settings.load().granola and not settings.load().todo_granola
    desk.finder.read_new(time.time())
    assert desk.thinker.prompts == []
    assert allow(desk, "granola").status_code == 200 and settings.load().todo_granola


def test_a_yes_left_over_from_an_older_retep_does_not_count(desk):
    """Before, disconnecting left it in the settings."""
    liveconfig.change(desk.config, lambda latest: setattr(latest, "todo_granola", True))
    desk.finder.read_new(time.time())
    assert desk.thinker.prompts == []
    desk.web.post("/granola", json={"key": KEY})
    assert not settings.load().todo_granola


def test_the_yes_ends_also_if_the_key_cannot_be_removed(desk, monkeypatch):
    desk.web.post("/granola", json={"key": KEY})
    allow(desk, "granola")

    def fail(name):
        raise keychain.KeychainError("The Keychain is locked.")

    monkeypatch.setattr(keychain, "delete", fail)
    assert desk.web.post("/granola/off").status_code == 400
    assert not settings.load().todo_granola


def test_notes_are_not_sent_if_turned_off_while_they_are_read(desk, monkeypatch):
    desk.web.post("/granola", json={"key": KEY})
    allow(desk, "granola")

    def read(now):
        allow(desk, "granola", False)
        return [{"id": "note:1", "kind": "granola", "about": "Planning", "text": "Made up"}], []

    monkeypatch.setattr(desk.finder, "_new_notes", read)
    desk.finder.read_new(time.time())
    assert desk.thinker.prompts == []


def test_disconnecting_the_last_mail_account_takes_the_yes_back(desk, monkeypatch):
    monkeypatch.setattr(google, "revoke", lambda kept: None)
    both = ["one@example.com", "two@example.com"]
    liveconfig.change(desk.config, lambda latest: setattr(latest, "google", both))
    assert allow(desk, "mail").status_code == 200
    assert keychain.load(secret_name(both[0])) is None
    for address, still in ((both[0], True), (both[1], False)):
        assert desk.web.post("/google/off", json={"account": address}).status_code == 200
        assert settings.load().todo_mail is still
    assert allow(desk, "mail").status_code == 400


# Turning it off while a look is under way


def texts(kind, number, account="one@example.com"):
    found = []
    for each in range(number):
        text = {"id": f"{kind}:{each}", "kind": kind, "about": "Made up", "text": f"text {kind} {each} of {account}"}
        if kind == "mail":
            text.update(account=account, **{"from": "Sam <sam@example.com>"})
        found.append(text)
    return found


def look(desk):
    """Look through what is new in another thread, as the daemon does."""
    thread = threading.Thread(target=desk.finder.read_new, args=(time.time(),), daemon=True)
    thread.start()
    return thread


def ended(thread):
    thread.join(20)
    return not thread.is_alive()


def turn_off_granola(desk):
    return allow(desk, "granola", False)


def disconnect_granola(desk):
    return desk.web.post("/granola/off")


@pytest.mark.parametrize("stop", [turn_off_granola, disconnect_granola])
def test_after_off_is_confirmed_only_the_batch_under_way_ends(desk, monkeypatch, stop):
    desk.web.post("/granola", json={"key": KEY})
    allow(desk, "granola")
    monkeypatch.setattr(desk.finder, "_new_notes", lambda now: (texts("granola", harvester.MAX_TEXTS * 3), []))
    desk.thinker.go_on.clear()
    thread = look(desk)
    assert desk.thinker.sent.wait(20)
    begun = time.monotonic()
    assert stop(desk).status_code == 200
    assert time.monotonic() - begun < 5, "it does not wait for the model"
    assert desk.web.get("/todos/settings").json()["sending"] == "granola"
    desk.thinker.go_on.set()
    assert ended(thread) and len(desk.thinker.prompts) == 1
    assert desk.web.get("/todos/settings").json()["sending"] is None
    assert desk.todos.looked_through("granola:0"), "what was sent is not sent again"
    assert not desk.todos.looked_through(f"granola:{harvester.MAX_TEXTS}"), "what was not sent is not called read"


def test_off_between_the_check_and_the_sending_stops_it(desk, monkeypatch):
    desk.web.post("/granola", json={"key": KEY})
    allow(desk, "granola")
    monkeypatch.setattr(desk.finder, "_new_notes", lambda now: (texts("granola", 20), []))
    original = harvester.todo.build_prompt

    def build(*args):
        # The latest moment before the texts are sent.
        assert allow(desk, "granola", False).json()["sending"] is None
        return original(*args)

    monkeypatch.setattr(harvester.todo, "build_prompt", build)
    assert desk.finder.read_new(time.time()) == []
    assert desk.thinker.prompts == [] and desk.finder.error is None


def test_mail_of_an_account_that_left_or_a_blocked_sender_is_dropped(desk, monkeypatch):
    monkeypatch.setattr(google, "revoke", lambda kept: None)
    both = ["one@example.com", "two@example.com"]
    liveconfig.change(desk.config, lambda latest: setattr(latest, "google", both))
    allow(desk, "mail")
    of_one, of_two = texts("mail", 10), texts("mail", 4, both[1])
    of_two[0]["from"] = "Ann <ann@example.com>"

    def read(now):
        assert desk.web.post("/google/off", json={"account": both[0]}).status_code == 200
        assert desk.web.post("/todos/settings", json={"block": "ann@example.com"}).status_code == 200
        return of_one + of_two, []

    monkeypatch.setattr(desk.finder, "_new_mail", read)
    desk.finder.read_new(time.time())
    assert len(desk.thinker.prompts) == 1
    prompt = desk.thinker.prompts[0]
    assert "of one@" not in prompt and "text mail 0 of" not in prompt and "text mail 3 of two@" in prompt


def test_a_model_that_fails_leaves_nothing_under_way(desk, monkeypatch):
    desk.web.post("/granola", json={"key": KEY})
    allow(desk, "granola")
    monkeypatch.setattr(desk.finder, "_new_notes", lambda now: (texts("granola", 1), []))

    def fail(prompt, schema):
        raise reasoners.ReasonerError("It broke.")

    monkeypatch.setattr(desk.thinker, "extract", fail)
    desk.finder.read_new(time.time())
    assert desk.finder.sending is None and desk.finder.error == "It broke."
    assert allow(desk, "granola", False).status_code == 200


def test_off_at_any_moment_lets_no_further_batch_begin(desk, monkeypatch):
    """Many times, at moments nobody chose."""
    desk.web.post("/granola", json={"key": KEY})
    monkeypatch.setattr(desk.finder, "_new_notes", lambda now: (texts("granola", harvester.MAX_TEXTS * 6), []))
    switch = lambda on: liveconfig.change(desk.config, lambda latest: setattr(latest, "todo_granola", on))  # noqa: E731
    for number in range(60):
        switch(True)
        desk.thinker.prompts.clear()
        thread = look(desk)
        time.sleep(number % 12 * 0.0005)
        switch(False)
        # In this order: a batch that begins to be counted twice does no harm, but none may be missed.
        under_way = desk.finder.sending is not None
        sent = len(desk.thinker.prompts)
        assert ended(thread)
        assert len(desk.thinker.prompts) <= sent + (1 if under_way else 0)
