"""Where a job starts: settled when it is submitted, also while its copy has to wait."""

import threading
from contextlib import contextmanager
from dataclasses import asdict

import pytest
from conftest import git, someone_elses_branch
from job_world import World

from retep import isolation, jobcommands, paths, runner
from retep.runner import JobError


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent):
    made = World(tmp_path, store, jobs, fake_agent)
    git(made.repo, "branch", "work")
    yield made
    made.runner.close()


@contextmanager
def busy(world):
    """Keep every new copy of the repository waiting, as while git deletes a large one."""
    common_dir = isolation._common_dir(world.store.projects()[0])
    taken = threading.Event()
    release = threading.Event()

    def delete():
        with isolation._worktrees_of(common_dir):
            taken.set()
            release.wait(30)

    deleting = threading.Thread(target=delete)
    deleting.start()
    try:
        assert taken.wait(5)
        yield
    finally:
        release.set()
        deleting.join()


def add_commit(repo, title="Later"):
    git(repo, "commit", "--quiet", "--allow-empty", "-m", title)


def commit_more(repo):
    add_commit(repo)


def switch(repo):
    git(repo, "checkout", "--quiet", "-b", "other")
    add_commit(repo)


def move_branch(repo):
    commit = git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Moved")
    git(repo, "branch", "--quiet", "--force", "work", commit)


def delete_branch(repo):
    git(repo, "branch", "--quiet", "-D", "work")


@pytest.mark.parametrize(
    "from_ref, change",
    [(None, commit_more), (None, switch), ("work", move_branch), ("work", delete_branch)],
)
def test_a_job_whose_copy_waits_starts_where_it_was_submitted(world, from_ref, change):
    # Of the branch work alone, so that nothing else leads to it once that is gone.
    commit = git(world.repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Work")
    git(world.repo, "branch", "--quiet", "--force", "work", commit)
    start = git(world.repo, "rev-parse", from_ref or "HEAD")
    (world.repo / "new.txt").write_text("not committed\n")
    with busy(world):
        job = world.submit("fake:edit", from_ref=from_ref)
        assert (job.state, job.worktree) == ("queued", None)
        assert (job.base_ref, job.base_commit, job.uncommitted) == (from_ref or "main", start, 1)
        change(world.repo)
        (world.repo / "new.txt").unlink()
    world.runner.start()
    done = world.wait(job.id)
    assert (done.state, done.error) == ("succeeded", None)
    assert (done.base_ref, done.base_commit, done.uncommitted) == (from_ref or "main", start, 1)
    assert git(world.repo, "rev-parse", f"{done.branch}^") == start
    assert done.changed_files == ["fake.txt"]


def test_a_start_that_is_gone_is_a_plain_error(world):
    add_commit(world.repo, "To be amended")
    with busy(world):
        job = world.submit("fake:edit")
        git(world.repo, "commit", "--quiet", "--amend", "--allow-empty", "-m", "Amended")
        git(world.repo, "reflog", "expire", "--expire=now", "--all")
        (world.repo / ".git" / "ORIG_HEAD").unlink(missing_ok=True)
        git(world.repo, "prune", "--expire=now")
    world.runner.start()
    done = world.wait(job.id)
    assert (done.state, done.worktree, world.agent.launches()) == ("failed", None, [])
    assert done.error == f"Commit {job.base_commit[:7]}, where this job was to start, is no longer in app."


def test_a_job_that_waits_for_others_starts_where_it_was_submitted(world):
    world.config.max_jobs = 1
    world.runner.start()
    first = world.submit("fake:hang")
    world.wait(first.id, "running")
    start = git(world.repo, "rev-parse", "HEAD")
    with busy(world):
        job = world.submit("fake:edit")
        add_commit(world.repo)
    assert world.jobs.job(job.id).state == "queued"
    world.runner.stop(first.id)
    assert world.wait(job.id).base_commit == start


def test_a_name_that_leads_nowhere_is_refused_at_once(world):
    with busy(world), pytest.raises(JobError, match='app has no branch or commit "nope"'):
        world.submit("fake:edit", from_ref="nope")
    assert world.jobs.jobs()[0].state == "failed"


def test_the_start_is_printed_while_the_copy_waits(world, capsys):
    (world.repo / "new.txt").write_text("not committed\n")
    with busy(world):
        job = world.submit("fake:edit", from_ref="work")
    jobcommands._print_started(asdict(job))
    said = capsys.readouterr().out
    assert f"Starts from: work at {job.base_commit[:12]}" in said
    assert "Warning: uncommitted changes in the main folder (1) are not included." in said


def test_setup_is_judged_while_the_copy_waits(world):
    marker = world.agent.control / "setups"
    world.jobs.allow(world.ids["app"], f"echo ran >> '{marker}'")
    commit = someone_elses_branch(world.repo)
    with busy(world):
        with pytest.raises(JobError, match="not on a branch of your own"):
            world.submit("fake:nothing", from_ref="origin/feature", origin="icloud")
        without = world.submit("fake:nothing", from_ref="origin/feature")
        assert without.note.count("Setup was not run") == 1
        agreed = world.submit("fake:nothing", from_ref="origin/feature", setup_commit=commit)
        assert agreed.note is None
        # The yes was for that commit, and so is the start.
        newer = git(world.repo, "commit-tree", "HEAD^{tree}", "-p", commit, "-m", "Added after the yes")
        git(world.repo, "update-ref", "refs/remotes/origin/feature", newer)
    world.runner.start()
    done = world.wait(without.id)
    assert (done.state, done.note) == ("succeeded", without.note)
    done = world.wait(agreed.id)
    assert (done.state, done.note, done.base_commit) == ("succeeded", None, commit)
    assert marker.read_text() == "ran\n"


def test_a_job_of_an_older_retep_without_a_start_is_prepared_as_before(world):
    with busy(world):
        job = world.submit("fake:edit", from_ref="work")
        world.jobs.update_job(job.id, base_ref=None, base_commit=None, uncommitted=0)
        move_branch(world.repo)
    world.runner.start()
    done = world.wait(job.id)
    assert (done.state, done.base_ref) == ("succeeded", "work")
    assert done.base_commit == git(world.repo, "rev-parse", "work")


def test_a_copy_that_was_cut_off_is_made_again_though_its_branch_is_gone(world):
    commit = git(world.repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Work")
    git(world.repo, "branch", "--quiet", "--force", "work", commit)
    with busy(world):
        job = world.submit("fake:edit", from_ref="work")
    # As if Retep had ended when git had only made the job's branch.
    git(world.repo, "branch", "--quiet", f"retep/{job.id}", commit)
    (paths.job_folder(job.id) / runner.COPY_MARK).touch()
    delete_branch(world.repo)
    world.runner.start()
    done = world.wait(job.id)
    assert (done.state, done.error, done.base_commit) == ("succeeded", None, commit)
