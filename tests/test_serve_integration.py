"""The real daemon, client, status view and store together, over the real socket.

Only refresh and session_dirs are stand-ins, because collecting is not part of this group.
"""

import threading
import time

import pytest

from retep import config as settings
from retep import daemon, refresh
from retep.client import Client, RequestFailed
from retep.collectors import sessions
from retep.config import Config
from retep.models import Checkout, Fact, FoundProject


class Collected:
    """Stands in for refresh: stores one project per extra path, with a commit and a process."""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def refresh(self, config, store, session_dirs, when_found):
        self.entered.set()
        assert self.release.wait(10)
        now = time.time()
        found = []
        for path in config.extra:
            checkout = Checkout(path=path, is_main=True, last_active=0.0)
            found.append(FoundProject(str(path), "folder", path, None, [checkout]))
        running = []
        for project in store.sync_projects(found):
            commit = make_fact("git.commit", project.id, {"subject": "work", "at": now - 60}, now)
            store.replace_facts("git", project.id, [commit], None)
            store.replace_facts("docs", project.id, [], "unreadable")
            running.append(make_fact("process.running", project.id, {"pid": 4}, now))
        store.replace_facts("processes", None, running, None)
        store.set_refreshed(now)


def make_fact(kind, project_id, value, now):
    return Fact(f"{kind}:{project_id}:0", project_id, "test", kind, value, "test", now)


@pytest.fixture
def collected(short_home, monkeypatch):
    state = Collected()
    monkeypatch.setattr(refresh, "refresh", state.refresh)
    monkeypatch.setattr(sessions, "session_dirs", lambda codex, claude, since: [])
    return state


@pytest.fixture
def running_daemon(collected, monkeypatch):
    """Run serve() in a thread, and stop it afterwards."""
    settings.save(Config(roots=[], exclude=[]))
    servers = []
    make_server = daemon._make_server

    def capture(app):
        server = make_server(app)
        servers.append(server)
        return server

    monkeypatch.setattr(daemon, "_make_server", capture)
    thread = threading.Thread(target=daemon.serve, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not (servers and servers[0].started) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert servers and servers[0].started
    yield collected
    collected.release.set()
    servers[0].should_exit = True
    thread.join(10)
    assert not thread.is_alive()


def test_add_then_status_then_relink(running_daemon, tmp_path):
    client = Client()
    old = tmp_path / "app"
    old.mkdir()
    listed = client.post("/projects", {"path": str(old)})["projects"]
    assert listed[0]["name"] == "app"
    project_id = listed[0]["id"]

    view = client.post("/refresh")
    assert view["refreshed_at"] is not None
    assert view["active"][0]["name"] == "app"
    assert view["active"][0]["facts"][0]["value"]["subject"] == "work"
    assert view["project_names"][view["running"][0]["project_id"]] == "app"
    assert view["errors"][0]["message"] == "unreadable"

    # The folder moves: the old place is dropped from the settings and the new one added.
    settings.save(Config(roots=[], exclude=[]))
    new = old.rename(tmp_path / "renamed")
    client.post("/projects", {"path": str(new)})
    assert client.get("/status")["missing"] == ["app"]
    listed = client.post("/projects/relink", {"name": "app", "path": str(new)})["projects"]
    assert len(listed) == 1
    assert listed[0]["id"] == project_id
    assert listed[0]["path"] == str(new.resolve())


def test_status_answers_over_the_socket_during_a_refresh(collected, request):
    collected.release.clear()
    request.getfixturevalue("running_daemon")
    assert collected.entered.wait(5)
    started = time.monotonic()
    view = Client().get("/status")
    assert time.monotonic() - started < 1
    assert view["refreshing"] is True
    assert view["refreshed_at"] is None


def test_a_refusal_reaches_the_client_as_one_line(running_daemon):
    with pytest.raises(RequestFailed, match="^There is no project named nope.$"):
        Client().post("/projects/relink", {"name": "nope", "path": "/x"})
    with pytest.raises(RequestFailed, match="missing a field"):
        Client().post("/projects", {})
