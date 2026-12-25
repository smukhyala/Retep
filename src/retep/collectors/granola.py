"""Titles of recent meeting notes in Granola. What a note says is asked for when it is opened."""

import hashlib
import re
import threading
import time

from retep import keychain
from retep.collectors.base import Context, MachineCollector, register
from retep.granola import Granola, GranolaError
from retep.models import Fact

SECRET = "granola"
KEEP_SECONDS = 600


class GranolaCollector(MachineCollector):
    """Collects granola.note facts: ref, id, title, at. ref is what the person types."""

    name = "granola"

    def __init__(self):
        self._lock = threading.Lock()
        self._facts: list[Fact] = []
        self._asked_at: float | None = None

    def forget(self) -> None:
        """Ask Granola again the next time."""
        with self._lock:
            self._asked_at = None

    def collect(self, context: Context) -> list[Fact]:
        """Return the facts of the last ten minutes, or ask Granola."""
        if not context.config.granola:
            return []
        with self._lock:
            now = time.time()
            if self._asked_at is not None and now - self._asked_at < KEEP_SECONDS:
                return list(self._facts)
            key = keychain.load(SECRET)
            if key is None:
                raise GranolaError("There is no key in the Keychain. Run: retep connect granola")
            granola = Granola(key)
            try:
                notes = granola.notes(now)
            except (KeyError, TypeError, ValueError, AttributeError):
                raise GranolaError("Granola gave an answer that Retep does not understand.") from None
            finally:
                granola.close()
            facts = []
            for number, note in enumerate(notes):
                # It goes into an address later.
                if re.fullmatch(r"\w+", note["id"], re.ASCII) is None:
                    continue
                ref = hashlib.sha256(note["id"].encode()).hexdigest()[:6]
                value = {"ref": ref, **note}
                facts.append(Fact(f"granola.note:machine:{number}", None, self.name, "granola.note", value, "Granola", now))
            self._facts = facts
            self._asked_at = now
            return list(facts)


COLLECTOR = GranolaCollector()
register(COLLECTOR)
