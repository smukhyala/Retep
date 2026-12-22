"""Turns stored facts into the view that `retep status` shows."""

from dataclasses import asdict, dataclass

from retep.config import Config
from retep.models import CollectorError, Fact
from retep.store import Store


@dataclass
class ProjectView:
    """One active project and its facts."""

    name: str
    kind: str
    path: str
    last_active: float
    facts: list[Fact]


@dataclass
class StatusView:
    """Everything `retep status` shows. quiet and missing hold project names."""

    generated_at: float
    refreshed_at: float | None
    refreshing: bool
    active: list[ProjectView]
    quiet: list[str]
    missing: list[str]
    running: list[Fact]
    errors: list[CollectorError]
    project_names: dict[str, str]  # every project's name by ID, for running and errors


def build_status(store: Store, config: Config, now: float, refreshing: bool) -> StatusView:
    """Build the view from what is stored, without collecting anything."""
    raise NotImplementedError


def to_dict(view: StatusView) -> dict:
    """Return the view as plain values, ready for JSON. Field names are the keys."""
    return asdict(view)
