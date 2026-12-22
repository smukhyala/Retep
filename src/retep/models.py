"""Records shared by every module."""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class Checkout:
    """One working folder of a project. Times everywhere are Unix seconds."""

    path: Path
    is_main: bool
    last_active: float
    # When work last happened, if last_active is not proof of it: merely looking at a
    # repository can change last_active. None means the same as last_active.
    last_work: float | None = None


@dataclass
class FoundProject:
    """A project as discovery sees it, before it has a Retep ID."""

    local_key: str
    kind: str  # "git" or "folder"
    path: Path
    remote_hint: str | None
    checkouts: list[Checkout]


@dataclass
class Project:
    """A project with its permanent Retep ID and unique display name."""

    id: str
    name: str
    kind: str  # "git" or "folder"
    path: Path
    remote_hint: str | None
    checkouts: list[Checkout]
    missing: bool
    # No longer found, though its folder is still there, as when it was excluded.
    hidden: bool = False


@dataclass
class Fact:
    """One observed thing. IDs are "<kind>:<project id or 'machine'>:<n>"."""

    id: str
    project_id: str | None
    collector: str
    kind: str
    value: dict
    source: str
    observed_at: float


@dataclass
class CollectorError:
    """The latest failure of one collector, for one project or the machine."""

    collector: str
    project_id: str | None
    message: str
    at: float
