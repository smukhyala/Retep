"""Reads one job file. What it says is data: nothing in it is run or used as a path."""

import json
import re
from dataclasses import dataclass

from retep.models import JobRequest

ORIGIN = "icloud"  # of every job that a job file makes
SUBMISSION_PREFIX = "icloud:"  # before a file's ID, in the database
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{8,64}")
PHONE_PROFILES = ["read", "edit"]
LONGEST_PROMPT = 20_000  # characters


@dataclass
class Submit:
    """Asks for a job."""

    id: str  # as in the file
    request: JobRequest  # with ORIGIN, and SUBMISSION_PREFIX + id as its submission_id


@dataclass
class Cancel:
    """Asks for a job to be stopped, or never to start."""

    id: str  # of this file, not of what it cancels
    target: str  # a submission's ID, as in its file, or a job's ID


class InboxFileError(ValueError):
    """A job file makes no sense. The message is one line to show.

    id is the file's ID if that much is valid. The file can then be refused under it.
    """

    def __init__(self, message: str, id: str | None = None):
        super().__init__(message)
        self.id = id


def parse(text: str) -> Submit | Cancel:
    """Return what a job file asks for. Raises InboxFileError."""
    data = _decode(text)
    file_id = data.get("id")
    if type(file_id) is not str or not ID_PATTERN.fullmatch(file_id):
        raise InboxFileError("id must be 8 to 64 letters, digits, dashes or underscores.")
    try:
        version = data.get("version")
        # true is equal to 1, so the type is checked too.
        if version != "1" and (type(version) is not int or version != 1):
            raise InboxFileError("version must be 1.")
        action = data.get("action")
        if action == "submit":
            return Submit(file_id, _request(data, SUBMISSION_PREFIX + file_id))
        if action == "cancel":
            return Cancel(file_id, _required(data, "job").strip())
        raise InboxFileError('action must be "submit" or "cancel".')
    except InboxFileError as error:
        raise InboxFileError(str(error), file_id) from error


def _decode(text: str) -> dict:
    try:
        data = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError) as error:
        raise InboxFileError("It is not valid JSON.") from error
    if type(data) is not dict:
        raise InboxFileError("It is not a JSON object.")
    return data


def _request(data: dict, submission_id: str) -> JobRequest:
    project = _required(data, "project").strip()
    prompt = _required(data, "prompt")
    if len(prompt) > LONGEST_PROMPT:
        raise InboxFileError(f"prompt is longer than {LONGEST_PROMPT:,} characters.")
    profile = _optional(data, "profile") or "edit"
    if profile not in PHONE_PROFILES:
        raise InboxFileError('profile must be "edit" or "read".')
    return JobRequest(
        project=project,
        prompt=prompt,
        profile=profile,
        agent=_name(data, "agent"),
        from_ref=_name(data, "from"),
        origin=ORIGIN,
        submission_id=submission_id,
    )


def _required(data: dict, name: str) -> str:
    """Return a field that must be there and say something."""
    value = _text(data, name)
    if value is None or not value.strip():
        raise InboxFileError(f"{name} is missing.")
    return value


def _optional(data: dict, name: str) -> str | None:
    """Return a field without the space around it. A Shortcut sends an empty one for none."""
    value = _text(data, name)
    if value is None:
        return None
    return value.strip() or None


def _name(data: dict, name: str) -> str | None:
    """Return an optional name of something, which must not pass for a command's option."""
    value = _optional(data, name)
    if value is not None and value.startswith("-"):
        raise InboxFileError(f'{name} must not start with "-".')
    return value


def _text(data: dict, name: str) -> str | None:
    value = data.get(name)
    if value is None:
        return None
    if type(value) is not str:
        raise InboxFileError(f"{name} must be text.")
    # JSON can spell half of a character pair, which no database or file takes.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InboxFileError(f"{name} holds characters that are not text.") from error
    if "\0" in value:
        raise InboxFileError(f"{name} holds characters that are not text.")
    return value
