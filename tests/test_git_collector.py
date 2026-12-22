import shutil
import time

import pytest

from conftest import git, make_context, make_project, make_repo
from retep.collectors import git as git_collector
from retep.collectors.git import GitCollector
from retep.gitio import GitError
from retep.models import Checkout

DAY = 86400


def collect(project):
    return GitCollector().collect(project, make_context([project]))


def of_kind(facts, kind):
    result = []
    for fact in facts:
        if fact.kind == kind:
            result.append(fact)
    return result


def project_with_worktrees(tmp_path, ages):
    """A repository with one linked worktree per age in days, each with one uncommitted file."""
    repo = make_repo(tmp_path / "repo")
    now = time.time()
    checkouts = [Checkout(path=repo, is_main=True, last_active=now)]
    number = 0
    for age in ages:
        folder = tmp_path / f"tree{number}"
        git(repo, "worktree", "add", "--quiet", "-b", f"feature{number}", str(folder))
        (folder / "new.txt").write_text("x")
        checkouts.append(Checkout(path=folder, is_main=False, last_active=now - age * DAY))
        number += 1
    return make_project(repo, checkouts=checkouts)


def test_git_facts_match_repository(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "new.txt").write_text("x")
    facts = collect(make_project(repo))
    head = of_kind(facts, "git.head")[0]
    assert head.id == "git.head:project-1:0"
    assert head.project_id == "project-1"
    assert head.collector == "git"
    assert head.value == {
        "branch": "main",
        "commit": git(repo, "rev-parse", "HEAD"),
        "dirty": 1,
        "unpushed": None,
        "worktrees": 0,
        "active_worktrees": 0,
    }
    commits = of_kind(facts, "git.commit")
    assert commits[0].value["subject"] == "Initial commit"
    assert commits[0].value["at"] == float(git(repo, "log", "-1", "--format=%ct"))


def test_dirty_counts_files_including_renames_and_untracked_folders(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(repo, "mv", "README.md", "renamed file.md")
    (repo / "folder").mkdir()
    (repo / "folder" / "a").write_text("a")
    (repo / "folder" / "b").write_text("b")
    assert collect(make_project(repo))[0].value["dirty"] == 3


def test_unpushed_counts_commits_ahead_of_upstream(tmp_path):
    origin = make_repo(tmp_path / "origin")
    git(tmp_path, "clone", "--quiet", str(origin), str(tmp_path / "clone"))
    clone = tmp_path / "clone"
    assert collect(make_project(clone))[0].value["unpushed"] == 0
    git(clone, "config", "user.name", "Test")
    git(clone, "config", "user.email", "test@example.com")
    git(clone, "commit", "--quiet", "--allow-empty", "-m", "More")
    assert collect(make_project(clone))[0].value["unpushed"] == 1


def test_only_latest_five_commits_newest_first(tmp_path):
    repo = make_repo(tmp_path / "repo")
    for number in range(6):
        git(repo, "commit", "--quiet", "--allow-empty", "-m", f"Commit {number}")
    commits = of_kind(collect(make_project(repo)), "git.commit")
    assert len(commits) == 5
    assert commits[0].value["subject"] == "Commit 5"
    assert commits[4].id == "git.commit:project-1:4"


def test_detached_head(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(repo, "checkout", "--quiet", "--detach")
    assert collect(make_project(repo))[0].value["branch"] == "(detached)"


def test_git_ignores_folder_projects(tmp_path):
    outer = make_repo(tmp_path / "outer")
    folder = outer / "notes"
    folder.mkdir()
    assert collect(make_project(folder, kind="folder")) == []


def test_broken_repository_does_not_report_the_outer_one(tmp_path):
    outer = make_repo(tmp_path / "outer")
    inner = outer / "inner"
    (inner / ".git").mkdir(parents=True)
    with pytest.raises(GitError):
        collect(make_project(inner))


def test_only_active_worktrees_are_checked_for_changes(tmp_path, monkeypatch):
    project = project_with_worktrees(tmp_path, [1, 30])
    seen = []
    real = git_collector.run_git

    def spy(path, args, timeout=10):
        seen.append(path)
        return real(path, args, timeout)

    monkeypatch.setattr(git_collector, "run_git", spy)
    facts = collect(project)
    assert project.checkouts[2].path not in seen
    head = of_kind(facts, "git.head")[0]
    assert head.value["worktrees"] == 2 and head.value["active_worktrees"] == 1
    trees = of_kind(facts, "git.worktree")
    assert len(trees) == 1
    assert trees[0].value == {
        "path": str(project.checkouts[1].path),
        "branch": "feature0",
        "dirty": 1,
    }


def test_only_ten_newest_worktrees_are_listed(tmp_path):
    ages = []
    for number in range(11):
        ages.append((11 - number) * 0.1)
    facts = collect(project_with_worktrees(tmp_path, ages))
    assert of_kind(facts, "git.head")[0].value["active_worktrees"] == 11
    trees = of_kind(facts, "git.worktree")
    assert len(trees) == 10
    assert trees[0].value["branch"] == "feature10"
    assert trees[9].value["branch"] == "feature1"


def test_removed_worktree_is_left_out(tmp_path):
    project = project_with_worktrees(tmp_path, [1])
    shutil.rmtree(project.checkouts[1].path)
    facts = collect(project)
    assert of_kind(facts, "git.worktree") == []
    assert of_kind(facts, "git.head")[0].value["active_worktrees"] == 0


def test_empty_repository_has_no_commits_and_no_error(tmp_path):
    repo = make_repo(tmp_path / "repo", commit=False)
    facts = collect(make_project(repo))
    assert of_kind(facts, "git.commit") == []
    assert facts[0].value["commit"] is None
    assert facts[0].value["branch"] == "main"


def test_commit_subjects_are_redacted(tmp_path):
    repo = make_repo(tmp_path / "repo")
    secret = "ghp_" + "a" * 36
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "Add " + secret)
    subject = of_kind(collect(make_project(repo)), "git.commit")[0].value["subject"]
    assert secret not in subject and "[redacted]" in subject


def test_worktrees_inside_the_project_are_not_uncommitted_files(tmp_path):
    repo = make_repo(tmp_path / "repo")
    hidden = repo / ".worktrees" / "a b"
    deeper = repo / ".claude" / "worktrees" / "x"
    git(repo, "worktree", "add", "--quiet", "-b", "one", str(hidden))
    git(repo, "worktree", "add", "--quiet", "-b", "two", str(deeper))
    # Only the first is a known checkout: git's own list must cover the other.
    checkouts = [
        Checkout(path=repo, is_main=True, last_active=time.time()),
        Checkout(path=hidden, is_main=False, last_active=time.time()),
    ]
    facts = collect(make_project(repo, checkouts=checkouts))
    assert of_kind(facts, "git.head")[0].value["dirty"] == 0
    assert of_kind(facts, "git.worktree")[0].value["dirty"] == 0


def test_worktree_nested_in_another_worktree_is_not_an_uncommitted_file(tmp_path):
    project = project_with_worktrees(tmp_path, [1])
    tree = project.checkouts[1].path
    git(project.path, "worktree", "add", "--quiet", "-b", "inner", str(tree / "inner"))
    assert of_kind(collect(project), "git.worktree")[0].value["dirty"] == 1


def test_unrelated_nested_repository_is_an_uncommitted_entry(tmp_path):
    repo = make_repo(tmp_path / "repo")
    make_repo(repo / "vendor")
    assert collect(make_project(repo))[0].value["dirty"] == 1
