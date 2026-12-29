import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from conftest import git, make_project, make_repo, someone_elses_branch

from retep import isolation, paths, processes, setupcheck


@pytest.fixture
def project(tmp_path, retep_home):
    return make_project(make_repo(tmp_path / "app"))


def refs(repo):
    return git(repo, "for-each-ref")


def copies_left():
    left = []
    for folder in (paths.home() / "worktrees").iterdir():
        if folder.name != "being-made":
            left.append(folder.name)
    return left


def assert_nothing_left(project):
    assert git(project.path, "branch", "--list", "retep/*") == ""
    assert git(project.path, "worktree", "list").count("\n") == 0
    assert copies_left() == []


def wait_until_gone(pid_file):
    pid = int(pid_file.read_text())
    end = time.monotonic() + 5
    while time.monotonic() < end:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        time.sleep(0.05)
    psutil.Process(pid).kill()
    pytest.fail(f"process {pid} was left running")


def detached(pid_file):
    """A shell command that leaves a sleeping program in a session of its own."""
    program = (
        "import subprocess, pathlib\n"
        "child = subprocess.Popen(['/bin/sleep', '30'], start_new_session=True)\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "child.wait()\n"
    )
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(program)}"


def test_a_working_setup_passes_and_leaves_no_branch(project):
    before = refs(project.path)
    result = setupcheck.check(project, "touch installed")
    assert result.ok and result.exit_code == 0 and result.cause is None and result.left is None
    assert result.seconds >= 0
    assert not (project.path / "installed").exists()
    assert refs(project.path) == before
    assert_nothing_left(project)


def test_all_that_setup_made_goes_with_the_copy_and_nothing_else(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    command = (
        f"mkdir -p .venv/lib && touch .venv/lib/big && git init --quiet nested && touch nested/file"
        f" && ln -s {shlex.quote(str(outside))} link && ln -s {shlex.quote(str(outside / 'keep'))} .venv/one"
        " && echo changed > README.md"
    )
    result = setupcheck.check(project, command)
    assert result.ok and result.left is None
    assert (outside / "keep").read_text() == "mine"
    assert (project.path / "README.md").read_text() == "# app\n"
    assert_nothing_left(project)


def test_the_copy_is_made_at_the_commit_that_is_given(project, tmp_path):
    feature = someone_elses_branch(project.path)
    seen = tmp_path / "seen"
    command = f"git rev-parse HEAD > {shlex.quote(str(seen))}"
    assert setupcheck.check(project, command, feature).ok
    assert seen.read_text().strip() == feature
    assert setupcheck.check(project, command).ok
    assert seen.read_text().strip() == git(project.path, "rev-parse", "HEAD")
    assert_nothing_left(project)


def test_a_failing_setup_names_its_cause(project):
    result = setupcheck.check(project, "echo 'error: broken'; echo done; exit 2")
    assert not result.ok
    assert result.exit_code == 2
    assert result.cause == "error: broken"
    assert result.log.read_text() == "error: broken\ndone\n"
    assert_nothing_left(project)


def test_a_failure_without_output_says_so(project):
    result = setupcheck.check(project, "exit 3")
    assert result.cause == "it ended with exit code 3 and no output"


def test_the_log_is_raw_and_the_cause_is_not(project):
    key = "sk-" + "a" * 30
    result = setupcheck.check(project, f"printf 'error: \\033[31m {key}\\n' >&2; exit 1")
    assert key in result.log.read_text()
    assert result.cause == "error: [31m [redacted]"


def test_only_the_newest_log_is_kept(project):
    first = setupcheck.check(project, "echo first")
    second = setupcheck.check(project, "echo second")
    assert first.log == second.log
    assert second.log.read_text() == "second\n"
    assert second.log.parent.parent == paths.home() / "setup-checks"
    assert second.log.parent.stat().st_mode & 0o777 == 0o700


def test_one_that_takes_too_long_is_ended(project, tmp_path, monkeypatch):
    monkeypatch.setattr(setupcheck, "SECONDS", 1)
    child = tmp_path / "child"
    result = setupcheck.check(project, f"sleep 30 & echo $! > {shlex.quote(str(child))}; wait")
    assert not result.ok
    assert result.exit_code is None
    assert result.cause == "It took longer than 1 s."
    wait_until_gone(child)
    assert_nothing_left(project)


def test_what_detached_itself_is_ended_too(project, tmp_path, monkeypatch):
    monkeypatch.setattr(setupcheck, "SECONDS", 3)
    pid_file = tmp_path / "detached"
    result = setupcheck.check(project, detached(pid_file))
    assert result.cause == "It took longer than 3 s."
    wait_until_gone(pid_file)


def test_what_a_working_setup_leaves_running_is_ended(project, tmp_path):
    child = tmp_path / "child"
    result = setupcheck.check(project, f"sleep 30 & echo $! > {shlex.quote(str(child))}")
    assert result.ok
    wait_until_gone(child)


def in_background(project, command):
    results = []
    thread = threading.Thread(target=lambda: results.append(setupcheck.check(project, command)))
    thread.start()
    return thread, results


def wait_for(file):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if file.exists() and file.read_text().strip():
            return
        time.sleep(0.05)
    pytest.fail(f"{file} did not come")


def test_a_second_check_is_refused_and_stopping_ends_the_first(project, tmp_path):
    child = tmp_path / "child"
    command = f"sleep 30 & echo $! > {shlex.quote(str(child))}; wait"
    thread, results = in_background(project, command)
    wait_for(child)
    with pytest.raises(ValueError, match="A check of app is already running."):
        setupcheck.check(project, "true")
    setupcheck.stop_all()
    # stop_all waits, so the copy is gone by the time the daemon goes on.
    assert_nothing_left(project)
    thread.join(10)
    assert not results[0].ok
    assert results[0].cause == "Retep was stopped during the check."
    wait_until_gone(child)
    with pytest.raises(ValueError, match="Retep is stopping"):
        setupcheck.check(project, "true")


def test_a_copy_that_cannot_be_removed_is_named(project):
    result = setupcheck.check(project, "mkdir locked && touch locked/file && chmod 500 locked")
    left = paths.home() / "worktrees" / copies_left()[0]
    try:
        assert result.ok
        assert str(left) in result.left
        assert git(project.path, "branch", "--list", "retep/*") == ""
    finally:
        (left / "locked").chmod(0o700)


def test_commits_that_setup_made_are_kept(project):
    result = setupcheck.check(project, "git commit --quiet --allow-empty -m from-setup")
    assert result.ok
    assert "retep/" in result.left
    assert "from-setup" in git(project.path, "log", "--all", "--format=%s")
    assert copies_left() == []


def test_a_copy_whose_git_file_was_changed_is_left_alone(project):
    result = setupcheck.check(project, "rm .git && echo 'gitdir: /nowhere' > .git")
    assert str(paths.home() / "worktrees" / copies_left()[0]) in result.left


def test_a_folder_without_a_repository_cannot_be_checked(tmp_path, retep_home):
    (tmp_path / "notes").mkdir()
    project = make_project(tmp_path / "notes", kind="folder")
    with pytest.raises(isolation.IsolationError, match="no git repository"):
        setupcheck.check(project, "true")
    assert not Path(tmp_path / "notes" / ".git").exists()


def notes():
    found = []
    for file in paths.setup_checks().glob("*/check-*.json"):
        found.append(file)
    return found


def mounted(monkeypatch, where):
    """Let the list of mounted volumes name one more, at the path that where returns."""
    real = psutil.disk_partitions

    def listed(all=False):
        found = list(real(all=all))
        at = where()
        if at is not None:
            found.append(SimpleNamespace(mountpoint=str(at)))
        return found

    monkeypatch.setattr(psutil, "disk_partitions", listed)


RESTART = "To try again: retep daemon restart"
# Nothing that would delete, whatever the reason that something is left.
DELETES = ("git -C", "worktree remove", "--force", "rm ", "rm -r", "branch -D", "chmod", "diskutil")


def assert_no_command_to_delete(left):
    for command in DELETES:
        assert command not in left


def the_copy():
    names = copies_left()
    return paths.home() / "worktrees" / names[0] if names else None


@pytest.mark.parametrize("below", ["", "a/mnt"])
def test_nothing_is_deleted_where_something_is_mounted(project, monkeypatch, below):
    mounted(monkeypatch, lambda: None if the_copy() is None else the_copy() / below)
    result = setupcheck.check(project, "mkdir -p a/mnt && echo theirs > a/mnt/file")
    copy = the_copy()
    assert result.ok
    assert (copy / "a" / "mnt" / "file").read_text() == "theirs\n"
    assert f"Mounted there: {copy / below}".rstrip("/") in result.left
    assert "Unmount them first." in result.left
    assert f"The copy is still at {copy}." in result.left
    assert result.left.endswith(RESTART)
    assert_no_command_to_delete(result.left)
    # The copy stays where it is, on its branch.
    assert f"retep/{copy.name}" in git(project.path, "branch", "--list", "retep/*")
    assert str(copy) in git(project.path, "worktree", "list")
    assert len(notes()) == 1


def test_a_mount_point_is_compared_as_the_disk_spells_it(project, tmp_path, monkeypatch):
    alias = tmp_path / "alias"

    def where():
        if the_copy() is None:
            return None
        if not alias.is_symlink():
            alias.symlink_to(the_copy())
        return alias

    mounted(monkeypatch, where)
    left = setupcheck.check(project, "true").left
    assert f"Mounted there: {the_copy()}." in left
    assert the_copy().is_dir()


def test_every_mounted_volume_is_named(project, monkeypatch):
    real = psutil.disk_partitions

    def listed(all=False):
        found = list(real(all=all))
        if the_copy() is not None:
            for name in ["one", "two"]:
                found.append(SimpleNamespace(mountpoint=str(the_copy() / name)))
        return found

    monkeypatch.setattr(psutil, "disk_partitions", listed)
    left = setupcheck.check(project, "mkdir one two").left
    assert f"Mounted there: {the_copy() / 'one'}, {the_copy() / 'two'}. Unmount them first." in left
    assert_no_command_to_delete(left)


def test_what_still_runs_is_said_together_with_what_is_mounted(project, monkeypatch):
    mounted(monkeypatch, lambda: None if the_copy() is None else the_copy() / "mnt")
    stop = processes.Family.stop

    def unending(family, grace):
        stop(family, grace)
        return False

    monkeypatch.setattr(processes.Family, "stop", unending)
    result = setupcheck.check(project, "mkdir mnt")
    assert "Not everything that setup started has ended. End it first." in result.left
    assert f"Mounted there: {the_copy() / 'mnt'}. Unmount them first." in result.left
    assert result.left.endswith(RESTART)
    assert_no_command_to_delete(result.left)
    assert len(notes()) == 1


@pytest.mark.parametrize("listed", [OSError("no"), []])
def test_nothing_is_deleted_if_the_mounted_volumes_cannot_be_read(project, monkeypatch, listed):
    def partitions(all=False):
        if type(listed) is OSError:
            raise listed
        return listed

    monkeypatch.setattr(psutil, "disk_partitions", partitions)
    result = setupcheck.check(project, "true")
    assert result.left.count("The list of mounted volumes could not be read") == 1
    assert result.left.endswith(RESTART)
    assert_no_command_to_delete(result.left)
    assert the_copy().is_dir()
    assert len(notes()) == 1


def hdiutil(*args):
    return subprocess.run(["hdiutil", *args], capture_output=True, text=True, timeout=60)


def test_a_volume_mounted_in_the_copy_keeps_its_files(project, tmp_path):
    """A real one, from a small disk image. Mounted by the test, as another program would."""
    image = tmp_path / "volume.dmg"
    if hdiutil("create", "-size", "4m", "-fs", "HFS+", "-volname", "retep-test", str(image)).returncode != 0:
        pytest.skip("hdiutil cannot make a disk image here")
    ready = tmp_path / "ready"
    go = tmp_path / "go"
    command = (
        f"mkdir mnt && echo ready > {shlex.quote(str(ready))}"
        f" && while [ ! -e {shlex.quote(str(go))} ]; do sleep 0.1; done"
    )
    thread, results = in_background(project, command)
    mount_point = None
    try:
        wait_for(ready)
        mount_point = the_copy() / "mnt"
        if hdiutil("attach", "-nobrowse", "-mountpoint", str(mount_point), str(image)).returncode != 0:
            pytest.skip("hdiutil cannot attach a disk image here")
        (mount_point / "file").write_text("theirs")
        go.write_text("")
        thread.join(30)
        assert results[0].ok
        assert (mount_point / "file").read_text() == "theirs"
        assert f"Mounted there: {mount_point}." in results[0].left
        assert_no_command_to_delete(results[0].left)
    finally:
        go.write_text("")
        thread.join(30)
        if mount_point is not None and os.path.ismount(mount_point):
            assert hdiutil("detach", "-force", str(mount_point)).returncode == 0


def test_a_link_in_the_copys_place_keeps_the_result(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    command = f'd=$(pwd); mv "$d" "$d.moved" && ln -s {shlex.quote(str(outside))} "$d"'
    result = setupcheck.check(project, command)
    assert result.ok
    assert "is a link" in result.left
    assert (outside / "keep").read_text() == "mine"


def test_a_branch_that_cannot_be_looked_at_keeps_the_result(project, monkeypatch):
    def refuse(project, job_id):
        raise RuntimeError("that is a link")

    monkeypatch.setattr(isolation, "discard_unused", refuse)
    result = setupcheck.check(project, "true")
    assert result.ok
    assert "that is a link" in result.left
    # A branch with nothing of setup's on it: another try can remove it.
    assert "The branch retep/check-" in result.left
    assert result.left.endswith(RESTART)
    assert_no_command_to_delete(result.left)
    assert len(notes()) == 1


def test_a_folder_that_git_forgot_is_named_and_not_tried_again(project):
    result = setupcheck.check(project, "mkdir locked && touch locked/file && chmod 500 locked")
    left = the_copy()
    try:
        assert f"The copy is still at {left}." in result.left
        assert "git no longer knows it" in result.left
        assert "branch" not in result.left
        assert "daemon restart" not in result.left
        assert_no_command_to_delete(result.left)
        assert notes() == []
    finally:
        (left / "locked").chmod(0o700)


def test_a_branch_with_commits_of_setup_is_named_and_not_tried_again(project):
    result = setupcheck.check(project, "git commit --quiet --allow-empty -m from-setup")
    assert "The branch retep/check-" in result.left
    assert "commits that setup made" in result.left
    assert "The copy" not in result.left
    assert "daemon restart" not in result.left
    assert_no_command_to_delete(result.left)
    assert notes() == []


def test_a_stop_while_the_copy_is_made_does_not_start_setup(project, tmp_path, monkeypatch):
    create = isolation.create

    def slow(*args):
        workspace = create(*args)
        for running in setupcheck._running.values():
            running.stop.set()
        return workspace

    monkeypatch.setattr(isolation, "create", slow)
    result = setupcheck.check(project, f"touch {shlex.quote(str(tmp_path / 'ran'))}")
    assert not result.ok
    assert result.cause == "Retep was stopped during the check."
    assert result.log.read_text() == ""
    assert not (tmp_path / "ran").exists()
    assert_nothing_left(project)


def test_a_check_leaves_no_note(project):
    assert setupcheck.check(project, "true").ok
    assert notes() == []


CHECK_IN_ITS_OWN_PROGRAM = """
import os, sys
from pathlib import Path
home = os.environ["RETEP_HOME"]
from conftest import make_project
from retep import isolation, setupcheck
# conftest sets its own when it is imported.
os.environ["RETEP_HOME"] = home

if sys.argv[3] == "create":
    create = isolation.create

    def dies(*args):
        create(*args)
        import signal
        os.kill(os.getpid(), signal.SIGKILL)

    isolation.create = dies
setupcheck.check(make_project(Path(sys.argv[1])), sys.argv[2])
"""


def check_in_its_own_program(project, command, dies_at="never"):
    """Run a check as a daemon would, in a program that can be killed."""
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).parent))
    arguments = [sys.executable, "-c", CHECK_IN_ITS_OWN_PROGRAM, str(project.path), command, dies_at]
    return subprocess.Popen(arguments, env=environment)


def clean_up(projects):
    setupcheck.start(projects)
    setupcheck.wait_until_idle(30)


def test_a_killed_daemons_check_is_cleaned_up_at_the_next_start(project, tmp_path):
    child = tmp_path / "child"
    command = f"mkdir .venv; sleep 60 & echo $! > {shlex.quote(str(child))}; wait"
    daemon = check_in_its_own_program(project, command)
    try:
        wait_for(child)
        time.sleep(1)
    finally:
        daemon.kill()
        daemon.wait(10)
    assert psutil.pid_exists(int(child.read_text()))
    assert len(notes()) == 1
    assert the_copy().is_dir()

    clean_up([project])
    wait_until_gone(child)
    assert notes() == []
    assert_nothing_left(project)


def test_a_daemon_killed_while_it_made_the_copy_leaves_no_branch(project):
    daemon = check_in_its_own_program(project, "true", "create")
    assert daemon.wait(30) == -signal.SIGKILL
    assert len(notes()) == 1
    clean_up([project])
    assert notes() == []
    assert git(project.path, "branch", "--list", "retep/check-*") == ""
    # As any unfinished copy, it is set aside, not deleted. Setup never ran in it.
    assert copies_left() == ["set-aside"]


def test_cleaning_up_does_not_delay_the_start_and_blocks_a_check_meanwhile(project, monkeypatch):
    real = psutil.disk_partitions
    mounted(monkeypatch, lambda: the_copy())
    setupcheck.check(project, "true")
    monkeypatch.setattr(psutil, "disk_partitions", real)
    release = threading.Event()
    delete = isolation.delete_copy

    def slow(*args):
        release.wait(10)
        delete(*args)

    monkeypatch.setattr(isolation, "delete_copy", slow)
    began = time.monotonic()
    setupcheck.start([project])
    assert time.monotonic() - began < 2
    with pytest.raises(ValueError, match="still being cleaned up"):
        setupcheck.check(project, "true")
    release.set()
    setupcheck.wait_until_idle(30)
    assert notes() == []
    assert_nothing_left(project)


@pytest.mark.parametrize("gone", ["project", "repository"])
def test_a_note_that_cannot_be_settled_stays(project, monkeypatch, caplog, gone):
    real = psutil.disk_partitions
    mounted(monkeypatch, lambda: the_copy())
    setupcheck.check(project, "true")
    monkeypatch.setattr(psutil, "disk_partitions", real)
    if gone == "repository":
        project.path.rename(project.path.with_name("moved"))
    clean_up([] if gone == "project" else [project])
    assert len(notes()) == 1
    assert the_copy().is_dir()
    assert "was not cleaned up" in caplog.text


def test_cleaning_up_keeps_the_rules_of_an_ordinary_end(project, monkeypatch, caplog):
    mounted(monkeypatch, lambda: the_copy())
    setupcheck.check(project, "true")
    clean_up([project])
    assert len(notes()) == 1
    assert the_copy().is_dir()


def test_a_damaged_note_does_not_stop_the_others(project, monkeypatch):
    real = psutil.disk_partitions
    mounted(monkeypatch, lambda: the_copy())
    setupcheck.check(project, "true")
    monkeypatch.setattr(psutil, "disk_partitions", real)
    damaged = notes()[0].with_name("check-000000.json")
    damaged.write_text("{")
    clean_up([project])
    assert notes() == [damaged]
    assert_nothing_left(project)


def test_leftovers_are_only_looked_for_where_the_sandbox_mark_is(project, monkeypatch):
    # Without it, a sandboxed program of anybody's might pass for one of an agent and be ended.
    looked = []

    def look(folder):
        looked.append((folder / processes.SANDBOX_MARK).is_dir())
        return True

    monkeypatch.setattr(processes, "stop_leftovers", look)
    folder = paths.setup_check_folder(project.id)
    (folder / "check-000000.json").write_text('{"project_id": "project-1", "workspace": null}')
    clean_up([project])
    assert looked == [True]
    assert notes() == []


def test_the_mark_is_there_before_the_copy_is_made(project, monkeypatch):
    seen = []
    create = isolation.create

    def looking(*args):
        seen.append((paths.setup_check_folder(project.id) / processes.SANDBOX_MARK).is_dir())
        return create(*args)

    monkeypatch.setattr(isolation, "create", looking)
    assert setupcheck.check(project, "true").ok
    assert seen == [True]


@pytest.mark.parametrize("renamed, project_id", [(False, None), (True, None), (True, "project-2")])
def test_a_note_that_does_not_belong_where_it_lies_settles_nothing(
    project, tmp_path, caplog, renamed, project_id
):
    other = make_project(make_repo(tmp_path / "other"), project_id="project-2")
    child = tmp_path / "child"
    command = f"mkdir .venv; sleep 30 & echo $! > {shlex.quote(str(child))}; wait"
    thread, results = in_background(project, command)
    try:
        wait_for(child)
        note = notes()[0]
        saved = json.loads(note.read_text())
        if project_id is not None:
            saved["project_id"] = project_id
        # In another project's folder: as it was, under another name, and as that project's.
        copied = paths.setup_check_folder(other.id) / ("check-000000.json" if renamed else note.name)
        copied.write_text(json.dumps(saved))
        setupcheck.start([project, other])
        end = time.monotonic() + 10
        while other.id in setupcheck._running and time.monotonic() < end:
            time.sleep(0.05)
        assert copied.exists()
        assert "was not cleaned up" in caplog.text
        assert (the_copy() / ".venv").is_dir()
    finally:
        setupcheck.stop_all()
        thread.join(10)


def test_a_locked_copy_is_said_without_gits_way_around_it(project):
    left = setupcheck.check(project, "git worktree lock .").left
    assert "somebody locked it with git worktree lock" in left
    assert "-f" not in left.replace(str(the_copy()), "").replace(str(project.path), "")
    assert left.endswith(RESTART)
    assert len(notes()) == 1


def test_a_branch_at_a_commit_that_was_amended_meanwhile_is_removed(project):
    """The commit is on no other branch then, but the check's branch still holds nothing of setup."""
    command = f"git -C {shlex.quote(str(project.path))} commit --quiet --amend --allow-empty -m amended"
    result = setupcheck.check(project, command)
    assert result.ok and result.left is None
    assert git(project.path, "log", "--format=%s", "main") == "amended"
    assert notes() == []
    assert_nothing_left(project)


def test_a_branch_that_another_worktree_is_on_stays(project, tmp_path):
    other = tmp_path / "elsewhere"
    main = shlex.quote(str(project.path))
    command = (
        f"git worktree add --quiet --force {shlex.quote(str(other))} $(git symbolic-ref --short HEAD)"
        f" && git -C {main} commit --quiet --amend --allow-empty -m amended"
    )
    result = setupcheck.check(project, command)
    assert "The branch retep/check-" in result.left
    assert git(other, "rev-parse", "HEAD") != ""


@pytest.mark.parametrize("amended", [False, True])
def test_a_link_in_the_branchs_place_does_not_take_the_persons_branch(project, amended):
    main = shlex.quote(str(project.path))
    command = "git symbolic-ref $(git symbolic-ref HEAD) refs/heads/main"
    if amended:
        git(project.path, "branch", "kept")
        command = f"git -C {main} commit --quiet --amend --allow-empty -m amended; {command}"
    before = git(project.path, "rev-parse", "main")
    setupcheck.check(project, command)
    after = git(project.path, "rev-parse", "main")
    assert amended or after == before


@pytest.mark.parametrize("ending", ["kill -TERM $$", "kill -HUP $$", "exit 143", "exit 130"])
def test_a_setup_that_was_ended_from_outside_is_not_called_broken(project, ending):
    result = setupcheck.check(project, f"echo 'error: half done'; {ending}")
    assert not result.ok
    assert result.exit_code is None
    assert result.cause == "Something other than Retep ended it, so this says nothing about setup. Try it again."
    assert_nothing_left(project)
