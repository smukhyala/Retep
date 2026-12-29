import io
import json
from pathlib import Path

import pytest
from conftest import make_job, make_project

from rich.console import Console

from retep.config import Config
from retep.models import Checkout, CollectorError, Fact, FoundProject, JobRequest
from retep.render import render_project_marks, render_status
from retep.status import ProjectView, StatusView, build_status, to_dict

NOW = 1_800_000_000.0
HOUR = 3600.0
DAY = 24 * HOUR


def found(name: str, last_active: float = 0.0) -> FoundProject:
    path = Path("/p") / name
    checkout = Checkout(path=path, is_main=True, last_active=last_active)
    return FoundProject(str(path), "git", path, None, [checkout])


def sync(store, *items: FoundProject) -> dict[str, str]:
    """Store the projects and return their IDs by name."""
    ids = {}
    for project in store.sync_projects(list(items)):
        ids[project.name] = project.id
    return ids


def add_fact(store, project_id: str, kind: str, value: dict) -> Fact:
    """Store one fact, as the only output of a collector named after its kind."""
    fact = Fact(kind + ":" + project_id + ":0", project_id, kind, kind, value, "test", NOW)
    store.replace_facts(kind, project_id, [fact], None)
    return fact


def build(store, refreshing: bool = False) -> StatusView:
    return build_status(store, Config(roots=[], exclude=[]), NOW, refreshing)


def shown(renderable) -> str:
    output = io.StringIO()
    Console(file=output, width=160, color_system=None).print(renderable)
    return output.getvalue()


def active_names(view: StatusView) -> list[str]:
    result = []
    for project in view.active:
        result.append(project.name)
    return result


def test_active_projects_sorted_by_newest_evidence(store):
    ids = sync(store, found("commit-project"), found("file-project"), found("session-project"))
    add_fact(store, ids["commit-project"], "git.commit", {"subject": "x", "at": NOW - 3 * DAY})
    add_fact(store, ids["file-project"], "files.recent", {"path": "a.py", "at": NOW - HOUR})
    add_fact(store, ids["session-project"], "session.recent", {"at": NOW - 2 * DAY})

    view = build(store)

    assert active_names(view) == ["file-project", "session-project", "commit-project"]
    assert view.active[0].last_active == NOW - HOUR
    assert view.active[0].path == "/p/file-project"
    assert view.active[0].kind == "git"
    assert view.active[0].facts[0].value["path"] == "a.py"


def test_newest_of_several_kinds_of_evidence_wins(store):
    ids = sync(store, found("app", last_active=NOW - 5 * DAY))
    add_fact(store, ids["app"], "git.commit", {"subject": "x", "at": NOW - 4 * DAY})
    add_fact(store, ids["app"], "files.output", {"path": "a.log", "at": NOW - DAY, "size": 1})

    assert build(store).active[0].last_active == NOW - DAY


def test_checkout_activity_counts_as_evidence(store):
    sync(store, found("worktrees-only", last_active=NOW - HOUR))

    assert build(store).active[0].last_active == NOW - HOUR


def test_quiet_after_active_days(store):
    sync(
        store,
        found("old", last_active=NOW - 15 * DAY),
        found("edge", last_active=NOW - 14 * DAY),
        found("older", last_active=NOW - 30 * DAY),
        found("empty"),
    )

    view = build(store)

    assert active_names(view) == ["edge"]
    assert view.quiet == ["old", "older", "empty"]


def test_the_person_decides_what_is_active(store, tmp_path):
    ids = sync(store, found("Busy", NOW - HOUR), found("old", NOW - 90 * DAY), found("never"))
    assert store.mark("busy", False) == "Busy"
    store.mark("old", True)
    store.mark("never", True)
    view = build(store)
    assert active_names(view) == ["old", "never"] and view.quiet == ["Busy"]
    assert view.marks == {"Busy": False, "old": True, "never": True}
    text = shown(render_project_marks(to_dict(view), NOW))
    assert "ACTIVE (2)" in text and "INACTIVE (1)" in text and "no activity seen" in text
    assert "last activity 1 hour ago" in text and "last activity 3 months ago · kept on" in text
    assert "last activity 1 hour ago · kept off" in text
    shown(render_status(to_dict(view), NOW))
    # The mark stays when the projects are looked for again.
    sync(store, found("Busy", NOW - HOUR), found("old", NOW - 90 * DAY), found("never"))
    assert store.marks() == {ids["Busy"]: False, ids["old"]: True, ids["never"]: True}
    store.mark("Busy", None)
    store.mark("old", None)
    assert active_names(build(store)) == ["Busy", "never"]
    with pytest.raises(ValueError, match="no project named nope"):
        store.mark("nope", True)


def test_status_before_first_refresh_says_so(store):
    view = build(store, refreshing=True)

    assert view.refreshed_at is None
    assert view.refreshing is True
    assert view.generated_at == NOW
    assert view.active == []


def test_refreshed_at_comes_from_the_store(store):
    store.set_refreshed(NOW - 120)

    view = build(store)

    assert view.refreshed_at == NOW - 120
    assert view.refreshing is False


def test_age_is_never_newer_than_the_facts(store, monkeypatch):
    store.set_refreshed(NOW - 300)
    read_facts = store.facts

    def refresh_finishes_after_the_read():
        facts = read_facts()
        store.set_refreshed(NOW)
        return facts

    monkeypatch.setattr(store, "facts", refresh_finishes_after_the_read)

    assert build(store).refreshed_at == NOW - 300


def test_missing_projects_are_listed_apart(store):
    sync(store, found("gone", last_active=NOW))
    sync(store, found("here", last_active=NOW))

    view = build(store)

    assert view.missing == ["gone"]
    assert active_names(view) == ["here"]
    assert view.quiet == []


def test_running_processes_are_named_but_are_not_evidence(store):
    ids = sync(store, found("app"))
    running = add_fact(store, ids["app"], "process.running", {"pid": 4, "started_at": NOW})

    view = build(store)

    assert view.running == [running]
    assert view.project_names == {ids["app"]: "app"}
    assert view.quiet == ["app"]


def test_collector_errors_are_included(store):
    ids = sync(store, found("app"))
    store.replace_facts("git", ids["app"], [], "timed out")

    view = build(store)

    assert view.errors[0].message == "timed out"
    assert view.project_names[view.errors[0].project_id] == "app"


def test_to_dict_is_json_ready():
    head = Fact("git.head:p1:0", "p1", "git", "git.head", {"branch": "main"}, "git", 1.0)
    running = Fact("process.running:p1:0", "p1", "processes", "process.running", {"pid": 4}, "ps", 1.0)
    view = StatusView(
        generated_at=3.0,
        refreshed_at=None,
        refreshing=True,
        active=[ProjectView("app", "git", "/p/app", 2.0, [head])],
        quiet=["old"],
        missing=["gone"],
        moved={},
        running=[running],
        errors=[CollectorError("git", "p1", "timed out", 2.0)],
        project_names={"p1": "app"},
    )
    data = json.loads(json.dumps(to_dict(view)))
    assert data["refreshed_at"] is None
    assert data["active"][0]["facts"][0]["value"] == {"branch": "main"}
    assert data["running"][0]["project_id"] == "p1"
    assert data["errors"][0]["message"] == "timed out"
    assert data["project_names"] == {"p1": "app"}


def test_looking_at_a_repository_does_not_make_it_active(store):
    old = found("app", last_active=NOW)
    old.checkouts[0].last_work = NOW - 100 * DAY
    sync(store, old)

    assert build(store).quiet == ["app"]


def test_future_times_are_not_evidence(store):
    ids = sync(store, found("odd", last_active=NOW + DAY), found("real", last_active=NOW - DAY))
    add_fact(store, ids["odd"], "git.commit", {"subject": "x", "at": NOW + 900 * DAY})

    view = build(store)

    assert active_names(view) == ["real"]
    assert view.quiet == ["odd"]


def test_missing_project_names_its_likely_new_place(store):
    old = found("app")
    old.remote_hint = "git@example.com:me/app.git"
    sync(store, old)
    new = found("moved")
    new.remote_hint = old.remote_hint
    sync(store, new, found("other"))
    assert build(store).moved == {"app": "/p/moved"}

    # With two candidates Retep does not guess.
    second = found("copy")
    second.remote_hint = old.remote_hint
    sync(store, new, second)
    assert build(store).moved == {}


def test_hidden_project_is_not_listed(store, tmp_path):
    kept = FoundProject(str(tmp_path), "folder", tmp_path, None, [Checkout(tmp_path, True, NOW)])
    sync(store, kept)
    sync(store)

    view = build(store)

    assert view.active == [] and view.quiet == [] and view.missing == []


def submit(jobs, now: float):
    project = make_project(Path("/p/app"))
    job, _ = jobs.submit(JobRequest("app", "Fix it"), project, "fake", now)
    return job


def test_status_holds_the_jobs_that_wait_or_run(store, jobs):
    queued = submit(jobs, NOW - 500)
    running = submit(jobs, NOW - 400)
    jobs.add_attempt(running.id, "other", "edit", "Fix it", NOW - 60)
    interrupted = submit(jobs, NOW - 300)
    jobs.move(interrupted.id, ["queued"], "interrupted")
    done = submit(jobs, NOW - 200)
    jobs.move(done.id, ["queued"], "succeeded")
    asking = submit(jobs, NOW - 100)
    jobs.move(asking.id, ["queued"], "needs_approval")

    view = build_status(store, Config(roots=[], exclude=[]), NOW, False, jobs)

    ids = []
    for job in view.jobs:
        ids.append(job.id)
    assert ids == [asking.id, interrupted.id, running.id, queued.id]
    assert view.job_attempts == {running.id: {"agent": "other", "started_at": NOW - 60}}


def test_status_holds_the_finished_work_that_nobody_looked_after(store, jobs):
    def finished(at, **changes):
        made = submit(jobs, at)
        jobs.move(made.id, ["queued"], "succeeded", finished_at=at)
        jobs.update_job(made.id, **{"changed_files": ["a.py"], "branch": "retep/x", **changes})
        return made.id

    older = finished(NOW - 2 * DAY)
    newer = finished(NOW - 60)
    finished(NOW - 30 * DAY)
    finished(NOW - 60, changed_files=[])
    finished(NOW - 60, pull_request="https://x")

    view = build_status(store, Config(roots=[], exclude=[]), NOW, False, jobs)

    assert [job.id for job in view.to_review] == [newer, older] and view.jobs == []
    json.dumps(to_dict(view))


def test_status_holds_the_jobs_that_lately_ended_without_changes_to_review(store, jobs):
    def ended(at, state, **changes):
        made = submit(jobs, at)
        jobs.move(made.id, ["queued"], state, finished_at=at)
        if changes:
            jobs.update_job(made.id, **changes)
        return made.id

    failed = ended(NOW - 3600, "failed")
    answered = ended(NOW - 60, "succeeded")
    ended(NOW - 2 * DAY, "failed")
    ended(NOW - 60, "succeeded", changed_files=["a.py"], branch="retep/x")
    ended(NOW - 60, "cancelled")
    ended(NOW - 60, "failed", changed_files=["a.py"], landed_at=NOW)

    view = build_status(store, Config(roots=[], exclude=[]), NOW, False, jobs)

    assert [job.id for job in view.ended] == [answered, failed]
    json.dumps(to_dict(view))


def test_status_without_a_job_store_has_no_jobs(store):
    view = build(store)

    assert view.jobs == [] and view.job_attempts == {}


def test_jobs_are_json_ready(store):
    view = build(store)
    view.jobs = [make_job(worktree=Path("/r/w"), common_dir=Path("/r/c"))]

    data = json.loads(json.dumps(to_dict(view)))

    assert data["jobs"][0]["worktree"] == "/r/w"
    assert data["jobs"][0]["common_dir"] == "/r/c"
    assert data["jobs"][0]["git_dir"] is None


def test_a_project_deleted_long_after_its_last_work_is_not_missed(store):
    remote = "git@example.com:me/app.git"
    moved = found("moved", last_active=NOW - 100 * DAY)
    moved.remote_hint = remote
    sync(store, found("finished", last_active=NOW - 100 * DAY), found("new", last_active=NOW), moved)
    now_at = found("now-at", last_active=NOW)
    now_at.remote_hint = remote
    sync(store, now_at)

    view = build(store)

    # One whose new place is known can still be reconnected.
    assert view.missing == ["moved", "new"]


def test_the_agents_of_a_team_are_not_among_the_jobs(store, jobs):
    project = make_project(Path("/p/app"))
    parent, _ = jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", NOW - 90)
    ends = {1: "queued", 2: "succeeded", 3: "failed", 4: "succeeded"}
    for piece, state in ends.items():
        made, _ = jobs.add_child(parent, "worker", piece, "fake", "edit", "Do your part", NOW - 60)
        jobs.move(made.id, ["queued"], state, finished_at=NOW - 30)
        if piece == 4:
            jobs.update_job(made.id, changed_files=["a.py"], branch="retep/x")

    view = build_status(store, Config(roots=[], exclude=[]), NOW, False, jobs)

    assert (view.jobs, view.to_review, view.ended) == ([parent], [], [])
