"""Git facts."""

from retep.collectors.base import Context, ProjectCollector, register
from retep.models import Fact, Project


class GitCollector(ProjectCollector):
    """Collects branch, changes, commits and active worktrees."""

    name = "git"

    def collect(self, project: Project, context: Context) -> list[Fact]:
        """Return the project's git.* facts."""
        raise NotImplementedError


register(GitCollector())
