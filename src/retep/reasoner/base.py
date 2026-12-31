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

    def ask(self, question: str, facts: list[Fact], project_names: dict[str, str]) -> list[Statement]:
        """Answer a question from the facts alone, as explain does."""
        raise ReasonerError(f"{self.name} cannot answer questions.")

    def request(
        self, text: str, about: str | None, facts: list[Fact], project_names: dict[str, str]
    ) -> tuple[list[Statement], list[str]]:
        """Answer the person's own words, typed after the command about, and suggest commands of plainwords."""
        raise ReasonerError(f"{self.name} cannot answer questions.")

    def extract(self, prompt: str, schema: dict) -> dict:
        """Return an answer of the schema's form to a prompt that holds all there is to know."""
        raise ReasonerError(f"{self.name} cannot make to-do lists.")

    def stop(self) -> None:
        """End any work in progress, because Retep is stopping."""


def keep_cited(statements: list[Statement], facts: list[Fact]) -> list[Statement]:
    """Return the statements that cite real facts, keeping only their real citations."""
    real = set()
    for fact in facts:
        real.add(fact.id)
    kept = []
    for statement in statements:
        cited = []
        for fact_id in statement.fact_ids:
            if fact_id in real and fact_id not in cited:
                cited.append(fact_id)
        if cited and statement.text.strip():
            kept.append(Statement(statement.text, cited))
    return kept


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
