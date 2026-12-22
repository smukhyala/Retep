"""Summaries written by the signed-in Codex CLI."""

from retep.models import Fact
from retep.reasoner.base import Reasoner, Statement, register


class CodexReasoner(Reasoner):
    """Runs Codex read-only in an empty folder."""

    name = "codex"

    def explain(self, facts: list[Fact], project_names: dict[str, str]) -> list[Statement]:
        """Return Codex's cited statements about the facts."""
        raise NotImplementedError


register(CodexReasoner())
