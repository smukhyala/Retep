"""Recognises secret file names and masks secrets in text."""

import re
from fnmatch import fnmatchcase

MASK = "[redacted]"

SECRET_NAMES = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_*",
    "*credential*",
    "*secret*",
    "*token*",
]

# Whole matches are replaced.
KEY_PATTERNS = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
        re.S,
    ),
    re.compile(r"\bsk-[\w-]{20,}"),
    re.compile(r"\b[sr]k_(?:live|test)_\w{10,}"),
    re.compile(r"\bglpat-[\w-]{15,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\bhooks\.slack\.com/services/[\w/-]+"),
    re.compile(r"\bgh[a-z]_\w{20,}"),
    re.compile(r"\bgithub_pat_\w{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}"),
    re.compile(r"\bAIza[\w-]{35}"),
    re.compile(r"\bxox[a-z]-[\w-]{10,}"),
    re.compile(r"\bya29\.[\w-]{20,}"),
    re.compile(r"(?<![\w/])1//0[\w-]{20,}"),
    re.compile(r"\bGOCSPX-[\w-]{20,}"),
    re.compile(r"\bSG\.[\w-]{16,}\.[\w-]{16,}"),
    re.compile(r"\b(?:whsec|xai|lin_api|pypi|dop_v1)[_-][\w-]{20,}"),
    # Canvas.
    re.compile(r"\b\d{1,6}~[A-Za-z0-9]{40,}"),
]

# The first group is kept, so the reader can see what was masked.
LABELLED_PATTERNS = [
    # A JSON web token. Only the start of a run of these characters is tried, and only if two
    # more parts follow, because trying each "eyJ" in a long run would take quadratic time.
    re.compile(
        r"(?<![\w-])(?=[\w-]+\.[\w-]+\.[\w-])([\w-]*?)\beyJ[\w-]{10,}\.[\w-]+\.[\w-]+"
    ),
    re.compile(r"(\bbearer\s+)[\w.~+/=-]{16,}", re.I),
    re.compile(r"(\bauthorization[\"']?\s*[:=]\s*[\"']?basic\s+)[\w+/=-]+", re.I),
    # Up to the last "@", because a password may contain one.
    re.compile(r"(://[^/\s:@]{0,100}:)[^/\s]+(?=@)"),
    # An address with a token alone in front of the "@".
    re.compile(r"(://)[\w.~-]{20,}(?=@)"),
    # Only with a digit, so that "--token option" stays.
    re.compile(r"(--[\w-]{0,40}(?:api-key|token|secret|password)[ \t]+)(?=[^\s\d]{0,200}\d)[^\s-]\S{5,}", re.I),
    re.compile(r"(_pass[ \t]*=[ \t]*)\S+", re.I),
    re.compile(
        r"((?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|passwd|password|passphrase|credentials?)"
        r"(?:[_-][\w-]{0,40})?[\"']?[ \t]*[:=][ \t]*)"
        r"(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)",
        re.I,
    ),
]


def is_secret_name(name: str) -> bool:
    """Say whether a file name looks like it holds secrets."""
    lowered = name.lower()
    for pattern in SECRET_NAMES:
        if fnmatchcase(lowered, pattern):
            return True
    return False


def redact(text: str) -> str:
    """Replace likely secrets with "[redacted]". Give it plain values, not serialized JSON."""
    for pattern in KEY_PATTERNS:
        text = pattern.sub(MASK, text)
    for pattern in LABELLED_PATTERNS:
        text = pattern.sub(r"\g<1>" + MASK, text)
    return text


def redact_value(value):
    """Return a copy of a JSON value with every string redacted. Keys are left alone."""
    if type(value) is str:
        return redact(value)
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            result[key] = redact_value(item)
        return result
    if type(value) in (list, tuple):
        items = []
        for item in value:
            items.append(redact_value(item))
        return items
    return value
