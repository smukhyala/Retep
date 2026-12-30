import os
import stat
from pathlib import Path

import pytest

from retep import paths


def test_home_is_private(retep_home):
    assert stat.S_IMODE(paths.home().stat().st_mode) == 0o700


def test_existing_open_home_is_made_private(retep_home):
    retep_home.chmod(0o755)
    assert stat.S_IMODE(paths.home().stat().st_mode) == 0o700


def test_location_creates_nothing():
    assert not paths.location().exists()
    assert paths.home() == paths.location()


def test_home_defaults_to_dot_retep(monkeypatch):
    monkeypatch.delenv("RETEP_HOME")
    assert paths.home() == Path.home() / ".retep"


def test_files_live_in_home(retep_home):
    assert paths.db_path() == retep_home / "retep.db"
    assert paths.socket_path() == retep_home / "retep.sock"


def test_short_home_fits_a_socket(short_home):
    assert paths.home() == short_home
    assert len(str(paths.socket_path())) < 104


def test_true_path_uses_the_spelling_on_disk(tmp_path):
    base = tmp_path.resolve()
    real = base / "Caf\u00e9" / "App"
    real.mkdir(parents=True)
    (base / "link").symlink_to(real)
    assert paths.true_path(base / "link" / "Gone" / "x") == real / "Gone" / "x"
    if not (base / "caf\u00e9").exists():
        pytest.skip("this disk tells letter case apart")
    assert paths.true_path(base / "CAF\u00c9" / "APP") == real
    assert paths.true_path(base / "CAF\u00c9" / "APP" / "Gone") == real / "Gone"
    real.chmod(0)
    try:
        assert paths.true_path(base / "caf\u00e9" / "app") == real
    finally:
        real.chmod(0o700)


def test_job_folders_are_private(retep_home):
    folders = [
        paths.job_folder("7f3a01"),
        paths.attempt_folder("7f3a01", 2),
        paths.temporary_folder("7f3a01"),
        paths.worktree_folder("7f3a01").parent,
    ]
    assert not paths.worktree_folder("7f3a01").exists(), "git creates it"
    assert folders == [
        retep_home / "jobs" / "7f3a01",
        retep_home / "jobs" / "7f3a01" / "attempts" / "2",
        retep_home / "tmp" / "7f3a01",
        retep_home / "worktrees",
    ]
    for folder in folders:
        while folder != retep_home:
            assert stat.S_IMODE(folder.stat().st_mode) == 0o700
            folder = folder.parent
    # Asking again keeps what is inside.
    (folders[1] / "launch.json").write_text("{}")
    paths.attempt_folder("7f3a01", 2)
    assert (folders[1] / "launch.json").read_text() == "{}"


@pytest.mark.parametrize("job_id", ["", ".", "..", "../x", "a/b", "/etc"])
def test_job_id_cannot_name_another_place(retep_home, job_id):
    with pytest.raises(ValueError):
        paths.job_folder(job_id)
    assert not (retep_home / "jobs").exists()


def test_a_link_in_the_place_of_a_job_folder_is_refused(retep_home, tmp_path):
    target = tmp_path / "other"
    target.mkdir(mode=0o755)
    (retep_home / "tmp").mkdir()
    (retep_home / "tmp" / "7f3a01").symlink_to(target)
    with pytest.raises(RuntimeError, match="is a link"):
        paths.temporary_folder("7f3a01")
    paths.worktree_folder("7f3a01").symlink_to(target)
    with pytest.raises(RuntimeError, match="is a link"):
        paths.worktree_folder("7f3a01")
    assert target.stat().st_mode & 0o777 == 0o755


def test_the_folder_of_all_worktrees_may_be_a_link(retep_home, tmp_path):
    (retep_home / "worktrees").symlink_to(tmp_path)
    assert paths.worktree_folder("7f3a01").resolve() == (tmp_path / "7f3a01").resolve()


def test_the_longest_user_id_fits():
    assert len(f"/private/tmp/r{2**32 - 1}/1aff2a") <= 33


def test_a_short_folder_is_private_and_made_again():
    folder = paths.short_temporary_folder("1aff2a")
    assert folder == paths.SHORT_TEMPORARY / f"r{os.getuid()}" / "1aff2a"
    for made in [folder, folder.parent]:
        assert stat.S_IMODE(made.stat().st_mode) == 0o700
    (folder / "kept").touch()
    assert paths.short_temporary_folder("1aff2a") == folder
    assert (folder / "kept").exists()
    # The Mac clears old files there.
    (folder / "kept").unlink()
    folder.rmdir()
    folder.parent.rmdir()
    paths.remove_short_temporary_folder("1aff2a")
    assert not folder.parent.exists()
    assert paths.short_temporary_folder("1aff2a").is_dir()
    with pytest.raises(ValueError):
        paths.short_temporary_folder("../x")
    with pytest.raises(ValueError):
        paths.remove_short_temporary_folder("..")


@pytest.mark.parametrize("trouble", ["a link", "a file", "another user", "open to others"])
def test_a_short_folder_that_is_not_ours_is_refused(tmp_path, monkeypatch, trouble):
    root = paths.SHORT_TEMPORARY / f"r{os.getuid()}"
    target = tmp_path / "target"
    (target / "1aff2a").mkdir(parents=True)
    (target / "1aff2a" / "precious").touch()
    if trouble == "a link":
        target.chmod(0o700)
        root.symlink_to(target)
    elif trouble == "a file":
        root.touch()
    else:
        root.mkdir(mode=0o700)
    if trouble == "open to others":
        root.chmod(0o755)
    if trouble == "another user":
        lstat = os.lstat

        def of_another(path, **options):
            values = list(lstat(path, **options))
            values[stat.ST_UID] += 1
            return os.stat_result(values)

        monkeypatch.setattr(os, "lstat", of_another)
    before = root.lstat().st_mode
    for action in [paths.short_temporary_folder, paths.remove_short_temporary_folder]:
        with pytest.raises(RuntimeError) as refused:
            action("1aff2a")
        assert str(root) in str(refused.value)
        assert "\n" not in str(refused.value)
    assert os.stat(root, follow_symlinks=False).st_mode == before, "it is not repaired"
    assert os.listdir(target / "1aff2a") == ["precious"]
    if trouble in ["another user", "open to others"]:
        assert os.listdir(root) == []


def test_a_link_in_the_place_of_a_short_folder_is_neither_used_nor_followed(tmp_path):
    root = paths.short_temporary_folder("1aff2a").parent
    (tmp_path / "precious").touch()
    (root / "7f3a01").symlink_to(tmp_path)
    with pytest.raises(RuntimeError, match="is a link"):
        paths.short_temporary_folder("7f3a01")
    with pytest.raises(OSError):
        paths.remove_short_temporary_folder("7f3a01")
    assert (tmp_path / "precious").exists()


def test_removing_a_short_folder_leaves_all_others(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").touch()
    outside.chmod(0o755)
    other = paths.short_temporary_folder("7f3a01")
    folder = paths.short_temporary_folder("1aff2a")
    (folder / "link").symlink_to(outside)
    # Some tools close the folders of their caches, which would keep them from being removed.
    closed = folder / "cache" / "closed"
    closed.mkdir(parents=True)
    (closed / "file").touch()
    (closed / "link").symlink_to(outside)
    closed.chmod(0)
    closed.parent.chmod(0o500)
    folder.chmod(0o500)
    paths.remove_short_temporary_folder("1aff2a")
    assert not folder.exists()
    assert other.is_dir()
    assert (outside / "precious").exists()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
