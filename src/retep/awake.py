"""Keeps the Mac from sleeping while it is idle, when the person has asked for that.

config.keep_awake is read at every look, so changing it and calling wake() applies it.
"""

import logging
import os
import threading
from collections.abc import Callable
from subprocess import DEVNULL, Popen, TimeoutExpired

import psutil

from retep.config import Config
from retep.jobstore import JobStore

LOOK_SECONDS = 15.0
END_SECONDS = 2.0  # how long a helper may take to end before it is killed

log = logging.getLogger(__name__)


class KeepAwake:
    """Owns the one helper process that holds off sleep."""

    def __init__(
        self,
        jobs: JobStore,
        config: Config,
        on_power: Callable[[], bool],
        start: Callable[[], Popen],
    ):
        """Prepare to hold off sleep: on_power says whether to, and start starts the helper."""
        self._jobs = jobs
        self._config = config
        self._on_power = on_power
        self._start = start
        self._lock = threading.Lock()  # one look at a time
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._helper: Popen | None = None
        self._error: str | None = None
        # Whether a night shift is on, which the person started and so wants the Mac awake for.
        self.night: Callable[[], bool] = lambda: False

    def start(self) -> None:
        """Begin looking every 15 seconds, in the background."""
        self._thread = threading.Thread(target=self._loop, name="retep-awake", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop looking, and end the helper."""
        self._closing.set()
        with self._lock:
            try:
                self._end()
            except Exception:
                # The rest of the daemon still has to close. The helper ends with it.
                log.exception("the helper that holds off sleep could not be ended")
        if self._thread is not None:
            self._thread.join(timeout=END_SECONDS)

    def wake(self) -> None:
        """Look again now."""
        with self._lock:
            # A look after close() would leave a helper that nothing ends.
            if self._closing.is_set():
                return
            try:
                self._look()
            except Exception as error:
                self._report(f"Cannot keep the Mac awake: {error}")

    def state(self) -> dict:
        """Return {"on": bool, "holding": bool, "error": str | None}, without waiting."""
        helper = self._helper
        holding = helper is not None and helper.poll() is None
        return {"on": self._config.keep_awake, "holding": holding, "error": self._error}

    def _loop(self) -> None:
        while not self._closing.is_set():
            self.wake()
            self._closing.wait(LOOK_SECONDS)

    def _look(self) -> None:
        if not self._wanted():
            self._end()
        elif self._helper is None:
            self._helper = self._start()
        elif self._helper.poll() is not None:
            code = self._helper.poll()
            self._helper = self._start()
            # Shown until a helper lasts from one look to the next.
            self._report(f"What holds off sleep ended by itself, with code {code}.")
            return
        self._error = None

    def _wanted(self) -> bool:
        if not self._config.keep_awake:
            return self.night() and self._on_power()
        # Jobs first, because they are reason enough if the power source is unknown.
        if self._jobs.jobs_in(["running"]):
            return True
        return self._on_power()

    def _end(self) -> None:
        helper = self._helper
        if helper is None:
            return
        helper.terminate()
        try:
            helper.wait(timeout=END_SECONDS)
        except TimeoutExpired:
            helper.kill()
            helper.wait(timeout=END_SECONDS)
        self._helper = None

    def _report(self, message: str) -> None:
        # The same trouble comes back every 15 seconds, and is logged only when it changes.
        if message != self._error:
            log.warning(message)
        self._error = message


def is_on_power() -> bool:
    """Say whether the Mac is on power, as one without a battery always is."""
    battery = psutil.sensors_battery()
    if battery is None:
        return True
    return bool(battery.power_plugged)


def start_caffeinate() -> Popen:
    """Start a caffeinate that holds off idle sleep until this process ends."""
    command = ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
    return Popen(command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
