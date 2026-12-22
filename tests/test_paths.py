import stat
from pathlib import Path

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
