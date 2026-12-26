"""context, sessions, merged work and the evening reminder."""

import json
import os
import time
from pathlib import Path

import pytest
from conftest import git, make_repo
from job_world import World

from retep import commands, context, evening, github, landing, notifier, paths, schema, sessionscommand
from retep.config import Config
from retep.store import Store
from retep.todostore import TodoStore

DAY = 86400
# A Wednesday, at 20:00 on this Mac's clock.
EVENING = time.mktime((2026, 6, 10, 20, 0, 0, 0, 0, -1))


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


def the_project(world):
    return world.store.projects()[0]


# context


def test_a_session_is_told_notes_jobs_and_only_typed_todos(world, monkeypatch, capsys):
    project = the_project(world)
    done = world.submit("fake:edit the parser, key sk-abcdefghijklmnopqrstuvwxyz")
    world.wait(done.id)
    world.jobs.remember(project.id, "We chose SQLite", 1.0)
    world.jobs.remember(None, "Use explicit loops", 2.0)
    world.jobs.remember("another", "Not for here", 3.0)
    todos = TodoStore(paths.db_path())
    typed = todos.add("Fix the login page", "Projects", 1.0, project=project.name)
    assert typed["source"] == "you"
    for source in ("mail", "canvas", "paste", "note"):
        todos.add(f"Secret {source}", "Projects", 1.0, None, source, source + ":1", "x", project=project.name)
    todos.close()
    monkeypatch.chdir(project.path)
    assert commands.dispatch("context", []) == 0
    said = capsys.readouterr().out
    for there in ("We chose SQLite", "Use explicit loops", "Fix the login page", "edit the parser", "waiting for the person's review"):
        assert there in said
    for hidden in ("Not for here", "Secret", "sk-abc"):
        assert hidden not in said


def test_outside_projects_there_are_only_the_notes_for_all(world, tmp_path, monkeypatch, capsys):
    world.jobs.remember(the_project(world).id, "We chose SQLite", 1.0)
    world.jobs.remember(None, "Use explicit loops", 2.0)
    monkeypatch.chdir("/")
    assert commands.dispatch("context", []) == 0
    said = capsys.readouterr().out
    assert "Use explicit loops" in said and "SQLite" not in said
    assert commands.dispatch("context", ["nowhere"]) == 1


def test_a_job_of_retep_is_not_told_twice(world, monkeypatch, capsys):
    world.jobs.remember(None, "Use explicit loops", 2.0)
    monkeypatch.setenv("RETEP_ATTEMPT", "/x")
    assert commands.dispatch("context", []) == 0
    assert "explicit" not in capsys.readouterr().out


def test_the_database_is_read_without_changing_it(retep_home):
    with pytest.raises(RuntimeError):
        schema.connect_to_read(paths.db_path())
    assert not paths.db_path().exists()
    Store(paths.db_path()).close()
    before = sorted(os.listdir(retep_home))
    paths.db_path().chmod(0o400)
    retep_home.chmod(0o500)
    try:
        # Nobody has it open, and nothing can be written beside it.
        assert Store(paths.db_path(), read_only=True).projects() == []
    finally:
        retep_home.chmod(0o700)
    assert sorted(os.listdir(retep_home)) == before


def test_setup_adds_its_lines_after_a_yes_and_takes_them_out_to_the_letter(tmp_path, monkeypatch, capsys):
    claude = tmp_path / "claude"
    codex = tmp_path / "codex"
    claude.mkdir()
    codex.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    mine = "# Mine\r\nno newline at the end"
    real = tmp_path / "dotfiles.md"
    real.write_text(mine, newline="")
    real.chmod(0o600)
    (claude / "CLAUDE.md").symlink_to(real)
    monkeypatch.setattr("builtins.input", lambda: "n")
    assert commands.dispatch("context", ["setup"]) == 0
    assert real.read_text(newline="") == mine and not (codex / "AGENTS.md").exists()
    monkeypatch.setattr("builtins.input", lambda: "y")
    for _ in range(2):
        assert commands.dispatch("context", ["setup"]) == 0
        assert real.read_text(newline="") == mine + "\n" + context.INSTRUCTION
    assert (claude / "CLAUDE.md").is_symlink() and real.stat().st_mode & 0o777 == 0o600
    assert context.INSTRUCTION in (codex / "AGENTS.md").read_text()
    assert "Nothing to change" in capsys.readouterr().out
    assert commands.dispatch("context", ["setup", "off"]) == 0
    assert real.read_text(newline="") == mine and (codex / "AGENTS.md").read_text() == ""


# merged work


def finished(world):
    made = world.submit("fake:edit please")
    world.wait(made.id)
    return world.jobs.job(made.id)


def test_work_is_merged_however_it_got_there(world):
    folder = the_project(world).path
    look = landing.Landing(world.jobs, world.store, lambda url: False).look
    merged, squashed = finished(world), finished(world)
    now = time.time()
    look(now)
    assert not world.jobs.job(merged.id).has_landed()
    git(folder, "merge", "-q", "--no-edit", merged.branch)
    look(now + 1)
    assert world.jobs.job(merged.id).has_landed()
    assert world.jobs.job(squashed.id).changed_files == merged.changed_files
    git(folder, "checkout", "-q", squashed.branch, "--", *squashed.changed_files)
    git(folder, "commit", "-q", "--allow-empty", "-m", "Squashed")
    look(now + 2)
    assert world.jobs.job(squashed.id).has_landed()


def test_work_that_changed_again_waits_again(world):
    job = finished(world)
    world.jobs.update_job(job.id, landed_at=job.finished_at + 1)
    assert world.jobs.job(job.id).has_landed()
    world.jobs.update_job(job.id, finished_at=job.finished_at + 5)
    assert not world.jobs.job(job.id).has_landed()


def test_github_is_asked_only_about_pull_requests_and_not_all_the_time(world):
    plain, sent = finished(world), finished(world)
    url = "https://github.com/me/app/pull/7"
    world.jobs.update_job(sent.id, pull_request=url)
    asked = []

    def merged(address):
        asked.append(address)
        if len(asked) == 1:
            raise github.GitHubError("offline")
        return True

    looking = landing.Landing(world.jobs, world.store, merged)
    now = time.time()
    looking.look(now)
    looking.look(now + 30)
    assert asked == [url] and not world.jobs.job(sent.id).has_landed()
    looking.look(now + landing.PULLS_SECONDS)
    assert asked == [url, url] and world.jobs.job(sent.id).has_landed()
    assert not world.jobs.job(plain.id).has_landed()


# the evening


def due(title, at, when="tomorrow"):
    return {"id": 1, "title": title, "due": at, "when": when, "notes": []}


def test_one_evening_word_about_what_is_due(retep_home, jobs):
    items = [due("HW 5", EVENING + 4 * 3600 - 60, "today 23:59"), due("Essay", EVENING + 27 * 3600), due("Lab", EVENING + DAY)]
    items += [due("Next week", EVENING + 5 * DAY), due("Long ago", EVENING - 3 * DAY)]
    told = []
    config = Config(roots=[], exclude=[], notify=True)

    def make():
        return notifier.Notifier(
            jobs, config, lambda title, text: told.append((title, text)), lambda: [], lambda: [], evening.Evening(lambda now: items)
        )

    make().look(EVENING - 2 * 3600)
    assert told == []
    make().look(EVENING)
    make().look(EVENING + 60)  # also after a restart
    assert len(told) == 1
    assert told[0][0].startswith("3 things") and "HW 5 (today 23:59)" in told[0][1] and "1 more" in told[0][1]
    config.evening = 0
    make().look(EVENING + DAY)
    config.evening = 19
    config.notify = False
    make().look(EVENING + DAY)
    items.clear()
    config.notify = True
    make().look(EVENING + DAY)
    assert len(told) == 1


def test_the_hour_can_be_written_in_several_ways():
    for text, hour in (("19", 19), ("19:00", 19), ("7pm", 19), ("7 PM", 19), ("12pm", 12), ("9", None), ("24", None), ("0pm", None), ("x", None)):
        assert evening.parse_hour(text) == hour, text


# sessions


def write(file: Path, records: list[dict], at: float) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("\n".join(json.dumps(record) for record in records) + "\n")
    os.utime(file, (at, at))


@pytest.fixture
def talks(tmp_path, monkeypatch, store):
    folder = make_repo(tmp_path / "mint")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    now = time.time()

    def claude(name, texts, cwd, at):
        records = []
        for role, text in texts:
            records.append({"type": role, "cwd": str(cwd), "message": {"role": role, "content": text}})
        write(tmp_path / "claude" / "projects" / "x" / f"{name}.jsonl", records, at)

    claude("11111111-aaaa-4aaa-8aaa-0000000000a1", [("user", "Fix the Login redirect"), ("assistant", "The token sk-abcdefghijklmnopqrstuvwxyz broke the café login")], folder, now - 60)
    claude("11111111-aaaa-4aaa-8aaa-0000000000b2", [("user", "Plot the data")], tmp_path / "gone", now - 120)
    claude("11111111-aaaa-4aaa-8aaa-0000000000c3", [("user", "Login job")], paths.home() / "worktrees" / "7f", now - 30)
    codex_id = "0199aaaa-bbbb-7ccc-8ddd-0000000000d4"
    records = [
        {"type": "session_meta", "payload": {"cwd": str(folder)}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Why is login slow?"}]}},
    ]
    write(tmp_path / "codex" / "sessions" / "2026" / "06" / "01" / f"rollout-2026-06-01T10-00-00-{codex_id}.jsonl", records, now - 90)
    return folder


def listed(capsys, *args):
    assert commands.dispatch("sessions", [*args, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_conversations_are_listed_and_found(talks, capsys):
    ids = [row["id"] for row in listed(capsys)["sessions"]]
    assert ids == ["0000a1", "0000d4", "0000b2"]  # and not the one of Retep's own job
    assert [row["id"] for row in listed(capsys, "find", "LOGIN")["sessions"]] == ["0000a1", "0000d4"]
    found = listed(capsys, "find", "café", "login")["sessions"]
    assert len(found) == 1 and "sk-abc" not in found[0]["text"]
    assert listed(capsys, "find", "login", "plot")["sessions"] == []
    assert len(listed(capsys, "mint")["sessions"]) == 2


def test_a_conversation_says_how_to_go_on_with_it(talks, capsys):
    shown = listed(capsys, "0000a1")
    assert shown["asked"] == ["Fix the Login redirect"] and "sk-abc" not in shown["last_answer"]
    assert shown["command"].endswith("claude --resume 11111111-aaaa-4aaa-8aaa-0000000000a1")
    assert listed(capsys, "0000d4")["command"].endswith("codex resume 0199aaaa-bbbb-7ccc-8ddd-0000000000d4")
    assert commands.dispatch("sessions", ["0000b2"]) == 0
    assert "folder is gone" in capsys.readouterr().out
    assert commands.dispatch("sessions", ["nothing"]) == 1


def test_only_the_ends_of_a_long_conversation_are_read_for_the_list(talks, tmp_path, monkeypatch):
    monkeypatch.setattr(sessionscommand, "TAIL", 400)
    file = next((tmp_path / "claude" / "projects" / "x").glob("*a1.jsonl"))
    more = []
    for number in range(50):
        more.append(json.dumps({"type": "user", "message": {"role": "user", "content": f"request {number}"}}))
    file.write_text(file.read_text() + "\n".join(more) + "\n")
    assert sessionscommand.ends("claude", file) == ("Fix the Login redirect", "request 49")


def test_a_job_whose_task_somebody_else_worded_is_not_told(world, monkeypatch, capsys):
    project = the_project(world)
    todos = TodoStore(paths.db_path())
    for source in ("mail", "paste"):
        title = f"fake:edit what {source} says"
        item = todos.add(title, "Projects", 1.0, None, source, None, "x", project=project.name)
        world.wait(world.submit(title).id)
        if source == "mail":
            todos.move(item["id"], "deleted", 2.0)
    todos.close()
    world.wait(world.submit("fake:edit my own words").id)
    monkeypatch.chdir(project.path)
    assert commands.dispatch("context", []) == 0
    said = capsys.readouterr().out
    assert "my own words" in said and "says" not in said
