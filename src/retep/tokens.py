"""Counts of the tokens that agents use, and reading them from files that still grow."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

UNKNOWN_FORM = "The vendor gave a token count in a form that Retep does not know."
# Far more than any agent can use, and far less than the database can hold.
LIMIT = 10**15


@dataclass(frozen=True)
class Tokens:
    """What an agent used. cached is input that the vendor read from its cache, new all the rest."""

    new: int = 0
    cached: int = 0


def add(counts: list[Tokens]) -> Tokens:
    """Return the sum of some counts. Raises ValueError if it is above LIMIT."""
    new = 0
    cached = 0
    for count in counts:
        new += count.new
        cached += count.cached
    if new > LIMIT or cached > LIMIT:
        raise ValueError(UNKNOWN_FORM)
    return Tokens(new, cached)


def minus(total: Tokens, earlier: Tokens) -> Tokens:
    """Return what was used since an earlier total, never below 0."""
    return Tokens(max(total.new - earlier.new, 0), max(total.cached - earlier.cached, 0))


def short(number: int) -> str:
    """Return a number of tokens in a few characters, such as 950, 64k or 1.2M."""
    if number < 1000:
        return str(number)
    thousands = (number + 500) // 1000
    if thousands < 1000:
        return f"{thousands}k"
    millions, tenths = divmod((number + 50_000) // 100_000, 10)
    if tenths == 0:
        return f"{millions}M"
    return f"{millions}.{tenths}M"


def numbers(usage, names: list[str]) -> list[int]:
    """Return these fields of a vendor's usage. Raises ValueError unless each is a whole number up to LIMIT."""
    if type(usage) is not dict:
        raise ValueError(UNKNOWN_FORM)
    found = []
    for name in names:
        if type(usage.get(name)) is not int or not 0 <= usage[name] <= LIMIT:
            raise ValueError(UNKNOWN_FORM)
        found.append(usage[name])
    return found


class NewLines:
    """Reads the lines that were added to a file since the last time."""

    def __init__(self, file: Path):
        self._file = file
        self._position = 0
        self._identity: tuple | None = None  # of the file that the position is in

    def read(self, ended: bool = False) -> Iterator[bytes]:
        """Yield each new line. The last one may be unfinished, and waits unless ended is true."""
        with open(self._file, "rb") as handle:
            about = os.fstat(handle.fileno())
            identity = (about.st_dev, about.st_ino)
            if identity != self._identity or about.st_size < self._position:
                self._position = 0  # It is another file now, or was begun again.
            self._identity = identity
            handle.seek(self._position)
            for line in handle:
                if not line.endswith(b"\n") and not ended:
                    return
                self._position += len(line)
                yield line
