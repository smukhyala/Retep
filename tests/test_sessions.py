import json
import os
import time
from pathlib import Path

import pytest
from conftest import make_context, make_project

from retep.collectors import base
from retep.collectors.sessions import SessionsCollector, session_dirs
from retep.config import Config
from retep.models import Checkout

DAY = 86400


@pytest.fixture
def homes(tmp_path):
    return tmp_path / "codex", tmp_path / "claude"


def folder(path):
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def write(path, lines, at=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ""
    for line in lines:
        if type(line) is str:
            text += line + "\n"
        else:
            text += json.dumps(line) + "\n"
    path.write_text(text, encoding="utf-8")
    if at is not None:
        os.utime(path, (at, at))
    return path


def codex_session(codex_home, name, cwd, at=None):
    meta = {"type": "session_meta", "payload": {"cwd": str(cwd)}}
    message = {"type": "response_item", "payload": {"text": "codex secret words"}}
    return write(codex_home / "sessions/2026/12/21" / name, [meta, message], at)


def claude_session(claude_home, name, cwd, at=None):
    first = {"type": "summary", "summary": "claude secret words"}
    second = {"type": "user", "cwd": str(cwd), "message": "claude secret words"}
    return write(claude_home / "projects/-some-folder" / name, [first, second], at)


def collect(homes, projects, config=None):
    collector = SessionsCollector(codex_home=homes[0], claude_home=homes[1])
    return collector.collect(make_context(projects, config=config))


def test_codex_and_claude_sessions_map_to_projects(tmp_path, homes):
    first = folder(tmp_path / "first")
    second = folder(tmp_path / "second")
    now = time.time()
    codex_file = codex_session(homes[0], "a.jsonl", folder(first / "src"), now - 100)
    claude_session(homes[1], "b.jsonl", second, now - 200)
    codex_session(homes[0], "outside.jsonl", folder(tmp_path / "elsewhere"))

    facts = collect(homes, [make_project(first, "p1"), make_project(second, "p2")])

    assert len(facts) == 2
    assert facts[0].id == "session.recent:p1:1"
    assert facts[0].project_id == "p1"
    assert facts[0].collector == "sessions"
    assert facts[0].kind == "session.recent"
    assert facts[0].source == str(codex_file)
    assert facts[0].value["agent"] == "codex"
    assert facts[0].value["folder"] == str(first / "src")
    assert facts[0].value["at"] == pytest.approx(now - 100)
    assert facts[1].project_id == "p2"
    assert facts[1].value["agent"] == "claude"


def test_session_in_worktree_maps_to_its_repository(tmp_path, homes):
    main = folder(tmp_path / "repo")
    worktree = folder(tmp_path / "repo-feature")
    checkouts = [Checkout(main, True, 0.0), Checkout(worktree, False, 0.0)]
    codex_session(homes[0], "a.jsonl", worktree)

    facts = collect(homes, [make_project(main, "p1", checkouts=checkouts)])

    assert len(facts) == 1
    assert facts[0].project_id == "p1"
    assert facts[0].value["folder"] == str(worktree)


def test_only_the_latest_session_per_agent_and_folder_is_kept(tmp_path, homes):
    project = folder(tmp_path / "p")
    now = time.time()
    codex_session(homes[0], "old.jsonl", project, now - 500)
    newest = codex_session(homes[0], "new.jsonl", project, now - 10)
    claude_session(homes[1], "c.jsonl", project, now - 50)

    facts = collect(homes, [make_project(project, "p1")])

    assert len(facts) == 2
    assert facts[0].source == str(newest)
    assert facts[1].value["agent"] == "claude"
    assert facts[1].id == "session.recent:p1:2"


def test_sessions_older_than_active_days_are_ignored(tmp_path, homes):
    project = folder(tmp_path / "p")
    codex_session(homes[0], "a.jsonl", project, time.time() - 15 * DAY)

    assert collect(homes, [make_project(project)]) == []
    config = Config(roots=[], exclude=[], active_days=30)
    assert len(collect(homes, [make_project(project)], config)) == 1


def test_session_in_excluded_folder_is_ignored(tmp_path, homes):
    project = folder(tmp_path / "p")
    codex_session(homes[0], "a.jsonl", folder(project / "old" / "deep"))
    config = Config(roots=[], exclude=[project / "old"])

    assert collect(homes, [make_project(project)], config) == []


def test_session_in_a_project_added_from_an_excluded_folder_counts(tmp_path, homes):
    project = folder(tmp_path / "old" / "p")
    codex_session(homes[0], "a.jsonl", project)
    config = Config(roots=[], exclude=[tmp_path / "old"], extra=[project])

    assert len(collect(homes, [make_project(project)], config)) == 1


def test_session_in_a_deleted_folder_still_counts_for_its_project(tmp_path, homes):
    project = folder(tmp_path / "p")
    codex_session(homes[0], "a.jsonl", project / "deleted")

    facts = collect(homes, [make_project(project, "p1")])

    assert len(facts) == 1
    assert facts[0].project_id == "p1"
    assert session_dirs(homes[0], homes[1], 0.0) == []


def test_malformed_session_file_is_skipped(tmp_path, homes):
    project = folder(tmp_path / "p")
    codex = homes[0] / "sessions/2026/12/21"
    claude = homes[1] / "projects/-x"
    write(codex / "empty.jsonl", [])
    write(codex / "text.jsonl", ["not json"])
    write(codex / "list.jsonl", ["[1, 2]"])
    write(codex / "payload.jsonl", [{"type": "session_meta", "payload": "x"}])
    write(codex / "number.jsonl", [{"type": "session_meta", "payload": {"cwd": 5}}])
    write(codex / "relative.jsonl", [{"type": "session_meta", "payload": {"cwd": "."}}])
    write(codex / "null.jsonl", [{"type": "session_meta", "payload": {"cwd": "/a\0b"}}])
    write(codex / "other.jsonl", [{"type": "other", "payload": {"cwd": str(project)}}])
    write(codex / "deep.jsonl", ["[" * 100000])
    (codex / "binary.jsonl").write_bytes(b"\xff\xfe\x00\n")
    (codex / "folder.jsonl").mkdir()
    write(claude / "bad.jsonl", ["{broken", "[1]", {"cwd": None}])
    good = write(claude / "good.jsonl", ["{broken", {"cwd": str(project)}])

    facts = collect(homes, [make_project(project)])

    assert len(facts) == 1
    assert facts[0].source == str(good)


def test_only_the_first_fifty_claude_lines_are_read(tmp_path, homes):
    early = folder(tmp_path / "early")
    late = folder(tmp_path / "late")
    write(homes[1] / "projects/-x/a.jsonl", [{}] * 49 + [{"cwd": str(early)}])
    write(homes[1] / "projects/-x/b.jsonl", [{}] * 50 + [{"cwd": str(late)}])

    assert session_dirs(homes[0], homes[1], 0.0) == [early]


def test_session_facts_contain_no_message_text(tmp_path, homes):
    project = folder(tmp_path / "p")
    codex_session(homes[0], "a.jsonl", project)
    claude_session(homes[1], "b.jsonl", project)

    facts = collect(homes, [make_project(project)])

    assert len(facts) == 2
    for fact in facts:
        assert sorted(fact.value) == ["agent", "at", "folder"]
        assert "secret words" not in json.dumps(fact.value) + fact.source


def test_session_dirs_are_recent_existing_and_unique(tmp_path, homes):
    first = folder(tmp_path / "first")
    second = folder(tmp_path / "second")
    stale = folder(tmp_path / "stale")
    now = time.time()
    codex_session(homes[0], "a.jsonl", first, now - 100)
    claude_session(homes[1], "b.jsonl", first, now - 10)
    claude_session(homes[1], "c.jsonl", second, now - 50)
    codex_session(homes[0], "d.jsonl", stale, now - 2 * DAY)
    codex_session(homes[0], "e.jsonl", tmp_path / "deleted", now)

    assert session_dirs(homes[0], homes[1], now - DAY) == [first, second]


def test_missing_homes_give_nothing(homes):
    assert session_dirs(homes[0], homes[1], 0.0) == []
    assert collect(homes, []) == []


def test_registered_collector_reads_the_current_home(tmp_path):
    project = folder(tmp_path / "p")
    codex_session(Path.home() / ".codex", "a.jsonl", project)
    claude_session(Path.home() / ".claude", "b.jsonl", project)
    registered = None
    for collector in base.machine_collectors():
        if collector.name == "sessions":
            registered = collector

    assert len(registered.collect(make_context([make_project(project)]))) == 2


def test_registered_collector_follows_the_agents_own_variables(tmp_path, homes, monkeypatch):
    project = folder(tmp_path / "p")
    codex_session(homes[0], "a.jsonl", project)
    claude_session(homes[1], "b.jsonl", project)
    monkeypatch.setenv("CODEX_HOME", str(homes[0]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(homes[1]))

    assert len(SessionsCollector().collect(make_context([make_project(project)]))) == 2


def test_folder_name_that_is_not_text_is_skipped(tmp_path, homes):
    app = folder(tmp_path / "app")
    codex_session(homes[0], "a.jsonl", str(app) + "/gone\udc80")
    assert collect(homes, [make_project(app)]) == []
