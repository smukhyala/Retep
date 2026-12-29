import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import psutil
import pytest

import retep.refresh
from conftest import git, make_repo
from retep.collectors import base as collectors_base
from retep.collectors.docs import DocsCollector
from retep.collectors.files import FilesCollector
from retep.collectors.base import MachineCollector, ProjectCollector, register
from retep.collectors.sessions import session_dirs
from retep.config import Config
from retep.gitio import GitError
from retep.models import Checkout, Fact, FoundProject
from retep.refresh import refresh
from retep.store import Store


class FakeProjectCollector(ProjectCollector):
    def __init__(self, name, action=None, text="hello"):
        self.name = name
        self.action = action
        self.text = text

    def collect(self, project, context):
        if self.action is not None:
            self.action(project)
        fact_id = f"{self.name}:{project.id}:0"
        value = {"text": self.text}
        return [Fact(fact_id, project.id, self.name, self.name, value, "test", context.now)]


class FakeMachineCollector(MachineCollector):
    def __init__(self, name, action=None):
        self.name = name
        self.action = action

    def collect(self, context):
        if self.action is not None:
            self.action(None)
        facts = []
        for project in context.projects:
            fact_id = f"{self.name}:{project.id}:0"
            value = {"name": project.name}
            facts.append(
                Fact(fact_id, project.id, self.name, self.name, value, "test", context.now)
            )
        return facts


def time_out(project):
    raise GitError("git status timed out after 10 s")


@pytest.fixture
def empty_registry(monkeypatch):
    monkeypatch.setattr(collectors_base, "_collectors", {})


def fake_discovery(monkeypatch, paths):
    found = []
    for path in paths:
        checkouts = [Checkout(path=path, is_main=True, last_active=1.0)]
        found.append(FoundProject(str(path), "folder", path, None, checkouts))

    def discover(config, session_dirs):
        return found

    monkeypatch.setattr(retep.refresh, "discover", discover)


def run(store):
    refresh(Config(roots=[], exclude=[]), store, [])


def test_a_look_finds_projects_without_collecting(store, tmp_path, monkeypatch, empty_registry):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    register(FakeProjectCollector("alpha"))
    found = retep.refresh.find_projects(Config(roots=[], exclude=[]), store, [])
    assert [project.name for project in found] == [project.name for project in store.projects()] == ["one"]
    assert store.facts() == [] and store.refreshed_at() is None


def kinds(store):
    result = []
    for fact in store.facts():
        result.append(fact.kind)
    return sorted(result)


def test_passes_config_and_session_folders_to_discovery(
    store, tmp_path, monkeypatch, empty_registry
):
    calls = []

    def discover(config, session_dirs):
        calls.append((config, session_dirs))
        return []

    monkeypatch.setattr(retep.refresh, "discover", discover)
    config = Config(roots=[tmp_path], exclude=[])
    refresh(config, store, [tmp_path / "session"])
    assert calls == [(config, [tmp_path / "session"])]


def test_stores_facts_of_every_collector_and_project(
    store, tmp_path, monkeypatch, empty_registry
):
    fake_discovery(monkeypatch, [tmp_path / "one", tmp_path / "two"])
    register(FakeProjectCollector("alpha"))
    register(FakeMachineCollector("beta"))
    before = time.time()
    run(store)
    assert kinds(store) == ["alpha", "alpha", "beta", "beta"]
    assert store.errors() == []
    assert store.refreshed_at() >= before


def test_one_hanging_collector_does_not_block_others(
    store, tmp_path, monkeypatch, empty_registry
):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    register(FakeProjectCollector("broken", time_out))
    register(FakeProjectCollector("fine"))
    register(FakeMachineCollector("machine"))
    run(store)
    assert kinds(store) == ["fine", "machine"]
    errors = store.errors()
    assert len(errors) == 1
    assert errors[0].collector == "broken"
    assert errors[0].project_id == store.projects()[0].id
    assert "timed out" in errors[0].message
    assert store.refreshed_at() is not None


def test_collectors_run_at_the_same_time(store, tmp_path, monkeypatch, empty_registry):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    barrier = threading.Barrier(2, timeout=5)

    def meet(project):
        barrier.wait()

    register(FakeProjectCollector("first", meet))
    register(FakeMachineCollector("second", meet))
    run(store)
    assert store.errors() == []
    assert kinds(store) == ["first", "second"]


def test_failure_keeps_old_facts_and_success_clears_the_error(
    store, tmp_path, monkeypatch, empty_registry
):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    collector = FakeProjectCollector("alpha")
    register(collector)
    run(store)
    collector.action = time_out
    run(store)
    assert kinds(store) == ["alpha"]
    assert len(store.errors()) == 1
    collector.action = None
    run(store)
    assert store.errors() == []


def test_error_messages_are_one_redacted_line(store, tmp_path, monkeypatch, empty_registry):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    secret = "sk-" + "a" * 40

    def leak(project):
        raise RuntimeError("bad key " + secret + "\nsecond line")

    def silent(project):
        raise NotImplementedError

    register(FakeProjectCollector("leaky", leak))
    register(FakeMachineCollector("silent", silent))
    run(store)
    messages = {}
    for error in store.errors():
        messages[error.collector] = error.message
    assert messages["leaky"] == "bad key [redacted]"
    assert messages["silent"] == "NotImplementedError"


def test_fact_text_is_redacted(store, tmp_path, monkeypatch, empty_registry):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    secret = "ghp_" + "a" * 36
    register(FakeProjectCollector("alpha", text="key " + secret))
    run(store)
    assert store.facts()[0].value == {"text": "key [redacted]"}


def test_nested_values_and_sources_are_redacted(store, tmp_path, monkeypatch, empty_registry):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    secret = "ghp_" + "a" * 36

    class Leaky(FakeProjectCollector):
        def collect(self, project, context):
            facts = super().collect(project, context)
            facts[0].value = {"list": [{"deep": secret}], "tuple": (secret,)}
            facts[0].source = "/logs/" + secret
            return facts

    register(Leaky("alpha"))
    run(store)
    fact = store.facts()[0]
    assert fact.value == {"list": [{"deep": "[redacted]"}], "tuple": ["[redacted]"]}
    assert fact.source == "/logs/[redacted]"


def test_unstorable_facts_are_recorded_as_an_error(
    store, tmp_path, monkeypatch, empty_registry
):
    fake_discovery(monkeypatch, [tmp_path / "one"])
    register(FakeProjectCollector("unstorable", text=object()))
    register(FakeProjectCollector("fine"))
    run(store)
    assert kinds(store) == ["fine"]
    assert store.errors()[0].collector == "unstorable"


def snapshot(folder: Path) -> dict:
    result = {}
    for path in sorted(folder.rglob("*")):
        digest = None
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result[str(path.relative_to(folder))] = digest
    return result


class FakeAgentProcess:
    """Stands for a running agent, so the test does not look at this Mac's processes."""

    pid = 11

    def __init__(self, folder):
        self.folder = folder

    def name(self):
        return "codex"

    def create_time(self):
        return time.time()

    def cwd(self):
        return str(self.folder)


def write_codex_session(name, folder):
    path = Path.home() / ".codex/sessions/2026/12/21" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"type": "session_meta", "payload": {"cwd": str(folder)}}
    path.write_text(json.dumps(record) + "\n")


def test_refresh_leaves_projects_untouched(store, tmp_path, monkeypatch):
    """Real discovery and every real collector, over temporary projects and sessions."""
    root = tmp_path / "projects"
    project = make_repo(root / "demo")
    (project / "TASKS.md").write_text("- [ ] write the report\n")
    (project / "train.log").write_text("epoch 1\n")
    side = root / "demo-side"
    git(project, "worktree", "add", "--quiet", "-b", "side", str(side))
    (side / "new.txt").write_text("uncommitted\n")
    scratch = root / "scratch"
    scratch.mkdir()
    write_codex_session("side.jsonl", side)
    write_codex_session("scratch.jsonl", scratch)
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([FakeAgentProcess(side)]))
    # A changed time on an unchanged file tempts git status to rewrite its index.
    os.utime(project / "README.md", (time.time() - 60, time.time() - 60))
    before = snapshot(root)

    config = Config(roots=[root], exclude=[])
    folders = session_dirs(Path.home() / ".codex", Path.home() / ".claude", 0.0)
    refresh(config, store, folders)

    assert snapshot(root) == before
    assert store.errors() == []
    ids = {}
    for found in store.projects():
        ids[found.name] = found.id
    assert sorted(ids) == ["demo", "scratch"]
    values = {}
    for fact in store.facts():
        values.setdefault((fact.project_id, fact.kind), []).append(fact.value)
    demo = ids["demo"]
    head = values[(demo, "git.head")][0]
    assert head["branch"] == "main"
    assert head["dirty"] == 2
    assert head["worktrees"] == 1
    worktree = values[(demo, "git.worktree")][0]
    assert worktree["branch"] == "side"
    assert worktree["dirty"] == 1
    assert values[(demo, "git.commit")][0]["subject"] == "Initial commit"
    assert values[(demo, "docs.task")][0]["text"] == "write the report"
    assert values[(demo, "files.output")][0]["path"] == "train.log"
    # Work in a linked worktree belongs to its repository's project.
    assert values[(demo, "session.recent")][0]["folder"] == str(side)
    assert values[(demo, "process.running")][0]["agent"] == "codex"
    # A folder known only from a session is a project, and has no git facts.
    assert (ids["scratch"], "session.recent") in values
    assert (ids["scratch"], "git.head") not in values


def test_characters_that_utf8_cannot_hold_are_replaced(
    store, tmp_path, monkeypatch, empty_registry
):
    fake_discovery(monkeypatch, [tmp_path / "one"])

    def fail(project):
        raise RuntimeError("bad \udc80 name")

    register(FakeProjectCollector("alpha", text="a\udc80b"))
    register(FakeProjectCollector("beta", fail))
    run(store)
    assert store.facts()[0].value == {"text": "a?b"}
    assert store.errors()[0].message == "bad ? name"


def test_unreadable_root_is_a_problem_and_hides_nothing(store, tmp_path, monkeypatch):
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([]))
    root = tmp_path.resolve() / "projects"
    make_repo(root / "app")
    away = root.with_name("disconnected")
    config = Config(roots=[root, tmp_path / "never made"], exclude=[])
    refresh(config, store, [])
    assert store.errors() == []

    root.chmod(0)
    try:
        refresh(config, store, [])
    finally:
        root.chmod(0o700)
    for attempt in ["not permitted", "not connected"]:
        assert store.projects()[0].missing is False and store.projects()[0].hidden is False
        assert len(store.errors()) == 1
        error = store.errors()[0]
        assert (error.collector, error.project_id) == ("discovery", None)
        assert error.message == f"cannot read {root}"
        if attempt == "not permitted":
            root.rename(away)
            refresh(config, store, [])

    away.rename(root)
    refresh(config, store, [])
    assert store.errors() == []


@pytest.mark.parametrize("mode", [0, 0o100])
def test_project_in_an_unreadable_folder_keeps_its_state_and_is_a_problem(
    store, tmp_path, monkeypatch, mode
):
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([]))
    root = tmp_path.resolve() / "projects"
    make_repo(root / "group" / "app")
    make_repo(root / "group" / "old")
    make_repo(root / "other")
    config = Config(roots=[root], exclude=[root / "group" / "old"])
    refresh(config, store, [])
    before = store.projects()

    (root / "group").chmod(mode)
    try:
        refresh(config, store, [])
    finally:
        (root / "group").chmod(0o700)
    assert store.projects() == before
    messages = []
    for error in store.errors():
        messages.append((error.collector, error.project_id, error.message))
    assert messages == [("discovery", None, f"cannot read {root / 'group'}")]

    # One that can be looked at but is no longer discovered is only hidden.
    config.exclude.append(root / "group" / "app")
    refresh(config, store, [])
    assert store.errors() == []
    assert store.projects()[0].hidden is True


def test_disconnected_root_typed_in_another_letter_case_hides_nothing(
    store, tmp_path, monkeypatch
):
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([]))
    root = tmp_path.resolve() / "projects"
    make_repo(root / "app")
    typed = root.with_name("PROJECTS")
    if not typed.exists():
        pytest.skip("this disk tells letter case apart")
    config = Config(roots=[typed], exclude=[])
    refresh(config, store, [])
    before = store.projects()
    root.rename(root.with_name("disconnected"))

    refresh(config, store, [])

    assert store.projects() == before
    assert store.errors()[0].message == f"cannot read {typed}"


def test_closed_store_ends_the_refresh_without_running_the_rest(
    tmp_path, monkeypatch, empty_registry, retep_home
):
    folders = []
    for number in range(100):
        folders.append(tmp_path / str(number))
    fake_discovery(monkeypatch, folders)
    opened = Store(retep_home / "closing.db")
    calls = []

    def close(project):
        calls.append(project.id)
        opened.close()
        time.sleep(0.02)

    register(FakeProjectCollector("alpha", close))
    with pytest.raises(sqlite3.ProgrammingError):
        run(opened)
    assert len(calls) < 50


def test_heavy_collectors_run_two_at_a_time(store, tmp_path, monkeypatch, empty_registry):
    paths = []
    for number in range(8):
        paths.append(tmp_path / str(number))
    fake_discovery(monkeypatch, paths)
    assert FilesCollector.heavy and DocsCollector.heavy
    lock = threading.Lock()
    running = []
    most = []

    def work(project):
        with lock:
            running.append(project.id)
            most.append(len(running))
        time.sleep(0.02)
        with lock:
            running.remove(project.id)

    for name in ["files", "docs"]:
        collector = FakeProjectCollector(name, work)
        collector.heavy = True
        register(collector)
    run(store)
    assert store.errors() == []
    assert max(most) == 2
