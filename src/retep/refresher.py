"""Shares refreshes between callers, and repeats them in the background."""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from retep import refresh
from retep.collectors import sessions
from retep.config import Config
from retep.store import Store

# How long a request waits for a look at the folders. A client waits 10 seconds for its answer.
LOOK_SECONDS = 8

log = logging.getLogger(__name__)


class _Run:
    """One refresh, which any number of callers may wait for."""

    def __init__(self):
        self.done = threading.Event()
        self.error: Exception | None = None


class Refresher:
    """Runs refreshes one at a time and lets callers share them."""

    def __init__(self, store: Store, config: Config):
        self._store = store
        self._config = config
        self._lock = threading.Lock()
        self._current: _Run | None = None
        self._looking: threading.Event | None = None  # set when the look in progress is over
        self._first_look = threading.Event()  # set when projects were looked for since the start

    def running(self) -> bool:
        """Say whether a refresh is in progress."""
        with self._lock:
            return self._current is not None

    def run(self, after_now: bool = False) -> None:
        """Refresh and wait, joining a run in progress.

        With after_now, a run that had already started is waited out first, so the
        result includes changes made before this call.
        """
        with self._lock:
            earlier = self._current
        if after_now and earlier is not None:
            earlier.done.wait()
        with self._lock:
            current = self._current
            owner = current is None
            if owner:
                current = _Run()
                self._current = current
        if owner:
            self._perform(current)
        else:
            current.done.wait()
        if current.error is not None:
            raise current.error

    def wait_for_first_look(self) -> bool:
        """Wait until projects were looked for once since the start, also if that failed.

        Returns False if it is not over after LOOK_SECONDS. It goes on then.
        """
        if not self._first_look.is_set() and not self.running():
            self._begin_look()
        return self._first_look.wait(LOOK_SECONDS)

    def look(self, is_known: Callable[[], bool]) -> bool:
        """Look for projects now, for one that is not known. Collects nothing, unlike run().

        Shares a look in progress. That may have begun before the project was there, so if it did
        not find it, one more is shared by all who wait. Returns False if this is not over after
        LOOK_SECONDS. It goes on then.
        """
        end = time.monotonic() + LOOK_SECONDS
        with self._lock:
            earlier = self._looking
        if earlier is not None:
            if not earlier.wait(LOOK_SECONDS):
                return False
            if is_known():
                return True
        return self._begin_look().wait(max(0, end - time.monotonic()))

    def _begin_look(self) -> threading.Event:
        """Start a look unless one is in progress, and return what is set when it is over."""
        with self._lock:
            if self._looking is None:
                self._looking = threading.Event()
                threading.Thread(target=self._look, args=(self._looking,), daemon=True).start()
            return self._looking

    def _look(self, over: threading.Event) -> None:
        try:
            refresh.find_projects(self._config, self._store, _session_folders())
        except Exception:
            log.exception("the look for projects failed")
        finally:
            with self._lock:
                self._looking = None
            self._first_look.set()
            over.set()

    def _perform(self, current: _Run) -> None:
        try:
            refresh.refresh(self._config, self._store, _session_folders(), self._first_look.set)
        except Exception as error:
            log.exception("refresh failed")
            current.error = error
        finally:
            self._first_look.set()
            with self._lock:
                self._current = None
            current.done.set()


def _session_folders() -> list[Path]:
    """Return the folders of all sessions. Also an old one marks its folder as a project."""
    codex_home, claude_home = sessions.homes()
    return sessions.session_dirs(codex_home, claude_home, 0.0)


def refresh_loop(refresher: Refresher, config: Config, stop: threading.Event) -> None:
    """Refresh now and then every refresh_seconds until told to stop."""
    while not stop.is_set():
        try:
            refresher.run()
        except Exception:
            pass  # Already logged. The next round tries again.
        stop.wait(config.refresh_seconds)
