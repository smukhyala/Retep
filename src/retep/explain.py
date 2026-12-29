"""Chooses and redacts what a reasoner is told."""

import re

from retep import todo
from retep.models import Fact, Job
from retep.redact import redact, redact_value
from retep.render import primary
from retep.status import StatusView

EXPLAINED_PROJECTS = 15
MOST_JOBS = 20
MOST_OF_A_KIND = 60
# What comes from the person's accounts and courses. It goes along only when they say so.
PERSONAL = (
    "google.event", "google.mail", "canvas.assignment", "granola.note", "school.course", "school.file",
)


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


def ask_input(
    question: str,
    view: StatusView,
    stored: list[Fact],
    jobs: list[Job],
    personal: bool,
    notes: list[dict] | None = None,
    todos: list[dict] | None = None,
    blocked: list[str] | None = None,
) -> tuple[list[Fact], dict[str, str]]:
    """Return what a question is answered from: explain_input, projects it names, and jobs.

    With personal, also open to-dos, and titles, times and senders from the person's accounts and courses.
    Mail from blocked senders and subjects with a sign-in code stay here.
    """
    facts, names = explain_input(view)
    asked = question.casefold()
    seen = set()
    for fact in facts:
        seen.add(fact.id)
    named = set()
    for project_id, name in view.project_names.items():
        if re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", asked):
            named.add(project_id)
            names[project_id] = redact(name)
    counts = {}
    for fact in stored:
        wanted = fact.project_id in named or (personal and fact.kind in PERSONAL)
        if fact.kind == "google.mail" and not primary([fact.value]):
            wanted = False  # Advertisements would take the place of mail that matters.
        if wanted and fact.kind == "google.mail":
            wanted = not todo.is_blocked(fact.value.get("from", ""), blocked or [])
            wanted = wanted and todo.CODE.search(fact.value["subject"]) is None
        group = (fact.project_id, fact.kind)
        if wanted and fact.id not in seen and counts.get(group, 0) < MOST_OF_A_KIND:
            counts[group] = counts.get(group, 0) + 1
            facts.append(_redacted(fact))
    if personal:
        for item in (todos or [])[:MOST_OF_A_KIND]:
            value = {"title": item["title"], "category": item["category"], "due": item["due"], "project": item["project"]}
            item_id = f"retep.todo:{item['id']}"
            facts.append(_redacted(Fact(item_id, None, "todos", "retep.todo", value, "Retep", item["created_at"])))
    for job in jobs[:MOST_JOBS]:
        value = {
            "project": job.project_name, "task": redact(job.prompt)[:500], "state": job.state, "agent": job.done_by(),
            "submitted_at": job.created_at, "finished_at": job.finished_at,
            "report": None if job.report is None else job.report.summary[:1500],
        }
        job_fact = Fact(f"retep.job:{job.id}", None, "jobs", "retep.job", value, "Retep", job.created_at)
        facts.append(_redacted(job_fact))
    for note in notes or []:
        if note["project_id"] is None or note["project_id"] in names:
            value = {"text": note["text"]}
            facts.append(
                Fact(f"retep.note:{note['id']}", note["project_id"], "memory", "retep.note", value,
                     "the person", note["created_at"])
            )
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
