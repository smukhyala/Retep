"""Turns what a message or an event says into plain lines that are safe to print."""

import base64
import binascii
import re
from html.parser import HTMLParser

from retep.render import clean

MAX_LENGTH = 20_000
# Newsletters pad their first line with these.
UNSEEN = " \xa0\u034f\u2007\u200c\u200d"
SILENT = {"script", "style", "head", "title", "template"}
BREAKS = {"br", "p", "div", "tr", "li", "ul", "ol", "table", "blockquote", "h1", "h2", "h3", "h4", "hr", "pre"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._silent: list[str] = []
        self._as_written = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in SILENT:
            self._silent.append(tag)
        elif tag == "body":
            # Whatever was left open before it is over.
            self._silent.clear()
        if tag == "pre":
            self._as_written += 1
        if tag in BREAKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._silent:
            self._silent.remove(tag)
        if tag == "pre":
            self._as_written = max(0, self._as_written - 1)
        if tag in BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._silent:
            return
        if not self._as_written:
            # Line ends and indentation in HTML are only a space.
            data = re.sub(r"[ \t\r\n\f]+", " ", data)
        self.parts.append(data)


def from_html(text: str) -> str:
    """Return the words of a page, without its links and pictures."""
    page = _Page()
    page.feed(text)
    page.close()
    lines = []
    for line in "".join(page.parts).split("\n"):
        lines.append(line.strip(" ").replace("\xa0", " "))
    return "\n".join(lines)


def tidy(text: str) -> str:
    """Return clean lines, without runs of empty ones, cut to MAX_LENGTH."""
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = clean(line).rstrip().rstrip(UNSEEN)
        if line or (lines and lines[-1]):
            lines.append(line)
    result = "\n".join(lines).strip("\n")
    if len(result) > MAX_LENGTH:
        return result[:MAX_LENGTH] + "\n[The rest is left out.]"
    return result


def of_message(payload: dict) -> tuple[str, list[str]]:
    """Return the text of a Gmail payload, and the names of the files attached to it."""
    plain = []
    pages = []
    files = []
    waiting = [payload]
    while waiting:
        part = waiting.pop(0)
        waiting = list(part.get("parts", [])) + waiting
        if part.get("filename"):
            files.append(clean(part["filename"]))
            continue
        kind = part.get("mimeType")
        if kind == "text/plain":
            plain.append(_decode(part))
        elif kind == "text/html":
            pages.append(from_html(_decode(part)))
    text = tidy("\n".join(plain))
    return text or tidy("\n".join(pages)), files


def _decode(part: dict) -> str:
    charset = "utf-8"
    for header in part.get("headers", []):
        if str(header.get("name", "")).lower() == "content-type":
            _, found, rest = str(header.get("value", "")).lower().partition("charset=")
            if found:
                charset = rest.split(";")[0].strip(" \"'")
    data = str(part.get("body", {}).get("data", ""))
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return ""
    try:
        return raw.decode(charset, errors="replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", errors="replace")
