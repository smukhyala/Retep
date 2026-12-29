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
from job_world import TeamWorld, World, checked, plan, problem, without_engine
from typer.testing import CliRunner

from retep import (
    cli,
    client,
    context,
    copies,
    copiescommand,
    daemon,
    landing,
    metadata,
    notifier,
    paths,
    renames,
    status,
    waiting,
    yesterday,
)
from retep.models import JobRequest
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
    """The change comes right before the folder is moved, or right after."""
    job = finished(world)
    merge(world, job)
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("late\n")
    real = renames.move_new

    def alter(folder):
        if what == "new file":
            (folder / "late").write_text("only here\n")
        elif what == "changed file":
            (folder / "fake.txt").write_text("only here\n")
        elif what == "metadata":
            xattr(folder / "fake.txt")
        else:
            xattr(folder)

    def move(source, target):
        if moment == "before":
            alter(source)
        real(source, target)
        if moment == "after":
            alter(target)

    monkeypatch.setattr(renames, "move_new", move)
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

    def fail(source, target):
        raise OSError(5, "the disk is gone")

    with monkeypatch.context() as patch:
        patch.setattr(renames, "move_new", fail)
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


CACHE = "Signature: 8a477f597d28d172789f06886806bc55\n"
MADE = [
    (".venv", "pyvenv.cfg", "home = /usr/bin\nversion = 3.13.0\n"),
    ("node_modules", ".package-lock.json", "{}"),
    ("node_modules", ".yarn-integrity", "{}"),
    ("node_modules", ".modules.yaml", "{}"),
    (".next", "build-manifest.json", "{}"),
    ("target", "CACHEDIR.TAG", CACHE),
    ("app.egg-info", "PKG-INFO", "Name: app\n"),
]


def ignore(world, *names):
    (paths.true_path(world.repo) / ".git" / "info" / "exclude").write_text("\n".join(names) + "\n")


@pytest.mark.parametrize("folder, mark, text", MADE)
def test_what_a_tool_made_and_marked_as_its_own_keeps_no_copy(world, web, folder, mark, text):
    job = finished(world)
    merge(world, job)
    ignore(world, folder)
    made = job.worktree / folder
    (made / "lib").mkdir(parents=True)
    (made / "lib" / "big.py").write_text("made by a tool\n")
    # Tools set such permissions, and macOS marks what was downloaded.
    (made / "lib" / "big.py").chmod(0o600)
    assert why(web, job) is not None, "its name alone says nothing"
    (made / mark).write_text(text)
    assert why(web, job) is None
    # What a person or an agent put into it is not the tool's.
    for name in (".env", ".env.local", ".envrc", "prod.env", "Prod.ENV"):
        (made / "lib" / name).write_text("KEY=made-up\n")
        assert why(web, job) == f"{copies.IGNORED}{folder}/lib/{name}"
        (made / "lib" / name).unlink()
    (made / "lib" / ".git").mkdir()
    (made / "lib" / ".git" / "config").write_text("x")
    assert why(web, job).startswith(copies.IGNORED + folder)


@pytest.mark.parametrize(
    "folder, mark, text",
    [("target", "CACHEDIR.TAG", "mine\n"), (".venv", "pyvenv.cfg", ""), ("notes", "pyvenv.cfg.txt", "home = x\n"), ("dist", "BUILD_ID", "1")],
)
def test_what_only_looks_like_a_tools_folder_keeps_the_copy(world, web, folder, mark, text):
    job = finished(world)
    merge(world, job)
    ignore(world, folder)
    (job.worktree / folder).mkdir()
    (job.worktree / folder / mark).write_text(text)
    assert why(web, job) == f"{copies.IGNORED}{folder}/{mark}"


def test_a_mark_that_is_a_link_is_none(world, web):
    job = finished(world)
    merge(world, job)
    ignore(world, "node_modules")
    (job.worktree / "node_modules").mkdir()
    (job.worktree / "node_modules" / ".package-lock.json").symlink_to("/dev/null")
    assert why(web, job) is not None


def test_a_file_beside_what_a_tool_made_still_keeps_the_copy(world, web):
    job = finished(world)
    merge(world, job)
    ignore(world, ".venv", ".env", "results")
    (job.worktree / ".venv").mkdir()
    (job.worktree / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (job.worktree / "results").mkdir()
    (job.worktree / "results" / "run.csv").write_text("a,b\n")
    (job.worktree / ".env").write_text("KEY=made-up\n")
    assert why(web, job) == f"{copies.IGNORED}.env, results/run.csv"


def test_what_pytest_compiled_from_a_committed_test_keeps_no_copy(world, web):
    (world.repo / "test_it.py").write_text("def test_it():\n    assert True\n")
    git(world.repo, "add", "test_it.py")
    git(world.repo, "commit", "--quiet", "-m", "Add a test")
    job = finished(world)
    merge(world, job)
    ignore(world, "__pycache__")
    compiled = Path(py_compile.compile(str(job.worktree / "test_it.py")))
    code = compiled.with_name("test_it.cpython-313-pytest-8.4.2.pyc")
    compiled.rename(code)
    assert why(web, job) is None
    lonely = code.with_name("test_gone.cpython-313-pytest-8.4.2.pyc")
    lonely.write_bytes(code.read_bytes())
    assert why(web, job) == f"{copies.IGNORED}__pycache__/{lonely.name}", "it has no source"


def test_why_a_copy_can_go_is_said_in_true_words(world, web):
    changed = finished(world)
    merge(world, changed)
    looked = finished(world, "fake:nothing", profile="read")
    listed = {}
    for copy in web.get("/copies").json()["copies"]:
        listed[copy["id"]] = (copy["kept"], copy["merged"])
    assert listed == {changed.id: (None, True), looked.id: (None, False)}
    for job in (changed, looked):
        note = web.post(f"/jobs/{job.id}/clear").json()["job"]["note"]
        assert "cleared" in note and "merged" not in note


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
        self.aside = {"folder": "/made/up/set-aside", "count": 0, "size": 0, "jobs": []}

    def get(self, path, timeout=0):
        assert path == "/copies"
        return {"copies": self.listed, "aside": self.aside}

    def post(self, path, body=None, timeout=0):
        self.posts.append(path)
        if path.split("/")[2] in self.refused:
            raise client.RequestFailed("it has changes that are not committed")
        self.aside["count"] += 1
        self.aside["jobs"].append({"id": path.split("/")[2], "project_name": "app", "count": 1, "size": 1_000_000})
        return {"job": {"note": "It is in /made/up/set-aside/x."}}


def copy(job_id, size, kept=None):
    return {
        "id": job_id, "project_name": "app", "prompt": "Fix it", "state": "succeeded", "size": size, "kept": kept,
        "count": 1, "merged": True, "not_looked_into": [], "only_in_agents": [],
    }


def shell(monkeypatch, stand_in, *words, typed=None):
    monkeypatch.setattr(client, "Client", lambda: stand_in)
    return CliRunner().invoke(cli.app, ["jobs", "copies", *words], input=typed)


def test_copies_are_shown_with_sizes_and_cleared_only_after_a_yes(monkeypatch):
    stand_in = Daemon([copy("7f3a01", 1_500_000_000), copy("81c004", 2_000_000), copy("99dd05", 5_000, "its work is not merged")])
    for typed in ("n\n", "\n", ""):
        output = shell(monkeypatch, stand_in, typed=typed).output
        assert "7f3a01" in output and "1.5 GB" in output and "its work is not merged" in output
        assert "Nothing was changed" in output and stand_in.posts == []
    assert "To drop all work of a job: retep review <id>, then discard" in output, "also if others can go"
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
    group = {"id": "81c004", "project_name": None, "count": 3, "size": 5_000_000}
    stand_in.aside.update(count=3, size=5_000_000, jobs=[group])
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


def test_the_agents_of_a_team_stay_out_of_what_the_person_sees(world, web, monkeypatch):
    """The job is the person's. What its agents left is told of there."""
    project = world.store.projects()[0]
    without_engine(monkeypatch)
    parent, _ = world.jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", time.time())
    parent = world.jobs.update_job(parent.id, base_commit=git(world.repo, "rev-parse", "HEAD"))
    child, _ = world.jobs.add_child(parent, "worker", 1, "fake", "edit", "fake:edit", time.time())
    world.wait(child.id, "succeeded")
    world.jobs.move(parent.id, ["queued"], "failed", finished_at=time.time())
    told = []
    world.config.notify = True
    teller = notifier.Notifier(world.jobs, world.config, lambda *words: told.append(words), lambda: [], lambda: [])
    merge(world, world.jobs.job(child.id))

    teller.look(time.time())
    landing.Landing(world.jobs, world.store, lambda url: False).look(time.time())

    assert world.jobs.job(child.id).worktree.is_dir() and world.jobs.job(child.id).changed_files
    assert told == []
    assert world.jobs.job(child.id).landed_at is None
    [listed] = web.get("/copies").json()["copies"]
    assert (listed["id"], listed["count"], listed["kept"]) == (parent.id, 1, copies.OF_AGENTS)
    found = []
    for job in context.gather("app", Path("/")).jobs:
        found.append(job.id)
    for entry in yesterday.read(time.time())["projects"]:
        for job in [*entry["jobs"], *entry["merged"]]:
            found.append(job.get("id"))
    # "merged" has None for the person's own merge of the branch, if any.
    assert child.id not in found and found.count(parent.id) == 2


@pytest.fixture
def team(tmp_path, store, jobs, fake_agent):
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    yield made
    made.runner.close()


def team_web(team):
    return TestClient(daemon.create_app(team.store, team.config, team.runner, team.jobs))


def test_finished_children_copies_are_set_aside(team, monkeypatch):
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", {"files": {"two.txt": "two\n"}})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    answer = team_web(team).get("/copies").json()
    assert [(copy["id"], copy["count"]) for copy in answer["copies"]] == [(parent.id, 1)]
    [group] = answer["aside"]["jobs"]
    assert (group["id"], group["project_name"], group["count"]) == (parent.id, "app", 5)
    assert group["size"] == answer["aside"]["size"] > 0
    stand_in = Daemon(answer["copies"])
    stand_in.aside = answer["aside"]
    group.update(id="5c1e07", project_name="gardens", size=1_200_000_000)
    lines = shell(monkeypatch, stand_in, typed="n\n").output.splitlines()
    assert "  5c1e07  gardens  5 copies  1.2 GB" in [line.rstrip() for line in lines]


def test_the_copies_of_a_team_that_can_go_on_are_one_row(team):
    wrong = problem(1)
    team.agent.script("worker", *[{"files": {"one.txt": f"{number}\n"}} for number in range(3)])
    team.agent.script("checker", *[checked("fail", "fix", wrong)] * 3)
    parent = team.wait(team.team("Fix it").id, seconds=60)
    assert parent.ending == "stuck"
    web = team_web(team)
    [listed] = web.get("/copies").json()["copies"]
    assert (listed["id"], listed["count"], listed["kept"]) == (parent.id, 4, copies.NOT_MERGED)
    own = copies.size_of(parent.worktree)
    assert listed["size"] > own

    # Once its work is taken over, it cannot go on, and neither can its agents.
    git(team.repo, "merge", "--quiet", "--no-edit", parent.branch)
    assert web.post(f"/jobs/{parent.id}/clear").status_code == 200
    end = time.monotonic() + 20
    while web.get("/copies").json()["copies"]:
        assert time.monotonic() < end
        time.sleep(0.05)
    aside = web.get("/copies").json()["aside"]
    assert [(group["id"], group["count"]) for group in aside["jobs"]] == [(parent.id, 4)]


def test_a_team_that_did_not_combine_all_work_keeps_its_copies(team):
    """Its own copy has no changes, which says nothing about those of its agents."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", {"word": "crash"}, {"word": "crash"})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    assert parent.state == "failed"
    web = team_web(team)
    [listed] = web.get("/copies").json()["copies"]
    assert listed["kept"] is not None and not listed["merged"]
    assert web.post(f"/jobs/{parent.id}/clear").status_code == 400
    child = team.child(parent.id, "worker", 1)
    answer = web.post(f"/jobs/{child.id}/clear")
    assert answer.status_code == 400 and parent.id in answer.json()["detail"]
    assert child.worktree.is_dir()


def test_a_set_aside_folder_of_no_known_job_is_counted_too(world, web):
    (paths.set_aside_root() / "ffffff").mkdir(parents=True)
    (paths.set_aside_root() / "ffffff.2").mkdir()
    (paths.set_aside_root() / ".DS_Store").write_text("x")
    aside = web.get("/copies").json()["aside"]
    assert aside["count"] == 2
    assert [(group["id"], group["project_name"], group["count"]) for group in aside["jobs"]] == [("ffffff", None, 2)]


def test_rows_say_merged_only_where_there_was_work(monkeypatch):
    looked = {**copy("81c004", 2_000_000), "merged": False}
    output = shell(monkeypatch, Daemon([copy("7f3a01", 1_000_000), looked]), typed="n\n").output
    rows = {}
    for line in output.splitlines():
        if line.strip():
            rows[line.split()[0]] = line
    assert " merged " in rows["7f3a01"]
    assert " no changes " in rows["81c004"] and "merged" not in rows["81c004"]
    assert "because their work was merged" not in output


def test_a_job_waiting_for_its_plan_keeps_its_teams_copies(team):
    team.agent.script("worker", {"files": {"one.txt": "one\n"}})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    git(team.repo, "merge", "--quiet", "--no-edit", parent.branch)
    team.jobs.move(parent.id, ["succeeded"], "failed", ending="plan_used_up")
    [listed] = team_web(team).get("/copies").json()["copies"]
    assert listed["kept"] == copies.PLAN


@pytest.mark.parametrize(
    "folder, mark, text, ignores",
    [
        (".pytest_cache", "CACHEDIR.TAG", CACHE, "# Created by pytest automatically.\n*\n"),
        ("sub/.venv", "pyvenv.cfg", "home = /usr/bin\n", "*"),
        (".venv", "pyvenv.cfg", "home = /usr/bin\n", "# Created by venv; see https://docs.python.org/3/library/venv.html\n*\n"),
    ],
)
def test_a_tools_folder_that_ignores_itself_keeps_no_copy(world, web, folder, mark, text, ignores):
    """git then names what is in it, and not the folder."""
    job = finished(world)
    merge(world, job)
    made = job.worktree / folder
    (made / "lib").mkdir(parents=True)
    (made / ".gitignore").write_text(ignores)
    (made / "lib" / "a.py").write_text("made by a tool\n")
    assert why(web, job) is not None
    (made / mark).write_text(text)
    assert why(web, job) is None
    assert web.get("/copies").json()["copies"][0]["not_looked_into"] == [folder]
    (made / "lib" / ".env").write_text("KEY=made-up\n")
    assert why(web, job) == f"{copies.IGNORED}{folder}/lib/.env"


def test_a_marked_folder_in_which_git_tracks_a_file_is_looked_into(world, web):
    (world.repo / "data").mkdir()
    (world.repo / "data" / "CACHEDIR.TAG").write_text(CACHE)
    git(world.repo, "add", "data")
    git(world.repo, "commit", "--quiet", "-m", "Add data")
    job = finished(world)
    merge(world, job)
    ignore(world, "*.csv")
    (job.worktree / "data" / "run.csv").write_text("a,b\n")
    assert why(web, job) == f"{copies.IGNORED}data/run.csv"


@pytest.mark.parametrize(
    "kept, is_work",
    [(copies.NOT_MERGED, True), (copies.NOT_COMBINED + "retep/a", True), (copies.UNCOMMITTED, False), (copies.PLAN, False)],
)
def test_what_to_do_about_a_copy_that_stays_fits_its_reason(monkeypatch, kept, is_work):
    output = " ".join(shell(monkeypatch, Daemon([copy("aa0001", 1, kept)])).output.split())
    assert ("can go once that is merged" in output) is is_work
    assert ("To drop all work of a job: retep review <id>, then discard" in output) is is_work
    assert ("The reason is next to each." in output) is not is_work


def test_folders_that_were_not_looked_into_are_named(world, web, monkeypatch):
    job = finished(world)
    merge(world, job)
    ignore(world, ".venv", "target")
    for folder, mark, text in [(".venv", "pyvenv.cfg", "home = x\n"), ("target", "CACHEDIR.TAG", CACHE)]:
        (job.worktree / folder).mkdir()
        (job.worktree / folder / mark).write_text(text)
    (job.worktree / ".venv" / "my-thesis.md").write_text("only here\n")
    [listed] = web.get("/copies").json()["copies"]
    assert (listed["kept"], listed["not_looked_into"]) == (None, [".venv", "target"])
    output = shell(monkeypatch, Daemon([listed]), typed="n\n").output
    assert "Not looked into: .venv, target" in output
    note = web.post(f"/jobs/{job.id}/clear").json()["job"]["note"]
    assert "Not looked into: .venv, target." in note


def test_what_only_a_copy_has_can_be_told_before_it_is_put_away(world):
    job = finished(world)
    project = world.store.projects()[0]
    assert copies.only_here(job, project) is None
    ignore(world, "results", ".venv")
    (job.worktree / "results").mkdir()
    (job.worktree / "results" / "run.csv").write_text("a,b\n")
    (job.worktree / ".venv").mkdir()
    (job.worktree / ".venv" / "pyvenv.cfg").write_text("home = x\n")
    told = copies.only_here(job, project)
    assert told == "Only its copy has these, because git ignores them: results/run.csv. Not looked into: .venv."
