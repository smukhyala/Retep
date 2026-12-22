"""Runs jobs with the Codex CLI."""

from pathlib import Path

from retep.agents.base import Agent, Launch, LaunchRequest, ParsedEvent, register
from retep.models import Report


class CodexAgent(Agent):
    """Runs Codex under a strict permission profile, without the personal configuration."""

    name = "codex"

    def available(self) -> str | None:
        """Return None, or one line saying that Codex is not installed."""
        raise NotImplementedError

    def launch(self, request: LaunchRequest) -> Launch:
        """Return the Codex command and environment for one attempt."""
        raise NotImplementedError

    def read_line(self, line: str) -> list[ParsedEvent]:
        """Return the events in one line of Codex's JSON output."""
        raise NotImplementedError

    def session_id(self, line: str) -> str | None:
        """Return the thread ID if this line starts the thread."""
        raise NotImplementedError

    def report(self, output: Path) -> Report | None:
        """Return the report in Codex's last message, or None without a valid one."""
        raise NotImplementedError


register(CodexAgent())
