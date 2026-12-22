"""What a collector is, and the registry of them."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from retep.config import Config
from retep.models import Fact, Project


@dataclass
class Context:
    """Inputs shared by every collector in one refresh."""

    config: Config
    projects: list[Project]
    now: float


class ProjectCollector(ABC):
    """Collects facts about one project at a time. May raise; refresh records the error."""

    name: str
    scope = "project"
    heavy = False  # True for one that mostly runs Python, so few run at the same time

    @abstractmethod
    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the facts observed for one project."""


class MachineCollector(ABC):
    """Collects facts about the whole machine. Each fact may name a project."""

    name: str
    scope = "machine"

    @abstractmethod
    def collect(self, context: Context) -> list[Fact]:
        """Return the facts observed on this machine."""


_collectors: dict[str, ProjectCollector | MachineCollector] = {}


def register(collector: ProjectCollector | MachineCollector) -> None:
    """Add a collector instance. Names must be unique."""
    if collector.name in _collectors:
        raise ValueError(f"A collector named {collector.name} is already registered.")
    _collectors[collector.name] = collector


def project_collectors() -> list[ProjectCollector]:
    """Return the registered project collectors, by name."""
    return _with_scope("project")


def machine_collectors() -> list[MachineCollector]:
    """Return the registered machine collectors, by name."""
    return _with_scope("machine")


def _with_scope(scope: str) -> list:
    result = []
    for name in sorted(_collectors):
        if _collectors[name].scope == scope:
            result.append(_collectors[name])
    return result
