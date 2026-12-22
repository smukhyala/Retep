"""Turns daemon answers into terminal output."""

from rich.console import RenderableType


def render_status(view: dict, now: float) -> RenderableType:
    """Lay out a GET /status answer."""
    raise NotImplementedError


def render_explanation(result: dict, view: dict) -> RenderableType:
    """Lay out a POST /explain answer as a separate Inferred section, beside its status view."""
    raise NotImplementedError
