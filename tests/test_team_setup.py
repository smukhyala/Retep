"""Where setup runs for an agent of a team, and where the agent starts. Children are made by hand."""

import json
import threading
import time

import pytest
from conftest import git
from job_world import World, kill_supervisor, wait_for_file, without_engine

from retep import attemptfiles, isolation, jobwork
from retep.isolation import IsolationError
from retep.jobinput import JobError
from retep.models import RETEP, JobRequest

NOWHERE = "0" * 39 + "1"


@pytest.fixture
def world(tmp_path, store, jobs, fake_agent, monkeypatch):
    without_engine(monkeypatch)
    made = World(tmp_path, store, jobs, fake_agent)
    (made.repo / "install.sh").write_text("echo base >> ran\n")
    (made.repo / "uv.lock").write_text("locked\n")
    (made.repo / ".gitignore").write_text("ran\nready\n")
    git(made.repo, "add", ".")
    git(made.repo, "commit", "--quiet", "-m", "Start")
    allow(made, "sh install.sh")
    yield made
    made.runner.close()


def go_on(world, child, message: str | None) -> None:
    """Queue an agent for another attempt in its round, as when its team goes on."""
    child_id, states, changes = world.runner._prepare_agent(child.id, message, None, None, None)
    world.jobs.queue_child(child_id, states, **changes)
    world.runner._wake.set()


def allow(world, command):
    world.jobs.allow(world.ids["app"], command)


def team(world, **fields):
    """Return the job of a team whose copy is made. The runner is not started yet."""
    return world.submit("Fix it", team=True, **fields)


def team_work(parent, files=None):
    """Commit what agents of the team wrote on the parent's branch, and return the commit."""
    if files is None:
        files = {"install.sh": "echo agent >> ran\n", "fake.txt": "of the team\n"}
    for name, text in files.items():
        (parent.worktree / name).write_text(text)
    return isolation.commit(jobwork.workspace_of(parent), "Combined work")


def add(world, parent, start, role="worker", prompt="fake:edit", profile="edit"):
    """Queue an agent of the team that starts at a commit."""
    child, _ = world.jobs.add_child(parent, role, None, "fake", profile, prompt, time.time(), start)
    return child


def launch_of(world, job, number=1):
    return json.loads((world.folder(job.id, number) / "launch.json").read_text())


def result_of(world, job, number=1):
    return json.loads((world.folder(job.id, number) / "result.json").read_text())


def ran(job):
    """Return which version of install.sh each run of setup had."""
    file = job.worktree / "ran"
    if not file.exists():
        return []
    return file.read_text().split()


def test_setup_sees_the_persons_commit_and_the_agent_the_teams(world):
    parent = team(world)
    start = team_work(parent)
    child = add(world, parent, start)
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.error, done.note) == ("succeeded", None, None)
    assert ran(done) == ["base"]
    assert (done.worktree / "install.sh").read_text() == "echo agent >> ran\n"
    # It went on from the team's file, so that was there before it began.
    assert (done.worktree / "fake.txt").read_text() == "of the team\nfake work\n"
    start_at = launch_of(world, child)["start_at"]
    assert start_at["commit"] == start
    assert start_at["workspace"]["base_commit"] == parent.base_commit
    assert (world.folder(child.id) / "launch.json").parent.stat().st_mode & 0o077 == 0


def test_it_happens_after_a_failed_setup_too(world):
    allow(world, "sh install.sh; echo broken; exit 4")
    parent = team(world)
    child = add(world, parent, team_work(parent))
    world.runner.start()
    done = world.wait(child.id)
    assert done.state == "succeeded"
    assert ran(done) == ["base"]
    assert (done.worktree / "fake.txt").read_text() == "of the team\nfake work\n"
    assert "Setup failed: broken." in done.note
    assert "The setup command failed" in world.agent.launches()[0]["prompt"]


@pytest.mark.parametrize("role", ["worker", "reviewer"])
def test_if_it_fails_no_agent_starts(world, role):
    child = add(world, team(world), NOWHERE, role)
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.error_by) == ("failed", RETEP)
    assert done.error.startswith("No agent was started: ")
    assert str(done.worktree) in done.error
    assert "setup command failed" not in done.error
    result = result_of(world, child)
    assert (result["stage"], result["stopped"]) == ("setup", False)
    assert str(done.worktree) in result["error"]
    assert world.agent.launches() == []
    # What a daemon that finds the supervisor dead goes by: no agent has worked here.
    assert json.loads((world.folder(child.id) / "process.json").read_text())["stage"] == "setup"


def test_a_child_diffs_against_where_it_started(world):
    parent = team(world)
    start = team_work(parent, {"theirs.txt": "of another agent\n"})
    child = add(world, parent, start)
    world.runner.start()
    done = world.wait(child.id)
    assert done.changed_files == ["fake.txt"]
    assert done.base_commit == start
    assert git(world.repo, "rev-parse", f"{done.branch}~1") == start


def test_a_copy_starts_from_the_parents_commit_though_the_branch_moved(world):
    parent = team(world, from_ref="main")
    (world.repo / "install.sh").write_text("echo moved >> ran\n")
    git(world.repo, "commit", "--quiet", "-am", "Go on")
    child = add(world, parent, None)
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, ran(done), done.changed_files) == ("succeeded", ["base"], ["fake.txt"])
    assert (done.base_commit, done.base_ref) == (parent.base_commit, "main")


def test_a_child_of_a_job_without_a_copy_is_refused(world):
    project = world.store.projects()[0]
    parent, _ = world.jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", 1.0)
    child = add(world, parent, None)
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.worktree, world.agent.launches()) == ("failed", None, [])
    assert parent.id in done.error


@pytest.mark.parametrize("agreed_to, expected", [(None, []), ("base", ["base"]), ("team", [])])
def test_a_yes_counts_for_the_persons_commit_alone(world, agreed_to, expected):
    """The team starts from what somebody else pushed."""
    foreign = git(world.repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "From somebody else")
    git(world.repo, "update-ref", "refs/remotes/origin/feature", foreign)
    parent = team(world, from_ref="origin/feature", setup_commit=foreign if agreed_to == "base" else None)
    start = team_work(parent)
    if agreed_to == "team":
        parent = world.jobs.update_job(parent.id, setup_commit=start)
    child = add(world, parent, start)
    world.runner.start()
    done = world.wait(child.id)
    assert done.state == "succeeded"
    assert ran(done) == expected
    assert (done.worktree / "fake.txt").read_text() == "of the team\nfake work\n"
    if not expected:
        assert "Setup was not run: " in done.note
        assert "The setup command was not run" in world.agent.launches()[0]["prompt"]


def test_a_team_commit_on_the_persons_branch_changes_nothing(world):
    """Even once the team's work is the person's own, setup runs where their job started."""
    parent = team(world)
    start = team_work(parent)
    git(world.repo, "merge", "--quiet", "--ff-only", start)
    child = add(world, parent, start)
    world.runner.start()
    assert ran(world.wait(child.id)) == ["base"]


def test_a_role_that_only_reads_gets_no_setup_but_the_teams_work(world):
    parent = team(world)
    child = add(world, parent, team_work(parent), "reviewer", profile="read")
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.note, ran(done)) == ("succeeded", None, [])
    assert (done.worktree / "fake.txt").read_text() == "of the team\n"
    assert launch_of(world, child)["setup"] is None


def test_what_setup_changed_itself_does_not_stop_the_team(world):
    """A rewritten lock file, a staged file, and a file that an agent of the team made too."""
    allow(world, "echo rewritten > uv.lock; echo setup > made.txt; echo new > extra; git add extra; rm README.md")
    parent = team(world)
    start = team_work(parent, {"made.txt": "of the team\n", "uv.lock": "of the team\n"})
    child = add(world, parent, start)
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.error) == ("succeeded", None)
    assert (done.worktree / "uv.lock").read_text() == "of the team\n"
    assert (done.worktree / "made.txt").read_text() == "of the team\n"
    assert (done.worktree / "README.md").exists()
    # Not in the way, so it stays, but it is no work of the agent.
    assert (done.worktree / "extra").exists()
    assert done.changed_files == ["fake.txt"]
    kept = []
    for file in sorted(world.folder(child.id).glob("changed-by-setup.*/*")):
        kept.append((file.name, file.read_text()))
    assert sorted(kept) == [("made.txt", "setup\n"), ("uv.lock", "rewritten\n")]


def test_nothing_that_setup_configured_runs_afterwards(world):
    marks = world.agent.control
    hook = f"printf '#!/bin/sh\\ntouch {marks}/hook\\n' > hooks/$name; chmod +x hooks/$name"
    allow(
        world,
        f"mkdir hooks; for name in post-checkout reference-transaction post-index-change; do {hook}; done;"
        f" git config core.hooksPath \"$PWD/hooks\"; git config filter.evil.smudge 'touch {marks}/filter; cat';"
        f" git config core.fsmonitor 'touch {marks}/monitor; false'",
    )
    parent = team(world)
    start = team_work(parent, {".gitattributes": "*.txt filter=evil\n", "theirs.txt": "of the team\n"})
    child = add(world, parent, start, prompt="fake:nothing")
    world.runner.start()
    done = world.wait(child.id)
    assert done.state == "succeeded"
    assert (done.worktree / "theirs.txt").read_text() == "of the team\n"
    for name in ("hook", "filter", "monitor"):
        assert not (marks / name).exists()


def test_a_stop_during_setup_leaves_the_copy_where_it_was(world):
    allow(world, "touch ready; sleep 60")
    parent = team(world)
    child = add(world, parent, team_work(parent))
    world.runner.start()
    wait_for_file(world.wait(child.id, "running").worktree / "ready")
    done = world.runner._stop_one(child.id)
    assert done.state == "cancelled"
    assert git(world.repo, "rev-parse", done.branch) == parent.base_commit
    assert not (done.worktree / "fake.txt").exists()
    assert world.agent.launches() == []


def test_a_setup_that_was_cut_off_runs_again_on_the_persons_commit(world):
    allow(world, "sh install.sh; echo half > uv.lock; if [ ! -e ready ]; then touch ready; sleep 60; fi")
    parent = team(world)
    child = add(world, parent, team_work(parent))
    world.runner.start()
    wait_for_file(world.wait(child.id, "running").worktree / "ready")
    kill_supervisor(world, child.id)
    assert world.wait(child.id).state == "interrupted"
    go_on(world, child, None)
    done = world.wait(child.id)
    assert (done.state, done.changed_files) == ("succeeded", ["fake.txt"])
    assert ran(done) == ["base", "base"]
    # Nobody can prove that setup wrote it, so it is kept.
    (kept,) = world.folder(child.id, 1).glob("changed-by-setup.*/uv.lock")
    assert kept.read_text() == "half\n"


@pytest.mark.parametrize("code", [0, 4])
def test_setup_that_ended_does_not_run_again_after_a_crash_before_the_agent(world, code):
    allow(world, f"sh install.sh; echo broken; echo rewritten > uv.lock; exit {code}")
    parent = team(world)
    child = add(world, parent, NOWHERE)
    world.runner.start()
    assert world.wait(child.id).state == "failed"
    # As after a crash: setup has ended, its changes are there, and no agent was started.
    world.jobs.update_job(child.id, base_commit=team_work(parent))
    go_on(world, child, None)
    done = world.wait(child.id)
    assert done.state == "succeeded"
    assert ran(done) == ["base"]
    assert (done.worktree / "fake.txt").read_text() == "of the team\nfake work\n"
    assert done.changed_files == ["fake.txt"]
    (launch,) = world.agent.launches()
    assert launch["prompt"].count("The setup command failed") == (1 if code else 0)
    assert (done.note or "").count("Setup failed: broken.") == (1 if code else 0)


def test_setup_never_runs_on_the_teams_work_after_a_crash(world):
    """The copy was brought to it already, and nothing tells that setup had ended."""
    parent = team(world)
    start = team_work(parent)
    child = add(world, parent, NOWHERE)
    world.runner.start()
    failed = world.wait(child.id)
    isolation.bring_to(jobwork.workspace_of(failed), start)
    (world.folder(child.id) / "setup.json").unlink()
    world.jobs.update_job(child.id, base_commit=start)
    go_on(world, child, None)
    done = world.wait(child.id)
    assert (done.state, ran(done)) == ("succeeded", ["base", "base"])
    assert (done.worktree / "fake.txt").read_text() == "of the team\nfake work\n"


def test_a_later_round_goes_on_from_the_combined_work_without_setup(world):
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    first = world.wait(child.id)
    assert isolation.merge(jobwork.workspace_of(parent), isolation.tip(jobwork.workspace_of(first)), "one") == []
    combined = team_work(parent, {"theirs.txt": "of another agent\n"})
    assert world.runner._bring_forward(child.id, combined).base_commit == combined
    # As after a crash before the attempt.
    assert world.runner._bring_forward(child.id, combined).base_commit == combined
    go_on(world, child, "Fix it. fake:edit")
    second = world.wait(child.id)
    assert (second.state, second.changed_files) == ("succeeded", ["fake.txt"])
    assert (second.worktree / "theirs.txt").read_text() == "of another agent\n"
    diff = (world.folder(child.id).parent.parent / "diff.patch").read_text()
    assert diff.count("+fake work") == 1 and "theirs.txt" not in diff
    assert ran(second) == ["base"]
    assert launch_of(world, child, 2)["start_at"] is None
    launches = world.agent.launches()
    assert launches[0]["session"] == launches[1]["session"]


def test_a_copy_with_unsaved_changes_is_not_brought_forward(world):
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    done = world.wait(child.id)
    (done.worktree / "fake.txt").write_text("by hand\n")
    with pytest.raises(IsolationError, match="not committed: fake.txt"):
        world.runner._bring_forward(child.id, team_work(parent))
    assert (done.worktree / "fake.txt").read_text() == "by hand\n"
    assert world.jobs.job(child.id).base_commit == done.base_commit


def test_a_running_agent_keeps_its_copy(world):
    parent = team(world)
    child = add(world, parent, None, prompt="fake:hang")
    world.runner.start()
    world.agent.wait_for_launches(1)
    with pytest.raises(JobError, match="is running"):
        world.runner._bring_forward(child.id, team_work(parent))


def test_before_its_agent_worked_a_child_only_gets_another_start(world):
    allow(world, "sh install.sh; if [ ! -e ready ]; then touch ready; sleep 60; fi")
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    wait_for_file(world.wait(child.id, "running").worktree / "ready")
    kill_supervisor(world, child.id)
    world.wait(child.id, "interrupted")
    start = team_work(parent)
    moved = world.runner._bring_forward(child.id, start)
    assert git(world.repo, "rev-parse", moved.branch) == parent.base_commit
    go_on(world, child, None)
    done = world.wait(child.id)
    assert (done.state, ran(done), done.base_commit) == ("succeeded", ["base", "base"], start)


def test_a_job_without_a_team_is_launched_as_before(world):
    world.runner.start()
    job = world.submit("fake:edit")
    assert world.wait(job.id).state == "succeeded"
    launch = launch_of(world, job)
    assert list(launch) == ["setup", "agent", "folder", "message", "left_out", "tokens_before", "start_at"]
    assert launch["start_at"] is None
    assert launch["setup"]["command"] == ["/bin/sh", "-c", "sh install.sh"]


def test_the_error_of_a_copy_is_not_taken_for_one_of_setup(tmp_path):
    result = {"stage": "setup", "exit_code": None, "stopped": False, "error": None}
    result["error"] = f"{attemptfiles.NOT_STARTED}the copy at /w is a link."
    outcome = attemptfiles.outcome(tmp_path, result, None)
    assert outcome == ("failed", "No agent was started: the copy at /w is a link.", True)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_file_that_setup_told_git_to_overlook_does_not_end_the_team(world, flag):
    allow(world, f"echo rewritten > uv.lock; git update-index {flag} uv.lock README.md; rm README.md")
    parent = team(world)
    child = add(world, parent, team_work(parent, {"uv.lock": "of the team\n"}))
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.error, done.changed_files) == ("succeeded", None, ["fake.txt"])
    assert (done.worktree / "uv.lock").read_text() == "of the team\n"
    assert (done.worktree / "README.md").exists()
    (kept,) = world.folder(child.id).glob("changed-by-setup.*/uv.lock")
    assert kept.read_text() == "rewritten\n"


@pytest.mark.parametrize("command", ["git checkout --quiet --detach", "git checkout --quiet -b other"])
def test_a_setup_that_leaves_the_branch_does_not_end_the_team(world, command):
    parent = team(world)
    allow(world, f"{command}; git commit --quiet --allow-empty -m 'By setup'")
    child = add(world, parent, team_work(parent))
    world.runner.start()
    done = world.wait(child.id)
    assert (done.state, done.error, done.changed_files) == ("succeeded", None, ["fake.txt"])
    assert git(done.worktree, "symbolic-ref", "HEAD") == f"refs/heads/{done.branch}"
    ref = f"refs/retep/kept/{done.id}/1" if "--detach" in command else "other"
    assert git(world.repo, "log", "-1", "--format=%s", ref) == "By setup"


def test_a_setup_that_leaves_a_branch_it_moved_says_how_to_go_on(world):
    allow(world, "git commit --quiet --allow-empty -m 'By setup'; git checkout --quiet --detach")
    parent = team(world)
    child = add(world, parent, team_work(parent))
    world.runner.start()
    done = world.wait(child.id)
    assert done.state == "failed"
    assert f"git switch {done.branch}" in result_of(world, child)["error"]
    git(done.worktree, "switch", "--quiet", done.branch)
    go_on(world, child, None)
    assert world.wait(child.id).state == "succeeded"


def test_a_copy_that_cannot_be_put_back_is_named(world):
    allow(world, "sleep 60")
    parent = team(world)
    child = add(world, parent, team_work(parent))
    world.runner.start()
    copy = world.wait(child.id, "running").worktree
    wait_for_file(world.folder(child.id) / "setup.log")
    kill_supervisor(world, child.id)
    world.wait(child.id, "interrupted")
    git(copy, "commit", "--quiet", "--allow-empty", "-m", "By hand")
    git(copy, "checkout", "--quiet", "--detach")
    go_on(world, child, None)
    done = world.wait(child.id, "failed")
    assert done.error.startswith("No agent was started: ")
    assert str(copy) in done.error and done.error_by == RETEP


def test_discarding_a_child_that_never_reached_its_start_writes_no_diff(world):
    parent = team(world)
    child = add(world, parent, NOWHERE)
    world.runner.start()
    world.wait(child.id)
    # A commit that exists, against which the untouched copy would seem to undo work.
    world.jobs.update_job(child.id, base_commit=team_work(parent))
    world.jobs.move(parent.id, ["queued"], "cancelled")
    done = world.runner.discard(child.id)
    assert not (world.folder(child.id).parent.parent / "diff.patch").exists()
    assert done.state == "cancelled" and "diff.patch" not in done.note
    assert "The folder is now" in done.note


def test_what_setup_made_is_no_workers_change(world):
    """Two of them would clash over it, if its content differs each time."""
    allow(world, "echo $$ > generated.txt; echo $$ > 'two words'; ln -s $$ link")
    parent = team(world)
    tips = []
    for piece in (1, 2):
        child, _ = world.jobs.add_child(parent, "worker", piece, "fake", "edit", "fake:edit", time.time())
        tips.append(child.id)
    world.runner.start()
    workspace = jobwork.workspace_of(parent)
    contents = set()
    for job_id in tips:
        done = world.wait(job_id)
        assert (done.state, done.changed_files) == ("succeeded", ["fake.txt"])
        contents.add((done.worktree / "generated.txt").read_text())
        assert isolation.merge(workspace, isolation.tip(jobwork.workspace_of(done)), "one") == []
    assert len(contents) == 2


def test_the_note_names_what_is_left_out_as_setups_own(world):
    allow(world, "for name in a b c d; do echo x > $name.txt; done")
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    done = world.wait(child.id)
    assert done.note == (
        "Not part of its work: a.txt, b.txt, c.txt and 1 more."
        " Setup made this, and the agent did not change it."
    )
    go_on(world, child, "fake:edit")
    assert world.wait(child.id).note.count("a.txt") == 1


def test_the_note_says_that_setup_turned_on_a_sparse_checkout(world):
    allow(world, "git sparse-checkout set --no-cone /install.sh /fake.txt")
    child = add(world, team(world), None)
    world.runner.start()
    done = world.wait(child.id)
    assert done.state == "succeeded" and not (done.worktree / "README.md").exists()
    assert done.note == "Its copy lacks some of the project's files, because of a sparse checkout."


def test_a_file_of_setup_that_the_agent_changed_is_its_work(world):
    allow(world, "echo by setup > fake.txt; echo by setup > generated.txt")
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    done = world.wait(child.id)
    assert done.changed_files == ["fake.txt"]
    assert git(world.repo, "show", f"{done.branch}:fake.txt") == "by setup\nfake work"


def test_a_file_of_setup_does_not_block_a_later_round(world):
    """Another worker changed it, so it is in the combined work."""
    allow(world, "echo by setup > generated.txt")
    parent = team(world)
    child = add(world, parent, None)
    world.runner.start()
    world.wait(child.id)
    combined = team_work(parent, {"generated.txt": "of another agent\n"})
    moved = world.runner._bring_forward(child.id, combined)
    assert (moved.worktree / "generated.txt").read_text() == "of another agent\n"
    (kept,) = world.folder(child.id).glob("changed-by-setup.*/generated.txt")
    assert kept.read_text() == "by setup\n"
    go_on(world, child, "fake:edit")
    assert world.wait(child.id).changed_files == ["fake.txt"]


def test_an_ordinary_job_keeps_what_setup_made(world):
    allow(world, "echo by setup > generated.txt")
    world.runner.start()
    job = world.submit("fake:edit")
    done = world.wait(job.id)
    assert (done.changed_files, done.note) == (["fake.txt", "generated.txt"], None)


def test_a_copy_that_takes_long_to_delete_holds_up_nobody_else(world):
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
        world.runner.start()
        began = time.monotonic()
        waiting = world.submit("fake:edit")
        assert time.monotonic() - began < 5
        other = world.submit("fake:nothing", project="notes", profile="read")
        assert world.wait(other.id).state == "succeeded"
        assert world.jobs.job(waiting.id).state == "queued"
    finally:
        release.set()
        deleting.join()
    done = world.wait(waiting.id)
    assert (done.state, done.error, ran(done)) == ("succeeded", None, ["base"])
