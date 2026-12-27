import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import git, make_repo

from retep import paths
from retep.config import Config
from retep.discovery import discover
from retep.models import Checkout, Fact, FoundProject
from retep.store import Store


def found(path: str, kind: str = "git", remote: str | None = None) -> FoundProject:
    local_key = path
    if kind == "git":
        local_key = path + "/.git"
    checkout = Checkout(path=Path(path), is_main=True, last_active=5.0)
    return FoundProject(local_key, kind, Path(path), remote, [checkout])


def make_fact(
    project_id: str | None, number: int = 0, kind: str = "git.head", collector: str = "git"
) -> Fact:
    fact_id = kind + ":" + str(project_id) + ":" + str(number)
    return Fact(fact_id, project_id, collector, kind, {"branch": "main"}, "git status", 10.0)


def names(store: Store) -> set[str]:
    result = set()
    for project in store.projects():
        result.add(project.name)
    return result


def test_project_keeps_id_across_syncs(store):
    first = store.sync_projects([found("/p/app")])[0]
    again = store.sync_projects([found("/p/app")])[0]
    assert first.id == again.id
    assert len(first.id) == 12
    int(first.id, 16)


def test_sync_updates_details_and_checkouts(store):
    store.sync_projects([found("/p/app")])
    changed = found("/p/app", remote="git@example.com:me/app.git")
    changed.checkouts.append(Checkout(Path("/w/app-1"), False, 9.0))
    project = store.sync_projects([changed])[0]
    assert project.remote_hint == "git@example.com:me/app.git"
    assert project.checkouts == changed.checkouts


def test_vanished_project_is_marked_missing_not_deleted(store):
    store.sync_projects([found("/p/app")])
    assert store.sync_projects([]) == []
    assert store.projects()[0].missing is True


def test_returned_project_is_no_longer_missing(store):
    first = store.sync_projects([found("/p/app")])[0]
    store.sync_projects([])
    store.sync_projects([found("/p/app")])
    assert store.projects()[0].missing is False
    assert store.projects()[0].id == first.id


def test_folder_that_becomes_a_repository_keeps_its_id(store):
    first = store.sync_projects([found("/p/app", kind="folder")])[0]
    after = store.sync_projects([found("/p/app")])
    assert len(store.projects()) == 1
    assert after[0].id == first.id
    assert after[0].kind == "git"


def project_at_new_place(store: Store):
    for project in store.projects():
        if project.path == Path("/q/app"):
            return project
    raise AssertionError("/q/app was not found")


def test_relink_keeps_id_and_removes_the_new_duplicate(store):
    original = store.sync_projects([found("/p/app")])[0]
    others = [found("/a/first"), found("/z/last")]
    ids = {}
    for project in store.sync_projects([others[0], found("/q/app"), others[1]]):
        ids[project.name] = project.id
    duplicate = project_at_new_place(store)
    store.replace_facts("git", duplicate.id, [make_fact(duplicate.id)], None)
    assert names(store) == {"p/app", "app", "first", "last"}
    with pytest.raises(ValueError, match="No project has been found at /q/other"):
        store.relink("p/app", Path("/q/other"))

    relinked = store.relink("p/app", Path("/q/app"))

    after = {}
    for project in store.projects():
        after[project.name] = (project.id, project.path)
    assert after == {
        "app": (original.id, Path("/q/app")),
        "first": (ids["first"], Path("/a/first")),
        "last": (ids["last"], Path("/z/last")),
    }
    assert relinked.id == original.id
    assert relinked.path == Path("/q/app")
    assert relinked.missing is False
    assert relinked.name == "app"
    assert store.facts() == []
    assert store.sync_projects([found("/q/app")])[0].id == original.id


def test_relink_refuses_unknown_names_and_places(store):
    store.sync_projects([found("/p/app")])
    store.sync_projects([])
    with pytest.raises(ValueError):
        store.relink("nope", Path("/q/app"))
    with pytest.raises(ValueError):
        store.relink("app", Path("/q/app"))


def test_relink_refuses_to_merge_two_present_projects(store):
    store.sync_projects([found("/p/app"), found("/q/app")])
    with pytest.raises(ValueError):
        store.relink("p/app", Path("/q/app"))
    assert len(store.projects()) == 2


def test_same_folder_names_get_distinct_names(store):
    store.sync_projects([found("/x/one/app"), found("/x/two/app"), found("/x/solo")])
    assert names(store) == {"one/app", "two/app", "solo"}


def test_same_parent_names_use_more_of_the_path(store):
    store.sync_projects([found("/x/src/app"), found("/y/src/app")])
    assert names(store) == {"x/src/app", "y/src/app"}


def test_two_clones_of_one_remote_stay_separate(store):
    remote = "git@example.com:me/app.git"
    synced = store.sync_projects([found("/a/app", remote=remote), found("/b/app", remote=remote)])
    assert synced[0].id != synced[1].id


def test_failed_collection_keeps_old_facts_and_records_error(store):
    pid = store.sync_projects([found("/p/app")])[0].id
    fact = make_fact(pid)
    store.replace_facts("git", pid, [fact], None)
    store.replace_facts("git", pid, [], "timed out")
    assert store.facts() == [fact]
    assert len(store.errors()) == 1
    assert store.errors()[0].message == "timed out"
    assert store.errors()[0].project_id == pid


def test_later_success_replaces_facts_and_clears_error(store):
    pid = store.sync_projects([found("/p/app")])[0].id
    store.replace_facts("git", pid, [make_fact(pid, 0), make_fact(pid, 1)], None)
    store.replace_facts("git", pid, [], "timed out")
    store.replace_facts("git", pid, [make_fact(pid, 0)], None)
    assert store.facts() == [make_fact(pid, 0)]
    assert store.errors() == []


def test_replacing_one_project_leaves_the_others(store):
    synced = store.sync_projects([found("/p/a"), found("/p/b")])
    for project in synced:
        store.replace_facts("git", project.id, [make_fact(project.id)], None)
    store.replace_facts("git", synced[0].id, [], None)
    assert store.facts() == [make_fact(synced[1].id)]


def test_machine_facts_about_a_project_are_replaced_as_one_set(store):
    pid = store.sync_projects([found("/p/app")])[0].id
    session = make_fact(pid, kind="session.recent", collector="sessions")
    loose = make_fact(None, kind="session.recent", collector="sessions")
    store.replace_facts("sessions", None, [session, loose], None)
    assert store.facts() == [session, loose]
    store.replace_facts("sessions", None, [loose], None)
    assert store.facts() == [loose]


def test_errors_of_missing_projects_are_dropped(store):
    pid = store.sync_projects([found("/p/app")])[0].id
    store.replace_facts("git", pid, [], "timed out")
    store.sync_projects([])
    assert store.errors() == []


def test_refreshed_at(store):
    assert store.refreshed_at() is None
    store.set_refreshed(12.5)
    store.set_refreshed(13.5)
    assert store.refreshed_at() == 13.5


def test_data_survives_reopening(retep_home):
    first = Store(paths.db_path())
    pid = first.sync_projects([found("/p/app")])[0].id
    first.close()
    second = Store(paths.db_path())
    assert second.projects()[0].id == pid
    second.close()


def test_store_works_from_many_threads(store):
    synced = []
    for number in range(8):
        synced.append(found("/p/app" + str(number)))
    projects = store.sync_projects(synced)
    failures = []

    def work(project_id):
        try:
            for _ in range(20):
                store.replace_facts("git", project_id, [make_fact(project_id)], None)
                store.facts()
        except Exception as error:
            failures.append(error)

    threads = []
    for project in projects:
        thread = threading.Thread(target=work, args=(project.id,))
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    assert failures == []
    assert len(store.facts()) == 8


def test_project_whose_folder_remains_is_hidden_not_missing(store, tmp_path):
    first = store.sync_projects([found(str(tmp_path), kind="folder")])[0]
    assert store.sync_projects([]) == []
    hidden = store.projects()[0]
    assert hidden.hidden is True and hidden.missing is False
    assert store.sync_projects([found(str(tmp_path), kind="folder")])[0].id == first.id
    assert store.projects()[0].hidden is False


def test_projects_under_an_unreadable_root_keep_their_state(store):
    store.sync_projects([found("/p/gone"), found("/q/app")])
    store.sync_projects([found("/p/app")])
    assert store.sync_projects([], [Path("/p")]) == []
    states = {}
    for project in store.projects():
        states[str(project.path)] = project.missing
    assert states == {"/p/gone": True, "/p/app": False, "/q/app": True}


def test_nothing_is_stored_for_a_removed_project(store):
    pid = store.sync_projects([found("/p/app")])[0].id
    store.replace_facts("git", "removed", [make_fact("removed")], None)
    store.replace_facts("git", "removed", [], "timed out")
    kept = make_fact(pid, kind="process.running")
    lost = make_fact("removed", kind="process.running")
    store.replace_facts("processes", None, [lost, kept], None)
    facts = store.facts()
    assert len(facts) == 1 and facts[0].id == kept.id
    assert store.errors() == []


def test_unknown_schema_version_is_refused(retep_home):
    Store(paths.db_path()).close()
    connection = sqlite3.connect(paths.db_path())
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    with pytest.raises(RuntimeError, match="unknown schema version 99"):
        Store(paths.db_path())


@pytest.mark.parametrize("kind", ["git", "folder"])
def test_folder_renamed_only_by_letter_case_keeps_its_id(store, tmp_path, kind):
    old = tmp_path / "group" / "app"
    old.mkdir(parents=True)
    if not (tmp_path / "group" / "APP").exists():
        pytest.skip("this disk tells letter case apart")
    other = tmp_path / "group" / "other"
    other.mkdir()
    if kind == "git":
        (old / ".git").mkdir()
    ids = {}
    for project in store.sync_projects([found(str(old), kind), found(str(other), kind)]):
        ids[project.name] = project.id
    new = old.rename(tmp_path / "group" / "App")

    store.sync_projects([found(str(new), kind), found(str(other), kind)])

    after = {}
    for project in store.projects():
        after[project.name] = (project.id, project.path, project.hidden, project.missing)
    assert after == {
        "App": (ids["app"], new, False, False),
        "other": (ids["other"], other, False, False),
    }


@pytest.fixture
def folding(tmp_path):
    """An empty approved root on a disk that ignores letter case."""
    root = tmp_path.resolve() / "projects"
    root.mkdir()
    if not (tmp_path / "PROJECTS").exists():
        pytest.skip("this disk tells letter case apart")
    return root


def scan_and_sync(store: Store, root: Path) -> list:
    return store.sync_projects(discover(Config(roots=[root], exclude=[]), []))


@pytest.mark.parametrize("place", [".worktrees/tree", "../tree"])
@pytest.mark.parametrize("folder", ["App", "Group/App"])
def test_case_rename_of_a_repository_with_a_worktree_keeps_one_project(
    store, folding, place, folder
):
    repo = make_repo(folding / folder)
    git(repo, "worktree", "add", "--quiet", "-b", "side", str(repo / place))
    before = scan_and_sync(store, folding)[0]
    top = folder.split("/")[0]
    (folding / top).rename(folding / top.lower())
    renamed = folding / folder.replace(top, top.lower())
    tree = (renamed / place).resolve()

    for repaired in [False, True]:
        if repaired:
            git(renamed, "worktree", "repair", str(tree))
        scan_and_sync(store, folding)
        after = store.projects()
        assert len(after) == 1
        assert after[0].id == before.id
        assert (after[0].path, after[0].name) == (renamed, renamed.name)
        assert after[0].hidden is False and after[0].missing is False
        checkouts = []
        for checkout in after[0].checkouts:
            checkouts.append((checkout.path, checkout.is_main))
        assert checkouts == [(renamed, True), (tree, False)]


@pytest.mark.parametrize("final", ["App", "app"])
def test_duplicate_left_by_a_case_rename_is_merged_into_the_older(store, folding, final):
    repo = make_repo(folding / "App")
    git(repo, "worktree", "add", "--quiet", "-b", "side", str(folding / "tree"))
    make_repo(folding / "other")
    config = Config(roots=[folding], exclude=[])
    first = discover(config, [])
    older = store.sync_projects(first)[0]
    # What earlier versions stored: the same repository once more, spelled the new way.
    renamed = folding / "app"
    second = replace(first[0], local_key=str(renamed / ".git"), path=renamed)
    younger = None
    for project in store.sync_projects([*first, second]):
        if project.path == renamed:
            younger = project
    store.replace_facts("git", younger.id, [make_fact(younger.id)], None)
    repo.rename(folding / final)

    scan_and_sync(store, folding)

    after = {}
    for project in store.projects():
        after[project.name] = project
    assert sorted(after) == [final, "other"]
    assert after[final].id == older.id
    assert after[final].hidden is False and after[final].missing is False
    assert store.facts() == []


def test_link_at_a_deleted_projects_place_does_not_pass_on_its_id(store, tmp_path):
    root = tmp_path.resolve() / "projects"
    old = make_repo(root / "old")
    before = scan_and_sync(store, root)[0]
    old.rename(tmp_path / "away")
    new = make_repo(root / "new")
    old.symlink_to(new)

    after = scan_and_sync(store, root)

    assert len(after) == 1 and after[0].path == new
    assert after[0].id != before.id


def states(store: Store) -> dict:
    """Return each project's name and whether it is missing, by ID."""
    result = {}
    for project in store.projects():
        assert project.hidden is False
        result[project.id] = (project.name, project.missing)
    return result


# The bare repository's path is its first worktree: "alpha" would become it, "zeta" not.
@pytest.mark.parametrize("name", ["alpha", "zeta"])
@pytest.mark.parametrize("bare_is_older", [False, True])
def test_worktree_at_a_moved_projects_place_does_not_replace_it(
    store, tmp_path, name, bare_is_older
):
    root = tmp_path.resolve() / "projects"
    root.mkdir()
    seed = make_repo(tmp_path / "seed")
    bare = root / "bare.git"
    if not bare_is_older:
        make_repo(root / name)
        scan_and_sync(store, root)
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    git(bare, "worktree", "add", "--quiet", "-b", "beta", str(root / "beta"))
    scan_and_sync(store, root)
    if bare_is_older:
        make_repo(root / name)
        scan_and_sync(store, root)
    ids = {}
    for project in store.projects():
        ids[project.name] = project.id
    assert sorted(ids) == sorted([name, "beta"])
    (root / name).rename(tmp_path / "away")
    scan_and_sync(store, root)
    assert states(store) == {ids[name]: (name, True), ids["beta"]: ("beta", False)}

    git(bare, "worktree", "add", "--quiet", "-b", name, str(root / name))
    scan_and_sync(store, root)

    after = {}
    for project in store.projects():
        after[project.id] = project
    assert sorted(after) == sorted(ids.values())
    assert after[ids[name]].missing is True
    assert after[ids["beta"]].missing is False
    assert len(after[ids["beta"]].checkouts) == 2

    back = (tmp_path / "away").rename(root / "back")
    scan_and_sync(store, root)
    relinked = store.relink(after[ids[name]].name, back)
    assert relinked.id == ids[name] and relinked.path == back
    first = min(name, "beta")
    assert states(store) == {ids[name]: ("back", False), ids["beta"]: (first, False)}


def test_bare_repository_added_by_name_beside_its_worktree_can_be_stored(store, tmp_path):
    root = tmp_path.resolve() / "projects"
    seed = make_repo(tmp_path / "seed")
    root.mkdir()
    bare = root / "bare.git"
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    git(bare, "worktree", "add", "--quiet", "-b", "beta", str(root / "beta"))

    # Discovery gives the named folder and the repository in it the same key.
    found_twice = discover(Config(roots=[root], exclude=[], extra=[bare]), [])
    first = store.sync_projects(found_twice)
    again = store.sync_projects(found_twice)

    assert len(first) == 1 and again[0].id == first[0].id


def test_path_does_not_give_away_an_id_that_a_key_still_matches(store, folding):
    """A renamed repository keeps its ID when a new project now has its old main path."""
    holder = folding / "Data"
    holder.mkdir()
    place = folding / "place"
    git(folding, "init", "--quiet", "--separate-git-dir", str(holder / "one.git"), str(place))
    before = scan_and_sync(store, folding)[0]
    assert before.path == place
    holder.rename(folding / "data")
    moved = place.rename(folding / "z-moved")
    (moved / ".git").write_text(f"gitdir: {folding / 'data' / 'one.git'}\n")
    make_repo(place)

    scan_and_sync(store, folding)

    after = {}
    for project in store.projects():
        after[project.path] = project.id
    assert sorted(after) == [place, moved]
    assert after[moved] == before.id


REMOTE = "git@example.com:me/app.git"


def moved_key(project: FoundProject, key: str) -> FoundProject:
    return replace(project, local_key=key)


@pytest.mark.parametrize(
    "old_remote, new_remote, is_kept",
    [
        (REMOTE, REMOTE, True),
        (REMOTE, "git@example.com:me/other.git", False),
        (REMOTE, None, False),
        (None, REMOTE, False),
        (None, None, False),
    ],
)
def test_other_repository_at_a_path_gets_the_id_only_with_the_same_remote(
    store, old_remote, new_remote, is_kept
):
    old = moved_key(found("/p/app", remote=old_remote), "/g/one.git")
    new = moved_key(found("/p/app", remote=new_remote), "/g/two.git")
    before = store.sync_projects([old])[0]
    after = store.sync_projects([new])[0]
    assert (after.id == before.id) is is_kept
    assert len(store.projects()) == 2 - is_kept


def test_folder_that_loses_its_repository_becomes_a_new_project(store):
    before = store.sync_projects([found("/p/app", remote=REMOTE)])[0]
    after = store.sync_projects([found("/p/app", kind="folder")])[0]
    assert after.id != before.id
    result = {}
    for project in store.projects():
        result[project.id] = project.missing
    assert result == {before.id: True, after.id: False}


def test_path_match_prefers_the_present_project(store):
    gone = moved_key(found("/p/app", remote=REMOTE), "/g/one.git")
    older = store.sync_projects([gone])[0]
    elsewhere = moved_key(found("/p/other", remote=REMOTE), "/g/two.git")
    younger = store.sync_projects([elsewhere])[0]
    present = moved_key(found("/p/app", remote=REMOTE), "/g/two.git")
    assert store.sync_projects([present])[0].id == younger.id

    after = store.sync_projects([moved_key(present, "/g/three.git")])

    assert after[0].id == younger.id
    result = {}
    for project in store.projects():
        result[project.id] = project.missing
    assert result == {older.id: True, younger.id: False}


@pytest.mark.parametrize("kind", ["folder", "git"])
@pytest.mark.parametrize("is_recased", [False, True])
def test_project_whose_place_is_taken_stays_missing_and_can_be_relinked(
    store, folding, kind, is_recased
):
    app = make_repo(folding / "app")
    old = folding / "Zeta"
    if kind == "git":
        make_repo(old)
    else:
        old.mkdir()
        (old / "README.md").write_text("x")
    scan_and_sync(store, folding)
    ids = {}
    for project in store.projects():
        ids[project.name] = project.id
    old.rename(folding.parent / "away")
    place = folding / "Zeta"
    if is_recased:
        place = folding / "zeta"
    git(app, "worktree", "add", "--quiet", "-b", "side", str(place))

    for _ in range(2):
        scan_and_sync(store, folding)
        assert states(store) == {ids["Zeta"]: ("Zeta", True), ids["app"]: ("app", False)}

    back = (folding.parent / "away").rename(folding / "back")
    scan_and_sync(store, folding)
    assert store.relink("Zeta", back).id == ids["Zeta"]


def test_renamed_bare_repository_keeps_its_id_beside_a_missing_project(store, tmp_path):
    root = tmp_path.resolve() / "projects"
    seed = make_repo(tmp_path / "seed")
    make_repo(root / "alpha")
    bare = root / "bare.git"
    git(seed, "clone", "--quiet", "--bare", str(seed), str(bare))
    git(bare, "worktree", "add", "--quiet", "-b", "beta", str(root / "beta"))
    ids = {}
    for project in scan_and_sync(store, root):
        ids[project.name] = project.id
    (root / "alpha").rename(tmp_path / "away")
    git(bare, "worktree", "add", "--quiet", "-b", "alpha", str(root / "alpha"))
    scan_and_sync(store, root)
    renamed = bare.rename(root / "repo.git")
    git(renamed, "worktree", "repair", str(root / "alpha"), str(root / "beta"))

    scan_and_sync(store, root)

    result = {}
    for project in store.projects():
        result[project.id] = project.missing
    assert result == {ids["alpha"]: True, ids["beta"]: False}


def test_a_project_that_is_not_there_does_not_lengthen_a_name(store, tmp_path):
    def item(place):
        folder = tmp_path / place
        folder.mkdir(parents=True, exist_ok=True)
        return FoundProject(str(folder), "folder", folder, None, [Checkout(folder, True, 1.0)])

    def names():
        result = {}
        for project in store.projects():
            result[str(project.path.relative_to(tmp_path))] = project.name
        return result

    store.sync_projects([item("work/engine"), item("old/engine")])
    assert names() == {"work/engine": "work/engine", "old/engine": "old/engine"}
    # Skipped, so hidden.
    store.sync_projects([item("work/engine")])
    assert names() == {"work/engine": "engine", "old/engine": "old/engine"}
    # Deleted, so missing.
    (tmp_path / "old" / "engine").rmdir()
    store.sync_projects([item("work/engine")])
    assert names() == {"work/engine": "engine", "old/engine": "old/engine"}
    store.sync_projects([item("work/engine"), item("old/engine")])
    assert names() == {"work/engine": "work/engine", "old/engine": "old/engine"}
