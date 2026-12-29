"""From version 8 to the next with everything kept, and back again. All that is stored here is made up."""

import errno
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

from retep import schema
from retep.goalstore import GoalStore
from retep.jobstore import JobStore
from retep.store import Store
from retep.todostore import TodoStore

OLD = 8


def make_old(path: Path) -> None:
    """Create a database as version 8 left it, with some of everything."""
    with closing(sqlite3.connect(path)) as connection:
        for statements in schema.MIGRATIONS[:OLD]:
            for statement in statements:
                connection.execute(statement)
        connection.execute(
            "INSERT INTO projects (id, local_key, name, kind, path, missing) VALUES ('p1', '/p/app/.git', 'app', 'git', '/p/app', 0)"
        )
        for number, state in enumerate(("succeeded", "failed", "queued"), 1):
            connection.execute(
                "INSERT INTO jobs (id, project_id, project_name, prompt, agent, profile, origin, machine, state,"
                " created_at, submission_id, submission_hash)"
                " VALUES (?, 'p1', 'app', 'do it', 'fake', 'edit', 'cli', 'local', ?, ?, ?, 'hash')",
                (f"aaaa0{number}", state, float(number), f"s{number}"),
            )
        connection.execute(
            "INSERT INTO attempts (job_id, number, agent, profile, prompt, session_id, state, started_at, finished_at)"
            " VALUES ('aaaa01', 1, 'fake', 'edit', 'do it', 'session-1', 'finished', 1.0, 2.0)"
        )
        rows = [
            ("Email Sam", "you", None, "open", None, None),
            ("HW 5 (MATH 1)", "canvas", "https://c.example/5", "open", 900.0, None),
            ("Sampling (DATA 1)", "canvas", "https://c.example/6", "open", None, None),
            ("Quiz (DATA 1)", "canvas", "https://c.example/7", "done", None, "canvas"),
        ]
        for title, source, key, state, due, by in rows:
            connection.execute(
                "INSERT INTO todos (title, category, state, due, source, source_key, about, is_new, can_research, created_at, finished_at, found_due, moved_by)"
                " VALUES (?, 'School', ?, ?, ?, ?, '', 0, 0, 5.0, ?, ?, ?)",
                (title, state, due, source, key, None if state == "open" else 6.0, due, by),
            )
        connection.execute("INSERT INTO meta VALUES ('refreshed_at', 12.5)")
        connection.execute("INSERT INTO marks VALUES ('p1', 1)")
        connection.execute(f"PRAGMA user_version = {OLD}")
        connection.commit()


def content(path: Path) -> dict:
    """Return the version, whether SQLite finds the file sound, and all rows by table."""
    with closing(sqlite3.connect(path)) as connection:
        found = {
            "version": connection.execute("PRAGMA user_version").fetchone()[0],
            "sound": connection.execute("PRAGMA integrity_check").fetchone()[0],
        }
        for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            found[table] = connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
    return found


def names(path: Path) -> list[str]:
    found = []
    for file in sorted(path.parent.iterdir()):
        if not file.name.endswith(("-wal", "-shm")):
            found.append(file.name)
    return found


def restore(path: Path, backup: Path) -> None:
    """Do what a person does to go back: put a copy in the database's place."""
    for ending in ("-wal", "-shm"):
        Path(str(path) + ending).unlink(missing_ok=True)
    shutil.copyfile(backup, path)


def is_folder(handle: int) -> bool:
    return stat.S_ISDIR(os.fstat(handle).st_mode)


@pytest.fixture
def path(tmp_path) -> Path:
    made = tmp_path / "retep.db"
    make_old(made)
    return made


def test_version_8_keeps_all_it_has(path):
    before = content(path)
    schema.connect(path).close()
    after = content(path)
    assert after["version"] == len(schema.MIGRATIONS) == OLD + 8 and after["sound"] == "ok"
    for table, rows in before.items():
        if table == "jobs":
            new = (None, None, 0, None, None, None, None, 1, None, "[]", None, 0, None, 0, None, None, "[]", 1, None, None)
            assert after[table] == [(*row, *new) for row in rows], "no model, no yes to setup, no team, and nobody wrote its error"
        elif table == "attempts":
            assert after[table] == [(*row, None, None, 0, None) for row in rows], "nobody counted their tokens"
        elif table != "version":
            assert after[table] == rows
    store, jobs, todos = Store(path), JobStore(path), TodoStore(path)
    assert store.refreshed_at() == 12.5 and jobs.job("aaaa01").model is None
    job = jobs.job("aaaa03")
    assert (job.is_team, job.parent_id, job.plan, job.plan_number, job.merged) == (False, None, None, 1, [])
    assert len(jobs.jobs()) == 3
    [attempt] = jobs.attempts("aaaa01")
    assert attempt.session_id == "session-1" and (attempt.new_tokens, attempt.cached_tokens) == (None, None)
    assert len(todos.items()) == 3 and todos.kept() == {}
    goals = GoalStore(path)
    assert goals.goals(None) == []
    for opened in (store, jobs, todos, goals):
        opened.close()


def test_the_copy_is_what_was_there_and_opens_with_the_older_retep(path, monkeypatch):
    before = content(path)
    schema.connect(path).close()
    copy = path.with_name("retep.db.version-8")
    assert content(copy) == before and before["sound"] == "ok"
    assert copy.stat().st_mode & 0o777 == 0o600
    assert schema.backups(path, OLD) == [copy] and names(path) == ["retep.db", copy.name]
    monkeypatch.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:OLD])
    with pytest.raises(RuntimeError, match="A newer Retep made it"):
        schema.connect(path)
    restore(path, copy)
    schema.connect(path).close()
    assert content(path) == before


def test_the_copy_has_what_was_written_last(path):
    """Recent changes are in a file beside the database."""
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("INSERT INTO meta VALUES ('last', 1.0)")
        writer.commit()
        schema.connect(path).close()
    assert ("last", 1.0) in content(schema.backups(path, OLD)[0])["meta"]


def test_no_upgrade_touches_an_earlier_copy(path):
    schema.connect(path).close()
    first = schema.backups(path, OLD)[0]
    kept = {first: first.read_bytes()}
    for number in (2, 3):
        restore(path, first)
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("INSERT INTO meta VALUES (?, 1.0)", (f"round {number}",))
            connection.commit()
        schema.connect(path).close()
        copies = schema.backups(path, OLD)
        assert len(copies) == number and copies[-1].name == f"retep.db.version-8.{number}"
        assert (f"round {number}", 1.0) in content(copies[-1])["meta"]
        for earlier, data in kept.items():
            assert earlier.read_bytes() == data
        kept[copies[-1]] = copies[-1].read_bytes()


def test_an_upgrade_from_the_same_content_needs_no_second_copy(path):
    schema.connect(path).close()
    first = schema.backups(path, OLD)[0]
    data = first.read_bytes()
    restore(path, first)
    schema.connect(path).close()
    schema.connect(path).close()
    assert schema.backups(path, OLD) == [first] and first.read_bytes() == data
    assert names(path) == ["retep.db", first.name]


def test_files_of_others_with_such_names_stay(path, tmp_path):
    theirs = {"retep.db.version-8": b"mine", "retep.db.version-8.new": b"half", "retep.db.version-8.abc.new": b"other"}
    for name, data in theirs.items():
        (tmp_path / name).write_bytes(data)
    link = tmp_path / "retep.db.version-8.2"
    link.symlink_to(tmp_path / "not there")
    schema.connect(path).close()
    for name, data in theirs.items():
        assert (tmp_path / name).read_bytes() == data
    assert link.is_symlink() and not (tmp_path / "not there").exists()
    assert content(tmp_path / "retep.db.version-8.3")["version"] == OLD


@pytest.mark.parametrize("alias", ["symlink", "hard link", "the database's own name"])
def test_another_name_of_the_database_is_no_copy_of_it(path, alias):
    before = content(path)
    taken = path.with_name("retep.db.version-8")
    if alias == "the database's own name":
        # The database is reached by a link, and is itself where the copy would be.
        path.rename(taken)
        path.symlink_to(taken)
    else:
        # As schema's own copy would be, so that comparing the bytes finds no difference.
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("PRAGMA journal_mode = DELETE")
        if alias == "symlink":
            taken.symlink_to(path)
        else:
            os.link(path, taken)
    schema.connect(path).close()
    copy = path.with_name("retep.db.version-8.2")
    assert content(copy) == before, "the older version is kept apart"
    assert not copy.is_symlink() and copy.stat().st_nlink == 1 and not os.path.samefile(copy, path)
    assert content(path)["version"] == OLD + 8
    assert os.path.samefile(taken, path), "the other name is left as it was"


def test_a_hard_link_to_an_equal_copy_is_not_relied_on(path, tmp_path):
    schema.connect(path).close()
    first = schema.backups(path, OLD)[0]
    os.link(first, tmp_path / "elsewhere")
    restore(path, first)
    schema.connect(path).close()
    assert len(schema.backups(path, OLD)) == 2


@pytest.mark.parametrize("what", ["other file", "symlink", "hard link", "changed", "gone"])
@pytest.mark.parametrize("moment", ["before it is opened", "after it was compared", "during the upgrade"])
def test_an_equal_copy_that_is_exchanged_is_not_relied_on(path, tmp_path, monkeypatch, what, moment):
    """An earlier copy fits, but something else comes under its name while it is looked at."""
    schema.connect(path).close()
    first = schema.backups(path, OLD)[0]
    restore(path, first)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
    before = content(path)
    away = tmp_path / "away"
    done = []

    def exchange():
        if done:
            return
        done.append(what)
        if what == "changed":
            with open(first, "r+b") as opened:
                opened.write(b"mine")
            return
        first.rename(away)
        if what == "other file":
            first.write_bytes(b"mine")
        elif what == "symlink":
            first.symlink_to(path)
        elif what == "hard link":
            os.link(path, first)

    if moment == "before it is opened":
        real_open = os.open

        def opening(name, *args, **more):
            if name == first:
                exchange()
            return real_open(name, *args, **more)

        monkeypatch.setattr(schema.os, "open", opening)
    elif moment == "after it was compared":
        real = schema._make_folder_durable

        def folder(which):
            exchange()
            real(which)

        monkeypatch.setattr(schema, "_make_folder_durable", folder)
    else:
        real_keep = schema._keep_copy

        def keep(*args):
            kept = real_keep(*args)
            exchange()
            return kept

        monkeypatch.setattr(schema, "_keep_copy", keep)
    if moment == "during the upgrade":
        with pytest.raises(RuntimeError, match="changed or replaced"):
            schema.connect(path)
        assert content(path) == before, "nothing of the upgrade was saved"
    else:
        schema.connect(path).close()
        assert content(path)["version"] == OLD + 8
        sound = []
        for copy in schema.backups(path, OLD) + [path.with_name("retep.db.version-8.2")]:
            if copy.is_file() and not copy.is_symlink() and copy.stat().st_nlink == 1 and copy.read_bytes()[:4] != b"mine":
                sound.append(copy)
        assert sound and content(sound[-1]) == before, "there is one to go back to"
    # What came there is as it was put there.
    if what in ("other file", "changed"):
        assert first.read_bytes()[:4] == b"mine"
    elif what == "symlink":
        assert first.readlink() == path
    elif what == "hard link":
        assert os.path.samefile(first, path)
    if what != "changed":
        assert content(away) == before, "the earlier copy itself is untouched"


@pytest.mark.parametrize("what", ["other file", "symlink"])
def test_a_new_copy_that_is_exchanged_stops_the_upgrade(path, tmp_path, monkeypatch, what):
    before = content(path)
    copy = path.with_name("retep.db.version-8")
    real = schema._make_folder_durable

    def folder(which):
        copy.rename(tmp_path / "away")
        if what == "symlink":
            copy.symlink_to(path)
        else:
            copy.write_bytes(b"mine")
        real(which)

    with monkeypatch.context() as patch:
        patch.setattr(schema, "_make_folder_durable", folder)
        with pytest.raises(RuntimeError, match="changed or replaced"):
            schema.connect(path)
    assert content(path) == before and content(tmp_path / "away") == before
    schema.connect(path).close()
    assert content(path.with_name("retep.db.version-8.2")) == before
    assert copy.is_symlink() if what == "symlink" else copy.read_bytes() == b"mine"


def test_the_copy_and_its_name_are_on_the_disk_before_the_upgrade(path, monkeypatch):
    order = []
    real = schema._make_durable

    def note(what):
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == OLD
        order.append((is_folder(what), len(schema.backups(path, OLD))))
        real(what)

    monkeypatch.setattr(schema, "_make_durable", note)
    schema.connect(path).close()
    assert order == [(False, 0), (True, 1)], "first the file, then, once it has its name, the folder"


@pytest.mark.parametrize("again", [False, True])
def test_a_folder_that_cannot_be_made_durable_stops_the_upgrade(path, monkeypatch, again):
    if again:
        schema.connect(path).close()
        restore(path, schema.backups(path, OLD)[0])
    before = content(path)
    real = schema._make_durable

    def fail(what):
        if is_folder(what):
            raise OSError("The disk is gone.")
        real(what)

    with monkeypatch.context() as patch:
        patch.setattr(schema, "_make_durable", fail)
        for _ in range(2):
            with pytest.raises(OSError, match="gone"):
                schema.connect(path)
    assert content(path) == before
    # The copy is whole, so it stays, and the next try makes no other.
    assert len(schema.backups(path, OLD)) == 1 and content(schema.backups(path, OLD)[0]) == before
    schema.connect(path).close()
    assert content(path)["version"] == OLD + 8 and len(names(path)) == 2


def test_only_a_disk_that_cannot_do_more_gets_by_with_less(path, monkeypatch):
    if not hasattr(schema.fcntl, "F_FULLFSYNC"):
        pytest.skip("only on a Mac")
    codes = [errno.ENOTSUP, errno.EIO]

    def refuse(handle, command):
        raise OSError(codes[0], "no")

    monkeypatch.setattr(schema.fcntl, "fcntl", refuse)
    with open(path, "rb") as opened:
        schema._make_durable(opened.fileno())
        codes.pop(0)
        with pytest.raises(OSError):
            schema._make_durable(opened.fileno())


def test_a_failed_upgrade_changes_nothing_and_repeats_add_no_copies(path, monkeypatch):
    before = content(path)
    broken = [*schema.MIGRATIONS[:OLD], [*schema.MIGRATIONS[OLD], "ALTER TABLE nowhere ADD COLUMN x TEXT"]]
    with monkeypatch.context() as patch:
        patch.setattr(schema, "MIGRATIONS", broken)
        for _ in range(3):
            with pytest.raises(sqlite3.OperationalError):
                schema.connect(path)
            assert content(path) == before
    assert len(schema.backups(path, OLD)) == 1 and content(schema.backups(path, OLD)[0]) == before
    schema.connect(path).close()
    assert content(path)["version"] == OLD + 8 and len(names(path)) == 2


@pytest.mark.parametrize("step", ["mkstemp", "link", "fsync"])
def test_without_a_copy_there_is_no_upgrade(path, monkeypatch, step):
    before = content(path)

    def fail(*args, **more):
        raise OSError("The disk is full.")

    with monkeypatch.context() as patch:
        patch.setattr(schema.tempfile if step == "mkstemp" else schema.os, step, fail)
        with pytest.raises(OSError, match="full"):
            schema.connect(path)
    assert content(path) == before and names(path) == ["retep.db"]


def test_a_damaged_copy_stops_the_upgrade(path, monkeypatch):
    before = content(path)
    with monkeypatch.context() as patch:
        real = schema._version
        answers = [OLD, OLD, OLD - 1]
        patch.setattr(schema, "_version", lambda connection: answers.pop(0) if answers else real(connection))
        with pytest.raises(RuntimeError, match="damaged"):
            schema.connect(path)
    assert content(path) == before and names(path) == ["retep.db"]


def test_a_new_database_has_nothing_to_keep(tmp_path):
    schema.connect(tmp_path / "new.db").close()
    assert os.listdir(tmp_path) == ["new.db"]
