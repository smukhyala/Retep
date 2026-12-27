import hashlib
import json
import re
import shutil
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import git, make_project, make_repo

from retep import paths
from retep.config import Config
from retep.discovery import discover
from retep.jobstore import DuplicateSubmission, JobStore, SubmissionCancelled, _content_hash
from retep.models import Checkout, FoundProject, JobRequest, Report

PROJECT = make_project(Path("/p/app"))


def submit(jobs, prompt="fix it", now=10.0, **request):
    return jobs.submit(JobRequest("app", prompt, **request), PROJECT, "fake", now)[0]


def in_threads(count, work) -> tuple[list, list]:
    """Run work(number) in threads that start together. Return its results and its errors."""
    results = []
    errors = []
    barrier = threading.Barrier(count)

    def run(number):
        barrier.wait()
        try:
            results.append(work(number))
        except Exception as error:
            errors.append(error)

    threads = []
    for number in range(count):
        thread = threading.Thread(target=run, args=(number,))
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    return results, errors


def test_job_round_trip(jobs):
    request = JobRequest("app", "fix it", "read", from_ref="dev", origin="icloud")
    job, created = jobs.submit(request, PROJECT, "fake", 10.0)
    assert created is True
    assert re.fullmatch("[0-9a-f]{6}", job.id)
    assert (job.project_id, job.project_name) == (PROJECT.id, "app")
    assert (job.prompt, job.agent, job.profile) == ("fix it", "fake", "read")
    assert (job.origin, job.machine, job.state) == ("icloud", "local", "queued")
    assert (job.created_at, job.finished_at, job.from_ref) == (10.0, None, "dev")

    changes = {
        "finished_at": 20.0,
        "base_ref": "dev",
        "base_commit": "abc",
        "branch": "retep/" + job.id,
        "worktree": Path("/w/x"),
        "common_dir": Path("/p/app/.git"),
        "git_dir": Path("/p/app/.git/worktrees/x"),
        "uncommitted": 3,
        "changed_files": ["a.py", "b c.py"],
        "report": Report("needs_approval", "Stuck.", "edit+network", "To install."),
        "error": "an error",
        "note": "a note",
        "next_message": "go on",
        "next_agent": "other",
        "next_profile": "edit+network",
    }
    updated = jobs.update_job(job.id, **changes)

    assert updated == replace(job, **changes)
    jobs.close()
    reopened = JobStore(paths.db_path())
    assert reopened.job(job.id) == updated
    assert reopened.jobs() == [updated]
    cleared = reopened.update_job(job.id, report=None, worktree=None)
    assert cleared.report is None and cleared.worktree is None
    reopened.close()


def test_jobs_are_listed_newest_first_and_the_queue_oldest_first(jobs):
    first = submit(jobs, now=1.0)
    second = submit(jobs, now=2.0)
    third = submit(jobs, now=3.0)
    jobs.move(second.id, ["queued"], "cancelled")
    listed = []
    for job in jobs.jobs(limit=2):
        listed.append(job.id)
    waiting = []
    for job in jobs.jobs_in(["queued"]):
        waiting.append(job.id)
    assert listed == [third.id, second.id]
    assert waiting == [first.id, third.id]
    assert len(jobs.jobs_in(["queued", "cancelled"])) == 3
    assert jobs.jobs_in([]) == []


def test_same_submission_twice_returns_the_same_job(jobs):
    request = JobRequest("app", "fix it", submission_id="s1")
    first, _ = jobs.submit(request, PROJECT, "fake", 10.0)
    # The default agent may have changed in between: what was asked for is still the same.
    second, created = jobs.submit(request, PROJECT, "other", 99.0)
    assert second.id == first.id and created is False
    assert second == first
    assert len(jobs.jobs()) == 1


def test_submissions_without_an_id_are_separate_jobs(jobs):
    assert submit(jobs).id != submit(jobs).id


@pytest.mark.parametrize(
    "change",
    [
        {"project": "other"},
        {"prompt": "break it"},
        {"profile": "read"},
        {"agent": "other"},
        {"from_ref": "dev"},
        {"model": "opus"},
    ],
)
def test_same_submission_id_with_other_content_is_refused(jobs, change):
    request = JobRequest("app", "fix it", submission_id="s1")
    first, _ = jobs.submit(request, PROJECT, "fake", 10.0)
    with pytest.raises(DuplicateSubmission):
        jobs.submit(replace(request, **change), PROJECT, "fake", 10.0)
    assert jobs.jobs() == [first]


@pytest.mark.parametrize("shared", [True, False])
def test_two_threads_submitting_one_id_create_one_job(jobs, shared):
    other = JobStore(paths.db_path())

    def work(number):
        chosen = jobs
        if number % 2 and not shared:
            chosen = other
        request = JobRequest("app", "fix it", submission_id="s1")
        return chosen.submit(request, PROJECT, "fake", 10.0)

    results, errors = in_threads(8, work)
    other.close()

    assert errors == []
    ids = set()
    created = 0
    for job, is_new in results:
        ids.add(job.id)
        created += is_new
    assert len(ids) == 1 and created == 1
    assert len(jobs.jobs()) == 1


def test_cancel_before_submit_blocks_the_job(jobs):
    assert jobs.cancel_submission("s1", 5.0) is None
    assert jobs.cancel_submission("s1", 6.0) is None
    for _ in range(2):
        with pytest.raises(SubmissionCancelled, match="s1"):
            submit(jobs, submission_id="s1")
    assert jobs.jobs() == []
    assert jobs.refusal("s1") is None
    # Another submission is not affected.
    submit(jobs, submission_id="s2")


def test_cancel_after_submit_returns_the_job(jobs):
    job = submit(jobs, submission_id="s1")
    assert jobs.cancel_submission("s1", 20.0) == job
    # Nothing was recorded against the submission: it still answers with its job.
    assert submit(jobs, submission_id="s1") == job


def test_refused_submission_stays_refused(jobs):
    jobs.refuse_submission("s1", "app is not allowed.", 5.0)
    jobs.refuse_submission("s1", "Another reason.", 6.0)
    assert jobs.cancel_submission("s1", 7.0) is None
    jobs.close()
    reopened = JobStore(paths.db_path())
    assert reopened.refusal("s1") == "app is not allowed."
    with pytest.raises(ValueError, match="^app is not allowed.$") as caught:
        submit(reopened, submission_id="s1")
    assert caught.type is ValueError
    assert reopened.jobs() == []
    assert reopened.refusal("unknown") is None
    reopened.close()


def test_cancelled_submission_cannot_become_refused(jobs):
    jobs.cancel_submission("s1", 5.0)
    jobs.refuse_submission("s1", "Too late.", 6.0)
    assert jobs.refusal("s1") is None
    with pytest.raises(SubmissionCancelled):
        submit(jobs, submission_id="s1")


def test_refusing_a_submission_that_has_a_job_changes_nothing(jobs):
    job = submit(jobs, submission_id="s1")
    jobs.refuse_submission("s1", "Too late.", 20.0)
    assert jobs.refusal("s1") is None
    assert submit(jobs, submission_id="s1") == job


def test_job_wins_over_a_row_in_the_inbox(jobs):
    job = submit(jobs, submission_id="s1")
    connection = sqlite3.connect(paths.db_path())
    connection.execute("INSERT INTO inbox VALUES ('s1', 'refused', 'A reason.', 5.0)")
    connection.commit()
    connection.close()
    assert submit(jobs, submission_id="s1") == job
    assert jobs.cancel_submission("s1", 20.0) == job
    assert jobs.refusal("s1") is None


def test_submit_and_cancel_racing_leave_one_outcome(jobs):
    other = JobStore(paths.db_path())
    for number in range(30):
        name = f"s{number}"

        def work(which, name=name):
            if which == 0:
                try:
                    return "submit", submit(jobs, submission_id=name)
                except SubmissionCancelled:
                    return "submit", None
            return "cancel", other.cancel_submission(name, 10.0)

        results, errors = in_threads(2, work)
        assert errors == []
        outcome = dict(results)
        # Either both know the job, or there is none and never will be.
        assert outcome["submit"] == outcome["cancel"]
        if outcome["submit"] is None:
            with pytest.raises(SubmissionCancelled):
                submit(jobs, submission_id=name)
        else:
            assert submit(jobs, submission_id=name) == outcome["submit"]
    other.close()


def test_jobs_are_found_by_origin(jobs):
    first = submit(jobs, now=1.0, origin="icloud")
    submit(jobs, now=2.0)
    second = submit(jobs, now=3.0, origin="icloud")
    assert jobs.jobs_from("icloud") == [first, second]
    assert jobs.jobs_from("other") == []


def test_published_results_are_remembered(jobs):
    assert jobs.published("7f3a01.md") is None
    jobs.note_published("7f3a01.md", "one")
    jobs.note_published("7f3a01.md", "two")
    jobs.note_published("projects.txt", "three")
    jobs.close()
    reopened = JobStore(paths.db_path())
    assert reopened.published("7f3a01.md") == "two"
    assert reopened.published("projects.txt") == "three"
    reopened.close()


def test_attempts_are_numbered_and_updated(jobs):
    job = submit(jobs)
    first = jobs.add_attempt(job.id, "fake", "edit", "fix it", 11.0)
    assert (first.job_id, first.number, first.state) == (job.id, 1, "starting")
    assert (first.agent, first.profile, first.prompt) == ("fake", "edit", "fix it")
    assert (first.session_id, first.started_at, first.finished_at) == (None, 11.0, None)
    assert jobs.job(job.id).state == "running"

    done = jobs.update_attempt(job.id, 1, state="finished", session_id="s", finished_at=12.0)
    assert done == replace(first, state="finished", session_id="s", finished_at=12.0)
    jobs.move(job.id, ["running"], "failed", finished_at=12.0)
    pending = {"next_message": "again", "next_agent": "other", "next_profile": "read"}
    assert jobs.move(job.id, ["failed"], "queued", **pending) is True
    assert jobs.job(job.id).next_message == "again"

    second = jobs.add_attempt(job.id, "other", "read", "again", 13.0)

    assert second.number == 2
    assert jobs.attempts(job.id) == [done, second]
    # The attempt holds what was pending now, so it cannot be used a second time.
    after = jobs.job(job.id)
    assert (after.next_message, after.next_agent, after.next_profile) == (None, None, None)
    assert after.finished_at is None


def test_attempt_can_only_be_added_to_a_queued_job(jobs):
    job = submit(jobs)
    for state in ["running", "succeeded", "failed", "needs_approval", "cancelled", "interrupted"]:
        jobs.move(job.id, [jobs.job(job.id).state], state)
        with pytest.raises(ValueError):
            jobs.add_attempt(job.id, "fake", "edit", "fix it", 11.0)
        assert jobs.job(job.id).state == state
    with pytest.raises(ValueError):
        jobs.add_attempt("nope", "fake", "edit", "fix it", 11.0)
    assert jobs.attempts(job.id) == []


def test_two_threads_claiming_one_job_add_one_attempt(jobs):
    job = submit(jobs)
    other = JobStore(paths.db_path())

    def work(number):
        chosen = [jobs, other][number % 2]
        return chosen.add_attempt(job.id, "fake", "edit", "fix it", 11.0)

    results, errors = in_threads(8, work)
    other.close()

    assert len(results) == 1 and len(errors) == 7
    for error in errors:
        assert type(error) is ValueError
    assert len(jobs.attempts(job.id)) == 1


def test_move_refuses_an_unexpected_state(jobs):
    job = submit(jobs)
    jobs.add_attempt(job.id, "fake", "edit", "fix it", 11.0)
    assert jobs.move(job.id, ["queued"], "cancelled") is False
    assert jobs.move(job.id, ["queued"], "cancelled", note="no") is False
    assert jobs.job(job.id).state == "running" and jobs.job(job.id).note is None
    assert jobs.move(job.id, ["queued", "running"], "cancelled", note="yes") is True
    assert jobs.job(job.id).state == "cancelled" and jobs.job(job.id).note == "yes"
    assert jobs.move("nope", ["queued"], "cancelled") is False


def test_unknown_states_and_fields_are_refused(jobs):
    job = submit(jobs)
    with pytest.raises(ValueError):
        jobs.move(job.id, ["queued"], "done")
    with pytest.raises(ValueError):
        jobs.update_job(job.id, state="succeeded")
    with pytest.raises(ValueError):
        jobs.update_job(job.id, nonsense=1)
    with pytest.raises(ValueError):
        jobs.update_job("nope", note="x")
    with pytest.raises(ValueError):
        jobs.update_attempt(job.id, 1, state="running")
    jobs.add_attempt(job.id, "fake", "edit", "fix it", 11.0)
    with pytest.raises(ValueError):
        jobs.update_attempt(job.id, 1, state="nonsense")
    with pytest.raises(ValueError):
        jobs.update_attempt(job.id, 1, nonsense=2)


def test_ambiguous_prefix_is_refused(jobs, monkeypatch):
    ids = iter(["abc111", "abc111", "abc222", "d%f333"])
    monkeypatch.setattr("retep.jobstore.secrets.token_hex", lambda size: next(ids))
    first = submit(jobs)
    second = submit(jobs)
    third = submit(jobs)
    assert [first.id, second.id] == ["abc111", "abc222"]
    assert jobs.job("abc1") == first
    assert jobs.job("abc222") == second
    assert jobs.job("d%") == third
    with pytest.raises(ValueError, match="abc"):
        jobs.job("abc")
    for unknown in ["", "%", "zzz"]:
        with pytest.raises(ValueError, match="no job"):
            jobs.job(unknown)


def test_permission_is_given_and_taken_away(jobs):
    assert jobs.permission("p1") == (False, None)
    jobs.allow("p1", "uv sync")
    assert jobs.permission("p1") == (True, "uv sync")
    jobs.allow("p1", None)
    assert jobs.permission("p1") == (True, None)
    assert jobs.permission("p2") == (False, None)
    jobs.disallow("p1")
    assert jobs.permission("p1") == (False, None)


def found(path, key=None, kind="git", remote=None) -> FoundProject:
    if key is None:
        key = str(path)
        if kind == "git":
            key = str(path) + "/.git"
    return FoundProject(key, kind, Path(path), remote, [Checkout(Path(path), True, 5.0)])


def test_relink_and_duplicate_merge_keep_jobs_and_permission(store, jobs, tmp_path):
    original = store.sync_projects([found("/p/app")])[0]
    duplicate = store.sync_projects([found("/q/app")])[0]
    old_job, _ = jobs.submit(JobRequest("app", "a"), original, "fake", 1.0)
    new_job, _ = jobs.submit(JobRequest("app", "b"), duplicate, "fake", 2.0)
    jobs.allow(original.id, None)
    jobs.allow(duplicate.id, "uv sync")

    relinked = store.relink("p/app", Path("/q/app"))

    assert relinked.id == original.id
    assert jobs.job(old_job.id).project_id == original.id
    assert jobs.job(new_job.id).project_id == original.id
    # The project is another repository now, so agents need a new yes.
    assert jobs.permission(original.id) == (False, None)
    assert jobs.permission(duplicate.id) == (False, None)

    # Two rows of one repository, as a rename by letter case once left behind.
    base = tmp_path.resolve() / "projects"
    repo = make_repo(base / "App")
    if not (base / "app").exists():
        pytest.skip("this disk tells letter case apart")
    first = discover(Config(roots=[base], exclude=[]), [])[0]
    second = replace(first, local_key=str(base / "app" / ".git"), path=base / "app")
    for older_allowed in [True, False]:
        ids = []
        for project in store.sync_projects([first, second]):
            ids.append(project.id)
        rows = {}
        for project in store.projects():
            rows[str(project.path)] = project.id
        older = rows[str(repo)]
        younger = rows[str(base / "app")]
        assert older != younger
        if older_allowed:
            jobs.allow(older, "npm ci")
        else:
            jobs.disallow(older)
        jobs.allow(younger, "uv sync")
        project = make_project(base / "app", younger)
        job, _ = jobs.submit(JobRequest("app", "c"), project, "fake", 3.0)

        merged = store.sync_projects([second])
        assert len(merged) == 1 and merged[0].id == older
        assert jobs.job(job.id).project_id == older
        if older_allowed:
            assert jobs.permission(older) == (True, "npm ci")
        else:
            assert jobs.permission(older) == (False, None)
        assert jobs.permission(younger) == (False, None)
        store.sync_projects([first])


@pytest.mark.parametrize("change", ["repository", "remote", "moved git data"])
def test_changed_key_drops_the_permission(store, jobs, change):
    remote = "git@example.com:me/app.git"
    if change == "repository":
        before = found("/p/app", kind="folder")
        after = found("/p/app")
    elif change == "remote":
        before = found("/p/app", remote=remote)
        after = found("/p/app", key="/g/app.git", remote=remote)
    else:
        before = found("/p/app", key="/g/one.git", remote=remote)
        after = found("/p/app", key="/g/two.git", remote=remote)
    project = store.sync_projects([before])[0]
    jobs.allow(project.id, "uv sync")
    store.sync_projects([before])
    assert jobs.permission(project.id) == (True, "uv sync")

    assert store.sync_projects([after])[0].id == project.id

    assert jobs.permission(project.id) == (False, None)


def test_missing_project_keeps_its_permission(store, jobs):
    project = store.sync_projects([found("/p/app")])[0]
    jobs.allow(project.id, None)
    store.sync_projects([])
    assert store.sync_projects([found("/p/app")])[0].id == project.id
    assert jobs.permission(project.id) == (True, None)


def test_case_rename_keeps_the_permission(store, jobs, tmp_path):
    base = tmp_path.resolve() / "projects"
    repo = make_repo(base / "App")
    if not (base / "app").exists():
        pytest.skip("this disk tells letter case apart")
    config = Config(roots=[base], exclude=[])
    project = store.sync_projects(discover(config, []))[0]
    jobs.allow(project.id, "uv sync")
    repo.rename(base / "app")

    renamed = store.sync_projects(discover(config, []))[0]

    assert renamed.id == project.id and renamed.path == base / "app"
    assert jobs.permission(project.id) == (True, "uv sync")


def sync(store, root):
    return store.sync_projects(discover(Config(roots=[root], exclude=[]), []))


@pytest.mark.parametrize("remote", ["https://e.com/stranger.git", "https://e.com/mine.git", None])
@pytest.mark.parametrize("seen_missing", [True, False])
def test_other_repository_with_the_same_key_gets_no_permission(
    store, jobs, tmp_path, remote, seen_missing
):
    root = tmp_path.resolve() / "projects"
    app = make_repo(root / "app")
    if remote is not None:
        git(app, "remote", "add", "origin", "https://e.com/mine.git")
    project = sync(store, root)[0]
    jobs.allow(project.id, "npm ci")
    assert sync(store, root)[0].id == project.id
    assert jobs.permission(project.id) == (True, "npm ci")

    shutil.rmtree(app)
    if seen_missing:
        sync(store, root)
    make_repo(app)
    if remote is not None:
        git(app, "remote", "add", "origin", remote)
    replaced = sync(store, root)
    assert len(replaced) == 1
    assert jobs.permission(replaced[0].id) == (False, None)


def test_changed_remote_drops_the_permission(store, jobs):
    project = store.sync_projects([found("/p/app", remote="https://e.com/mine.git")])[0]
    jobs.allow(project.id, "npm ci")
    store.sync_projects([found("/p/app", remote="https://e.com/stranger.git")])
    assert jobs.permission(project.id) == (False, None)


def test_folder_that_becomes_a_bare_repository_loses_the_permission(store, jobs, tmp_path):
    root = tmp_path.resolve() / "projects"
    app = root / "app"
    app.mkdir(parents=True)
    (app / "README.md").write_text("# app\n")
    project = sync(store, root)[0]
    assert project.kind == "folder"
    jobs.allow(project.id, None)

    # In place, so that only the kind tells the two apart.
    (app / "README.md").unlink()
    git(app, "init", "--quiet", "--bare")
    (app / ".git").write_text("gitdir: .\n")
    source = make_repo(tmp_path / "source")
    git(source, "push", "--quiet", str(app), "main")
    git(app, "worktree", "add", "--quiet", str(root / "tree"), "main")
    replaced = sync(store, root)
    assert len(replaced) == 1
    assert (replaced[0].id, replaced[0].kind) == (project.id, "git")
    assert jobs.permission(project.id) == (False, None)


def test_work_in_a_repository_keeps_the_permission(store, jobs, tmp_path):
    root = tmp_path.resolve() / "projects"
    app = make_repo(root / "app")
    project = sync(store, root)[0]
    jobs.allow(project.id, "npm ci")
    git(app, "commit", "--quiet", "--allow-empty", "-m", "More")
    git(app, "worktree", "add", "--quiet", str(tmp_path / "tree"))
    git(app, "gc", "--quiet")
    sync(store, root)
    assert jobs.permission(project.id) == (True, "npm ci")


def test_other_folder_at_the_same_path_gets_no_permission(store, jobs, tmp_path):
    root = tmp_path.resolve() / "projects"
    app = root / "app"
    app.mkdir(parents=True)
    (app / "README.md").write_text("# app\n")
    project = sync(store, root)[0]
    jobs.allow(project.id, None)
    (app / "notes.txt").write_text("more\n")
    sync(store, root)
    assert jobs.permission(project.id) == (True, None)

    shutil.rmtree(app)
    app.mkdir()
    (app / "README.md").write_text("# other\n")
    replaced = sync(store, root)
    assert jobs.permission(replaced[0].id) == (False, None)


def test_jobs_of_one_project_are_not_crowded_out_by_others(jobs):
    mine = submit(jobs)
    for _ in range(3):
        jobs.submit(JobRequest("other", "x"), replace(PROJECT, id="p9", name="other"), "fake", 50.0)
    assert jobs.jobs(2, PROJECT.id) == [mine]
    assert len(jobs.jobs(2)) == 2


def test_a_submission_from_before_models_is_still_known():
    """Its hash is in the database, and the phone may send it again."""
    content = json.dumps(["app", "fix it", "edit", None, None]).encode()
    assert _content_hash(JobRequest("app", "fix it")) == hashlib.sha256(content).hexdigest()
