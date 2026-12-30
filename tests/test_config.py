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
        'eli5 = "off"',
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
    assert suggestion.extra == [] and suggestion.lists == ["Work", "Projects"]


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


def test_results_are_explained_simply_unless_turned_off(retep_home):
    # A config.toml from before has no eli5.
    (paths.home() / "config.toml").write_text('roots = ["/a"]\n')
    settings = config.load()
    assert settings.eli5 is True

    settings.eli5 = False
    config.save(settings)
    assert config.load().eli5 is False


TEAM = {"orchestrator": "claude", "worker": "codex", "tester": "codex", "reviewer": "claude", "checker": "claude"}


def test_team_settings(retep_home):
    # A config.toml from before has neither.
    config.file().write_text('roots = ["/a"]\n')
    settings = config.load()
    assert (settings.job_tokens, settings.team) == (1_000_000, TEAM)

    config.file().write_text('job_tokens = 300000\n[team]\nworker = "claude"\n')
    settings = config.load()
    assert (settings.job_tokens, settings.team) == (300_000, {**TEAM, "worker": "claude"})
    settings.inbox = Path("/c/Retep")
    config.save(settings)
    assert config.load() == settings
    # One that is changed leaves the others' defaults alone.
    assert Config(roots=[], exclude=[]).team == TEAM


@pytest.mark.parametrize(
    "text, named",
    [
        ('[team]\nmanager = "claude"', "manager"),
        ('[team]\nworker = "grok"', "grok"),
        ("[team]\nworker = 5", "worker"),
        ('[team]\nworker = ["codex"]', "worker"),
        ('team = "codex"', "team"),
        ("job_tokens = 0", "job_tokens"),
        ("job_tokens = -5", "job_tokens"),
        ("job_tokens = 1.5", "job_tokens"),
        ("job_tokens = true", "job_tokens"),
    ],
)
def test_unusable_team_settings_are_named(retep_home, text, named):
    config.file().write_text(text)
    with pytest.raises(config.ConfigError, match=f"config.toml.*{named}"):
        config.load()


def test_lists_are_kept_and_left_out_until_they_are_settled(retep_home):
    unsettled = Config(roots=[], exclude=[])
    config.save(unsettled)
    assert "lists" not in config.file().read_text() and config.load().lists is None
    for lists in ([], ["Garden", "Band practice"]):
        config.save(Config(roots=[], exclude=[], lists=lists))
        assert config.load().lists == lists


def test_a_list_that_is_there_already_is_left_out(retep_home):
    config.file().write_text('lists = ["Garden", "school", "WAITING ON", "garden", " Band  practice ", "For skydive", "Personal"]')
    assert config.load().lists == ["Garden", "Band practice"]
    config.file().write_text(f'lists = ["{"x" * 40}"]')
    assert config.load().lists == ["x" * 40]


@pytest.mark.parametrize(
    "name", ["School\u200b", "Sch\u200dool", "\uff33\uff43\uff48\uff4f\uff4f\uff4c", "\u202eschool", "Scho\x07ol", "Waiting\u00a0on"]
)
def test_a_name_that_only_looks_different_is_the_built_in_list(retep_home, name):
    """No agent may do coursework because of a letter that nobody sees."""
    config.save(Config(roots=[], exclude=[], lists=[name, "Garden"]))
    assert config.load().lists == ["Garden"]


def test_an_ordinary_name_stays_as_typed(retep_home):
    names = ["Caf\u00e9 & M\u00fcsli", "\u82b1\u56ed", "R&D (2027)"]
    config.save(Config(roots=[], exclude=[], lists=names))
    assert config.load().lists == names


@pytest.mark.parametrize("text", ['""', '"  "', '"\\u0007\\u001b"', '"\\u200b"', f'"{"x" * 41}"', "5", '["Garden"]'])
def test_an_unusable_list_is_named(retep_home, text):
    for line in (f"lists = [{text}]", "lists = 5", 'lists = "Garden"'):
        config.file().write_text(line)
        with pytest.raises(config.ConfigError, match="config.toml.*lists"):
            config.load()
