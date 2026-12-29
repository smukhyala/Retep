"""review, handoff, remember, notify and do."""

import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest
from conftest import git, make_repo
from fastapi.testclient import TestClient
from job_world import World
from rich.console import Console

from retep import client, daemon, docommand, github, handoff, jobinput, memory, notifier, paths, repl, review, today
from retep.config import Config
from retep.explain import ask_input
from retep.models import Checkout, FoundProject
from retep.status import StatusView
from retep.usage import Plan, Window

NOW = 1_780_000_000.0
DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,3 @@
-old
+new
+--- not a header
diff --git a/config/.env b/config/.env
new file mode 100644
@@ -0,0 +1 @@
+API_KEY=abcdefgh12345678
"""


def show(renderable):
    console = Console(width=160, color_system=None, record=True)
    console.print(renderable)
    return console.export_text()


def job(**changes):
    return {
        "id": "7f3a01", "project_id": "p1", "project_name": "app", "prompt": "Fix the tests", "agent": "codex",
        "profile": "edit", "state": "succeeded", "finished_at": NOW - 60, "error": None, "note": None,
        "changed_files": ["app.py", "config/.env"], "worktree": "/w", "branch": "retep/7f3a01", "base_ref": "main",
        "base_commit": "abc", "pull_request": None,
        "report": {"outcome": "done", "summary": "Fixed\x1b[2J it.", "requested_profile": None, "reason": None},
        **changes,
    }


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


@pytest.fixture
def web(world):
    app = daemon.create_app(
        world.store, world.config, world.runner, world.jobs,
        notifier=notifier.Notifier(world.jobs, world.config, show=lambda title, text: None),
    )
    return TestClient(app)


# review


def test_a_review_shows_changes_and_what_to_look_at_closely():
    assert review.file_changes(DIFF) == [("app.py", 2, 1), ("config/.env", 1, 0)]
    text = show(review.render_review(job(), DIFF, NOW))
    for there in ("+2 -1", "config/.env", "may hold secrets", "password or key", "WHAT CODEX SAYS"):
        assert there in text
    assert "\x1b" not in text
    assert "No files were changed" in show(review.render_review(job(changed_files=[]), "", NOW))


def test_changed_files_keep_their_names(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / "a b").mkdir()
    (repo / "a b" / "café.txt").write_text("x\n")
    (repo / "a b" / "plain").write_text("x\n")
    (repo / 'say "hi".txt').write_text("x\n")
    (repo / "plot.png").write_bytes(b"\x89PNG\0" * 50)
    (repo / "READ b").mkdir()
    git(repo, "mv", "README.md", "READ b/me")
    git(repo, "add", "-A")
    diff = git(repo, "diff", "--cached", "--binary", "--find-renames")
    names = []
    for name, _, _ in review.file_changes(diff):
        names.append(name)
    assert sorted(names) == ["READ b/me", "a b/café.txt", "a b/plain", "plot.png", 'say "hi".txt']


def test_a_file_that_is_not_text_is_named_but_not_printed(capsys):
    diff = (
        "diff --git a/p.png b/p.png\nnew file mode 100644\nindex 000..111\nGIT binary patch\nliteral 2\n"
        "JcmZQz1ONa700IC2\n\nliteral 0\nHcmV?d00001\n\ndiff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"
    )
    review.print_diff(diff)
    said = capsys.readouterr().out
    assert "not text" in said and "JcmZ" not in said and "HcmV" not in said and "+b" in said
    text = show(review.render_review(job(changed_files=["p.png", "x"]), diff, NOW))
    assert "+0 -0" not in text and "changed  p.png" in text


def test_a_review_says_what_a_job_asks_for():
    report = {"outcome": "needs_approval", "summary": "Planned it.", "requested_profile": "edit+network", "reason": "The page is online."}
    text = show(review.render_review(job(state="needs_approval", report=report), DIFF, NOW))
    assert "Asks for: edit+network" in text and "The page is online." in text


def test_review_alone_lists_the_work_that_waits(monkeypatch, capsys):
    jobs = [job(), job(id="sent", pull_request="https://x"), job(id="none", changed_files=[]), job(id="busy", state="running")]
    monkeypatch.setattr(client, "Client", lambda: Daemon({"/jobs": {"jobs": jobs}}))
    assert review.run_review([], True) == 0
    listed = json.loads(capsys.readouterr().out)["jobs"]
    assert [one["id"] for one in listed] == ["7f3a01"]
    jobs.clear()
    assert review.run_review([], False) == 0 and "No job" in capsys.readouterr().out


def test_a_review_of_a_running_job_says_how_to_watch_it(monkeypatch, capsys):
    class Daemon:
        def get(self, path):
            return {"job": job(state="running", finished_at=None)}

    monkeypatch.setattr(review.client, "Client", Daemon)
    assert review.run_review(["7f3a01"], False) == 1
    assert capsys.readouterr().err == "Job 7f3a01 is running. Watch it: retep watch 7f3a01\n"


def test_the_test_command_fits_the_project(tmp_path):
    assert review.propose_tests(tmp_path) is None
    (tmp_path / "package.json").write_text('{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}')
    assert review.propose_tests(tmp_path) is None
    (tmp_path / "package.json").write_text('{"keywords": ["test"]}')
    assert review.propose_tests(tmp_path) is None
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest run"}}')
    assert review.propose_tests(tmp_path) == "npm test"
    (tmp_path / "uv.lock").touch()
    assert review.propose_tests(tmp_path) == "uv run pytest -q"


def test_tests_run_only_after_a_yes_and_without_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_SECRET", "x")
    command = 'test -z "$MY_SECRET" && touch ran'
    answers = [command, "n", command, "y"]
    monkeypatch.setattr("builtins.input", lambda *_: answers.pop(0))
    assert review._test(tmp_path) is None and not (tmp_path / "ran").exists()
    assert review._test(tmp_path) == f"`{command}` passed." and (tmp_path / "ran").exists()


def test_discard_keeps_the_changes_and_ends_the_job(world, web):
    made = world.submit("fake:edit")
    done = world.wait(made.id, "succeeded")
    (done.worktree / "later.txt").write_text("by hand\n")
    before = git(world.repo, "rev-parse", "HEAD")
    answer = web.post(f"/jobs/{made.id}/discard")
    assert answer.status_code == 200, answer.text
    after = answer.json()["job"]
    assert after["state"] == "cancelled" and after["branch"] is None and after["worktree"] is None
    kept = paths.set_aside_root() / made.id / world.repo.name
    assert not done.worktree.exists() and (kept / "later.txt").read_text() == "by hand\n"
    assert not git(world.repo, "branch", "--list", done.branch).strip()
    branch = f"retep/set-aside/{made.id}"
    assert git(world.repo, "show", f"{branch}:later.txt").strip() == "by hand"
    assert str(kept) in after["note"].replace("/private/", "/") or str(kept.resolve()) in after["note"]
    assert branch in after["note"] and git(kept, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert git(world.repo, "rev-parse", "HEAD") == before
    patch = (paths.job_folder(made.id) / "diff.patch").read_text()
    assert "fake work" in patch and "by hand" in patch
    assert web.post(f"/jobs/{made.id}/discard").status_code == 400
    assert web.post(f"/jobs/{made.id}/resume", json={}).status_code == 400


def test_a_running_job_cannot_be_discarded(world, web):
    made = world.submit("fake:wait")
    world.wait(made.id, "running")
    answer = web.post(f"/jobs/{made.id}/discard")
    assert answer.status_code == 400 and "Stop it first" in answer.json()["detail"]
    world.agent.release()
    assert world.wait(made.id).worktree.is_dir()


class Daemon:
    def __init__(self, answers):
        self.answers = answers
        self.posts = []

    def get(self, path):
        return self.answers[path]

    def post(self, path, body=None, timeout=0):
        self.posts.append((path, body))
        return {"job": {**self.answers.get("job", job()), **(body or {})}}


@pytest.fixture
def github_repo(tmp_path, monkeypatch):
    """A repository whose origin is a bare one here, which git is told is on GitHub."""
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    repo = make_repo(tmp_path / "app")
    git(repo, "branch", "-M", "main")
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "branch", "retep/7f3a01")
    run = review._run
    calls = []
    # What GitHub says of the repository, and of the branch's open pull request.
    state = SimpleNamespace(about="PUBLIC trunk", open="")

    def fake_run(command, folder, given=None):
        if command[0] == "gh":
            calls.append((command, given))
            if command[1] == "repo":
                return state.about
            return state.open if command[2] == "list" else "https://github.com/me/app/pull/5"
        if command[1:3] == ["remote", "get-url"]:
            return "https://github.com/me/app.git"
        return run(command, folder, given)

    monkeypatch.setattr(review, "_run", fake_run)
    monkeypatch.setattr(review, "_gh", lambda: "gh")
    project = {"id": "p1", "name": "app", "path": str(repo), "remote": "git@github.com:me/app.git"}
    state.repo = repo
    state.bare = bare
    state.calls = calls
    state.daemon = Daemon({"/projects": {"projects": [project]}})
    return state


def test_a_pull_request_is_made_only_after_a_yes(github_repo, monkeypatch, capsys):
    one = job(base_commit=git(github_repo.repo, "rev-parse", "HEAD").strip())
    answers = ["n", "y"]
    monkeypatch.setattr("builtins.input", lambda *_: answers.pop(0))
    assert review._pull(github_repo.daemon, "/jobs/7f3a01", one, DIFF, None) is None
    assert "retep/7f3a01" not in git(github_repo.bare, "branch") and github_repo.daemon.posts == []
    said = capsys.readouterr().out
    assert "me/app, which is public" in said and "into main" in said and "password or key" in said
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, DIFF, "`pytest` passed.")
    assert "retep/7f3a01" in git(github_repo.bare, "branch")
    command, body = github_repo.calls[-1]
    assert command[1:3] == ["pr", "create"] and command[command.index("--base") + 1] == "main"
    assert "`pytest` passed." in body
    assert github_repo.daemon.posts == [("/jobs/7f3a01/pull", {"url": "https://github.com/me/app/pull/5"})]


def test_work_on_a_pull_request_goes_into_its_branch(github_repo, monkeypatch, capsys):
    """Its commits are on GitHub already, so they are not called the person's own."""
    repo = github_repo.repo
    theirs = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "From somebody else").strip()
    git(repo, "push", "-q", "origin", f"{theirs}:refs/heads/login")
    git(repo, "update-ref", "refs/retep/pulls/4", theirs)
    git(repo, "update-ref", "-d", "refs/remotes/origin/login")
    asked = []

    def details(repository, number):
        asked.append((repository, number))
        return {"branch": "login", "from_fork": False, "failing": [], "asked": []}

    monkeypatch.setattr(github, "pull_details", details)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    one = job(base_commit=theirs, base_ref="refs/retep/pulls/4")
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    said = capsys.readouterr().out
    assert "into login" in said and "of your own commits" not in said
    assert asked == [("me/app", 4)]

    def silent(repository, number):
        raise github.GitHubError("GitHub did not answer.")

    monkeypatch.setattr(github, "pull_details", silent)
    with pytest.raises(review.ReviewError, match="did not answer"):
        review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)


def test_a_branch_goes_only_where_the_person_is_told(github_repo, monkeypatch):
    """git can send to another address than the one it reads from."""
    answered = review._run

    def run(command, folder, given=None):
        if command[1:3] == ["remote", "get-url"] and "--push" in command:
            return "https://github.com/me/app.git\nhttps://github.com/other/app.git"
        return answered(command, folder, given)

    monkeypatch.setattr(review, "_run", run)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    with pytest.raises(review.ReviewError, match="is not me/app"):
        review._pull(github_repo.daemon, "/jobs/7f3a01", job(base_commit="HEAD"), DIFF, None)
    assert "retep/7f3a01" not in git(github_repo.bare, "branch")


def add_copy(github_repo, tmp_path):
    """Make the job's worktree, with one commit of its own, and return the job."""
    copy = tmp_path / "copy"
    base = git(github_repo.repo, "rev-parse", "HEAD").strip()
    git(github_repo.repo, "worktree", "add", "-q", str(copy), "retep/7f3a01")
    (copy / "app.py").write_text("new\n")
    git(copy, "add", ".")
    git(copy, "commit", "-q", "-m", "work")
    git_dir = git(copy, "rev-parse", "--absolute-git-dir").strip()
    return copy, job(base_commit=base, worktree=str(copy), git_dir=git_dir)


def test_later_changes_in_the_copy_are_named_because_they_are_not_sent(github_repo, tmp_path, monkeypatch, capsys):
    copy, one = add_copy(github_repo, tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    assert "not sent" not in capsys.readouterr().out
    (copy / "by hand.txt").write_text("x\n")
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    assert "not sent: by hand.txt" in capsys.readouterr().out


def test_an_open_pull_request_gets_the_changes_and_a_merged_one_is_replaced(github_repo, tmp_path, monkeypatch, capsys):
    copy, one = add_copy(github_repo, tmp_path)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    # It was opened, but Retep did not live to note it.
    github_repo.open = "https://github.com/me/app/pull/4"
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    assert "Sent." in capsys.readouterr().out
    assert github_repo.daemon.posts == [("/jobs/7f3a01/pull", {"url": "https://github.com/me/app/pull/4"})]
    one["pull_request"] = github_repo.open
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    assert "has all of this already" in capsys.readouterr().out
    github_repo.open = ""
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    said = capsys.readouterr().out
    assert "no longer open" in said and "Opened: https://github.com/me/app/pull/5" in said
    assert github_repo.daemon.posts[-1][1] == {"url": "https://github.com/me/app/pull/5"}


def test_a_pull_request_says_nothing_secret_or_internal(github_repo, monkeypatch):
    prompt = "Use password=hunter2hunter2 to log in" + review.jobcommands.AWAY
    one = job(base_commit=git(github_repo.repo, "rev-parse", "HEAD").strip(), prompt=prompt, report=None)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    command, body = github_repo.calls[-1]
    assert "hunter2" not in " ".join(command) + body and "The person is away" not in body


def test_the_commit_of_a_job_names_no_secret(world):
    made = world.submit("fake:edit with password=hunter2hunter2")
    world.wait(made.id, "succeeded")
    title = git(world.repo, "log", "-1", "--format=%s", f"retep/{made.id}")
    assert "fake:edit with" in title and "hunter2" not in title


def test_why_there_can_be_no_pull_request(github_repo, monkeypatch):
    one = job(base_commit=git(github_repo.repo, "rev-parse", "HEAD").strip(), base_ref="HEAD")
    github_repo.about = "PRIVATE "
    with pytest.raises(review.ReviewError, match="no branch on GitHub"):
        review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    project = github_repo.daemon.answers["/projects"]["projects"][0]
    project["remote"] = None
    with pytest.raises(review.ReviewError, match="git merge retep/7f3a01"):
        review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    project["path"] += "-moved"
    with pytest.raises(review.ReviewError, match="relink"):
        review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)


def test_work_is_not_stranded_when_its_project_moves(world, web):
    made = world.submit("fake:edit")
    world.wait(made.id, "succeeded")
    moved = world.repo.with_name("elsewhere")
    world.repo.rename(moved)
    checkouts = [Checkout(path=moved, is_main=True, last_active=time.time())]
    world.store.sync_projects([FoundProject(str(moved), "git", moved, None, checkouts)])
    world.store.relink("app", moved)
    world.jobs.allow(world.ids["app"], None)
    assert web.post(f"/jobs/{made.id}/resume", json={"message": "fake:edit"}).status_code == 200
    world.wait(made.id, "succeeded")
    assert git(moved, "show", f"retep/{made.id}:fake.txt").strip().split("\n") == ["fake work", "fake work"]
    answer = web.post(f"/jobs/{made.id}/discard")
    assert answer.status_code == 200, answer.text
    assert not git(moved, "branch", "--list", f"retep/{made.id}").strip()
    assert git(moved, "branch", "--list", "retep/set-aside/*").strip()


def test_own_commits_that_would_go_along_are_named(github_repo, monkeypatch, capsys):
    git(github_repo.repo, "commit", "-q", "--allow-empty", "-m", "not pushed")
    one = job(base_commit=git(github_repo.repo, "rev-parse", "HEAD").strip())
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    review._pull(github_repo.daemon, "/jobs/7f3a01", one, "", None)
    assert "1 of your own commits" in capsys.readouterr().out


# remember


def test_notes_reach_new_agent_sessions_of_their_project(world, web):
    assert web.post("/memories", json={"project": "app", "text": "Use  explicit\nloops"}).status_code == 200
    web.post("/memories", json={"text": "Be brief"})
    web.post("/memories", json={"project": "notes", "text": "Only for notes"})
    refused = web.post("/memories", json={"text": "password: hunter2hunter2"})
    assert refused.status_code == 400 and "hunter2" not in refused.text
    assert web.post("/memories", json={"project": "nope", "text": "x"}).status_code == 400
    listed = web.get("/memories?project=app").json()["memories"]
    assert [(note["text"], note["everywhere"]) for note in listed] == [("Use explicit loops", False), ("Be brief", True)]
    made = world.submit("fake:edit")
    world.wait(made.id)
    prompt = world.jobs.attempts(made.id)[0].prompt
    assert "- Use explicit loops" in prompt and "- Be brief" in prompt and "Only for notes" not in prompt
    assert web.post("/memories/forget", json={"id": listed[0]["id"]}).json()["memory"]["project"] == "app"
    assert web.post("/memories/forget", json={"id": listed[0]["id"]}).status_code == 400


def test_a_note_finds_its_project_in_any_letter_case(web):
    assert web.post("/memories", json={"project": "APP", "text": "x"}).json()["memory"]["project"] == "app"
    refused = web.post("/memories", json={"project": "Use", "text": "explicit loops"})
    assert refused.status_code == 400 and "--everywhere" in refused.json()["detail"]


def test_a_session_that_goes_on_is_not_told_again():
    one = SimpleNamespace(prompt="Fix it", parent_id=None, next_profile=None, next_message=None)
    text = jobinput.build_prompt(one, None, None, [], "session", [{"text": "Be brief"}])
    assert "Be brief" not in text and memory.told([]) is None


def test_ask_knows_the_notes_of_the_projects_it_is_about():
    view = StatusView(active=[], quiet=["app", "ap"], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={"p1": "app", "p2": "ap"})
    notes = []
    for number, project_id in enumerate(("p1", "p2", None)):
        notes.append({"id": number, "project_id": project_id, "text": "x", "created_at": 1.0})
    facts, _ = ask_input("What about app?", view, [], [], False, notes)
    assert [fact.id for fact in facts] == ["retep.note:0", "retep.note:2"]


def test_codex_can_be_told_of_facts_that_belong_to_no_project(world):
    from retep.reasoner import codex

    world.jobs.remember(None, "Be brief", 1.0)
    world.wait(world.submit("fake:edit").id)
    view = StatusView(active=[], quiet=["app"], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={"p1": "app"})
    facts, names = ask_input("What is done?", view, [], world.jobs.jobs(), False, world.jobs.memories())
    told = codex._prompt("Answer.", facts, names)
    assert '"kind": "retep.job"' in told and '"project": null' in told and "Be brief" in told


def test_the_prompt_takes_an_apostrophe_in_a_note():
    assert repl.split_line("/remember app Don't use mocks") == ["/remember", "app", "Don't use mocks"]
    assert repl.split_line("/remember --everywhere Don't use mocks") == ["/remember", "--everywhere", "Don't use mocks"]


# notify


@pytest.fixture
def told(jobs):
    config = Config(roots=[], exclude=[], notify=True)
    state = SimpleNamespace(told=[], sessions=[], plans=[], config=config)
    state.notifier = notifier.Notifier(
        jobs, config, lambda title, text: state.told.append((title, text)),
        lambda: state.sessions, lambda: state.plans,
    )
    return state


def test_only_changes_of_jobs_are_told_and_once(world, told):
    first = world.submit("fake:edit please")
    world.wait(first.id)
    told.notifier.look(NOW)
    told.notifier.look(NOW + 1)
    assert len(told.told) == 1 and "retep review " + first.id in told.told[0][1]
    told.config.notify = False
    second = world.submit("fake:block")
    world.wait(second.id)
    told.notifier.look(NOW + 2)
    told.config.notify = True
    told.notifier.look(NOW + 3)
    assert len(told.told) == 1


def test_sessions_and_plans_are_told_when_they_come_to_need_the_person(told):
    old = {"id": "a", "pid": 1, "state": "needs you", "folder": "/p/mint"}
    told.sessions = [old]
    told.plans = [Plan("codex", windows=[Window("Week", 95.0, None, None, "", True)])]
    told.notifier.look(NOW)
    assert told.told == []
    told.sessions = [old, {**old, "id": "b", "folder": "/p/engine"}, {**old, "id": "c", "pid": None}]
    told.plans = [Plan("codex", error="No answer."), Plan("claude", windows=[Window("Week", 93.0, None, None, "", True)])]
    told.notifier.look(NOW + 4000)
    told.plans = [Plan("codex", windows=[Window("Week", 96.0, None, None, "", True)])]
    told.notifier.look(NOW + 8000)
    assert [title for title, _ in told.told] == ["Claude · engine", "Claude plan is running low"]


def test_a_notification_that_fails_is_reported(jobs):
    def fail(title, text):
        raise subprocess.CalledProcessError(1, "osascript")

    made = notifier.Notifier(jobs, Config(roots=[], exclude=[]), fail)
    made.tell("a", "b")
    assert "did not take" in made.error


def test_notify_is_saved(web, world):
    assert web.get("/notify").json() == {"on": False, "evening": 19, "error": None}
    assert web.post("/notify", json={"on": True}).json()["on"] and world.config.notify
    assert "notify = true" in (paths.home() / "config.toml").read_text()


# handoff


def write_lines(file, records):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("not json\n" + "\n".join(json.dumps(record) for record in records))


def claude_line(role, content, **more):
    return {"type": role, "message": {"role": role, "content": content}, **more}


def test_messages_are_read_from_both_kinds_of_session(tmp_path):
    claude = tmp_path / "c.jsonl"
    write_lines(claude, [
        claude_line("user", "Add a login page"), claude_line("user", "a rule", isMeta=True),
        claude_line("user", "<command-name>/x</command-name>"), claude_line("user", "summary", isCompactSummary=True),
        claude_line("user", [{"type": "tool_result", "content": "file text"}]),
        claude_line("assistant", [{"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "Done with the form."}]),
    ])
    assert handoff.read_messages("claude", claude) == (["Add a login page"], ["Done with the form."])
    codex = tmp_path / "x.jsonl"

    def line(role, kind, text):
        return {"type": "response_item", "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}

    write_lines(codex, [
        {"type": "session_meta", "payload": {"cwd": "/x"}}, line("developer", "input_text", "rules"),
        line("user", "input_text", "<environment_context>"), line("user", "input_text", "Fix it"), line("assistant", "output_text", "Fixed."),
    ])
    assert handoff.read_messages("codex", codex) == (["Fix it"], ["Fixed."])


@pytest.fixture
def claude_session(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "engine")
    (repo / "README.md").write_text("Half way\n")
    (repo / ".env").write_text("PASSWORD=first")
    git(repo, "add", "-f", ".env")
    home = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    asked = []
    for number in range(12):
        asked.append(claude_line("user", f"request {number}", cwd=str(repo)))
    asked.append(claude_line("user", "the key is sk-abcdefghijklmnopqrstuvwxyz", cwd=str(repo)))
    write_lines(home / "projects" / "x" / "s1.jsonl", asked)
    answers = {
        "/projects": {"projects": [{"name": "Engine", "path": str(repo)}]},
        "/memories?project=Engine": {"memories": [{"text": "Be brief"}]},
        "/jobs": {"jobs": [job()]},
    }
    monkeypatch.setattr(client, "Client", lambda: Daemon(answers))
    monkeypatch.setattr(handoff.agentsview, "claude_sessions", lambda: [])
    monkeypatch.setattr(handoff, "program", lambda agent: "/bin/echo")
    return repo


def test_a_handoff_tells_the_goal_the_state_and_no_secrets(claude_session, capsys):
    assert handoff.run_handoff(["engine"], True) == 0
    answer = json.loads(capsys.readouterr().out)
    text = answer["brief"]
    assert (answer["from"], answer["to"], answer["folder"]) == ("claude", "codex", str(claude_session))
    for there in ("> request 0", "> request 11", "5 messages in between", "- Be brief", "+Half way", ".env"):
        assert there in text
    for absent in ("request 4\n", "sk-abc", "PASSWORD"):
        assert absent not in text


def test_a_handoff_masks_a_secret_before_it_cuts():
    secret = "ghp_" + "a" * 36
    text = "x" * (handoff.MESSAGE_LENGTH - 11) + " " + secret
    assert "ghp_" not in handoff._quote([text])


def test_sessions_that_cannot_be_handed_over_are_passed_over(claude_session, tmp_path, capsys):
    sessions = tmp_path / "claude" / "projects" / "x"
    later = time.time() + 5
    gone = str(claude_session / ".worktrees" / "merged")
    write_lines(sessions / "gone.jsonl", [claude_line("user", "old work", cwd=gone)])
    write_lines(sessions / "empty.jsonl", [claude_line("user", "[Request interrupted by user]", cwd=str(claude_session))])
    for name in ("gone", "empty"):
        os.utime(sessions / f"{name}.jsonl", (later, later))
    assert handoff.run_handoff(["engine"], True) == 0
    assert "> request 0" in json.loads(capsys.readouterr().out)["brief"]
    (sessions / "s1.jsonl").unlink()
    (sessions / "empty.jsonl").unlink()
    assert handoff.run_handoff(["engine"], True) == 1 and "is gone" in capsys.readouterr().err


def test_a_handoff_takes_every_id_that_agents_shows(claude_session, tmp_path, monkeypatch, capsys):
    asked = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Fix it"}]}
    file = tmp_path / "codex" / "sessions" / "1" / "2" / "3" / "x.jsonl"
    file.parent.mkdir(parents=True)
    meta = {"type": "session_meta", "payload": {"cwd": str(claude_session)}}
    file.write_text(json.dumps(meta) + "\n" + json.dumps({"type": "response_item", "payload": asked}))
    process = SimpleNamespace(name=lambda: "codex", cwd=lambda: str(claude_session))
    monkeypatch.setattr(handoff.psutil, "Process", lambda pid: process)
    assert handoff.run_handoff(["4242"], True) == 0
    answer = json.loads(capsys.readouterr().out)
    assert (answer["from"], answer["to"], answer["first_request"]) == ("codex", "claude", "Fix it")
    assert handoff.run_handoff(["7f3a01"], True) == 1
    assert "retep resume 7f3a01 --agent claude" in capsys.readouterr().err


def test_a_team_is_not_handed_over(claude_session, monkeypatch, capsys):
    answers = {"/projects": {"projects": []}, "/jobs": {"jobs": [{**job(), "is_team": True}]}}
    monkeypatch.setattr(client, "Client", lambda: Daemon(answers))
    assert handoff.run_handoff(["7f3a01"], True) == 1
    said = capsys.readouterr().err
    assert "done by a team" in said and 'retep resume 7f3a01 "<message>" --agent codex' in said


def test_a_handoff_outside_projects_still_has_the_notes_for_all(monkeypatch):
    notes = [{"text": "Be brief", "everywhere": True}, {"text": "Only here", "everywhere": False}]
    monkeypatch.setattr(client, "Client", lambda: Daemon({"/memories": {"memories": notes}}))
    assert handoff._notes(None) == notes[:1]


def test_a_handoff_opens_the_other_agent_only_after_a_yes(claude_session, monkeypatch, capsys):
    started = []
    real = subprocess.run

    def run(command, **options):
        if command[0] == "/bin/echo":
            started.append((command, options["cwd"]))
            return SimpleNamespace(returncode=0)
        return real(command, **options)

    monkeypatch.setattr(handoff.subprocess, "run", run)
    assert handoff.run_handoff(["Engine"], False) == 1
    monkeypatch.setattr(handoff.jobcommands, "_has_terminal", lambda: True)
    answers = ["n", "y"]
    monkeypatch.setattr("builtins.input", lambda *_: answers.pop(0))
    assert handoff.run_handoff(["Engine"], False) == 0 and started == []
    assert handoff.run_handoff(["Engine"], False) == 0
    assert started[0][1] == claude_session and "taking over" in started[0][0][1]
    assert handoff.run_handoff(["nothing"], False) == 1


# do


def test_do_goes_by_the_list_that_was_shown(retep_home, monkeypatch, capsys):
    assert docommand.run_do(["1"], False) == 1 and "retep today" in capsys.readouterr().err
    done = {**job(), "state": "succeeded", "finished_at": NOW - 60}
    chosen = today.pick({"jobs": [done], "projects": {"active": [], "to_review": [done]}}, NOW)
    items = today.first_items(chosen, NOW)
    assert [item["about"]["id"] for item in items] == ["7f3a01"] and items[0]["text"].startswith("Review job 7f3a01")
    docommand.keep(items, time.time())
    assert (paths.home() / "today.json").stat().st_mode & 0o777 == 0o600
    opened = []
    monkeypatch.setattr(client, "Client", lambda: Daemon({"/jobs/7f3a01": {"job": done}}))
    monkeypatch.setattr(docommand.review, "run_review", lambda args, as_json: opened.append(args) or 0)
    assert docommand.run_do(["1"], False) == 0 and opened == [["7f3a01"]]
    assert docommand.run_do(["2"], False) == 1
    docommand.keep(items, time.time() - 90000)
    assert docommand.run_do(["1"], False) == 1


def test_do_suggests_a_job_for_a_failing_pull_request(tmp_path, monkeypatch, capsys):
    pull = {"repository": "Me/App", "number": 4, "title": "Login", "checks": "FAILURE", "review": None}
    details = {"branch": "login", "from_fork": False, "failing": ["unit"], "asked": ["Rename it"]}
    project = {"name": "app", "path": str(make_repo(tmp_path / "app")), "remote": "https://github.com/me/app", "missing": False}
    monkeypatch.setattr(client, "Client", lambda: Daemon({"/projects": {"projects": [project]}}))
    monkeypatch.setattr(github, "pull_details", lambda repository, number: details)
    fetched = []
    monkeypatch.setattr(docommand.review, "_run", lambda command, folder: fetched.append(command))
    monkeypatch.setattr(docommand.jobcommands, "_has_terminal", lambda: True)
    started = []
    monkeypatch.setattr(docommand.jobcommands, "run_run", lambda args, as_json, told=None: started.append(args) or 0)
    answers = ["", "start", "Only look"]
    monkeypatch.setattr("builtins.input", lambda *_: answers.pop(0))
    assert docommand._pull(pull) == 0 and started == []
    docommand._pull(pull)
    docommand._pull(pull)
    assert started[0][:5] == ["--from", "refs/retep/pulls/4", "--solo", "--", "app"]
    assert "unit" in started[0][5] and "> Rename it" in started[0][5] and started[1][5] == "Only look"
    assert fetched[0][-1] == "+refs/heads/login:refs/retep/pulls/4"
    details["from_fork"] = True
    assert docommand._pull(pull) == 1


def test_course_files_are_found_by_the_name_canvas_uses():
    files = [{"course": "MATH110", "path": "a"}, {"course": "MATH1", "path": "b"}, {"course": "", "path": "c"}]
    assert docommand.course_files("MATH 110 - LEC 001", files) == ["a"]
    assert docommand.course_files("STAT 134", files) == []


def test_a_handoff_leaves_out_what_is_in_secret_folders_and_login_files(tmp_path):
    repo = make_repo(tmp_path / "app")
    names = ["secrets/prod.txt", "deep/Credentials/a/b.json", ".netrc", "deep/.npmrc", "id_rsa", "deep/.env.local", ".envrc", "deep/.env-prod", "plain.txt"]
    for text in ("old", "changed"):
        for name in names:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(f"{text} {name}\n")
        git(repo, "add", "-f", ".")
        if text == "old":
            git(repo, "commit", "-q", "-m", "x")
    told = handoff.changes_in(repo)
    assert "+changed plain.txt" in told
    for name in names[:-1]:
        assert name in told and f"changed {name}" not in told


def test_nothing_is_sent_or_run_once_a_job_has_changed_elsewhere(monkeypatch, capsys):
    shown = job()
    monkeypatch.setattr(review, "_pull", lambda *_: pytest.fail("sent"))
    monkeypatch.setattr(review, "_test", lambda *_: pytest.fail("run"))
    for latest, diff in ((job(state="running"), DIFF), (job(finished_at=NOW), DIFF), (job(), DIFF + "+more\n")):
        web = Daemon({"/jobs/7f3a01": {"job": latest}, "/jobs/7f3a01/diff": {"diff": diff}})
        for action in ("pr", "test"):
            monkeypatch.setattr("builtins.input", lambda *_, action=action: action)
            assert review._choose(web, "/jobs/7f3a01", shown, DIFF) == 1
            assert "has changed since" in capsys.readouterr().err


def test_a_new_session_gets_no_half_of_a_secret(world):
    done = world.wait(world.submit("fake:edit").id)
    (paths.job_folder(done.id) / "diff.patch").write_text("x" * (jobinput.MAX_DIFF - 11) + " ghp_" + "a" * 36)
    prompt = jobinput.build_prompt(done, world.store.projects()[0], done.worktree, world.jobs.attempts(done.id), None)
    assert "ghp_" not in prompt
