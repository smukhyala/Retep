import time

import pytest
from conftest import git, make_repo

from retep.gitio import GitError, ignored, run_git, run_git_write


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
