"""Turns what any agent prints into texts and reports that are safe to keep."""

import json

from retep.models import PROFILES, Report
from retep.redact import redact

TEXT_LIMIT = 4000
OUTCOMES = ["done", "blocked", "needs_approval"]
REPORT_FIELDS = {"outcome", "summary", "requested_profile", "reason"}
EXPLAINED_FIELDS = REPORT_FIELDS | {"did", "eli5", "decisions"}
DID_WORDS = 5
MOST_DECISIONS = 5
# How a line starts that holds a piece of a message. Claude Code prints one for every few words,
# and the whole message in a line of its own.
PIECE_START = '{"type":"stream_event",'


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
    """Return the report in an agent's JSON, or None if it is not a valid one.

    It has the four fields of the old form, or those and the explanation, with or without a
    result. What is in a result is for whoever asked for it to check.
    """
    if set(data) not in (REPORT_FIELDS, EXPLAINED_FIELDS, EXPLAINED_FIELDS | {"result"}):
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
    report = Report(data["outcome"], clean(data["summary"]), data["requested_profile"], reason)
    if set(data) == REPORT_FIELDS:
        return report
    if type(data["did"]) is not str or type(data["eli5"]) is not str:
        return None
    decisions = _decisions(data["decisions"])
    if decisions is None:
        return None
    result = data.get("result")
    if result is not None:
        if type(result) is not dict:
            return None
        try:
            result = _clean_value(result)
        except RecursionError:
            return None
    # Clean first, as in bounded.
    report.did = " ".join(clean(data["did"]).split()[:DID_WORDS])
    report.eli5 = clean(data["eli5"])
    report.decisions = decisions
    report.result = result
    return report


def _decisions(value) -> list[dict] | None:
    """Return the first decisions, cleaned, or None if the value is not a list of decisions."""
    if type(value) is not list:
        return None
    decisions = []
    for item in value:
        if type(item) is not dict or set(item) != {"what", "why"}:
            return None
        if type(item["what"]) is not str or type(item["why"]) is not str:
            return None
        decisions.append({"what": clean(item["what"]), "why": clean(item["why"])})
    return decisions[:MOST_DECISIONS]


def _clean_value(value):
    """Return a copy of a JSON value with every text in it cleaned, keys included."""
    if type(value) is str:
        return clean(value)
    if type(value) is dict:
        cleaned = {}
        for key, item in value.items():
            cleaned[clean(key)] = _clean_value(item)
        return cleaned
    if type(value) is list:
        items = []
        for item in value:
            items.append(_clean_value(item))
        return items
    return value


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
