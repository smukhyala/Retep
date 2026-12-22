"""Recently changed files and outputs."""

from retep.collectors.base import Context, ProjectCollector, register
from retep.models import Fact, Project


class FilesCollector(ProjectCollector):
    """Collects names and times of recent files, never contents."""

    name = "files"

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's files.* facts."""
        raise NotImplementedError


register(FilesCollector())
