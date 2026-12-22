"""Tasks and headings from known documents."""

from retep.collectors.base import Context, ProjectCollector, register
from retep.models import Fact, Project


class DocsCollector(ProjectCollector):
    """Collects unchecked tasks and headings from the five known files."""

    name = "docs"

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's docs.* facts."""
        raise NotImplementedError


register(DocsCollector())
