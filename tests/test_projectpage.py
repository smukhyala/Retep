"""One page about one project, and what happened since yesterday."""

import json
import os
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from conftest import git, make_job, make_repo

from retep import client, commands, paths, waiting, yesterday
from retep.collectors.base import Context
from retep.collectors.docs import DocsCollector
from retep.collectors.git import GitCollector
from retep.config import Config
from retep.jobstore import _to_columns
from retep.models import Checkout, FoundProject
from retep.planlimit import UsedUp
from retep.todostore import TodoStore

DAY = 86400


class Desk:
    """Two repositories and a folder, a job store and a to-do list, all made up."""

    def __init__(self, folder: Path, store, jobs, now: float):
        self.folder, self.store, self.jobs, self.now = folder, store, jobs, now
        self.engine = make_repo(folder / "engine")
        self.other = make_repo(folder / "other")
        self.essay = folder / "essay"
        self.essay.mkdir()
        found = []
        for kind, path, remote in (
            ("git", self.engine, "https://github.com/me/engine.git"), ("git", self.other, None), ("folder", self.essay, None),
        ):
            found.append(FoundProject(str(path), kind, path, remote, [Checkout(path, True, now)]))
        store.sync_projects(found)
        self.ids = {}
        for project in store.projects():
            self.ids[project.name] = project.id
        self.todos = TodoStore(paths.db_path())

    def look(self) -> None:
        """Do what a refresh does, for git and documents."""
        projects = self.store.projects()
        context = Context(config=Config(roots=[], exclude=[]), projects=projects, now=self.now)
        for project in projects:
            for collector in (GitCollector(), DocsCollector()):
                self.store.replace_facts(collector.name, project.id, collector.collect(project, context), None)
        self.store.set_refreshed(self.now)

    def job(self, job_id: str, project: str = "engine", **fields):
        job = make_job(job_id, project_id=self.ids[project], project_name=project, **fields)
        with self.jobs._writing():
            self.jobs._insert("jobs", {**_to_columns(asdict(job)), "submission_hash": job_id})
        return job


def commit(folder: Path, subject: str, at: float, *more: str) -> None:
    os.environ["GIT_COMMITTER_DATE"] = f"{int(at)} +0000"
    try:
        git(folder, "commit", "-q", "--allow-empty", "-m", subject, *more)
    finally:
        del os.environ["GIT_COMMITTER_DATE"]


@pytest.fixture
def desk(tmp_path, store, jobs, monkeypatch):
    monkeypatch.setenv("COLUMNS", "160")
    monkeypatch.setattr(commands, "fresh_status", lambda daemon, say=False: {})
    made = Desk(tmp_path, store, jobs, time.time())
    yield made
    made.todos.close()


def page(capsys, *words) -> str:
    assert commands.dispatch("projects", list(words)) == 0
    return capsys.readouterr().out


def talk(desk, monkeypatch) -> None:
    file = desk.folder / "claude" / "projects" / "x" / "11111111-aaaa-4aaa-8aaa-0000000000a1.jsonl"
    file.parent.mkdir(parents=True)
    said = "Fix the login, key sk-abcdefghijklmnopqrstuvwxyz"
    record = {"type": "user", "cwd": str(desk.engine), "message": {"role": "user", "content": said}}
    file.write_text(json.dumps(record) + "\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(desk.folder / "claude"))


# one project


def test_one_page_has_all_that_is_known_of_a_project(desk, monkeypatch, capsys):
    now = desk.now
    git(desk.engine, "commit", "-q", "--allow-empty", "-m", "Teach the parser commas")
    (desk.engine / "new.py").write_text("x")
    (desk.engine / "TASKS.md").write_text("- [ ] Handle empty files\n")
    git(desk.engine, "worktree", "add", "-q", "-b", "side", str(desk.folder / "side"))
    (desk.folder / "side" / "half.py").write_text("x")
    found = []
    for project in desk.store.projects():
        checkouts = [Checkout(project.path, True, now)]
        if project.name == "engine":
            checkouts.append(Checkout(desk.folder / "side", False, now))
        found.append(FoundProject(str(project.path), project.kind, project.path, project.remote_hint, checkouts))
    desk.store.sync_projects(found)
    desk.look()
    changed = {"state": "succeeded", "changed_files": ["a.py"]}
    desk.job("aaaa01", prompt="Speed it up", finished_at=now - 60, branch="retep/aaaa01", **changed)
    desk.job("aaaa02", prompt="Sent on", finished_at=now - 90, branch="retep/aaaa02", pull_request="https://github.com/me/engine/pull/7", **changed)
    desk.job("aaaa03", prompt="Already in", finished_at=now - 99, branch="retep/aaaa03", pull_request="https://github.com/me/engine/pull/6", landed_at=now, **changed)
    desk.job("bbbb01", "other", prompt="Not for here", state="failed", finished_at=now - 60)
    desk.jobs.remember(desk.ids["engine"], "We chose SQLite", now)
    desk.jobs.remember(None, "Use explicit loops", now)
    desk.jobs.remember(desk.ids["other"], "A note of the other", now)
    desk.todos.add("Answer the review", "Projects", now, None, "mail", "mail:1", "x", project="engine")
    desk.todos.add("Somewhere else", "Projects", now, project="other")
    talk(desk, monkeypatch)
    said = page(capsys, "ENGINE")
    for there in (
        "Teach the parser commas", "2 uncommitted", "side", "Handle empty files", "aaaa01", "Speed it up", "pull/7",
        "We chose SQLite", "Use explicit loops", "Answer the review", "Fix the login",
        "retep review aaaa01", "retep sessions 0000a1", "retep github engine", "retep projects allow engine",
    ):
        assert there in said, there
    for hidden in ("Not for here", "other", "Somewhere else", "sk-abc", "pull/6"):
        assert hidden not in said, hidden
    answer = json.loads(page(capsys, "engine", "--json"))
    assert answer["project"] == "engine" and answer["commits"][0]["subject"] == "Teach the parser commas"
    assert [pull["url"] for pull in answer["pulls"]] == ["https://github.com/me/engine/pull/7"]


def test_a_project_with_nothing_still_has_a_page(desk, capsys):
    desk.look()
    said = page(capsys, "essay")
    assert "essay" in said and "retep projects allow essay" in said
    assert "LAST COMMITS" not in said and "UNFINISHED" not in said
    desk.jobs.allow(desk.ids["essay"], None)
    # A folder without a repository takes only reading jobs.
    assert "retep run essay" in page(capsys, "essay") and "--profile read" in page(capsys, "essay")


def test_jobs_that_wait_are_never_crowded_out(desk, capsys):
    now = desk.now
    desk.job("dddd01", prompt="Needs a word", state="needs_approval", finished_at=now - 90 * DAY)
    desk.job("dddd02", prompt="Cut off", state="interrupted", finished_at=now - 90 * DAY)
    for number in range(7):
        desk.job(f"eeee0{number}", prompt="Nothing to change", state="succeeded", finished_at=now - number)
    said = page(capsys, "engine")
    assert "retep approve dddd01" in said and "retep resume dddd02" in said
    assert said.count("Nothing to change") == 5


def test_a_job_that_waits_for_its_plan_says_so(desk, capsys):
    desk.job("ffff01", prompt="Go on later", state="queued")
    paths.job_folder("ffff01").mkdir(parents=True, exist_ok=True)
    waiting.settle("ffff01", "codex", UsedUp(desk.now + 3600))
    waiting.set_start("ffff01", desk.now + 3660)
    assert "waits until" in page(capsys, "engine")


def test_a_job_that_lately_failed_has_a_next_step(desk, capsys):
    for job_id, ended in (("ffff02", desk.now - 60), ("ffff03", desk.now - 120), ("ffff04", desk.now - 2 * DAY)):
        desk.job(job_id, prompt="Try it", state="failed", finished_at=ended)
    paths.job_folder("ffff02").mkdir(parents=True, exist_ok=True)
    waiting.settle("ffff02", "codex", UsedUp(desk.now + 3600))
    assert commands.dispatch("status", ["yesterday"]) == 0
    looked_back = " ".join(capsys.readouterr().out.split())
    assert "job plan used up: Try it (ffff02)" in looked_back and "failed: Try it (ffff03" in looked_back
    said = page(capsys, "engine")
    assert "retep resume ffff02 --after-reset" in said and "once its plan has reset" in said
    assert "retep jobs ffff03" in said and "see why it failed" in said and "retep jobs ffff04" not in said


def test_old_facts_and_failed_looks_are_named(desk, capsys):
    desk.look()
    desk.store.replace_facts("git", desk.ids["engine"], [], error="git status timed out")
    desk.store.set_refreshed(desk.now - 7200)
    said = page(capsys, "engine")
    assert "git status timed out" in said and "2 hours ago" in said


def test_a_name_nobody_knows_is_one_line_with_a_guess(desk, capsys):
    assert commands.dispatch("projects", ["engin"]) == 1
    said = capsys.readouterr().err
    assert "no project named engin" in said and "engine" in said and said.count("\n") == 1
    assert commands.dispatch("projects", ["--bogus"]) == 2


def test_a_new_project_is_looked_for_before_it_is_refused(desk, monkeypatch, capsys):
    folder = desk.folder / "fresh"
    folder.mkdir()

    class Daemon:
        def get(self, path):
            assert path == "/projects/setup?name=fresh"
            found = [FoundProject(str(folder), "folder", folder, None, [Checkout(folder, True, desk.now)])]
            desk.store.sync_projects(found)
            return {}

    monkeypatch.setattr(client, "Client", Daemon)
    assert "fresh" in page(capsys, "fresh")


def test_while_retep_still_looks_the_page_says_so(desk, monkeypatch, capsys):
    said = "Retep is still looking for your projects, and knows none named engin yet."

    class Daemon:
        def get(self, path):
            raise client.RequestFailed(said)

    monkeypatch.setattr(client, "Client", Daemon)
    assert commands.dispatch("projects", ["engin"]) == 1
    assert capsys.readouterr().err == said + "\n"


def test_a_project_that_is_gone_says_how_to_reconnect_it(desk, capsys):
    os.rename(desk.other, desk.folder / "moved")
    desk.store.sync_projects([])
    said = page(capsys, "other")
    assert "not there" in said and "retep projects relink other" in said and "retep run" not in said


# since yesterday


def test_yesterday_begins_at_midnight():
    noon = time.mktime((2026, 3, 9, 12, 0, 0, 0, 0, -1))  # the day after clocks changed in the US
    assert time.localtime(yesterday.since(noon))[:5] == (2026, 3, 8, 0, 0)


def test_what_happened_since_yesterday_by_project(desk, capsys):
    now = desk.now
    start = yesterday.since(now)
    commit(desk.other, "Long ago", start - 60, "--amend")
    commit(desk.engine, "Before midnight", start - 60, "--amend")
    commit(desk.engine, "Teach the parser commas", start + 60)
    git(desk.engine, "checkout", "-q", "-b", "feat/fast")
    commit(desk.engine, "Make it fast", start + 70)
    git(desk.engine, "checkout", "-q", "main")
    git(desk.engine, "merge", "-q", "--no-ff", "-m", "Merge pull request #14 from me/feat/fast", "-m", "Faster parser", "feat/fast")
    git(desk.engine, "checkout", "-q", "-b", "retep/cccc01", start_of(desk.engine))
    commit(desk.engine, "Of a job nobody took over", start + 80)
    git(desk.engine, "checkout", "-q", "main")
    # An agent's own copy is often on no branch.
    git(desk.engine, "worktree", "add", "-q", "--detach", str(desk.folder / "loose"))
    commit(desk.folder / "loose", "On no branch", start + 90)
    desk.job("aaaa01", prompt="Speed it up", state="succeeded", finished_at=start + 5)
    desk.job("aaaa02", prompt="Old", state="succeeded", finished_at=start - 5)
    desk.job("aaaa03", prompt="Still going", state="running")
    desk.job("aaaa04", prompt="Taken over", state="succeeded", finished_at=start - 5, landed_at=start + 5, branch="retep/aaaa04")
    # The same work, as git and GitHub tell of it.
    for told in ("Merge branch 'retep/aaaa04'", "Merge pull request #15 from me/retep/aaaa05"):
        git(desk.engine, "merge", "-q", "--no-ff", "-m", told, git(desk.engine, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "x"))
    desk.job("aaaa05", prompt="Sent on", state="succeeded", finished_at=start - 5, landed_at=start + 6, pull_request="https://github.com/me/engine/pull/15")
    for title, project, at in (("Email Sam", "engine", start + 5), ("Buy milk", None, start + 5), ("Too old", "engine", start - 5)):
        item = desk.todos.add(title, "Projects", start - 99, project=project)
        desk.todos.move(item["id"], "done", at)
    deleted = desk.todos.add("Dropped", "Projects", start, project="engine")
    desk.todos.move(deleted["id"], "deleted", start + 5)
    for title, due in (("Handed in", start), ("Undated practice", None)):
        item = desk.todos.add(title, "School", start - 99, due, "canvas", f"https://c.example/{title}")
        desk.todos.move(item["id"], "done", start + 5, "canvas")
    assert commands.dispatch("status", ["yesterday"]) == 0
    said = capsys.readouterr().out
    assert "no longer open on Canvas: Handed in" in said
    for there in ("engine", "5 commits", "#14 Faster parser", "job done: Speed it up (aaaa01)", "retep jobs <id>", "Sent on and 1 more", "Email Sam", "Buy milk"):
        assert there in said, there
    for hidden in ("Long ago", "other", "Old", "Still going", "Too old", "Dropped", "Of a job", "Before midnight", "retep/", "#15", "Undated practice"):
        assert hidden not in said, hidden
    assert commands.dispatch("status", ["yesterday", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert [project["name"] for project in answer["projects"]] == ["engine", None]
    assert "On no branch" in [found["title"] for found in answer["projects"][0]["commits"]]
    assert [found["title"] for found in answer["projects"][0]["merged"]] == ["#14 Faster parser", "Sent on", "Taken over"]


def test_the_same_number_in_another_project_is_other_work(desk, capsys):
    start = yesterday.since(desk.now)
    desk.job("aaaa05", prompt="Sent on", state="succeeded", finished_at=start - 5, landed_at=start + 6, pull_request="https://github.com/me/engine/pull/15")
    git(desk.other, "merge", "-q", "--no-ff", "-m", "Merge pull request #15 from me/big", "-m", "Big feature",
        git(desk.other, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "x"))
    assert commands.dispatch("status", ["yesterday"]) == 0
    assert "#15 Big feature" in capsys.readouterr().out


def start_of(folder: Path) -> str:
    return git(folder, "rev-list", "--max-parents=0", "HEAD")


def test_a_merge_into_a_branch_of_work_is_no_merged_work():
    assert yesterday.merged_title("Merge branch 'feat/fast'", "") == "feat/fast"
    assert yesterday.merged_title("Merge pull request #14 from me/feat/fast", "Faster parser\n\nMore") == "#14 Faster parser"
    assert yesterday.merged_title("Merge pull request #14 from me/feat/fast", "") == "#14"
    assert yesterday.merged_title("Merge branch 'main' into feat/fast", "") is None
    assert yesterday.merged_title("Merge remote-tracking branch 'origin/main'", "") is None


def test_a_quiet_time_and_a_broken_repository(desk, capsys):
    start = yesterday.since(desk.now)
    for folder in (desk.engine, desk.other):
        commit(folder, "Long ago", start - 60, "--amend")
    assert commands.dispatch("status", ["yesterday"]) == 0
    assert "Nothing" in capsys.readouterr().out
    (desk.engine / ".git" / "HEAD").write_text("nonsense")
    assert commands.dispatch("status", ["yesterday"]) == 0
    assert "Problem with engine" in capsys.readouterr().out
    assert commands.dispatch("status", ["yesterday", "x"]) == 2


def test_a_new_repository_without_commits_is_no_problem(desk, capsys):
    empty = make_repo(desk.folder / "empty", commit=False)
    desk.store.sync_projects([FoundProject(str(empty), "git", empty, None, [Checkout(empty, True, desk.now)])])
    assert commands.dispatch("status", ["yesterday"]) == 0
    assert "Problem" not in capsys.readouterr().out
