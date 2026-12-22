import stat
from pathlib import Path

from retep import config, paths
from retep.config import Config


def test_config_round_trip(retep_home):
    assert config.load() is None
    saved = Config(
        roots=[Path("/a")],
        exclude=[Path("/a/old")],
        refresh_seconds=60,
        active_days=7,
        extra=[Path("/b/one")],
    )
    config.save(saved)
    assert config.load() == saved


def test_missing_settings_use_defaults(retep_home):
    (paths.home() / "config.toml").write_text('roots = ["/a"]\n')
    assert config.load() == Config(roots=[Path("/a")], exclude=[])


def test_saved_file_is_private(retep_home):
    config.save(Config(roots=[], exclude=[]))
    mode = (paths.home() / "config.toml").stat().st_mode
    assert stat.S_IMODE(mode) == 0o600


def test_suggested_folders():
    suggestion = config.suggested()
    home = Path.home()
    assert suggestion.roots == [home / "projects", home / "Claude" / "Projects"]
    assert suggestion.exclude == [home / "projects" / "old"]
    assert suggestion.extra == []
