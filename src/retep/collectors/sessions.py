"""Codex and Claude sessions."""

from pathlib import Path

from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact


def session_dirs(codex_home: Path, claude_home: Path, since: float) -> list[Path]:
    """Return the working folders of sessions active since a time, without duplicates."""
    raise NotImplementedError


class SessionsCollector(MachineCollector):
    """Collects the folder and last activity of agent sessions."""

    name = "sessions"

    def collect(self, context: Context) -> list[Fact]:
        """Return session.recent facts."""
        raise NotImplementedError


register(SessionsCollector())
