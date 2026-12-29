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
