"""Reads meeting notes from Granola's official API, with a key the person makes there.

Described at https://docs.granola.ai/introduction. Every request is a GET.
"""

from datetime import UTC, datetime

import httpx

from retep import plaintext

API = "https://public-api.granola.ai/v1"
TIMEOUT = 15.0
DAYS = 30
MAX_PAGES = 4
PAGE = 30  # the most that Granola gives at once


class GranolaError(Exception):
    """Granola cannot be read. The message is one line, and never holds the key."""


class Granola:
    """One person's notes."""

    def __init__(self, key: str):
        headers = {"Authorization": f"Bearer {key}"}
        self._connection = httpx.Client(headers=headers, timeout=TIMEOUT)

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()

    def notes(self, now: float) -> list[dict]:
        """Return the id, title and time of the last month's notes, newest first."""
        after = datetime.fromtimestamp(now - DAYS * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        asked = {"created_after": after, "page_size": PAGE}
        found = []
        for _ in range(MAX_PAGES):
            answer = self._get("/notes", asked)
            for note in answer["notes"]:
                found.append(_heading(note))
            if not answer.get("hasMore") or not answer.get("cursor"):
                break
            asked = {**asked, "cursor": answer["cursor"]}
        return found

    def note(self, note_id: str) -> dict:
        """Return one note with its summary and who was there. The transcript is not asked for."""
        answer = self._get(f"/notes/{note_id}", {})
        people = []
        for person in answer.get("attendees") or []:
            people.append(str(person.get("name") or person.get("email") or ""))
        text = str(answer.get("summary_markdown") or answer.get("summary_text") or "")
        return {**_heading(answer), "people": people, "text": plaintext.tidy(text)}

    def _get(self, path: str, params: dict) -> dict:
        try:
            response = self._connection.get(API + path, params=params)
        except httpx.HTTPError as error:
            raise GranolaError(f"Granola cannot be reached ({type(error).__name__}).") from None
        if response.status_code in (401, 403):
            raise GranolaError("Granola does not accept the key. Make one in Granola: Connect, Personal API keys.")
        if response.status_code == 404:
            raise GranolaError("Granola does not have this note any more.")
        if response.status_code == 429:
            raise GranolaError("Granola asks to slow down. Try again in a minute.")
        if response.status_code != 200:
            raise GranolaError(f"Granola answered with HTTP {response.status_code}.")
        try:
            data = response.json()
        except ValueError:
            data = None
        if type(data) is not dict:
            raise GranolaError("Granola gave an answer that Retep does not understand.")
        return data


def _heading(note: dict) -> dict:
    return {
        "id": str(note["id"]),
        "title": str(note.get("title") or "(no title)"),
        "at": datetime.fromisoformat(note["created_at"]).timestamp(),
    }
