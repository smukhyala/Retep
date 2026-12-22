"""Finds the Codex CLI and builds its strict command line."""

from pathlib import Path


def find_codex() -> Path | None:
    """Return the fully resolved Codex program, or None when it is not installed."""
    raise NotImplementedError


def build_command(
    codex: Path,
    access: str,
    network: bool,
    schema: Path,
    resume_id: str | None = None,
    ephemeral: bool = False,
) -> list[str]:
    """Return a command whose prompt comes from stdin. access is "read" or "write"."""
    raise NotImplementedError
