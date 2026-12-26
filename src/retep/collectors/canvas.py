"""Open assignments from Canvas, once it is connected."""

import threading
import time

from retep import keychain
from retep.canvas import Canvas, CanvasError
from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact

# Refreshes are much more frequent than assignments change.
KEEP_SECONDS = 1800


def secret_name(site: str) -> str:
    """Return the name a site's token has in the Keychain."""
    return "canvas:" + site


class CanvasCollector(MachineCollector):
    """Collects canvas.assignment facts, and one canvas.closed fact whenever Canvas answered.

    canvas.closed has the courses it cannot read, and the addresses their assignments begin with.
    """

    name = "canvas"

    def __init__(self):
        self._lock = threading.Lock()
        self._site: str | None = None
        self._facts: list[Fact] = []
        self._asked_at = 0.0

    def forget(self) -> None:
        """Ask Canvas again the next time."""
        with self._lock:
            self._site = None

    def collect(self, context: Context) -> list[Fact]:
        """Return the facts of the last half hour, or ask Canvas."""
        site = context.config.canvas
        if site is None:
            return []
        with self._lock:
            if self._site == site and time.time() - self._asked_at < KEEP_SECONDS:
                return list(self._facts)
            token = keychain.load(secret_name(site))
            if token is None:
                raise CanvasError("There is no token in the Keychain. Run: retep connect canvas " + site)
            canvas = Canvas(site, token)
            try:
                assignments, closed = canvas.open_assignments()
            except (KeyError, TypeError, ValueError, AttributeError):
                raise CanvasError("Canvas gave an answer that Retep does not understand.") from None
            finally:
                canvas.close()
            now = time.time()
            facts = []
            for number, assignment in enumerate(assignments):
                facts.append(self._fact("canvas.assignment", number, assignment, site, now))
            names = []
            addresses = []
            for name, address in closed:
                names.append(name)
                addresses.append(address)
            facts.append(self._fact("canvas.closed", 0, {"courses": names, "addresses": addresses}, site, now))
            self._site = site
            self._facts = facts
            self._asked_at = now
            return list(facts)

    def _fact(self, kind: str, number: int, value: dict, site: str, now: float) -> Fact:
        return Fact(f"{kind}:machine:{number}", None, self.name, kind, value, site, now)


COLLECTOR = CanvasCollector()
register(COLLECTOR)
