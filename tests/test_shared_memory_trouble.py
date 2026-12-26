"""context, sessions, merged work and the evening reminder, when things are not as expected."""

import json
import os
import time
from datetime import datetime

import pytest
from conftest import git
from fastapi.testclient import TestClient
from job_world import World

from retep import commands, context, daemon, evening, handoff, landing, paths, review, sessionscommand
from retep.config import Config
from retep.harvester import Harvester
from retep.models import Fact
from retep.todostore import TodoStore


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


@pytest.fixture
def homes(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    codex = tmp_path / "codex"
    claude.mkdir()
    codex.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setattr("builtins.input", lambda: "y")
    return claude, codex


# context setup


@pytest.mark.parametrize("changed", [
    context.INSTRUCTION.removesuffix("\n"),  # an editor took the last line end away
    context.INSTRUCTION.replace("\n", "\r\n"),
])
def test_lines_that_an_editor_saved_differently_are_still_known(changed):
    assert context.without_block("# Mine\n\n" + changed) == "# Mine\n"
    assert context.with_block("# Mine\n\n" + changed).count(context.BEGIN) == 1


def test_what_was_written_after_the_lines_stays_a_line_of_its_own():
    text = context.with_block("no line end") + "- more\n"
    assert context.with_block(text) == text
    assert context.without_block(text) == "no line end\n- more\n"


def test_a_lost_end_mark_takes_nothing_of_the_person_away():
    text = context.BEGIN + "\nmy own words\n"
    assert context.without_block(context.with_block(text)) == text


def test_one_file_for_both_agents_is_changed_once(homes, capsys):
    claude, codex = homes
    (codex / "AGENTS.md").write_text("# Mine\n")
    (claude / "CLAUDE.md").symlink_to(codex / "AGENTS.md")
    assert commands.dispatch("context", ["setup"]) == 0
    assert (codex / "AGENTS.md").read_text() == "# Mine\n\n" + context.INSTRUCTION
    assert commands.dispatch("context", ["setup", "off"]) == 0
    assert (codex / "AGENTS.md").read_text() == "# Mine\n"


def test_a_file_that_cannot_be_written_is_one_line(homes, tmp_path, capsys):
    claude, _ = homes
    (claude / "CLAUDE.md").symlink_to(tmp_path / "gone" / "CLAUDE.md")
    assert commands.dispatch("context", ["setup"]) == 1
    assert "cannot be written" in capsys.readouterr().err


def test_a_job_that_changed_nothing_waits_for_no_review(world, monkeypatch, capsys):
    made = world.submit("fake:nothing")
    job = world.wait(made.id)
    assert job.state == "succeeded" and job.branch and not job.changed_files
    monkeypatch.chdir(world.repo)
    assert commands.dispatch("context", []) == 0
    assert "waiting for" not in capsys.readouterr().out


# merged work


def finished(world):
    made = world.submit("fake:edit please")
    world.wait(made.id)
    return world.jobs.job(made.id)


def look(world, at, merged=lambda url: False):
    landing.Landing(world.jobs, world.store, merged).look(at)


def test_only_looking_at_the_work_does_not_take_it_over(world):
    job = finished(world)
    git(world.repo, "checkout", "-q", "--detach", job.branch)
    look(world, time.time())
    assert not world.jobs.job(job.id).has_landed()
    git(world.repo, "checkout", "-q", "main")
    git(world.repo, "merge", "-q", "--squash", job.branch)
    look(world, time.time())
    assert not world.jobs.job(job.id).has_landed()  # not committed yet
    git(world.repo, "commit", "-q", "-m", "Squashed")
    look(world, time.time())
    assert world.jobs.job(job.id).has_landed()


def test_a_commit_that_was_undone_on_the_branch_is_not_merged(world):
    job = finished(world)
    git(job.worktree, "reset", "-q", "--soft", job.base_commit)
    look(world, time.time())
    assert not world.jobs.job(job.id).has_landed()


def test_a_merged_pull_request_says_nothing_about_later_work(world):
    job = finished(world)
    world.jobs.update_job(job.id, pull_request="https://github.com/me/app/pull/7")
    look(world, time.time(), lambda url: True)
    assert world.jobs.job(job.id).has_landed()
    world.jobs.update_job(job.id, finished_at=time.time() + 5)
    look(world, time.time() + 10, lambda url: True)
    assert not world.jobs.job(job.id).has_landed()
    # A new one is asked about, but not the same one again.
    web = TestClient(daemon.create_app(world.store, world.config, world.runner, world.jobs))
    for number, landed in ((7, False), (8, True)):
        body = {"url": f"https://github.com/me/app/pull/{number}"}
        assert web.post(f"/jobs/{job.id}/pull", json=body).status_code == 200
        look(world, time.time() + 10, lambda url: True)
        assert world.jobs.job(job.id).has_landed() == landed


def test_merged_work_of_a_failed_job_is_not_offered_either(world):
    job = finished(world)
    world.jobs.move(job.id, ["succeeded"], "failed")
    assert "failed" in review.ENDED
    git(world.repo, "merge", "-q", "--no-edit", job.branch)
    look(world, time.time())
    assert world.jobs.job(job.id).has_landed()


# the evening


def due(title, at):
    return {"id": 1, "title": title, "due": at, "when": "tomorrow", "notes": []}


def test_the_last_second_of_tomorrow_is_tomorrow():
    # Canvas gives 23:59:59 when a teacher chooses only a day.
    now = datetime(2026, 6, 10, 20).timestamp()
    items = [due("Essay", datetime(2026, 6, 11, 23, 59, 59).timestamp()), due("Later", datetime(2026, 6, 12).timestamp())]
    assert evening.open_until_tomorrow(items, now) == items[:1]


def test_tomorrow_is_the_next_day_also_when_the_clocks_change(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        now = datetime(2026, 3, 7, 23, 30).timestamp()  # the next day has 23 hours
        assert evening.open_until_tomorrow([due("Monday", datetime(2026, 3, 9, 12).timestamp())], now) == []
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_damaged_note_of_the_day_does_not_end_the_reminders(retep_home):
    (retep_home / "evening-told").write_bytes(b"\xff\xfe\x00")
    now = datetime(2026, 6, 10, 20).timestamp()
    looking = evening.Evening(lambda at: [due("Essay", now)])
    assert looking.look(now, 19) is not None
    assert looking.look(now, 19) is None


def test_work_the_person_ticked_off_is_not_called_open(store, jobs):
    now = time.time()
    work = {
        "course": "MATH 1", "name": "Essay", "url": "https://c/1", "due_at": now + 60, "missing": False,
        "elsewhere": True,
    }
    store.replace_facts("canvas", None, [Fact("canvas.assignment:1", None, "canvas", "canvas.assignment", work, "canvas", now)], None)
    todos = TodoStore(paths.db_path())
    try:
        config = Config(roots=[], exclude=[], canvas="c")
        harvester = Harvester(todos, store, config, None, jobs, "none")
        assert len(daemon._due(store, config, harvester, now)) == 1
        todos.move(todos.items()[0]["id"], "done", now, "you")
        assert daemon._due(store, config, harvester, now) == []
    finally:
        todos.close()


# sessions


def talk(homes, name, texts, at, folder="/x/mint"):
    file = homes[0] / "projects" / "x" / f"{name}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "system", "cwd": folder})]
    for text in texts:
        lines.append(json.dumps({"type": "user", "message": {"role": "user", "content": text}}))
    file.write_text("\n".join(lines) + "\n")
    os.utime(file, (at, at))


def test_empty_conversations_do_not_hide_the_others(homes, capsys):
    now = time.time()
    for number in range(sessionscommand.MAX_SHOWN + 1):
        talk(homes, f"empty-{number:06}", [], now - number)
    talk(homes, "real-0000aa", ["Fix the login"], now - 500)
    assert commands.dispatch("sessions", []) == 0
    said = capsys.readouterr().out
    assert "0000aa" in said and "left out" not in said


def test_an_old_conversation_that_was_found_can_be_opened(homes, capsys):
    talk(homes, "real-0000aa", ["Fix the login"], time.time() - 300 * 86400)
    assert commands.dispatch("sessions", ["find", "login", "--days", "365"]) == 0
    assert "0000aa" in capsys.readouterr().out
    assert commands.dispatch("sessions", ["0000aa"]) == 0
    assert "Fix the login" in capsys.readouterr().out


def test_a_conversation_too_long_to_show_is_one_line(homes, capsys, monkeypatch):
    talk(homes, "real-0000aa", ["Fix the login"], time.time())
    monkeypatch.setattr(handoff, "MAX_BYTES", 10)
    assert commands.dispatch("sessions", ["0000aa"]) == 1
    assert "too long" in capsys.readouterr().err


def test_a_project_without_recent_conversations_is_not_called_unknown(world, homes, capsys):
    talk(homes, "real-0000aa", ["Fix the login"], time.time() - 60 * 86400, str(world.repo))
    assert commands.dispatch("sessions", ["app"]) == 1
    assert "--days" in capsys.readouterr().err
    assert commands.dispatch("sessions", ["app", "--days", "90"]) == 0
