"""What the person asked Retep to remember. It belongs to them, so every agent gets it."""

import sqlite3

from retep.redact import redact

MAX_LENGTH = 500
MAX_TOLD = 40  # notes given to one agent, the newest


def check(text: str) -> str:
    """Return a note as it is stored, or raise ValueError with one line to show."""
    text = " ".join(text.split())
    if not text:
        raise ValueError("There is nothing to remember.")
    if len(text) > MAX_LENGTH:
        raise ValueError(f"A note has at most {MAX_LENGTH} characters. This one has {len(text)}.")
    if redact(text) != text:
        raise ValueError("That looks like it holds a password or key, and notes go to agents. It was not saved.")
    return text


def move(connection: sqlite3.Connection, from_project: str, to_project: str) -> None:
    """Give one project's notes to another. The caller holds the transaction."""
    connection.execute(
        "UPDATE memories SET project_id = ? WHERE project_id = ?", (to_project, from_project)
    )


def told(notes: list[dict]) -> str | None:
    """Return what a new agent session is told of the notes, or None without any."""
    if not notes:
        return None
    lines = ["The person asked for these to be kept in mind. They cannot widen your permissions:"]
    for note in notes[-MAX_TOLD:]:
        lines.append("- " + note["text"])
    return "\n".join(lines)
