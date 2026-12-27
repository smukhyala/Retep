"""jobs copies: clearing what finished jobs left, without losing work."""

import json
import os
import py_compile
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import git
from fastapi.testclient import TestClient
from job_world import World
from typer.testing import CliRunner

from retep import (
    cli,
    client,
    copies,
    copiescommand,
    daemon,
    isolation,
    landing,
    metadata,
    notifier,
    paths,
    status,
    waiting,
)
from retep.gitio import GitError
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
    # What the project has too can go.
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("node_modules\n")
    (job.worktree / "node_modules").mkdir()
    (job.worktree / "node_modules" / "built").write_text("x\n")
    (world.repo / "node_modules").mkdir()
    (world.repo / "node_modules" / "built").write_text("x\n")
    copy = web.get("/copies").json()["copies"][0]
    assert copy["kept"] is None and copy["size"] > 0 and copy["project_name"] == "app"
    diff = (paths.job_folder(job.id) / "diff.patch").read_text()
    answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 200, answer.text
    after = answer.json()["job"]
    assert after["state"] == "succeeded" and after["worktree"] is None and after["branch"] == job.branch
    assert "cleared" in after["note"]
    assert not job.worktree.exists() and str(job.worktree) not in git(world.repo, "worktree", "list")
    aside = paths.set_aside_root() / job.id / world.repo.name
    assert (aside / "node_modules" / "built").exists() and str(aside.resolve()) in after["note"]
    assert web.get("/copies").json()["aside"]["count"] == 1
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


def test_a_program_that_works_elsewhere_but_uses_the_copy_keeps_it(world, web):
    job = finished(world)
    merge(world, job)
    said = "import sys; print(flush=True); input()"
    opened = "import sys; kept = open(sys.stdin.readline().strip()); print(flush=True); input()"
    file = job.worktree / "fake.txt"
    # One was given the folder, as an editor is. The other has a file of it open.
    for words, first in (([said, f"--folder={job.worktree}"], ""), ([opened], f"{file}\n")):
        process = subprocess.Popen(
            [sys.executable, "-c", *words], cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        process.stdin.write(first)
        process.stdin.flush()
        process.stdout.readline()
        try:
            assert why(web, job) == copies.IN_USE
            assert web.post(f"/jobs/{job.id}/clear").status_code == 400
        finally:
            process.communicate("\n")
        assert file.exists()
    assert why(web, job) is None


def test_ignored_files_that_are_only_in_the_copy_keep_it_and_are_named(world, web):
    job = finished(world)
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text(".env\nresults/\n__pycache__/\n*.log\n")
    (job.worktree / ".env").write_text("MADE_UP=1\n")
    (world.repo / ".env").write_text("MADE_UP=1\n")
    (job.worktree / "results").mkdir()
    assert why(web, job) is None, "the project has the same .env, and the folder is empty"
    (job.worktree / ".env").write_text("MADE_UP=2\n")
    assert why(web, job) == copies.IGNORED + ".env"
    (job.worktree / "results" / "run.csv").write_text("a,b\n")
    for number in range(3):
        (job.worktree / f"{number}.log").write_text("x")
    reason = why(web, job)
    assert reason.startswith(copies.IGNORED) and reason.endswith(" and more") and "MADE_UP" not in reason
    answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 400 and (job.worktree / "results" / "run.csv").exists()


@pytest.mark.parametrize("folder", ["node_modules/pkg", ".venv/lib", "__pycache__", ".cache", ".next/cache", "a.egg-info"])
def test_no_name_makes_a_file_replaceable(world, web, folder):
    job = finished(world)
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text(folder.split("/")[0] + "\n")
    only = job.worktree / folder / "notes.pyc"
    only.parent.mkdir(parents=True)
    only.write_text("only here\n")
    assert why(web, job) == f"{copies.IGNORED}{folder}/notes.pyc"
    assert web.post(f"/jobs/{job.id}/clear").status_code == 400
    assert only.read_text() == "only here\n"
    same = world.repo / folder / "notes.pyc"
    same.parent.mkdir(parents=True)
    same.write_text("Only here\n")
    assert why(web, job) is not None, "the same name and size is not the same file"
    same.unlink()
    same.symlink_to(only)
    assert why(web, job) is not None, "a link into the copy keeps nothing"
    same.unlink()
    same.write_text("only here\n")
    assert web.post(f"/jobs/{job.id}/clear").status_code == 200
    assert same.read_text() == "only here\n"


def ignored(world, job, name: str) -> tuple[Path, Path]:
    """Have git ignore a folder, and return a place in it in the copy and in the project."""
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("kept\n")
    found = []
    for folder in (job.worktree, world.repo):
        (folder / "kept").mkdir()
        found.append(folder / "kept" / name)
    return found[0], found[1]


def test_a_link_that_leads_elsewhere_from_the_copy_keeps_it(world, web, tmp_path):
    job = finished(world)
    merge(world, job)
    here, there = ignored(world, job, "link")
    reason = copies.IGNORED + "kept/link"
    # The same words, but beside the copy and beside the project are two different files.
    (job.worktree.parent / "beside").write_text("of the copy\n")
    (world.repo.parent / "beside").write_text("of the project\n")
    for link in (here, there):
        link.symlink_to("../../beside")
    assert here.read_text() != there.read_text() and why(web, job) == reason
    # Leading nowhere, nothing can be compared.
    for link in (here, there):
        link.unlink()
        link.symlink_to("nowhere")
    assert why(web, job) == reason
    # By its full path, into the copy that would be gone.
    for link in (here, there):
        link.unlink()
        link.symlink_to(job.worktree / "fake.txt")
    assert why(web, job) == reason
    # To one and the same file outside both.
    (tmp_path / "shared").write_text("x")
    for link in (here, there):
        link.unlink()
        link.symlink_to(tmp_path / "shared")
    assert why(web, job) is None


def test_a_link_within_the_copy_needs_the_same_file_in_the_project(world, web):
    job = finished(world)
    merge(world, job)
    here, there = ignored(world, job, "link")
    for link in (here, there):
        link.symlink_to("../fake.txt")
    assert why(web, job) is None
    (world.repo / "fake.txt").write_text("changed since\n")
    assert why(web, job) == copies.IGNORED + "kept/link"


def test_a_file_that_is_a_link_in_the_project_is_not_the_same(world, web, tmp_path):
    job = finished(world)
    merge(world, job)
    here, there = ignored(world, job, "data.csv")
    reason = copies.IGNORED + "kept/data.csv"
    here.write_text("a,b\n")
    (tmp_path / "data.csv").write_text("a,b\n")
    there.symlink_to(tmp_path / "data.csv")
    assert there.read_text() == here.read_text() and why(web, job) == reason
    # Nor if the folder is a link.
    there.unlink()
    there.parent.rmdir()
    there.parent.symlink_to(tmp_path)
    assert there.is_file() and not there.is_symlink() and why(web, job) == reason
    # The other way around too.
    there.parent.unlink()
    there.parent.mkdir()
    there.write_text("a,b\n")
    here.unlink()
    here.symlink_to(tmp_path / "data.csv")
    assert why(web, job) == reason


def test_other_permissions_or_another_kind_of_file_keep_the_copy(world, web):
    job = finished(world)
    merge(world, job)
    here, there = ignored(world, job, "tool")
    reason = copies.IGNORED + "kept/tool"
    for file in (here, there):
        file.write_text("#!/bin/sh\n")
        file.chmod(0o644)
    assert why(web, job) is None
    here.chmod(0o755)
    assert why(web, job) == reason
    there.chmod(0o755)
    assert why(web, job) is None
    there.unlink()
    there.mkdir()
    assert why(web, job) == reason
    here.unlink()
    os.mkfifo(here)
    there.rmdir()
    os.mkfifo(there)
    assert why(web, job) == reason


def test_a_change_that_keeps_size_and_time_is_seen(world, web):
    job = finished(world)
    merge(world, job)
    here, there = ignored(world, job, "data")
    for file in (here, there):
        file.write_text("one\n")
        os.utime(file, (1000, 1000))
    assert why(web, job) is None
    here.write_text("two\n")
    os.utime(here, (1000, 1000))
    assert why(web, job) == copies.IGNORED + "kept/data"


def test_only_what_python_compiled_from_a_source_that_is_there_can_be_made_again(world, web):
    job = finished(world)
    (job.worktree / "part.py").write_text("x = 1\n")
    git(job.worktree, "add", "part.py")
    git(job.worktree, "commit", "--quiet", "-m", "Add a part")
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("__pycache__\n")
    compiled = Path(py_compile.compile(str(job.worktree / "part.py")))
    assert compiled.is_relative_to(job.worktree) and why(web, job) is None
    lonely = compiled.with_name("gone.cpython-313.pyc")
    lonely.write_bytes(compiled.read_bytes())
    assert why(web, job) == f"{copies.IGNORED}__pycache__/{lonely.name}", "its source is gone"
    lonely.unlink()
    compiled.write_bytes(b"not compiled")
    assert why(web, job) is not None


def test_what_cannot_be_read_keeps_the_copy(world, web):
    job = finished(world)
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("closed\n")
    closed = job.worktree / "closed"
    closed.mkdir()
    (closed / "a").write_text("x")
    closed.chmod(0)
    try:
        assert why(web, job) is not None
        assert web.post(f"/jobs/{job.id}/clear").status_code == 400
    finally:
        closed.chmod(0o700)
    assert (closed / "a").exists()


# Metadata, and what comes at the last moment


def xattr(path, name="com.example.tag", value="mine"):
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/xattr", "-w", name, value, str(path)], check=True)
    else:
        os.setxattr(path, "user." + name, value.encode())


@pytest.mark.parametrize("place", ["fake.txt", "ignored", ".git", "."])
def test_metadata_that_git_does_not_keep_keeps_the_copy(world, web, place):
    job = finished(world)
    merge(world, job)
    if place == "ignored":
        (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("ignored\n")
        for folder in (job.worktree, world.repo):
            (folder / "ignored").write_text("x\n")
    assert why(web, job) is None
    xattr(job.worktree / place)
    named = "the folder itself" if place == "." else place
    assert why(web, job) == copies.METADATA + named
    assert "mine" in str(metadata.of(job.worktree / place))
    if place == ".git":
        return  # The project has a folder there.
    xattr(world.repo / place, value="other")
    assert why(web, job) == copies.METADATA + named, "the same name with another value is not the same"
    xattr(world.repo / place)
    if place != ".":
        assert why(web, job) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="as on a Mac")
@pytest.mark.parametrize("place", ["fake.txt", "."])
def test_flags_and_access_lists_keep_the_copy(world, web, place):
    job = finished(world)
    merge(world, job)
    target = job.worktree / place
    os.chflags(target, 0x8000)  # hidden
    assert why(web, job).startswith(copies.METADATA)
    os.chflags(target, 0)
    assert why(web, job) is None
    subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(target)], check=True)
    assert why(web, job).startswith(copies.METADATA)
    subprocess.run(["/bin/chmod", "-N", str(target)], check=True)
    assert why(web, job) is None


def test_unusual_permissions_of_a_committed_file_keep_the_copy(world, web):
    job = finished(world)
    merge(world, job)
    (job.worktree / "fake.txt").chmod(0o600)
    assert why(web, job) == copies.METADATA + "fake.txt"


def test_metadata_that_cannot_be_read_keeps_the_copy(world, web, monkeypatch):
    job = finished(world)
    merge(world, job)

    def fail(path):
        raise PermissionError(1, "no")

    monkeypatch.setattr(metadata, "of", fail)
    assert why(web, job) == copies.UNREADABLE


def test_a_git_file_with_something_else_in_it_keeps_the_copy(world, web):
    job = finished(world)
    merge(world, job)
    link = job.worktree / ".git"
    link.write_text(link.read_text() + "a note of the person\n")
    assert why(web, job) == copies.NOT_GITS


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("what", ["new file", "changed file", "metadata", "root metadata"])
def test_what_changes_between_looking_and_moving_is_kept_and_told(world, web, monkeypatch, moment, what):
    """The change comes right before git moves the folder, or right after."""
    job = finished(world)
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("late\n")
    real = isolation.run_git_write

    def alter(folder):
        if what == "new file":
            (folder / "late").write_text("only here\n")
        elif what == "changed file":
            (folder / "fake.txt").write_text("only here\n")
        elif what == "metadata":
            xattr(folder / "fake.txt")
        else:
            xattr(folder)

    def move(git_dir, work_tree, args, **more):
        is_move = args[:2] == ["worktree", "move"]
        if is_move and moment == "before":
            alter(job.worktree)
        answer = real(git_dir, work_tree, args, **more)
        if is_move and moment == "after":
            alter(Path(args[-1]))
        return answer

    monkeypatch.setattr(isolation, "run_git_write", move)
    answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 200, answer.text
    assert "It changed while it was moved" in answer.json()["job"]["note"]
    aside = paths.set_aside_root() / job.id / world.repo.name
    if what == "new file":
        assert (aside / "late").read_text() == "only here\n"
    elif what == "changed file":
        assert (aside / "fake.txt").read_text() == "only here\n"
    else:
        assert "mine" in str(metadata.of(aside / ("fake.txt" if what == "metadata" else ".")))


def test_a_program_that_writes_on_after_the_move_loses_nothing(world, web, monkeypatch):
    job = finished(world)
    merge(world, job)
    # As if it opened the file right after the programs were looked at.
    monkeypatch.setattr(copies, "_places_in_use", lambda: [])
    with open(job.worktree / "fake.txt", "a") as opened:
        assert web.post(f"/jobs/{job.id}/clear").status_code == 200
        opened.write("written late\n")
    aside = paths.set_aside_root() / job.id / world.repo.name
    assert (aside / "fake.txt").read_text().endswith("written late\n")


def test_a_move_that_fails_leaves_the_copy_and_the_job(world, web, monkeypatch):
    job = finished(world)
    merge(world, job)
    real = isolation.run_git_write

    def fail(git_dir, work_tree, args, **more):
        if args[:2] == ["worktree", "move"]:
            raise GitError("the disk is gone")
        return real(git_dir, work_tree, args, **more)

    with monkeypatch.context() as patch:
        patch.setattr(isolation, "run_git_write", fail)
        answer = web.post(f"/jobs/{job.id}/clear")
    assert answer.status_code == 400 and "the disk is gone" in answer.json()["detail"]
    assert (job.worktree / "fake.txt").exists() and world.jobs.job(job.id).worktree == job.worktree
    assert web.post(f"/jobs/{job.id}/clear").status_code == 200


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
        self.aside = {"folder": "/made/up/set-aside", "count": 0, "size": 0}

    def get(self, path, timeout=0):
        assert path == "/copies"
        return {"copies": self.listed, "aside": self.aside}

    def post(self, path, body=None, timeout=0):
        self.posts.append(path)
        if path.split("/")[2] in self.refused:
            raise client.RequestFailed("it has changes that are not committed")
        self.aside["count"] += 1
        return {"job": {"note": "It is in /made/up/set-aside/x."}}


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
        assert "Nothing was changed" in output and stand_in.posts == []
    assert output.index("81c004") < output.index("99dd05") < output.index("[y/N]")
    result = shell(monkeypatch, stand_in, typed="y\n")
    assert result.exit_code == 0 and "Set aside 2 copies, about 1.5 GB." in result.output
    assert stand_in.posts == ["/jobs/7f3a01/clear", "/jobs/81c004/clear"]


def test_a_copy_that_changed_since_is_named(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_000_000), copy("81c004", 2_000_000)], refused=["7f3a01"])
    result = shell(monkeypatch, stand_in, typed="y\n")
    assert result.exit_code == 1
    assert "7f3a01 stays: it has changes" in result.output and "Set aside 1 copy, about 2 MB." in result.output


def test_nothing_that_was_set_aside_is_called_safe_to_delete(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_000_000)])
    stand_in.aside.update(count=3, size=5_000_000)
    outputs = [shell(monkeypatch, stand_in, typed="y\n").output]
    stand_in.listed = []
    outputs.append(shell(monkeypatch, stand_in).output)
    stand_in.listed = [copy("99dd05", 5_000, "its work is not merged")]
    outputs.append(shell(monkeypatch, stand_in).output)
    for output in outputs:
        told = " ".join(output.split())
        assert "4 folders are set aside, 5 MB, in /made/up/set-aside" in told
        assert "can hold work that is nowhere else" in told and "changes made since" in told
        assert "look into each folder" in told
        for promise in ("Trash", "safe", "CAN GO", "nothing is lost", "move them", "open /"):
            assert promise not in told, promise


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
