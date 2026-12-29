"""last: what the person did last in Retep, to go on with it after the terminal was closed.

Kept are the last few jobs they started or looked at, and questions with their answers, in a
file that only this user can read. A question with --personal is not kept: its answer can hold
mail and calendar.
"""

import json
import os
import sys
import time

from rich.console import Console

from retep import paths
from retep.redact import redact
from retep.render import DAY, age, clean, first_line

USAGE = "last [<number>] [--json]"
KEPT = 5
SHOWN = 3
MAX_AGE = 7 * DAY  # what is older is not shown when Retep opens


def note_job(job_id: str) -> None:
    """Remember a job that the person just started or looked at."""
    _note({"kind": "job", "id": job_id})


def note_answer(question: str, answer: dict) -> None:
    """Remember a question without --personal, and the daemon's answer to it."""
    if redact(question) == question:
        _note({"kind": "ask", "question": question, "answer": answer})


def items() -> list[dict]:
    """Return what is kept, the newest first. Each has "kind", "at", and what note_* gave it."""
    try:
        found = []
        for item in json.loads(_file().read_text(encoding="utf-8"))["items"]:
            kept = {"kind": item["kind"], "at": float(item["at"])}
            for name in ("id",) if item["kind"] == "job" else ("question", "answer"):
                kept[name] = item[name]
            found.append(kept)
        return found[:KEPT]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def lines(jobs: list[dict], now: float) -> tuple[float, list[tuple[str, str]]] | None:
    """Return when the person was last here, and rows of a number and words. None if there is nothing.

    jobs are as the daemon lists them. The numbers are those that `last` takes.
    """
    known = {}
    for job in jobs:
        known[job["id"]] = job
    kept = items()
    rows = []
    for number, item in enumerate(kept, 1):
        if len(rows) == SHOWN or now - item["at"] > MAX_AGE:
            continue
        if item["kind"] == "ask":
            rows.append((f"{number}.", f'You asked "{first_line(item["question"], 60)}"'))
        elif item["id"] in known:
            job = known[item["id"]]
            rows.append((f"{number}.", f"{clean(job['id'])} · {first_line(job['prompt'], 40)} · {_state(job, item['at'])}"))
    return (kept[0]["at"], rows) if rows else None


def run_last(args: list[str], as_json: bool) -> int:
    """last [<number>]: open what the person did last again, or what they did before that."""
    if len(args) > 1 or (args and not args[0].isdecimal()):
        from retep import commands  # It imports this module.

        raise commands.UsageError(USAGE)
    kept = items()
    if as_json:
        print(json.dumps({"items": kept}, indent=2, ensure_ascii=False))
        return 0
    if not kept:
        print("There is nothing to go back to yet. Retep remembers the jobs you start or look at, and what you ask.")
        return 0
    number = int(args[0]) if args else 1
    if not 1 <= number <= len(kept):
        print(f"Retep remembers {len(kept)}: last 1 is the newest.", file=sys.stderr)
        return 1
    item = kept[number - 1]
    if item["kind"] == "job":
        from retep import watchcommand  # It imports what imports this module.

        return watchcommand.run_watch([item["id"]], False)
    from retep import askcommand

    print(f'You asked {age(item["at"], time.time())}: {clean(item["question"])}')
    Console().print(askcommand.render_answer(item["answer"], False))
    return 0


def _state(job: dict, at: float) -> str:
    """Say how a job stands, and whether it ended after the person last saw it."""
    if job["state"] in ("needs_approval", "interrupted"):
        return "needs you"
    if job["state"] == "running":
        return "still at work"
    if job["state"] == "queued":
        return "waits to start"
    said = {"succeeded": "finished", "cancelled": "stopped"}.get(job["state"], "did not finish")
    is_news = job["finished_at"] is not None and job["finished_at"] > at
    return f"{said} while you were away" if is_news else said


def _note(item: dict) -> None:
    if not _is_person():
        return
    kept = [{**item, "at": time.time()}]
    for earlier in items():
        if (earlier["kind"], earlier.get("id"), earlier.get("question")) != (item["kind"], item.get("id"), item.get("question")):
            kept.append(earlier)
    new = _file().with_suffix(".new")
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
            json.dump({"items": kept[:KEPT]}, handle)
        os.replace(new, _file())
    except OSError:
        pass  # What the person asked for still happens.


def _is_person() -> bool:
    """Say whether somebody types, and not an agent or a script."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _file():
    return paths.home() / "last.json"
