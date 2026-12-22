"""Settings in config.toml."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

from retep import paths


@dataclass
class Config:
    """Approved folders and limits. An extra path is always a project itself."""

    roots: list[Path]
    exclude: list[Path]
    refresh_seconds: int = 300
    active_days: int = 14
    extra: list[Path] = field(default_factory=list)


def suggested() -> Config:
    """Return the settings offered on first use."""
    user = Path.home()
    return Config(
        roots=[user / "projects", user / "Claude" / "Projects"],
        exclude=[user / "projects" / "old"],
    )


def load() -> Config | None:
    """Read config.toml, or return None when it does not exist."""
    try:
        text = _file().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = tomllib.loads(text)
    config = Config(
        roots=_to_paths(data.get("roots", [])),
        exclude=_to_paths(data.get("exclude", [])),
        extra=_to_paths(data.get("extra", [])),
    )
    config.refresh_seconds = data.get("refresh_seconds", config.refresh_seconds)
    config.active_days = data.get("active_days", config.active_days)
    return config


def save(config: Config) -> None:
    """Write config.toml, replacing it in one step."""
    data = {
        "roots": _to_strings(config.roots),
        "exclude": _to_strings(config.exclude),
        "extra": _to_strings(config.extra),
        "refresh_seconds": config.refresh_seconds,
        "active_days": config.active_days,
    }
    target = _file()
    temporary = target.with_suffix(".toml.new")
    temporary.write_text(tomli_w.dumps(data), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, target)


def _file() -> Path:
    return paths.home() / "config.toml"


def _to_paths(values: list[str]) -> list[Path]:
    result = []
    for value in values:
        result.append(Path(value).expanduser())
    return result


def _to_strings(values: list[Path]) -> list[str]:
    result = []
    for value in values:
        result.append(str(value))
    return result
