"""Running agents and long-running processes."""

from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact


class ProcessesCollector(MachineCollector):
    """Collects processes whose working folder is in a project, never their arguments."""

    name = "processes"

    def collect(self, context: Context) -> list[Fact]:
        """Return process.running facts."""
        raise NotImplementedError


register(ProcessesCollector())
