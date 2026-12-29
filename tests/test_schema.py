import sqlite3
import threading

import pytest
from conftest import make_repo

from retep import paths, schema
from retep.config import Config
from retep.discovery import discover
from retep.goalstore import GoalStore
from retep.jobstore import JobStore
from retep.models import JobRequest
from retep.store import Store
from retep.todostore import TodoStore


def make_version_1() -> None:
    """Create the database that the first released version made."""
    connection = sqlite3.connect(paths.db_path())
    for statement in schema.MIGRATIONS[0]:
        connection.execute(statement)
    connection.execute(
        "INSERT INTO projects VALUES ('p1', '/p/app/.git', 'app', 'git', '/p/app', NULL, 0)"
    )
    connection.execute("INSERT INTO checkouts VALUES ('p1', '/p/app', 1, 5.0, NULL)")
    connection.execute("INSERT INTO meta VALUES ('refreshed_at', 12.5)")
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()


def tables() -> set[str]:
    connection = sqlite3.connect(paths.db_path())
    result = set()
    for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        result.add(row[0])
    connection.close()
    return result


def test_version_1_database_is_migrated_with_its_projects(retep_home):
    make_version_1()
    assert "jobs" not in tables()

    store = Store(paths.db_path())
    jobs = JobStore(paths.db_path())

    project = store.projects()[0]
    assert (project.id, project.name) == ("p1", "app")
    assert len(project.checkouts) == 1
    assert store.refreshed_at() == 12.5
    job, created = jobs.submit(JobRequest("app", "do it"), project, "fake", 1.0)
    assert created is True and jobs.jobs() == [job]
    store.close()
    jobs.close()


def test_version_two_database_is_upgraded_with_its_jobs(retep_home):
    make_version_1()
    connection = sqlite3.connect(paths.db_path())
    for statement in schema.MIGRATIONS[1]:
        connection.execute(statement)
    connection.execute(
        "INSERT INTO jobs (id, project_id, project_name, prompt, agent, profile, origin,"
        " machine, state, created_at, submission_id, submission_hash)"
        " VALUES ('7f3a01', 'p1', 'app', 'do it', 'fake', 'edit', 'cli',"
        " 'local', 'succeeded', 3.0, 's1', 'hash')"
    )
    connection.execute("INSERT INTO permissions VALUES ('p1', 'make')")
    connection.execute("PRAGMA user_version = 2")
    connection.commit()
    connection.close()
    assert "inbox" not in tables()

    jobs = JobStore(paths.db_path())

    job = jobs.job("7f3a01")
    assert (job.prompt, job.state, job.created_at) == ("do it", "succeeded", 3.0)
    assert jobs.permission("p1") == (True, "make")
    assert jobs.cancel_submission("s1", 9.0) == job
    assert jobs.cancel_submission("s2", 9.0) is None
    assert jobs.published("7f3a01.md") is None
    jobs.close()
    assert {"inbox", "published", "marks"} <= tables()


def test_only_this_user_can_read_the_database(retep_home):
    make_version_1()
    paths.db_path().chmod(0o644)
    connection = schema.connect(paths.db_path())
    modes = set()
    for file in retep_home.glob("retep.db*"):
        modes.add(file.stat().st_mode & 0o777)
    connection.close()
    assert modes == {0o600}


def test_failed_migration_changes_nothing(retep_home, monkeypatch):
    make_version_1()
    before = tables()
    broken = [schema.MIGRATIONS[0], [*schema.MIGRATIONS[1], "CREATE NONSENSE"]]
    monkeypatch.setattr(schema, "MIGRATIONS", broken)
    with pytest.raises(sqlite3.OperationalError):
        schema.connect(paths.db_path())
    assert tables() == before


def test_a_to_do_list_of_an_earlier_checkout_gets_the_new_columns(retep_home):
    connection = sqlite3.connect(paths.db_path())
    for statements in schema.MIGRATIONS[:6]:
        for statement in statements:
            connection.execute(statement)
    connection.execute(
        "INSERT INTO todos (title, category, due, state, source, about, is_new, can_research, created_at)"
        " VALUES ('HW 5', 'School', 9.0, 'open', 'canvas', '', 0, 0, 1.0)"
    )
    connection.execute("PRAGMA user_version = 6")
    connection.commit()
    connection.close()
    todos = TodoStore(paths.db_path())
    assert (todos.items()[0]["found_due"], todos.items()[0]["moved_by"]) == (9.0, None)
    assert todos.add("Call Sam", "Personal", 2.0) is not None
    todos.close()


def test_goals_of_an_earlier_checkout_are_kept(retep_home):
    connection = sqlite3.connect(paths.db_path())
    for statements in schema.MIGRATIONS[:14]:
        for statement in statements:
            connection.execute(statement)
    connection.execute(
        "INSERT INTO goals (title, kind, unit, state, added, created_at, finished_at, moved_from)"
        " VALUES ('Plant a tree', 'steps', '', 'done', '2027-01-01', 1.0, 9.0, 'active')"
    )
    connection.execute("PRAGMA user_version = 14")
    connection.commit()
    connection.close()
    kept = GoalStore(paths.db_path())
    assert kept.goals("done")[0]["finished_at"] == 9.0 and kept.undo(10.0) is None
    kept.close()


def test_new_and_migrated_databases_are_equal(retep_home, tmp_path):
    make_version_1()
    migrated = schema.connect(paths.db_path())
    new = schema.connect(tmp_path / "new.db")
    query = "SELECT name, sql FROM sqlite_master ORDER BY name"
    assert migrated.execute(query).fetchall() == new.execute(query).fetchall()
    migrated.close()
    new.close()


def test_newer_database_is_refused_with_one_line(retep_home):
    Store(paths.db_path()).close()
    connection = sqlite3.connect(paths.db_path())
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    for kind in [Store, JobStore]:
        with pytest.raises(RuntimeError, match="unknown schema version 99") as caught:
            kind(paths.db_path())
        assert "\n" not in str(caught.value)


@pytest.mark.parametrize("count", [2, 6])
def test_opening_from_many_threads_creates_one_schema(tmp_path, count):
    failures = []

    def work(path, barrier):
        barrier.wait()
        try:
            schema.connect(path).close()
        except Exception as error:
            failures.append(error)

    # Several new files, because the threads do not collide every time.
    for number in range(20):
        path = tmp_path / f"{number}.db"
        barrier = threading.Barrier(count)
        threads = []
        for _ in range(count):
            thread = threading.Thread(target=work, args=(path, barrier))
            thread.start()
            threads.append(thread)
        for thread in threads:
            thread.join()
        connection = schema.connect(path)
        assert connection.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        connection.close()
    assert failures == []


def test_waiting_for_a_locked_database_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "LOCK_WAIT", 0.2)
    path = tmp_path / "locked.db"
    holder = sqlite3.connect(path)
    holder.execute("CREATE TABLE other (value TEXT)")
    holder.execute("BEGIN EXCLUSIVE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        schema.connect(path)
    holder.close()


def test_real_project_can_be_stored_after_migration(retep_home, tmp_path):
    make_version_1()
    root = tmp_path.resolve() / "projects"
    make_repo(root / "new")
    store = Store(paths.db_path())
    synced = store.sync_projects(discover(Config(roots=[root], exclude=[]), []))
    assert len(synced) == 1 and len(store.projects()) == 2
    store.close()
