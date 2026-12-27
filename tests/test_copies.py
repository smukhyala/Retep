"""jobs copies: clearing what finished jobs left, without losing work."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import git
from fastapi.testclient import TestClient
from job_world import World
from typer.testing import CliRunner

from retep import cli, client, copies, copiescommand, daemon, landing, notifier, paths, status, waiting
from retep.planlimit import UsedUp
from retep.runner import JobError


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


def finished(world, prompt="fake:edit", **fields):
    return world.wait(world.submit(prompt, **fields).id, "succeeded")


def merge(world, job):
    git(world.repo, "merge", "--quiet", "--no-edit", job.branch)


def squash(world, job):
    git(world.repo, "merge", "--quiet", "--squash", job.branch)
    git(world.repo, "commit", "--quiet", "-m", "Take it over")


def why(web, job):
    """Return why a job's copy is kept, after checking that clearing it is refused too."""
    listed = {}
    for copy in web.get("/copies").json()["copies"]:
        listed[copy["id"]] = copy["kept"]
    reason = listed[job.id]
    if reason is not None:
        answer = web.post(f"/jobs/{job.id}/clear")
        assert answer.status_code == 400 and reason in answer.json()["detail"]
        assert job.worktree.is_dir()
    return reason


@pytest.mark.parametrize("take_over", [merge, squash])
def test_a_merged_copy_is_cleared_and_its_branch_and_record_stay(world, web, take_over):
    job = finished(world)
    assert why(web, job) == copies.NOT_MERGED
    take_over(world, job)
    # What git ignores can be made again, and is most of the size.
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("built\n")
    (job.worktree / "built").write_text("x\n")
    copy = web.get("/copies").json()["copies"][0]
    assert copy["kept"] is None and copy["size"] > 0 and copy["project_name"] == "app"
    diff = (paths.job_folder(job.id) / "diff.patch").read_text()
    answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 200, answer.text
    after = answer.json()["job"]
    assert after["state"] == "succeeded" and after["worktree"] is None and after["branch"] == job.branch
    assert "cleared" in after["note"]
    assert not job.worktree.exists() and str(job.worktree) not in git(world.repo, "worktree", "list")
    assert job.branch in git(world.repo, "branch", "--list", "retep/*")
    assert (paths.job_folder(job.id) / "diff.patch").read_text() == diff
    assert web.get("/copies").json()["copies"] == []
    # A new copy would lack what the setup command and the agent had made there.
    with pytest.raises(JobError, match="start a new one: retep run app"):
        world.runner.resume(job.id, "more")
    assert world.jobs.job(job.id).state == "succeeded"
    assert web.post(f"/jobs/{job.id}/clear").status_code == 400


def test_squashed_work_counts_also_after_the_same_file_changed_again(world, web):
    job = finished(world)
    squash(world, job)
    (world.repo / "fake.txt").write_text("rewritten\n")
    git(world.repo, "commit", "--quiet", "-am", "Go on")
    assert why(web, job) is None
    landing.Landing(world.jobs, world.store, lambda url: False).look(time.time())
    assert not world.jobs.job(job.id).has_landed()
    assert web.post(f"/jobs/{job.id}/clear").status_code == 200
    # Nothing is left to review.
    assert world.jobs.job(job.id).has_landed()
    assert status._to_review(world.jobs, time.time()) == []


def test_a_job_that_changed_nothing_leaves_a_copy_that_can_go(world, web):
    assert why(web, finished(world, profile="read")) is None


def test_a_commit_that_was_only_looked_at_is_not_merged(world, web):
    job = finished(world)
    git(world.repo, "checkout", "--quiet", "--detach", job.branch)
    assert why(web, job) == copies.NOT_MERGED


def test_a_job_that_can_go_on_after_its_plan_resets_keeps_its_copy(world, web):
    job = world.wait(world.submit("fake:crash", profile="read").id, "failed")
    assert why(web, job) is None
    waiting.settle(job.id, job.agent, UsedUp(time.time() + 3600))
    assert why(web, job) == copies.PLAN


def test_a_copy_with_anything_unsaved_is_kept(world, web):
    job = finished(world)
    merge(world, job)
    new = job.worktree / "by hand.txt"
    new.write_text("mine\n")
    assert why(web, job) == copies.UNCOMMITTED
    # Committed by the person, but on no branch of their own.
    git(job.worktree, "add", ".")
    git(job.worktree, "commit", "--quiet", "-m", "By hand")
    assert why(web, job) == copies.NOT_MERGED
    # Squashed work that was added to since is not merged either, whatever was noted before.
    world.jobs.update_job(job.id, landed_at=time.time() + 60)
    assert why(web, job) == copies.NOT_PULLED
    merge(world, job)
    assert why(web, job) is None
    (job.worktree / "fake.txt").write_text("changed\n")
    assert why(web, job) == copies.UNCOMMITTED
    git(job.worktree, "checkout", "--quiet", "fake.txt")
    # A repository of its own, which no commit of the copy holds.
    git(job.worktree, "init", "--quiet", "inner")
    (job.worktree / "inner" / "a.txt").write_text("x\n")
    assert why(web, job) == copies.UNCOMMITTED


def test_squashed_work_with_a_later_commit_is_kept(world, web):
    job = finished(world)
    squash(world, job)
    assert why(web, job) is None
    (job.worktree / "later.txt").write_text("mine\n")
    git(job.worktree, "add", ".")
    git(job.worktree, "commit", "--quiet", "-m", "By hand")
    assert why(web, job) == copies.NOT_MERGED


def test_commits_on_no_branch_are_kept(world, web):
    job = finished(world)
    merge(world, job)
    git(job.worktree, "checkout", "--quiet", "--detach")
    assert why(web, job) == copies.OTHER_BRANCH


def test_a_copy_in_use_is_kept(world, web):
    job = finished(world)
    merge(world, job)
    process = subprocess.Popen([sys.executable, "-c", "print(flush=True); input()"], cwd=job.worktree, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    process.stdout.readline()
    try:
        assert why(web, job) == copies.IN_USE
    finally:
        process.communicate(b"\n")
    assert why(web, job) is None


def test_a_link_or_a_locked_copy_is_not_removed(world, web, tmp_path):
    job = finished(world)
    merge(world, job)
    git(world.repo, "worktree", "lock", str(job.worktree))
    answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 400 and "locked" in answer.json()["detail"]
    assert job.worktree.is_dir() and world.jobs.job(job.id).worktree == job.worktree
    git(world.repo, "worktree", "unlock", str(job.worktree))
    moved = tmp_path / "moved"
    job.worktree.rename(moved)
    job.worktree.symlink_to(moved)
    assert why(web, job) == copies.LINK
    assert (moved / "fake.txt").exists()


def test_only_finished_jobs_are_looked_at(world, web):
    asking = world.wait(world.submit("fake:network").id, "needs_approval")
    running = world.submit("fake:wait")
    world.wait(running.id, "running")
    assert web.get("/copies").json()["copies"] == []
    for job in (asking, running):
        assert web.post(f"/jobs/{job.id}/clear").status_code == 400
    world.agent.release()
    assert world.wait(running.id).worktree.is_dir()


def test_a_moved_project_keeps_its_copies(world, web):
    job = finished(world)
    merge(world, job)
    world.repo.rename(world.repo.with_name("elsewhere"))
    assert why(web, job) == copies.PROJECT_GONE


def test_size_counts_a_file_once_and_follows_no_link(tmp_path):
    (tmp_path / "copy").mkdir()
    (tmp_path / "big").write_bytes(b"x" * 1_000_000)
    (tmp_path / "copy" / "link").symlink_to(tmp_path / "big")
    (tmp_path / "copy" / "one").write_bytes(b"x" * 100_000)
    os.link(tmp_path / "copy" / "one", tmp_path / "copy" / "two")
    assert 100_000 <= copies.size_of(tmp_path / "copy") < 200_000


# The command


class Daemon:
    def __init__(self, listed, refused=()):
        self.listed = listed
        self.refused = refused
        self.posts = []

    def get(self, path, timeout=0):
        assert path == "/copies"
        return {"copies": self.listed}

    def post(self, path, body=None, timeout=0):
        self.posts.append(path)
        if path.split("/")[2] in self.refused:
            raise client.RequestFailed("it has changes that are not committed")
        return {"job": {}}


def copy(job_id, size, kept=None):
    return {"id": job_id, "project_name": "app", "prompt": "Fix it", "state": "succeeded", "size": size, "kept": kept}


def shell(monkeypatch, stand_in, *words, typed=None):
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    return CliRunner().invoke(cli.app, ["jobs", "copies", *words], input=typed)


def test_copies_are_shown_with_sizes_and_cleared_only_after_a_yes(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_500_000_000), copy("81c004", 2_000_000), copy("99dd05", 5_000, "its work is not merged")])
    for typed in ("n\n", "\n", ""):
        output = shell(monkeypatch, stand_in, typed=typed).output
        assert "7f3a01" in output and "1.5 GB" in output and "its work is not merged" in output
        assert "Nothing was removed" in output and stand_in.posts == []
    assert output.index("81c004") < output.index("99dd05") < output.index("[y/N]")
    result = shell(monkeypatch, stand_in, typed="y\n")
    assert result.exit_code == 0 and "Cleared 2 copies, about 1.5 GB." in result.output
    assert stand_in.posts == ["/jobs/7f3a01/clear", "/jobs/81c004/clear"]


def test_a_copy_that_changed_since_is_named(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_000_000), copy("81c004", 2_000_000)], refused=["7f3a01"])
    result = shell(monkeypatch, stand_in, typed="y\n")
    assert result.exit_code == 1
    assert "7f3a01 stays: it has changes" in result.output and "Cleared 1 copy, about 2 MB." in result.output


def test_json_only_lists(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_000)])
    assert json.loads(shell(monkeypatch, stand_in, "--json", typed="y\n").output)["copies"][0]["id"] == "7f3a01"
    assert stand_in.posts == []
    assert "No finished job has a copy" in shell(monkeypatch, Daemon([])).output
    kept = shell(monkeypatch, Daemon([copy("99dd05", 5_000, "its work is not merged")]))
    assert "[y/N]" not in kept.output and "None can go" in kept.output
    assert shell(monkeypatch, stand_in, "now").exit_code == 2


@pytest.mark.parametrize("size, text", [(0, "0 MB"), (400_000, "under 1 MB"), (2_400_000, "2 MB"), (999_700_000, "1.0 GB"), (1_260_000_000, "1.3 GB")])
def test_sizes_read_well(size, text):
    assert copiescommand.size_text(size) == text
