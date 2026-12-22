"""Turns what any agent prints into texts and reports that are safe to keep."""

import json

from retep.models import PROFILES, Report
from retep.redact import redact

TEXT_LIMIT = 4000
OUTCOMES = ["done", "blocked", "needs_approval"]
REPORT_FIELDS = {"outcome", "summary", "requested_profile", "reason"}


def parse_object(text: str) -> dict:
    """Return the JSON object in a text, or an empty one."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    if type(data) is not dict:
        return {}
    return data


def parse_report(data: dict) -> Report | None:
    """Return the report in an agent's JSON, or None if it is not a valid one."""
    if set(data) != REPORT_FIELDS:
        return None
    if data["outcome"] not in OUTCOMES or type(data["summary"]) is not str:
        return None
    if data["requested_profile"] is not None and data["requested_profile"] not in PROFILES:
        return None
    reason = data["reason"]
    if reason is not None:
        if type(reason) is not str:
            return None
        reason = clean(reason)
    return Report(data["outcome"], clean(data["summary"]), data["requested_profile"], reason)


def clean(text: str) -> str:
    """Return a text redacted. A text that is not a string raises TypeError."""
    # JSON can name half a character, which neither a file nor the database accepts.
    return redact(text).encode("utf-8", "replace").decode("utf-8")


def bounded(text: str) -> str:
    """Return the start of a text, cleaned. A text that is not a string raises TypeError."""
    # Clean first: cutting could leave part of a secret that no longer looks like one.
    return clean(text)[:TEXT_LIMIT]


def message_text(text: str) -> str:
    """Return what the agent said. Its report is JSON, so only the words in it are kept."""
    if type(text) is str:
        report = parse_report(parse_object(text))
        if report is not None:
            text = report.summary
            if report.reason:
                text = f"{text}\nReason: {report.reason}"
    return bounded(text)
