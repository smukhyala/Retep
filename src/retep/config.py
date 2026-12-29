"""Settings in config.toml."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

import retep.agents  # noqa: F401  (registers the built-in agents)
from retep import paths, todo
from retep.agents import base
from retep.canvas import site_of

# The roles in a team, and the agent that has each unless the person chose another.
TEAM = {
    "orchestrator": "claude",
    "worker": "codex",
    "tester": "codex",
    "reviewer": "claude",
    "checker": "claude",
}

# In the home folder. Not Documents or Desktop, for which macOS would ask as well.
FOLDERS = [
    "projects", "Projects", "code", "Code", "dev", "Developer", "src", "repos", "git",
    "workspace", "GitHub", "Claude/Projects",
]  # fmt: skip


class ConfigError(ValueError):
    """config.toml cannot be used. The message is one line naming the file."""


@dataclass
class Config:
    """Approved folders and limits. An extra path is always a project itself."""

    roots: list[Path]
    exclude: list[Path]
    refresh_seconds: int = 300
    active_days: int = 14
    extra: list[Path] = field(default_factory=list)
    max_jobs: int = 2
    default_agent: str = "codex"
    job_tokens: int = 1_000_000  # the most new tokens for one job, over all its agents
    team: dict[str, str] = field(default_factory=lambda: dict(TEAM))  # the agent for each role
    inbox: Path | None = None  # the folder that phone jobs arrive in; None means off
    keep_awake: bool = False
    eli5: bool = True  # whether results are shown in simple words first
    notify: bool = False  # whether to show notifications
    evening: int = 19  # with notify, the hour from which one tells what is due; 0 means none does
    canvas: str | None = None  # the host name of a connected Canvas; its token is in the Keychain
    google: list[str] = field(default_factory=list)  # addresses; the sign-ins are in the Keychain
    granola: bool = False  # whether it is connected; its key is in the Keychain
    school: Path | None = None  # the folder that holds a folder per term
    todo_mail: bool = False  # whether the text of Primary mail goes to the reasoner for to-dos
    todo_granola: bool = False  # the same for meeting notes
    todo_jobs: bool = False  # whether read-only jobs may start for to-dos the person typed
    todo_block: list[str] = field(default_factory=list)  # senders whose mail is never sent
    # The person's own to-do lists, beside the built-in ones. None is a home from before, until
    # the daemon starts.
    lists: list[str] | None = None


def usual_folders() -> list[Path]:
    """Return those of FOLDERS that are there, each place once. None of them is opened."""
    found = []
    for name in FOLDERS:
        folder = Path.home() / name
        if paths.is_dir(folder):
            # As the disk spells it: a Mac's disk opens Code as code too.
            place = paths.true_path(folder)
            if place not in found:
                found.append(place)
    return found


def suggested() -> Config:
    """Return the settings offered on first use, with those usual folders that are there."""
    config = Config(roots=usual_folders(), exclude=[], lists=list(todo.NEW_LISTS))
    old = Path.home() / "projects" / "old"
    if paths.is_dir(old):
        config.exclude.append(paths.true_path(old))
    return config


def load() -> Config | None:
    """Read config.toml, or return None when it does not exist. Creates nothing."""
    source = file()
    try:
        data = tomllib.loads(source.read_text(encoding="utf-8"))
        config = Config(
            roots=_to_paths(data, "roots"),
            exclude=_to_paths(data, "exclude"),
            extra=_to_paths(data, "extra"),
        )
        config.refresh_seconds = _to_number(data, "refresh_seconds", config.refresh_seconds)
        config.active_days = _to_number(data, "active_days", config.active_days)
        config.max_jobs = _to_number(data, "max_jobs", config.max_jobs)
        config.default_agent = _to_name(data, "default_agent", config.default_agent)
        config.job_tokens = _to_number(data, "job_tokens", config.job_tokens)
        config.team = _to_team(data)
        config.inbox = _to_folder(data, "inbox")
        if "canvas" in data:
            config.canvas = site_of(_to_name(data, "canvas", ""))
        config.google = _to_names(data, "google")
        config.granola = _to_switch(data, "granola", config.granola)
        config.school = _to_folder(data, "school")
        config.eli5 = _to_switch(data, "eli5", config.eli5)
        config.notify = _to_switch(data, "notify", config.notify)
        if data.get("evening") != 0:
            config.evening = _to_number(data, "evening", config.evening)
        else:
            config.evening = 0
        config.todo_mail = _to_switch(data, "todo_mail", config.todo_mail)
        config.todo_granola = _to_switch(data, "todo_granola", config.todo_granola)
        config.todo_jobs = _to_switch(data, "todo_jobs", config.todo_jobs)
        config.todo_block = _to_names(data, "todo_block")
        config.lists = _to_lists(data)
        config.keep_awake = _to_switch(data, "keep_awake", config.keep_awake)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ConfigError(f"{source} cannot be read: {error}") from error
    return config


def save(config: Config) -> None:
    """Write config.toml, replacing it in one step."""
    data = {
        "roots": _to_strings(config.roots),
        "exclude": _to_strings(config.exclude),
        "extra": _to_strings(config.extra),
        "refresh_seconds": config.refresh_seconds,
        "active_days": config.active_days,
        "max_jobs": config.max_jobs,
        "default_agent": config.default_agent,
        "job_tokens": config.job_tokens,
        "team": config.team,
        "keep_awake": config.keep_awake,
        "eli5": config.eli5,
        "notify": config.notify,
        "evening": config.evening,
        "google": config.google,
        "granola": config.granola,
        "todo_mail": config.todo_mail,
        "todo_granola": config.todo_granola,
        "todo_jobs": config.todo_jobs,
        "todo_block": config.todo_block,
    }
    # TOML has no null.
    if config.inbox is not None:
        data["inbox"] = str(config.inbox)
    if config.school is not None:
        data["school"] = str(config.school)
    if config.canvas is not None:
        data["canvas"] = config.canvas
    if config.lists is not None:
        data["lists"] = config.lists
    target = paths.home() / file().name
    temporary = target.with_suffix(".toml.new")
    temporary.write_text(tomli_w.dumps(data), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, target)


def file() -> Path:
    """Return the location of config.toml."""
    return paths.location() / "config.toml"


def _to_paths(data: dict, name: str) -> list[Path]:
    # A plain string must not be read letter by letter: "~/x" would approve "~" and "/".
    values = data.get(name, [])
    if type(values) is not list:
        raise ValueError(f"{name} must be a list of folders")
    result = []
    for value in values:
        if type(value) is not str:
            raise ValueError(f"{name} must be a list of folders")
        result.append(Path(value).expanduser())
    return result


def _to_number(data: dict, name: str, default: int) -> int:
    value = data.get(name, default)
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a whole number above zero")
    return value


def _to_name(data: dict, name: str, default: str) -> str:
    value = data.get(name, default)
    if type(value) is not str or not value:
        raise ValueError(f"{name} must be a name")
    return value


def _to_team(data: dict) -> dict[str, str]:
    values = data.get("team", {})
    if type(values) is not dict:
        raise ValueError("team must be a table with an agent for each role")
    result = dict(TEAM)
    for role in values:
        if role not in TEAM:
            raise ValueError(f"team has no role {role}, only {', '.join(TEAM)}")
        name = _to_name(values, role, "")
        base.get_agent(name)  # Raises ValueError, naming it, if there is no such agent.
        result[role] = name
    return result


def _to_names(data: dict, name: str) -> list[str]:
    values = data.get(name, [])
    if type(values) is not list:
        raise ValueError(f"{name} must be a list of names")
    for value in values:
        if type(value) is not str or not value:
            raise ValueError(f"{name} must be a list of names")
    return list(values)


def _to_lists(data: dict) -> list[str] | None:
    if "lists" not in data:
        return None
    names = []
    for value in _to_names(data, "lists"):
        name = todo.list_name(value)
        if not name or len(name) > todo.MAX_LIST:
            raise ValueError(f"lists must have names of 1 to {todo.MAX_LIST} characters")
        names.append(name)
    return todo.own_lists(names)


def _to_folder(data: dict, name: str) -> Path | None:
    if name not in data:
        return None
    value = data[name]
    if type(value) is not str or not value:
        raise ValueError(f"{name} must be a folder")
    return Path(value).expanduser()


def _to_switch(data: dict, name: str, default: bool) -> bool:
    value = data.get(name, default)
    if type(value) is not bool:
        raise ValueError(f"{name} must be true or false")
    return value


def _to_strings(values: list[Path]) -> list[str]:
    result = []
    for value in values:
        result.append(str(value))
    return result
