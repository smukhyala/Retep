import time

import psutil
import pytest
from conftest import git, make_repo

from retep.gitio import (
    GitError,
    end_worktree_add,
    ignored,
    merge_trees,
    run_git,
    run_git_write,
    running_git,
)


def fake_git(tmp_path, monkeypatch, script):
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "git"
    program.write_text("#!/bin/sh\n" + script + "\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder) + ":/usr/bin:/bin")


def test_returns_output_unchanged(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / "README.md").write_text("changed\n")
    assert run_git(repo, ["status", "--porcelain"]) == " M README.md\n"


def test_failure_raises_git_error(tmp_path):
    with pytest.raises(GitError, match="not a git repository"):
        run_git(tmp_path, ["status"])


def test_missing_folder_raises_git_error(tmp_path):
    with pytest.raises(GitError):
        run_git(tmp_path / "gone", ["status"])


def test_missing_git_raises_git_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(GitError):
        run_git(tmp_path, ["status"])


def test_timeout_raises_git_error(tmp_path, monkeypatch):
    fake_git(tmp_path, monkeypatch, "exec sleep 30")
    started = time.monotonic()
    with pytest.raises(GitError, match="timed out"):
        run_git(tmp_path, ["status"], timeout=0.3)
    assert time.monotonic() - started < 5


def test_environment_forbids_locks_and_prompts(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/somewhere/else")
    fake_git(tmp_path, monkeypatch, 'echo "$GIT_OPTIONAL_LOCKS $GIT_TERMINAL_PROMPT $GIT_NO_LAZY_FETCH [$GIT_DIR]"')
    assert run_git(tmp_path, ["status"]) == "0 0 1 []\n"


def test_project_configuration_cannot_run_a_program(tmp_path):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    hook = tmp_path / "hook"
    hook.write_text("#!/bin/sh\ntouch " + str(marker) + "\n")
    hook.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(hook))
    run_git(repo, ["status", "--porcelain"])
    assert not marker.exists()


def test_a_diff_runs_no_filter(tmp_path):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    git(repo, "config", "filter.a.clean", f"touch '{marker}'; cat")
    (repo / ".gitattributes").write_text("README.md filter=a\n")
    (repo / "README.md").write_text("changed\n")
    assert "+changed" in run_git(repo, ["diff", "HEAD"])
    assert not marker.exists()


def test_filter_with_an_undecodable_name_is_not_run(tmp_path):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    with (repo / ".git" / "config").open("ab") as config:
        config.write(b'[filter "a\xff"]\n\tclean = "touch \'' + bytes(marker) + b"'; cat\"\n")
    (repo / ".gitattributes").write_bytes(b"README.md filter=a\xff\n")
    (repo / "README.md").write_text("= app\n")
    run_git(repo, ["status", "--porcelain"])
    assert not marker.exists()
    git(repo, "status")
    assert marker.exists()


def test_undecodable_output_is_tolerated(tmp_path, monkeypatch):
    fake_git(tmp_path, monkeypatch, "printf 'a\\377b'")
    assert run_git(tmp_path, ["log"]) == "a\ufffdb"


def test_line_ends_in_names_are_kept(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / "Icon\r").write_text("x\n")
    (repo / "a\r\nb").write_text("x\n")
    git(repo, "add", ".")
    names = ["Icon\r", "README.md", "a\r\nb", ""]
    assert run_git(repo, ["ls-files", "-z"]).split("\0") == names
    assert run_git_write(repo / ".git", repo, ["ls-files", "-z"]).split("\0") == names
    (repo / ".gitignore").write_text("Icon?\n")
    assert ignored(repo, ["Icon\r"]) == set()  # It is tracked.
    (repo / "sub").mkdir()
    assert ignored(repo, ["sub/Icon\r"]) == {"sub/Icon\r"}


def test_ignored_names_the_ignored_paths(tmp_path):
    repo = make_repo(tmp_path / "app")
    (repo / ".gitignore").write_text("vendor/\n")
    (repo / "vendor" / "a\nb").mkdir(parents=True)
    (repo / "own").mkdir()
    assert ignored(repo, ["vendor/a\nb", "own"]) == {"vendor/a\nb"}
    assert ignored(repo, ["own"]) == set()


def test_ignored_does_not_ask_an_outer_repository(tmp_path):
    outer = make_repo(tmp_path / "outer")
    (outer / ".gitignore").write_text("*\n")
    (outer / "plain" / "x").mkdir(parents=True)
    with pytest.raises(GitError, match="not a git repository"):
        ignored(outer / "plain", ["x"])


def test_write_uses_the_given_repository_whatever_the_folder_says(tmp_path):
    repo = make_repo(tmp_path / "app")
    other = make_repo(tmp_path / "other")
    (other / "new.txt").write_text("x\n")
    run_git_write(repo / ".git", other, ["add", "new.txt"])
    assert git(repo, "ls-files") == "README.md\nnew.txt"
    assert git(other, "ls-files") == "README.md"


def test_write_failure_raises_git_error(tmp_path):
    repo = make_repo(tmp_path / "app")
    with pytest.raises(GitError, match="git add failed"):
        run_git_write(repo / ".git", repo, ["add", "gone.txt"])


@pytest.mark.parametrize("name", ["evil", "a=b.c", ""])
def test_write_switches_configured_hooks_off_by_name(tmp_path, monkeypatch, name):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    # Git 2.54 has no switch by event.
    monkeypatch.setattr("retep.gitio.HOOK_EVENTS", [])
    git(repo, "config", "hook.jobs", "1")
    git(repo, "config", f"hook.{name}.command", f"touch '{marker}'; true")
    git(repo, "config", f"hook.{name}.event", "reference-transaction")
    run_git_write(repo / ".git", repo, ["update-ref", "refs/heads/one", "HEAD"])
    assert not marker.exists()
    git(repo, "update-ref", "refs/heads/two", "HEAD")
    assert marker.exists()


def test_write_runs_no_smudge_filter(tmp_path):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    git(repo, "config", "filter.a.smudge", f"touch '{marker}'; cat")
    git(repo, "config", "filter.a.required", "true")
    (repo / ".gitattributes").write_text("* filter=a\n")
    (repo / "README.md").unlink()
    run_git_write(repo / ".git", repo, ["read-tree", "--reset", "-u", "HEAD"])
    assert (repo / "README.md").read_text() == "# app\n"
    assert not marker.exists()


@pytest.mark.parametrize("name", ["evil", "Evil Two", "a=b.c"])
def test_merging_runs_no_configured_program(tmp_path, name):
    repo = make_repo(tmp_path / "app")
    marker = tmp_path / "ran"
    git(repo, "config", f"merge.{name}.driver", f"touch '{marker}'")
    git(repo, "config", "merge.default", name)
    commits = []
    for text in ["one\n", "two\n"]:
        (repo / "README.md").write_text(text)
        git(repo, "commit", "--quiet", "-am", text)
        commits.append(git(repo, "rev-parse", "HEAD"))
        git(repo, "reset", "--quiet", "--hard", "HEAD~1")
    _, clashing = merge_trees(repo / ".git", repo, commits[0], commits[1])
    assert clashing == ["README.md"]
    assert not marker.exists()
    git(repo, "merge-tree", "--write-tree", commits[0], commits[1])
    assert marker.exists()


def test_what_cannot_be_merged_is_an_error_and_no_clash(tmp_path):
    repo = make_repo(tmp_path / "app")
    head = git(repo, "rev-parse", "HEAD")
    unrelated = git(repo, "commit-tree", "HEAD^{tree}", "-m", "unrelated")
    for other in [unrelated, "0" * 40]:
        with pytest.raises(GitError, match="merge-tree failed"):
            merge_trees(repo / ".git", repo, head, other)


@pytest.mark.parametrize(
    "command, is_counted",
    [
        ("git log --stat", False),
        ("/usr/bin/git --no-pager -C x -c core.pager=less show HEAD", False),
        ("git --git-dir=x -P blame a.txt", False),
        ("git cat-file --batch", False),
        ("git commit -m log", True),
        # These can refresh the index.
        ("git diff", True),
        ("git status", True),
        # What takes the next word is not always known, and an alias can be anything.
        ("git --namespace log commit", True),
        ("git --new-option log commit", True),
        ("git lg", True),
        ("git", True),
    ],
)
def test_only_a_git_that_surely_just_reads_is_left_out(tmp_path, monkeypatch, command, is_counted):
    class Process:
        pid = 7

        def name(self):
            return "git"

        def cmdline(self):
            return command.split()

        def cwd(self):
            return str(tmp_path)

    monkeypatch.setattr("retep.gitio.psutil.process_iter", lambda: [Process()])
    assert (running_git(tmp_path / "data", tmp_path) is not None) == is_counted
    assert running_git(tmp_path / "data") is None


class Unreadable:
    """Stands in for a process of which some things cannot be read."""

    pid = 7

    def __init__(self, error, fails_at, command="git commit -a"):
        self.error = error
        self.fails_at = fails_at
        self.command = command

    def read(self, what, answer):
        if what == self.fails_at:
            raise self.error
        return answer

    def name(self):
        return self.read("name", "git")

    def cmdline(self):
        return self.read("cmdline", self.command.split())

    def cwd(self):
        return self.read("cwd", "/")


UNREADABLE = [psutil.AccessDenied(7), SystemError("an exception set"), PermissionError("denied")]
ENDED = [psutil.NoSuchProcess(7), psutil.ZombieProcess(7), ProcessLookupError("gone")]


@pytest.mark.parametrize("fails_at", ["cmdline", "cwd"])
@pytest.mark.parametrize("error", UNREADABLE, ids=repr)
def test_a_git_that_cannot_be_looked_at_counts(tmp_path, monkeypatch, error, fails_at):
    monkeypatch.setattr("retep.gitio.psutil.process_iter", lambda: [Unreadable(error, fails_at)])
    assert "(process 7)" in running_git(tmp_path / "data", tmp_path)
    # What its command says is enough to know that it only reads.
    reader = Unreadable(error, "cwd", "git log")
    monkeypatch.setattr("retep.gitio.psutil.process_iter", lambda: [reader])
    assert running_git(tmp_path / "data", tmp_path) is None


@pytest.mark.parametrize("error", ENDED, ids=repr)
def test_a_git_that_has_ended_does_not_count(tmp_path, monkeypatch, error):
    ended = [Unreadable(error, "name"), Unreadable(error, "cmdline"), Unreadable(error, "cwd")]
    monkeypatch.setattr("retep.gitio.psutil.process_iter", lambda: ended)
    assert running_git(tmp_path / "data", tmp_path) is None


def test_a_process_without_a_readable_name_is_passed_over(tmp_path, monkeypatch):
    processes = []
    for error in UNREADABLE:
        processes.append(Unreadable(error, "name"))
    monkeypatch.setattr("retep.gitio.psutil.process_iter", lambda: processes)
    assert running_git(tmp_path / "data", tmp_path) is None
    processes.append(Unreadable(UNREADABLE[1], "cmdline"))
    end_worktree_add(str(tmp_path / "copy"))


def test_git_that_takes_too_long_can_remove_its_lock(tmp_path, monkeypatch):
    lock = tmp_path / "index.lock"
    script = f"touch '{lock}'; trap \"rm '{lock}'; exit 1\" TERM; sleep 30 & wait"
    fake_git(tmp_path, monkeypatch, script)
    with pytest.raises(GitError, match="timed out"):
        run_git(tmp_path, ["log"], timeout=1)
    assert not lock.exists()


def test_git_that_ignores_the_request_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr("retep.gitio.END_SECONDS", 0.3)
    fake_git(tmp_path, monkeypatch, "trap '' TERM; sleep 30")
    started = time.monotonic()
    with pytest.raises(GitError, match="timed out"):
        run_git(tmp_path, ["log"], timeout=0.5)
    assert time.monotonic() - started < 10


def test_git_has_its_own_process_group(tmp_path, monkeypatch):
    fake_git(tmp_path, monkeypatch, "ps -o pgid= -p $$; echo $$")
    group, own = run_git(tmp_path, ["log"]).split()
    assert group == own
