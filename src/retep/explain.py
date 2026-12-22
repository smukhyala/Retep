"""Chooses and redacts what a reasoner is told."""

from retep.models import Fact
from retep.redact import redact, redact_value
from retep.status import StatusView

EXPLAINED_PROJECTS = 15


def explain_input(view: StatusView) -> tuple[list[Fact], dict[str, str]]:
    """Return redacted facts and names for the most recently active projects."""
    ids_by_name = {}
    for project_id, name in view.project_names.items():
        ids_by_name[name] = project_id
    chosen = set()
    facts = []
    seen = set()
    for project in view.active[:EXPLAINED_PROJECTS]:
        chosen.add(ids_by_name.get(project.name))
        for fact in project.facts:
            seen.add(fact.id)
            facts.append(_redacted(fact))
    chosen.discard(None)
    for fact in view.running:
        if fact.project_id in chosen and fact.id not in seen:
            facts.append(_redacted(fact))
    names = {}
    for project_id in chosen:
        names[project_id] = redact(view.project_names[project_id])
    return facts, names


def _redacted(fact: Fact) -> Fact:
    return Fact(
        id=fact.id,
        project_id=fact.project_id,
        collector=fact.collector,
        kind=fact.kind,
        value=redact_value(fact.value),
        source=redact(fact.source),
        observed_at=fact.observed_at,
    )
