"""Shares refreshes between callers, and repeats them in the background."""

import logging
import threading

from retep import refresh
from retep.collectors import sessions
from retep.config import Config
from retep.store import Store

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

    def _perform(self, current: _Run) -> None:
        try:
            # An old session still marks its folder as a project, so there is no time limit.
            codex_home, claude_home = sessions.homes()
            folders = sessions.session_dirs(codex_home, claude_home, 0.0)
            refresh.refresh(self._config, self._store, folders)
        except Exception as error:
            log.exception("refresh failed")
            current.error = error
        finally:
            with self._lock:
                self._current = None
            current.done.set()


def refresh_loop(refresher: Refresher, config: Config, stop: threading.Event) -> None:
    """Refresh now and then every refresh_seconds until told to stop."""
    while not stop.is_set():
        try:
            refresher.run()
        except Exception:
            pass  # Already logged. The next round tries again.
        stop.wait(config.refresh_seconds)
