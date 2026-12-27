"""A yes to sending text to a model ends with the connection it was given for. All accounts and notes are made up."""

import threading
import time

import pytest
from fastapi.testclient import TestClient
from test_today import KEY, notes_api  # noqa: F401

from retep import config as settings
from retep import (
    connectcommands,
    daemon,
    google,
    granola,
    harvester,
    keychain,
    liveconfig,
)
from retep.collectors.granola import SECRET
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
    # The same key again is no new connection.
    assert desk.web.post("/granola", json={"key": KEY}).json()["auto_ended"] is False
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


OTHER = "grn_OTHER-SECRET"


@pytest.fixture
def any_key(monkeypatch):
    """Granola accepts both made-up keys, and no one can tell whose they are."""
    monkeypatch.setattr(granola.Granola, "notes", lambda self, now: [])


@pytest.fixture
def agreed(desk, any_key):
    desk.web.post("/granola", json={"key": KEY})
    assert allow(desk, "granola").status_code == 200
    return desk


def test_another_key_ends_the_yes_before_it_is_saved(agreed, monkeypatch):
    real = keychain.save
    seen = []

    def save(name, value):
        seen.append((agreed.config.todo_granola, settings.load().todo_granola, keychain.load(name)))
        real(name, value)

    monkeypatch.setattr(keychain, "save", save)
    answer = agreed.web.post("/granola", json={"key": OTHER})
    assert answer.status_code == 200 and answer.json()["auto_ended"] is True
    assert seen == [(False, False, KEY)], "at that moment the old key was still the one in use"
    assert keychain.load(SECRET) == OTHER and settings.load().granola and not settings.load().todo_granola
    assert OTHER not in answer.text
    monkeypatch.setattr(agreed.finder, "_new_notes", lambda now: (texts("granola", 2), []))
    agreed.finder.read_new(time.time())
    assert agreed.thinker.prompts == []
    # A yes for the new one counts.
    assert allow(agreed, "granola").status_code == 200
    agreed.finder.read_new(time.time())
    assert len(agreed.thinker.prompts) == 1


def test_a_key_that_cannot_be_compared_ends_the_yes(agreed, monkeypatch):
    def fail(name):
        raise keychain.KeychainError("The Keychain is locked.")

    with monkeypatch.context() as patch:
        patch.setattr(keychain, "load", fail)
        assert agreed.web.post("/granola", json={"key": KEY}).json()["auto_ended"] is True
    assert not settings.load().todo_granola


def test_a_key_that_granola_refuses_changes_nothing(agreed, monkeypatch):
    def refuse(self, now):
        raise granola.GranolaError("Granola does not accept the key.")

    monkeypatch.setattr(granola.Granola, "notes", refuse)
    assert agreed.web.post("/granola", json={"key": OTHER}).status_code == 400
    assert keychain.load(SECRET) == KEY and settings.load().todo_granola


@pytest.mark.parametrize("step", ["yes", "key"])
def test_a_key_change_that_fails_never_leaves_a_new_key_with_the_old_yes(agreed, monkeypatch, step):
    def fail(*args):
        raise (OSError if step == "yes" else keychain.KeychainError)("It cannot be saved.")

    with monkeypatch.context() as patch:
        patch.setattr(settings if step == "yes" else keychain, "save", fail)
        answer = agreed.web.post("/granola", json={"key": OTHER})
    assert answer.status_code == 400 and OTHER not in answer.text
    assert keychain.load(SECRET) == KEY, "the old key is still the one in use"
    if step == "yes":
        assert agreed.config.todo_granola and "turned off" not in answer.text
    else:
        assert not settings.load().todo_granola and "was turned off before that" in answer.text


def test_a_restart_keeps_the_yes(agreed):
    again = settings.load()
    assert again.granola and again.todo_granola
    settings.save(again)
    assert settings.load().todo_granola


@pytest.mark.parametrize("yes_again", [False, True])
def test_notes_of_the_old_key_do_not_follow_a_key_change(agreed, monkeypatch, yes_again):
    """Also if the person says yes for the new key while the old notes still wait."""
    monkeypatch.setattr(agreed.finder, "_new_notes", lambda now: (texts("granola", harvester.MAX_TEXTS * 3), []))
    agreed.thinker.go_on.clear()
    thread = look(agreed)
    assert agreed.thinker.sent.wait(20)
    begun = time.monotonic()
    assert agreed.web.post("/granola", json={"key": OTHER}).json()["auto_ended"] is True
    assert time.monotonic() - begun < 5, "it does not wait for the model"
    assert agreed.web.get("/todos/settings").json()["sending"] == "granola", "the person can be told"
    if yes_again:
        assert allow(agreed, "granola").status_code == 200
    agreed.thinker.go_on.set()
    assert ended(thread) and len(agreed.thinker.prompts) == 1
    assert not agreed.todos.looked_through(f"granola:{harvester.MAX_TEXTS}")


class Pause:
    """Holds a step up until it is told to go on, and can let it fail then."""

    def __init__(self, monkeypatch, where, name, error=None):
        self.reached, self.go_on = threading.Event(), threading.Event()
        real = getattr(where, name)

        def step(*args):
            self.reached.set()
            assert self.go_on.wait(20)
            if error is not None:
                raise error
            return real(*args)

        monkeypatch.setattr(where, name, step)


def in_background(work):
    answers = []
    thread = threading.Thread(target=lambda: answers.append(work()), daemon=True)
    thread.start()
    return thread, answers


@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("fails", [False, True])
def test_a_yes_while_the_key_is_saved_is_refused(desk, any_key, monkeypatch, before, fails):
    """It could be meant for the old key, or stay for the new one."""
    desk.web.post("/granola", json={"key": KEY})
    if before:
        allow(desk, "granola")
    keys = []

    def read(now):
        keys.append(keychain.load(SECRET))
        return texts("granola", 2), []

    monkeypatch.setattr(desk.finder, "_new_notes", read)
    with monkeypatch.context() as patch:
        pause = Pause(patch, keychain, "save", keychain.KeychainError("It is locked.") if fails else None)
        thread, answers = in_background(lambda: desk.web.post("/granola", json={"key": OTHER}))
        assert pause.reached.wait(20)
        asked = allow(desk, "granola")
        assert asked.status_code == 400 and "Try again in a moment" in asked.json()["detail"]
        # Not even by hand, with another setting changed at that moment.
        by_hand = settings.load()
        by_hand.todo_granola = True
        settings.save(by_hand)
        assert allow(desk, "jobs", False).status_code == 200
        assert not desk.config.todo_granola and not settings.load().todo_granola
        desk.finder.read_new(time.time())
        assert keys == [] and desk.thinker.prompts == []
        pause.go_on.set()
        assert ended(thread)
    assert answers[0].status_code == (400 if fails else 200)
    assert keychain.load(SECRET) == (KEY if fails else OTHER)
    assert not desk.config.todo_granola and not settings.load().todo_granola
    desk.finder.read_new(time.time())
    assert desk.thinker.prompts == []
    # Now it is clear which key a yes is for.
    assert allow(desk, "granola").status_code == 200
    desk.finder.read_new(time.time())
    assert keys == [KEY if fails else OTHER] and len(desk.thinker.prompts) == 1


def test_notes_being_read_with_the_old_key_are_dropped_under_a_new_yes(agreed, monkeypatch):
    first = [True]

    def read(now):
        if not first:
            return [], []
        first.clear()
        found = texts("granola", 2)
        # The key changes, and the person says yes to the new one, before the reading ends.
        assert agreed.web.post("/granola", json={"key": OTHER}).status_code == 200
        assert allow(agreed, "granola").status_code == 200
        return found, []

    monkeypatch.setattr(agreed.finder, "_new_notes", read)
    agreed.finder.read_new(time.time())
    assert agreed.config.todo_granola and agreed.thinker.prompts == []
    assert not agreed.todos.looked_through("granola:0")


def test_a_yes_while_granola_is_disconnected_is_refused(agreed, monkeypatch):
    with monkeypatch.context() as patch:
        pause = Pause(patch, keychain, "delete")
        thread, answers = in_background(lambda: agreed.web.post("/granola/off"))
        assert pause.reached.wait(20)
        assert allow(agreed, "granola").status_code == 400
        pause.go_on.set()
        assert ended(thread) and answers[0].status_code == 200
    assert not settings.load().todo_granola and not settings.load().granola


def test_a_yes_and_a_key_change_at_any_moment(agreed):
    """Many times: whatever comes first, a yes that stays was given after the new key was active."""
    keys = [OTHER, KEY]
    for number in range(40):
        agreed.web.post("/todos/settings", json={"name": "granola", "on": True})
        thread, answers = in_background(lambda: agreed.web.post("/granola", json={"key": keys[number % 2]}))
        time.sleep(number % 10 * 0.0005)
        keychain_before = keychain.load(SECRET)
        said_yes = allow(agreed, "granola").status_code == 200
        assert ended(thread) and answers[0].status_code == 200
        if settings.load().todo_granola:
            assert said_yes and keychain.load(SECRET) == keys[number % 2]
        assert keychain_before in (KEY, OTHER)


def test_the_person_is_told_that_the_yes_ended(monkeypatch, capsys):
    class Answers:
        def post(self, path, body=None, timeout=0):
            return {"connected": True, "error": None, "notes": [], "auto_ended": self.ended}

        def get(self, path, timeout=0):
            return {"sending": "granola"}

    monkeypatch.setattr(connectcommands.client, "Client", Answers)
    monkeypatch.setattr(connectcommands.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(connectcommands.getpass, "getpass", lambda prompt: OTHER)
    for Answers.ended in (True, False):
        assert connectcommands.run_connect_granola([], False) == 0
        said = " ".join(capsys.readouterr().out.split())
        assert ("may be of another account" in said and "retep todo auto granola on" in said) is Answers.ended
        assert ("already on its way" in said) is Answers.ended and OTHER not in said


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
