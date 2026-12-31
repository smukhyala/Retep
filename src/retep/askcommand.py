"""ask: a question, answered by the reasoner from what Retep knows, with its sources."""

import sys

from rich.console import Console, Group
from rich.text import Text

from retep import client, commands, last
from retep.render import clean

TIMEOUT = 150
USAGE = "ask [--personal] <question> [--json]"


def run_ask(args: list[str], as_json: bool) -> int:
    """ask [--personal] <question>. Only --personal lets mail, calendar and courses go along."""
    personal = False
    words = list(args)
    # Like the options of run, it counts only before and after the question.
    for place in (0, -1):
        if words and words[place] == "--personal":
            personal = True
            words.pop(place)
    question = " ".join(words).strip()
    if not question or question.startswith("--"):
        raise commands.UsageError(USAGE)
    if sys.stderr.isatty():
        what = "your projects and jobs"
        if personal:
            what += ", to-dos, goals, calendar, assignments, mail subjects, course files and note titles"
        print(f"Asking Codex, with facts about {what}…", file=sys.stderr)
    # What was added a moment ago must count.
    daemon = client.Client()
    commands.fresh_status(daemon)
    if personal:
        for name in ("google", "granola"):
            try:
                daemon.post(f"/{name}/refresh", timeout=60)
            except (client.NoAnswer, client.RequestFailed):
                commands._complain(f"No news from {name.title()}, so this goes by what it said before.")
    answer = daemon.post("/ask", {"question": question, "personal": personal}, timeout=TIMEOUT)
    if as_json:
        commands._print_json(answer)
        return 0 if answer["error"] is None else 1
    if answer["error"] is not None:
        commands._complain(f"No answer: {answer['error']}")
        return 1
    if not personal:
        last.note_answer(question, answer)
    Console().print(render_answer(answer, personal))
    return 0


def render_answer(answer: dict, personal: bool) -> Group:
    """Lay out the statements, each with what it rests on."""
    parts = []
    names = answer["project_names"]
    facts = {}
    for fact in answer["facts"]:
        facts[fact["id"]] = fact
    for statement in answer["statements"]:
        sources = []
        for fact_id in statement["fact_ids"]:
            fact = facts[fact_id]
            source = clean(fact["kind"])
            if fact["kind"] == "retep.job":
                source = "job " + clean(fact["id"].partition(":")[2])
            if fact["kind"] == "retep.goal":
                source = "goal " + clean(fact["value"]["title"])
            if fact["project_id"] is not None:
                source = f"{clean(names.get(fact['project_id'], ''))} {source}".strip()
            if source not in sources:
                sources.append(source)
        parts.append(Text("\n" + clean(statement["text"])))
        parts.append(Text("  based on: " + ", ".join(sources), style="dim"))
    if not parts:
        parts.append(Text("\nWhat Retep knows does not answer that."))
    note = "\nWritten by Codex from these facts, so check what matters."
    if not personal:
        note += " It saw projects and jobs only. To include to-dos, goals, mail, calendar and courses, ask without /ask, or with --personal"
    parts.append(Text(note, style="dim"))
    return Group(*parts)
