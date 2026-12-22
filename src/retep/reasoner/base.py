"""What a reasoner is, and the registry of them."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from retep.models import Fact


@dataclass
class Statement:
    """One inferred sentence and the IDs of the facts it rests on."""

    text: str
    fact_ids: list[str]


class ReasonerError(Exception):
    """A summary could not be made. The message is one line, fit to show."""


class Reasoner(ABC):
    """Writes statements about facts. It never acts on them."""

    name: str

    @abstractmethod
    def explain(self, facts: list[Fact], project_names: dict[str, str]) -> list[Statement]:
        """Return cited statements, or raise ReasonerError. project_names maps ID to name."""


def keep_cited(statements: list[Statement], facts: list[Fact]) -> list[Statement]:
    """Return only the statements that cite real facts."""
    raise NotImplementedError


_reasoners: dict[str, Reasoner] = {}


def register(reasoner: Reasoner) -> None:
    """Add a reasoner instance. Names must be unique."""
    if reasoner.name in _reasoners:
        raise ValueError(f"A reasoner named {reasoner.name} is already registered.")
    _reasoners[reasoner.name] = reasoner


def get_reasoner(name: str) -> Reasoner:
    """Return a registered reasoner."""
    if name not in _reasoners:
        raise ValueError(f"There is no reasoner named {name}.")
    return _reasoners[name]
