import stat
from pathlib import Path

import pytest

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
        max_jobs=5,
        default_agent="other",
        inbox=Path("/c/Retep"),
        keep_awake=True,
    )
    config.save(saved)
    assert config.load() == saved


def test_missing_settings_use_defaults(retep_home):
    (paths.home() / "config.toml").write_text('roots = ["/a"]\n')
    assert config.load() == Config(roots=[Path("/a")], exclude=[])


@pytest.mark.parametrize(
    "text",
    [
        "roots = [",
        "roots = 5",
        'roots = "~/projects"',
        "extra = [5]",
        'refresh_seconds = "x"',
        "active_days = 0",
        "max_jobs = 0",
        "max_jobs = true",
        "default_agent = 5",
        'default_agent = ""',
        "inbox = 5",
        'inbox = ""',
        "inbox = false",
        "keep_awake = 1",
        'keep_awake = "yes"',
    ],
)
def test_unusable_file_is_named_in_one_error(retep_home, text):
    config.file().write_text(text)
    with pytest.raises(config.ConfigError, match="config.toml"):
        config.load()


def test_load_creates_nothing():
    assert config.load() is None
    assert not paths.location().exists()


def test_saved_file_is_private(retep_home):
    config.save(Config(roots=[], exclude=[]))
    mode = (paths.home() / "config.toml").stat().st_mode
    assert stat.S_IMODE(mode) == 0o600


def test_suggested_folders():
    home = Path.home()
    assert (config.suggested().roots, config.suggested().exclude) == ([], [])
    for name in ("projects/old", "Claude/Projects"):
        (home / name).mkdir(parents=True)
    suggestion = config.suggested()
    assert suggestion.roots == [home / "projects", home / "Claude" / "Projects"]
    assert suggestion.exclude == [home / "projects" / "old"]
    assert suggestion.extra == []


def test_job_settings_have_defaults():
    settings = Config(roots=[], exclude=[])
    assert (settings.max_jobs, settings.default_agent) == (2, "codex")


def test_config_keeps_inbox_and_keep_awake(retep_home):
    settings = Config(roots=[], exclude=[])
    # Both are off until the person turns them on.
    assert (settings.inbox, settings.keep_awake) == (None, False)
    config.save(settings)
    assert config.load() == settings

    settings.inbox = Path("/c/Retep")
    settings.keep_awake = True
    config.save(settings)
    assert config.load() == settings

    settings.inbox = None
    settings.keep_awake = False
    config.save(settings)
    assert config.load() == settings


def test_inbox_folder_may_start_at_home(retep_home):
    config.file().write_text('inbox = "~/Retep"\n')
    assert config.load().inbox == Path.home() / "Retep"
