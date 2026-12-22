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
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\bsk-[\w-]{20,}"),
    re.compile(r"\bgh[a-z]_\w{20,}"),
    re.compile(r"\bgithub_pat_\w{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}"),
    re.compile(r"\bAIza[\w-]{35}"),
    re.compile(r"\bxox[a-z]-[\w-]{10,}"),
    re.compile(r"\beyJ[\w-]{10,}\.[\w-]+\.[\w-]+"),
]

# The first group is kept, so the reader can see what was masked.
LABELLED_PATTERNS = [
    re.compile(r"(\bbearer\s+)[\w.~+/=-]{16,}", re.I),
    re.compile(r"(://[^/\s:@]{0,100}:)[^/\s@]+(?=@)"),
    re.compile(
        r"((?:api[_-]?key|access[_-]?key|private[_-]?key|secret|token|passwd|password|credentials?)"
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
