import fcntl
import stat
import subprocess
import threading
import time
from dataclasses import asdict
from types import SimpleNamespace

import httpx
import pytest
from conftest import make_script
from fastapi.testclient import TestClient
from phone_stand_ins import install

from retep import config as settings
from retep import daemon, paths, refresh, refresher, status
from retep.collectors import sessions
from retep.config import Config
from retep.models import Checkout, Fact, FoundProject
from retep.reasoner import base as reasoners
from retep.todostore import TodoStore


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    """Replace refresh, session folders, build_status and keep_cited."""
    state = Fakes()
    monkeypatch.setattr(refresh, "refresh", state.refresh)
    monkeypatch.setattr(sessions, "session_dirs", lambda codex, claude, since: [])
    monkeypatch.setattr(status, "build_status", state.build_status)
    monkeypatch.setattr(reasoners, "keep_cited", fake_keep_cited)
    return state


class Fakes:
    def __init__(self):
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.error = None
        self.seen_extra = []
        self.active = []
        self.running = []
        self.names = {}

    def refresh(self, config, store, session_dirs, when_found):
        self.calls += 1
        self.when_found = when_found
        self.seen_extra.append(list(config.extra))
        self.entered.set()
        assert self.release.wait(10)
        if self.error is not None:
            raise self.error

    def build_status(self, store, config, now, refreshing, job_store=None):
        return status.StatusView(
            generated_at=now,
            refreshed_at=None,
            refreshing=refreshing,
            active=self.active,
            quiet=[],
            missing=[],
            moved={},
            running=self.running,
            errors=[],
            project_names=self.names,
        )


def fake_keep_cited(statements, facts):
    known = set()
    for fact in facts:
        known.add(fact.id)
    kept = []
    for statement in statements:
        if set(statement.fact_ids) & known:
            kept.append(statement)
    return kept


class FakeRunner:
    """Stands in for the real runner, and records how serve() treats it."""

    made = []
    start_error = None

    def __init__(self, store, jobs, config):
        self.store = store
        self.jobs = jobs
        self.config = config
        self.calls = []
        FakeRunner.made.append(self)

    def start(self):
        # Both databases must be open by now.
        self.store.projects()
        self.jobs.jobs()
        self.calls.append("start")
        if FakeRunner.start_error is not None:
            raise FakeRunner.start_error

    def close(self):
        self.store.projects()
        self.jobs.jobs()
        self.calls.append("close")

    def stop(self, job_id):
        self.calls.append("stop")


@pytest.fixture(autouse=True)
def fake_runner(monkeypatch):
    monkeypatch.setattr(FakeRunner, "made", [])
    monkeypatch.setattr(FakeRunner, "start_error", None)
    monkeypatch.setattr(daemon, "Runner", FakeRunner)
    install(monkeypatch, daemon)
    return FakeRunner


class FakeReasoner(reasoners.Reasoner):
    name = "codex"

    def __init__(self, statements=None, error=None):
        self.statements = statements or []
        self.error = error
        self.facts = None
        self.project_names = None

    def explain(self, facts, project_names):
        self.facts = facts
        self.project_names = project_names
        if self.error is not None:
            raise self.error
        return self.statements


def use_reasoner(monkeypatch, reasoner):
    monkeypatch.setitem(reasoners._reasoners, "codex", reasoner)


def make_client(store, config=None):
    if config is None:
        config = Config(roots=[], exclude=[])
    return TestClient(daemon.create_app(store, config))


def in_thread(function):
    result = []
    thread = threading.Thread(target=lambda: result.append(function()), daemon=True)
    thread.start()
    return thread, result


def make_fact(number, project_id, value=None):
    return Fact(
        id=f"git.commit:{project_id}:{number}",
        project_id=project_id,
        collector="git",
        kind="git.commit",
        value=value or {"subject": "work"},
        source="git log",
        observed_at=1.0,
    )


def add_projects(fakes, count):
    for number in range(count):
        project_id = f"id{number}"
        name = f"project{number}"
        fakes.names[project_id] = name
        view = status.ProjectView(
            name=name, kind="git", path="/x", last_active=100.0 - number,
            facts=[make_fact(0, project_id)],
        )
        fakes.active.append(view)


def test_health_and_status(store):
    client = make_client(store)
    assert client.get("/health").json()["ok"] is True
    answer = client.get("/status").json()
    assert answer["refreshed_at"] is None
    assert answer["refreshing"] is False


def test_health_says_which_agents_the_daemon_finds(store, tmp_path, monkeypatch):
    ran = tmp_path / "ran"
    make_script(tmp_path / "claude", f"touch {ran}")
    monkeypatch.setenv("PATH", str(tmp_path))
    client = make_client(store)
    assert client.get("/health").json()["agents"] == {"codex": False, "claude": True}
    claude = str((tmp_path / "claude").resolve())
    assert client.get("/health").json()["programs"] == {"codex": None, "claude": claude}
    # One that is installed later is found without a restart.
    make_script(tmp_path / "codex", f"touch {ran}")
    assert client.get("/health").json()["agents"] == {"codex": True, "claude": True}
    assert not ran.exists()


def test_status_returns_during_refresh(store, fakes):
    fakes.release.clear()
    client = make_client(store)
    thread, result = in_thread(lambda: client.post("/refresh"))
    assert fakes.entered.wait(5)
    started = time.monotonic()
    answer = client.get("/status")
    assert time.monotonic() - started < 1
    assert answer.json()["refreshing"] is True
    fakes.release.set()
    thread.join(5)
    assert result[0].status_code == 200
    assert result[0].json()["refreshing"] is False


def test_two_refreshes_share_one_run(store, fakes):
    fakes.release.clear()
    client = make_client(store)
    first, first_result = in_thread(lambda: client.post("/refresh"))
    assert fakes.entered.wait(5)
    second, second_result = in_thread(lambda: client.post("/refresh"))
    time.sleep(0.3)
    assert second.is_alive()
    fakes.release.set()
    first.join(5)
    second.join(5)
    assert first_result[0].status_code == 200
    assert second_result[0].status_code == 200
    assert fakes.calls == 1


def test_failed_refresh_answers_400_with_one_line(store, fakes):
    fakes.error = RuntimeError("disk\nfull")
    answer = make_client(store).post("/refresh")
    assert answer.status_code == 400
    assert answer.json()["detail"] == "The refresh failed: disk full"


def test_startup_and_periodic_refresh(store, fakes):
    config = Config(roots=[], exclude=[], refresh_seconds=0.05)
    with make_client(store, config):
        deadline = time.monotonic() + 5
        while fakes.calls < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert fakes.calls >= 3


def test_add_saves_an_extra_path_not_a_root(store, fakes, tmp_path):
    client = make_client(store)
    answer = client.post("/projects", json={"path": str(tmp_path)})
    assert answer.status_code == 200
    assert answer.json() == {"projects": []}
    client.post("/projects", json={"path": str(tmp_path)})
    saved = settings.load()
    assert saved.extra == [tmp_path.resolve()]
    assert saved.roots == []
    assert fakes.seen_extra[0] == [tmp_path.resolve()]


def test_add_keeps_edits_made_to_config_while_running(store, fakes, tmp_path):
    config = Config(roots=[tmp_path / "old-root"], exclude=[])
    settings.save(config)
    client = make_client(store, config)
    edited = Config(
        roots=[tmp_path / "new-root"],
        exclude=[tmp_path / "private"],
        refresh_seconds=60,
        active_days=3,
        extra=[tmp_path / "hand-added"],
    )
    settings.save(edited)
    folder = tmp_path / "added"
    folder.mkdir()
    assert client.post("/projects", json={"path": str(folder)}).status_code == 200
    edited.extra.append(folder.resolve())
    assert settings.load() == edited
    assert config == edited


def test_add_leaves_an_unreadable_config_alone(store, fakes, tmp_path):
    broken = paths.home() / "config.toml"
    broken.write_text("roots = [", encoding="utf-8")
    answer = make_client(store).post("/projects", json={"path": str(tmp_path)})
    assert answer.status_code == 400
    assert answer.json()["detail"].startswith("config.toml could not be read or saved")
    assert broken.read_text(encoding="utf-8") == "roots = ["
    assert fakes.calls == 0


def test_add_refuses_a_config_with_wrong_types(store, fakes, tmp_path):
    broken = paths.home() / "config.toml"
    broken.write_text("roots = [1]", encoding="utf-8")
    answer = make_client(store).post("/projects", json={"path": str(tmp_path)})
    assert answer.status_code == 400
    assert answer.json()["detail"].startswith("config.toml could not be read or saved")
    assert broken.read_text(encoding="utf-8") == "roots = [1]"
    assert fakes.calls == 0


def test_add_reports_a_config_that_cannot_be_saved(store, fakes, tmp_path, monkeypatch):
    def full_disk(config):
        raise OSError("No space left on device")

    monkeypatch.setattr(settings, "save", full_disk)
    config = Config(roots=[], exclude=[])
    answer = make_client(store, config).post("/projects", json={"path": str(tmp_path)})
    assert answer.status_code == 400
    assert "No space left on device" in answer.json()["detail"]
    assert config.extra == []
    assert fakes.calls == 0


def test_add_waits_for_a_refresh_that_sees_the_new_path(store, fakes, tmp_path):
    fakes.release.clear()
    client = make_client(store)
    first, _ = in_thread(lambda: client.post("/refresh"))
    assert fakes.entered.wait(5)
    second, result = in_thread(lambda: client.post("/projects", json={"path": str(tmp_path)}))
    time.sleep(0.3)
    fakes.release.set()
    first.join(5)
    second.join(5)
    assert result[0].status_code == 200
    assert fakes.seen_extra == [[], [tmp_path.resolve()]]


@pytest.mark.parametrize("body", [{"path": "relative"}, {"path": "/no/such/folder"}, {}])
def test_add_refuses_bad_requests(store, body):
    answer = make_client(store).post("/projects", json=body)
    assert answer.status_code == 400
    assert answer.json()["detail"]
    assert settings.load() is None


def test_projects_and_relink(store, tmp_path):
    checkout = Checkout(path=tmp_path / "app", is_main=True, last_active=1.0)
    found = FoundProject("key", "git", tmp_path / "app", None, [checkout])
    store.sync_projects([found])
    client = make_client(store)
    listed = client.get("/projects").json()["projects"]
    assert listed[0]["name"] == "app"
    assert listed[0]["checkouts"] == 1
    assert listed[0]["missing"] is False
    answer = client.post("/projects/relink", json={"name": "nope", "path": "/x"})
    assert answer.status_code == 400
    assert answer.json()["detail"] == "There is no project named nope."


def test_relink_refreshes_before_it_answers(store, fakes, tmp_path):
    for name in ["old", "new"]:
        checkout = Checkout(path=tmp_path / name, is_main=True, last_active=1.0)
        store.sync_projects([FoundProject(name, "git", tmp_path / name, None, [checkout])])
    client = make_client(store)
    body = {"name": "old", "path": str(tmp_path / "new")}
    answer = client.post("/projects/relink", json=body)
    assert answer.status_code == 200
    assert fakes.calls == 1
    store.sync_projects([])
    store.sync_projects([FoundProject("next", "git", tmp_path / "next", None, [])])
    fakes.error = RuntimeError("disk full")
    answer = client.post("/projects/relink", json={"name": "new", "path": str(tmp_path / "next")})
    assert answer.status_code == 400
    assert answer.json()["detail"] == (
        "The project was relinked, but the refresh failed: disk full"
    )


def test_hidden_projects_are_not_listed(store, tmp_path):
    store.sync_projects([FoundProject("key", "folder", tmp_path, None, [])])
    store.sync_projects([])
    assert make_client(store).get("/projects").json() == {"projects": [], "looking": False}


def test_projects_are_marked(store, tmp_path):
    server = make_client(store)
    refused = server.post("/projects/mark", json={"name": "nope", "active": True})
    assert refused.status_code == 400 and "nope" in refused.json()["detail"]
    assert server.post("/projects/mark", json={"name": "nope"}).status_code == 400
    path = tmp_path / "App"
    path.mkdir()
    checkout = Checkout(path=path, is_main=True, last_active=time.time())
    store.sync_projects([FoundProject(str(path), "git", path, None, [checkout])])
    marked = server.post("/projects/mark", json={"name": "app", "active": False})
    assert marked.json() == {"name": "App", "active": False} and list(store.marks().values()) == [False]


def test_session_folders_come_from_the_agents_own_homes(store, tmp_path, monkeypatch):
    asked = []

    def session_dirs(codex, claude, since):
        asked.append((codex, claude, since))
        return []

    monkeypatch.setattr(sessions, "session_dirs", session_dirs)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    make_client(store).post("/refresh")
    assert asked == [(tmp_path / "codex", tmp_path / "claude", 0.0)]


@pytest.fixture
def looks(monkeypatch, tmp_path):
    """Let a look find what is in looks.folders, once looks.release is set."""
    found = SimpleNamespace(folders=[], calls=0, entered=threading.Event(), release=threading.Event())
    found.release.set()

    def find_projects(config, store, session_dirs):
        found.calls += 1
        found.entered.set()
        assert found.release.wait(10)
        projects = []
        for folder in found.folders:
            folder.mkdir(exist_ok=True)
            checkouts = [Checkout(folder, True, 1.0)]
            projects.append(FoundProject(str(folder), "folder", folder, None, checkouts))
        return store.sync_projects(projects)

    monkeypatch.setattr(refresh, "find_projects", find_projects)
    return found


def names_in(answer):
    names = []
    for project in answer["projects"]:
        names.append(project["name"])
    return names


def test_the_first_list_waits_for_the_first_look(store, looks, tmp_path):
    looks.folders = [tmp_path / "app"]
    client = make_client(store)
    answer = client.get("/projects").json()
    assert names_in(answer) == ["app"] and answer["looking"] is False
    # From then on, a list needs no look.
    assert names_in(client.get("/projects").json()) == ["app"]
    assert looks.calls == 1


def test_an_empty_list_is_looked_for_once(store, looks):
    client = make_client(store)
    for _ in range(5):
        assert client.get("/projects").json() == {"projects": [], "looking": False}
    assert looks.calls == 1


def test_the_refresh_at_the_start_is_the_first_look(store, fakes, looks):
    fakes.release.clear()
    shared = refresher.Refresher(store, Config(roots=[], exclude=[]))
    refreshing, _ = in_thread(shared.run)
    assert fakes.entered.wait(5)
    waiting, over = in_thread(shared.wait_for_first_look)
    # Its projects are stored, but it still collects.
    fakes.when_found()
    waiting.join(5)
    assert over == [True] and refreshing.is_alive() and looks.calls == 0
    fakes.release.set()
    refreshing.join(5)


def test_requests_during_a_look_share_it(store, looks, monkeypatch):
    monkeypatch.setattr(refresher, "LOOK_SECONDS", 0.01)
    looks.release.clear()
    client = make_client(store)
    for _ in range(15):
        assert client.get("/projects").json() == {"projects": [], "looking": True}
    assert looks.entered.wait(5) and looks.calls == 1
    looks.release.set()


def test_an_unknown_name_has_at_most_one_look_at_a_time(store, looks, monkeypatch):
    monkeypatch.setattr(refresher, "LOOK_SECONDS", 0.01)
    looks.release.clear()
    shared = refresher.Refresher(store, Config(roots=[], exclude=[]))
    for _ in range(15):
        assert shared.look(lambda: False) is False
    assert looks.entered.wait(5) and looks.calls == 1
    monkeypatch.setattr(refresher, "LOOK_SECONDS", 10)
    looks.release.set()
    assert shared.look(lambda: False) is True
    # What a look in progress did not find may be newer than that, but nothing else piled up.
    assert looks.calls == 2


def test_a_look_that_fails_is_no_answer_of_its_own(store, monkeypatch):
    def fail(config, store, session_dirs):
        raise OSError("disk full")

    monkeypatch.setattr(refresh, "find_projects", fail)
    assert make_client(store).get("/projects").json() == {"projects": [], "looking": False}


def test_shutdown_stops_the_reasoner(store, monkeypatch):
    stopped = []
    reasoner = FakeReasoner()
    reasoner.stop = lambda: stopped.append(True)
    use_reasoner(monkeypatch, reasoner)
    with make_client(store):
        assert stopped == []
    assert stopped == [True]


def test_explain_sends_only_15_projects_and_keeps_cited(store, fakes, monkeypatch):
    add_projects(fakes, 17)
    running = make_fact(9, "id0")
    fakes.running = [running, make_fact(9, "id16")]
    reasoner = FakeReasoner(
        statements=[
            reasoners.Statement("cited", ["git.commit:id0:0"]),
            reasoners.Statement("invented", ["nope"]),
        ]
    )
    use_reasoner(monkeypatch, reasoner)
    answer = make_client(store).post("/explain").json()
    assert answer == {
        "statements": [{"text": "cited", "fact_ids": ["git.commit:id0:0"]}],
        "facts": [asdict(make_fact(0, "id0"))],
        "error": None,
    }
    assert len(reasoner.project_names) == 15
    assert "id15" not in reasoner.project_names
    sent = []
    for fact in reasoner.facts:
        sent.append(fact.id)
    assert len(sent) == 16
    assert running.id in sent
    assert "git.commit:id15:0" not in sent


def test_explain_redacts_facts(store, fakes, monkeypatch):
    add_projects(fakes, 1)
    secret = "sk-" + "a" * 30
    original = make_fact(1, "id0", {"subject": secret, "list": [secret], "n": 3})
    fakes.active[0].facts = [original]
    reasoner = FakeReasoner()
    use_reasoner(monkeypatch, reasoner)
    make_client(store).post("/explain")
    assert reasoner.facts[0].value == {"subject": "[redacted]", "list": ["[redacted]"], "n": 3}
    assert original.value["subject"] == secret


@pytest.mark.parametrize(
    "error, message",
    [
        (reasoners.ReasonerError("Codex is not installed."), "Codex is not installed."),
        (RuntimeError("boom"), "boom"),
    ],
)
def test_reasoner_failure_is_a_message_not_a_500(store, fakes, monkeypatch, error, message):
    add_projects(fakes, 1)
    use_reasoner(monkeypatch, FakeReasoner(error=error))
    answer = make_client(store).post("/explain")
    assert answer.status_code == 200
    assert answer.json() == {"statements": [], "facts": [], "error": message}


def start_serving(monkeypatch):
    servers = []
    make_server = daemon._make_server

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
    return servers[0], thread


def ask_health():
    transport = httpx.HTTPTransport(uds=str(paths.socket_path()))
    with httpx.Client(transport=transport, base_url="http://retep") as client:
        return client.get("/health").json()


def test_socket_is_private(short_home, monkeypatch):
    settings.save(Config(roots=[], exclude=[]))
    server, thread = start_serving(monkeypatch)
    try:
        assert stat.S_IMODE(paths.socket_path().stat().st_mode) == 0o600
        assert ask_health()["ok"] is True
    finally:
        server.should_exit = True
        thread.join(10)
    assert not thread.is_alive()
    assert not paths.socket_path().exists()


def test_a_sandboxed_agent_cannot_use_the_socket(short_home, monkeypatch):
    """With network access its sandbox lets it connect, although it may not read the folder."""
    settings.save(Config(roots=[], exclude=[]))
    server, thread = start_serving(monkeypatch)
    folder = short_home.resolve()
    ask = ["/usr/bin/curl", "-s", "-m", "5", "--unix-socket", str(folder / "retep.sock")]
    ask.append("http://retep/health")
    closed = f'(version 1)(allow default)(deny file-read* (subpath "{folder}"))'
    unrelated = '(version 1)(allow default)(deny file-read* (subpath "/nowhere"))'
    try:
        refused = subprocess.run(["/usr/bin/sandbox-exec", "-p", closed, *ask], capture_output=True)
        assert (refused.returncode != 0, refused.stdout) == (True, b"")
        answered = subprocess.run(["/usr/bin/sandbox-exec", "-p", unrelated, *ask], capture_output=True)
        assert b'"ok":true' in answered.stdout
        assert ask_health()["ok"] is True
    finally:
        server.should_exit = True
        thread.join(10)


def test_stale_socket_is_replaced_but_live_daemon_is_not(short_home, monkeypatch):
    settings.save(Config(roots=[], exclude=[]))
    stale = daemon.bind_socket(paths.socket_path())
    stale.close()
    assert paths.socket_path().exists()
    server, thread = start_serving(monkeypatch)
    try:
        with pytest.raises(SystemExit, match="already running"):
            daemon.serve()
        with pytest.raises(daemon.AlreadyRunning):
            daemon.bind_socket(paths.socket_path())
        assert ask_health()["ok"] is True
    finally:
        server.should_exit = True
        thread.join(10)


def test_daemon_that_is_still_starting_keeps_others_out(short_home, monkeypatch):
    def started(app):
        raise AssertionError("a second daemon started")

    monkeypatch.setattr(daemon, "_make_server", started)
    settings.save(Config(roots=[], exclude=[]))
    with open(short_home / "daemon.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="already running"):
            daemon.serve()
    assert not paths.socket_path().exists()


def test_serve_without_config_says_to_run_init(short_home):
    with pytest.raises(SystemExit, match="retep init"):
        daemon.serve()


def ask(path):
    transport = httpx.HTTPTransport(uds=str(paths.socket_path()))
    with httpx.Client(transport=transport, base_url="http://retep") as client:
        return client.get(path).json()


def test_serve_starts_the_runner_and_closes_it_without_stopping_jobs(
    short_home, monkeypatch, fake_runner
):
    settings.save(Config(roots=[], exclude=[]))
    server, thread = start_serving(monkeypatch)
    try:
        assert len(fake_runner.made) == 1
        runner = fake_runner.made[0]
        assert runner.calls == ["start"]
        assert ask("/jobs") == {"jobs": [], "project": None}
    finally:
        server.should_exit = True
        thread.join(10)
    assert not thread.is_alive()
    assert runner.calls == ["start", "close"]


def test_a_runner_that_cannot_start_is_closed_and_leaves_no_socket(short_home, fake_runner):
    settings.save(Config(roots=[], exclude=[]))
    fake_runner.start_error = RuntimeError("cannot settle jobs")
    with pytest.raises(RuntimeError, match="cannot settle jobs"):
        daemon.serve()
    assert fake_runner.made[0].calls == ["start", "close"]
    assert not paths.socket_path().exists()


def test_a_second_daemon_makes_no_runner(short_home, fake_runner):
    settings.save(Config(roots=[], exclude=[]))
    with open(short_home / "daemon.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="already running"):
            daemon.serve()
    assert fake_runner.made == []


def test_a_home_from_before_gets_its_lists_once(short_home, monkeypatch):
    """The lists that its to-dos are in, also deleted ones, become the person's own."""
    settings.save(Config(roots=[], exclude=[]))
    todos = TodoStore(paths.db_path())
    todos.move(todos.add("Water the plants", "Garden", 1.0)["id"], "deleted", 2.0)
    todos.add("Fix the fence", "Garden", 3.0)
    todos.add("Read the paper", "Research", 4.0)
    before = [todos.items("deleted"), todos.items()]
    saved = []
    save = settings.save
    monkeypatch.setattr(settings, "save", lambda config: (saved.append(config.lists), save(config)))

    def lists_after_a_start():
        with monkeypatch.context() as patch:
            server, thread = start_serving(patch)
            try:
                return ask("/todos")["lists"][1:-3]
            finally:
                server.should_exit = True
                thread.join(10)

    try:
        assert lists_after_a_start() == ["Research", "Garden", "Projects"]
        assert settings.load().lists == ["Research", "Garden", "Projects"] and len(saved) == 1
        assert [todos.items("deleted"), todos.items()] == before
        save(Config(roots=[], exclude=[], lists=[]))
        assert lists_after_a_start() == [] and settings.load().lists == [] and len(saved) == 1
    finally:
        todos.close()


def block_somebody(sender):
    """Change a setting that has nothing to do with lists."""
    transport = httpx.HTTPTransport(uds=str(paths.socket_path()))
    with httpx.Client(transport=transport, base_url="http://retep") as client:
        assert client.post("/todos/settings", json={"block": sender}).status_code == 200


def test_lists_that_could_not_be_saved_are_saved_with_the_next_change(short_home, monkeypatch, fake_runner):
    settings.save(Config(roots=[], exclude=[]))
    todos = TodoStore(paths.db_path())
    todos.add("Water the plants", "Garden", 1.0)
    todos.close()
    wanted = ["Research", "Garden", "Projects"]

    def full(config):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(settings, "save", full)
        server, thread = start_serving(monkeypatch)
    running = fake_runner.made[0].config
    try:
        assert settings.load().lists is None and ask("/todos")["lists"][1:-3] == wanted
        block_somebody("one@example.com")
        assert running.lists == settings.load().lists == ask("/todos")["lists"][1:-3] == wanted
        # The same when the person takes the line out of the file meanwhile.
        settings.save(Config(roots=[], exclude=[]))
        block_somebody("two@example.com")
        assert running.lists == settings.load().lists == ask("/todos")["lists"][1:-3] == wanted
        settings.save(Config(roots=[], exclude=[], lists=[]))
        block_somebody("three@example.com")
        assert running.lists == settings.load().lists == ask("/todos")["lists"][1:-3] == [], "emptied is not missing"
    finally:
        server.should_exit = True
        thread.join(10)
