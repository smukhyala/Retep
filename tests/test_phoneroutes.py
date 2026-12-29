import threading
import time

import pytest
from fastapi.testclient import TestClient
from phone_stand_ins import StandInAwake, StandInInbox, install

from retep import config as settings
from retep import daemon, paths, refresh
from retep.client import Client, DaemonUnavailable
from retep.collectors import sessions
from retep.config import Config

OFF = {"on": False, "folder": None, "error": None}


@pytest.fixture
def config(retep_home, tmp_path):
    made = Config(roots=[tmp_path / "old-root"], exclude=[])
    settings.save(made)
    return made


@pytest.fixture
def inbox(config):
    return StandInInbox(config=config)


@pytest.fixture
def awake(config):
    return StandInAwake(config=config)


@pytest.fixture
def client(store, config, inbox, awake):
    return TestClient(daemon.create_app(store, config, inbox=inbox, awake=awake))


def refused(answer):
    assert answer.status_code == 400
    detail = answer.json()["detail"]
    assert detail and "\n" not in detail
    return detail


def break_saving(monkeypatch, after=0):
    """Let saving fail once it has worked a number of times."""
    save = settings.save
    saved = []

    def failing(config):
        saved.append(config)
        if len(saved) > after:
            raise OSError("disk full")
        save(config)

    monkeypatch.setattr(settings, "save", failing)


def test_inbox_goes_on_and_off_and_is_saved(client, config, inbox, tmp_path):
    folder = str(tmp_path / "Retep")
    assert client.get("/inbox").json() == OFF
    on = {"on": True, "folder": folder, "error": None}
    assert client.post("/inbox", json={"folder": folder}).json() == on
    assert client.get("/inbox").json() == on
    assert settings.load().inbox == tmp_path / "Retep"
    assert config.inbox == tmp_path / "Retep"
    assert client.post("/inbox", json={"folder": None}).json() == OFF
    assert settings.load().inbox is None
    assert config.inbox is None
    assert inbox.used == [tmp_path / "Retep", None]


def test_a_folder_that_fails_is_not_saved(client, inbox, tmp_path):
    before = settings.file().read_text()
    inbox.broken[str(tmp_path)] = "iCloud Drive\nis away."
    detail = refused(client.post("/inbox", json={"folder": str(tmp_path)}))
    assert detail == "iCloud Drive is away."
    assert settings.file().read_text() == before
    assert client.get("/inbox").json() == OFF


@pytest.mark.parametrize("body", [{}, {"folder": 5}, {"folder": ""}, {"folder": "Retep"}])
def test_a_wrong_folder_is_refused_before_it_is_tried(client, inbox, body):
    refused(client.post("/inbox", json=body))
    assert inbox.used == []


@pytest.mark.parametrize("body", [{}, {"on": None}, {"on": "yes"}, {"on": 1}])
def test_awake_takes_only_true_or_false(client, config, body):
    refused(client.post("/awake", json=body))
    assert config.keep_awake is False


def test_changes_keep_edits_made_by_hand(client, config, tmp_path):
    edited = Config(roots=[tmp_path / "new-root"], exclude=[tmp_path / "x"], max_jobs=5)
    settings.save(edited)
    client.post("/inbox", json={"folder": str(tmp_path)})
    client.post("/awake", json={"on": True})
    edited.inbox = tmp_path
    edited.keep_awake = True
    assert settings.load() == edited
    assert config == edited


def test_an_inbox_removed_by_hand_is_shown_until_it_is_really_off(client, inbox, tmp_path):
    client.post("/inbox", json={"folder": str(tmp_path / "Retep")})
    edited = settings.load()
    edited.inbox = None
    settings.save(edited)
    # Another change takes the edit over, but does not put it back or hide what is in use.
    client.post("/awake", json={"on": True})
    assert settings.load().inbox is None
    assert client.get("/inbox").json()["on"] is True
    assert client.post("/inbox", json={"folder": None}).json() == OFF
    assert inbox.folder is None


def test_awake_is_saved_and_applied_at_once(client, config, awake):
    assert client.get("/awake").json() == {"on": False, "holding": False, "error": None}
    answer = client.post("/awake", json={"on": True}).json()
    assert answer == {"on": True, "holding": True, "error": None}
    assert awake.calls == ["wake"]
    assert settings.load().keep_awake is True
    client.post("/awake", json={"on": False})
    assert awake.holding is False
    assert settings.load().keep_awake is False


def test_broken_settings_are_left_alone_and_nothing_is_tried(client, inbox, config, tmp_path):
    settings.file().write_text("roots = 5")
    for path, body in [
        ("/inbox", {"folder": str(tmp_path)}),
        ("/inbox", {"folder": None}),
        ("/awake", {"on": True}),
    ]:
        detail = refused(client.post(path, json=body))
        assert detail.startswith("config.toml could not be read or saved")
    assert settings.file().read_text() == "roots = 5"
    assert inbox.used == []
    assert config.keep_awake is False


def test_a_failed_save_goes_back_to_the_earlier_folder(client, inbox, monkeypatch, tmp_path):
    earlier = str(tmp_path / "earlier")
    client.post("/inbox", json={"folder": earlier})
    break_saving(monkeypatch)
    assert "disk full" in refused(client.post("/inbox", json={"folder": str(tmp_path / "new")}))
    assert inbox.folder == tmp_path / "earlier"
    # If the earlier one is away too, the inbox still goes on trying that one.
    inbox.broken[earlier] = "away"
    refused(client.post("/inbox", json={"folder": str(tmp_path / "new")}))
    assert inbox.folder == tmp_path / "earlier"


def test_a_failed_save_leaves_an_inbox_that_was_off_off(client, inbox, monkeypatch, tmp_path):
    break_saving(monkeypatch)
    refused(client.post("/inbox", json={"folder": str(tmp_path)}))
    assert inbox.used == [tmp_path, None]


def test_a_folder_that_fails_writes_no_settings_file(client, inbox, tmp_path):
    settings.file().unlink()
    inbox.broken[str(tmp_path)] = "away"
    refused(client.post("/inbox", json={"folder": str(tmp_path)}))
    assert not settings.file().exists()


def test_off_that_cannot_be_saved_changes_nothing(client, inbox, config, monkeypatch, tmp_path):
    client.post("/inbox", json={"folder": str(tmp_path)})
    break_saving(monkeypatch)
    refused(client.post("/inbox", json={"folder": None}))
    assert inbox.folder == tmp_path
    assert config.inbox == tmp_path


def test_status_lists_an_inbox_error(client, inbox):
    assert client.get("/status").json()["errors"] == []
    inbox.error = "iCloud Drive is away."
    error = client.get("/status").json()["errors"][0]
    assert error["collector"] == "inbox"
    assert error["project_id"] is None
    assert error["message"] == "iCloud Drive is away."


@pytest.fixture
def serve(short_home, monkeypatch):
    """Return a function that runs the real daemon with stand-ins, and one that ends it."""
    monkeypatch.setattr(refresh, "refresh", lambda config, store, session_dirs, when_found: None)
    monkeypatch.setattr(sessions, "session_dirs", lambda codex, claude, since: [])
    install(monkeypatch, daemon)
    settings.save(Config(roots=[], exclude=[]))
    make_server = daemon._make_server
    running = []

    def start():
        servers = []

        def capture(app):
            servers.append(make_server(app))
            return servers[0]

        monkeypatch.setattr(daemon, "_make_server", capture)
        thread = threading.Thread(target=daemon.serve, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not (servers and servers[0].started) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert servers and servers[0].started
        running.append((servers[0], thread))

    def stop():
        while running:
            server, thread = running.pop()
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()

    yield start, stop
    for inbox in StandInInbox.made:
        inbox.release.set()
    stop()


def test_settings_survive_restart(serve, tmp_path):
    start, stop = serve
    start()
    Client().post("/inbox", {"folder": str(tmp_path)})
    Client().post("/awake", {"on": True})
    stop()
    start()
    assert Client().get("/inbox")["folder"] == str(tmp_path)
    assert Client().get("/awake") == {"on": True, "holding": True, "error": None}
    stop()
    assert len(StandInInbox.made) == 2
    for made in StandInInbox.made:
        assert made.calls == ["start", "close"]
    for made in StandInAwake.made:
        assert made.calls[0] == "start" and made.calls[-1] == "close"


def test_a_folder_that_hangs_stops_neither_status_nor_shutdown(serve, monkeypatch, tmp_path):
    monkeypatch.setattr(daemon, "SHUTDOWN_WAIT", 1)
    start, stop = serve
    start()
    inbox = StandInInbox.made[0]
    inbox.release.clear()
    trouble = []

    def turn_on():
        try:
            Client().post("/inbox", {"folder": str(tmp_path)})
        except Exception as error:
            trouble.append(error)

    asking = threading.Thread(target=turn_on, daemon=True)
    asking.start()
    assert inbox.entered.wait(5)
    started = time.monotonic()
    assert Client().get("/status")["errors"] == []
    assert Client().get("/awake")["on"] is False
    assert time.monotonic() - started < 1
    stop()
    assert time.monotonic() - started < 5
    asking.join(5)
    assert len(trouble) == 1
    assert not paths.socket_path().exists()
    assert settings.load().inbox is None
    with pytest.raises(DaemonUnavailable):
        Client().get("/inbox")
