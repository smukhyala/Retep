import os
import shutil
import subprocess
import time

import pytest

from conftest import git, make_context, make_project, make_repo
from retep.collectors import git as git_collector
from retep.collectors.git import GitCollector
from retep.config import Config
from retep.discovery import discover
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


def test_dirty_counts_edited_staged_deleted_and_conflicted_files(tmp_path):
    repo = make_repo(tmp_path / "repo")
    for name in ["edited", "staged", "deleted", "conflict"]:
        (repo / name).write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", "Files")
    git(repo, "checkout", "--quiet", "-b", "other")
    (repo / "conflict").write_text("theirs\n")
    git(repo, "commit", "--quiet", "-am", "Theirs")
    git(repo, "checkout", "--quiet", "main")
    (repo / "conflict").write_text("ours\n")
    git(repo, "commit", "--quiet", "-am", "Ours")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "merge", "other")
    assert collect(make_project(repo))[0].value["dirty"] == 1
    (repo / "edited").write_text("two\n")
    assert collect(make_project(repo))[0].value["dirty"] == 2
    (repo / "staged").write_text("two\n")
    git(repo, "add", "staged")
    (repo / "deleted").unlink()
    assert collect(make_project(repo))[0].value["dirty"] == 4


def add_filter(repo, name, marker):
    """Configure a clean filter that leaves a marker, and make git want to run it."""
    git(repo, "config", f"filter.{name}.clean", f"touch '{marker}'; cat")
    git(repo, "config", f"filter.{name}.required", "true")
    (repo / ".gitattributes").write_text(f"README.md filter={name}\n")
    text = (repo / "README.md").read_text()
    (repo / "README.md").write_text(text.replace("#", "="))  # same size, so git must compare


@pytest.mark.parametrize("name", ["x", "a=b", "a.b", "Upper"])
def test_filters_of_the_repository_are_never_run(tmp_path, name):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path / "repo")
    add_filter(repo, name, marker)
    assert collect(make_project(repo))[0].value["dirty"] == 2
    assert not marker.exists()
    git(repo, "status")
    assert marker.exists()  # The filter does run without Retep's protection.


def test_filters_of_a_submodule_are_never_run(tmp_path):
    marker = tmp_path / "ran"
    source = make_repo(tmp_path / "source")
    repo = make_repo(tmp_path / "repo")
    allow = "protocol.file.allow=always"
    git(repo, "-c", allow, "submodule", "--quiet", "add", str(source), "sub")
    git(repo, "commit", "--quiet", "-m", "Add sub")
    add_filter(repo / "sub", "x", marker)
    collect(make_project(repo))
    assert not marker.exists()
    git(repo, "status")
    assert marker.exists()


def test_partial_clone_is_not_completed(tmp_path):
    source = make_repo(tmp_path / "source")
    lines = []
    for number in range(100):
        lines.append(f"line {number}\n")
    (source / "long.txt").write_text("".join(lines))
    git(source, "add", ".")
    git(source, "commit", "--quiet", "-m", "Long")
    git(source, "config", "uploadpack.allowFilter", "true")
    git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", "--filter=blob:none", source.as_uri(), str(clone))
    git(clone, "mv", "long.txt", "moved.txt")
    with (clone / "moved.txt").open("a") as handle:
        handle.write("more\n")
    git(clone, "add", "moved.txt")
    before = sorted((clone / ".git" / "objects").rglob("*"))
    assert collect(make_project(clone))[0].value["dirty"] == 2
    assert sorted((clone / ".git" / "objects").rglob("*")) == before


def test_slow_worktrees_share_one_time_budget(tmp_path, monkeypatch):
    project = project_with_worktrees(tmp_path, [1, 2, 3, 4])
    monkeypatch.setattr(git_collector, "WORKTREES_SECONDS", 0.5)
    real = git_collector.run_git

    def slow(path, args, timeout=10):
        if path != project.path:
            time.sleep(min(timeout, 0.3))
            if timeout < 0.3:
                raise GitError("git status timed out")
        return real(path, args)

    monkeypatch.setattr(git_collector, "run_git", slow)
    changes = []
    for fact in of_kind(collect(project), "git.worktree"):
        changes.append(fact.value["dirty"])
    assert changes == [1, None, None, None]


def test_bare_repository_beside_its_worktree_has_git_facts(tmp_path):
    base = tmp_path.resolve()
    seed = make_repo(base / "seed")
    holder = base / "root" / "p"
    git(base, "clone", "--quiet", "--bare", str(seed), str(holder / ".git"))
    git(holder / ".git", "worktree", "add", "--quiet", "-b", "side", str(holder / "wt"))
    found = discover(Config(roots=[base / "root"], exclude=[]), [])[0]
    facts = collect(make_project(found.path, checkouts=found.checkouts))
    assert of_kind(facts, "git.head")[0].value["branch"] == "side"
    assert len(of_kind(facts, "git.commit")) == 1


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


def test_worktree_inside_a_project_renamed_by_letter_case_is_not_a_change(tmp_path):
    root = tmp_path.resolve()
    repo = make_repo(root / "App")
    git(repo, "worktree", "add", "--quiet", "-b", "one", str(repo / ".worktrees" / "one"))
    renamed = repo.rename(root / "app")
    if not repo.exists():
        pytest.skip("this disk tells letter case apart")
    found = discover(Config(roots=[root], exclude=[]), [])[0]
    assert found.path == renamed

    facts = collect(make_project(found.path, checkouts=found.checkouts))

    assert of_kind(facts, "git.head")[0].value["dirty"] == 0


def commit_at(folder, subject, at):
    """Make an empty commit with the given time."""
    git(folder, "commit", "--quiet", "--allow-empty", "-m", subject)
    environment = dict(os.environ)
    environment["GIT_COMMITTER_DATE"] = f"{int(at)} +0000"
    command = ["git", "-C", str(folder), "commit", "--quiet", "--amend", "--allow-empty", "--no-edit"]
    subprocess.run(command, check=True, env=environment)


def test_latest_commit_is_found_on_any_branch(tmp_path):
    project = project_with_worktrees(tmp_path, [0, 0])
    later = time.time() + 100
    commit_at(tmp_path / "tree0", "Newest", later + 50)
    commit_at(tmp_path / "tree1", "Newer", later)
    facts = collect(project)
    latest = of_kind(facts, "git.latest")
    assert len(latest) == 1
    assert latest[0].value == {"subject": "Newest", "at": float(int(later + 50)), "branch": "feature0"}
    assert of_kind(facts, "git.commit")[0].value["subject"] == "Initial commit"


def test_latest_commit_can_be_on_a_branch_without_a_worktree(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(repo, "checkout", "--quiet", "-b", "side")
    commit_at(repo, "Aside", time.time() + 100)
    git(repo, "checkout", "--quiet", "main")
    value = of_kind(collect(make_project(repo)), "git.latest")[0].value
    assert (value["subject"], value["branch"]) == ("Aside", "side")


def test_latest_commit_can_be_in_a_detached_worktree(tmp_path):
    project = project_with_worktrees(tmp_path, [0])
    git(tmp_path / "tree0", "checkout", "--quiet", "--detach")
    commit_at(tmp_path / "tree0", "Loose", time.time() + 100)
    value = of_kind(collect(project), "git.latest")[0].value
    assert (value["subject"], value["branch"]) == ("Loose", None)


def test_latest_commit_is_found_while_the_main_folder_has_none(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(repo, "checkout", "--quiet", "--orphan", "empty")
    facts = collect(make_project(repo))
    assert of_kind(facts, "git.commit") == []
    assert of_kind(facts, "git.latest")[0].value["branch"] == "main"


def test_a_damaged_branch_costs_only_the_latest_commit(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / ".git" / "refs" / "heads" / "broken").write_text("1" * 40 + "\n")
    facts = collect(make_project(repo))
    assert len(of_kind(facts, "git.commit")) == 1


def test_no_latest_commit_in_a_new_repository(tmp_path):
    repo = make_repo(tmp_path / "repo", commit=False)
    assert of_kind(collect(make_project(repo)), "git.latest") == []
