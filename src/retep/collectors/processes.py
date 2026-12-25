"""Running agents and long-running processes."""

import os
import re
from pathlib import Path

import psutil

from retep import discovery, paths
from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact

LONG_RUNNING_SECONDS = 60
# The kernel keeps at least this much of the executable's name.
STORED_NAME_LENGTH = 15
AGENT_NAMES = frozenset(["codex", "claude"])
SHELL_NAMES = frozenset(["sh", "bash", "zsh", "fish", "dash", "csh", "tcsh", "ksh", "login"])
# They only wait, for something else that is shown itself.
WAITING_NAMES = frozenset(["caffeinate", "sleep"])

# A job's processes all descend from `python -m` this module.
SUPERVISOR_MODULE = "retep.supervisor"

# Claude Code's native build runs from a file named after its version, such as
# "2.1.354", so that is the process name the system reports.
CLAUDE_VERSION_NAME = re.compile(r"\d+\.\d+\.\d+")


class ProcessesCollector(MachineCollector):
    """Collects processes whose working folder is in a project, never their arguments."""

    name = "processes"

    def collect(self, context: Context) -> list[Fact]:
        """Return process.running facts. Jobs are listed by status, so not their processes."""
        running = list(psutil.process_iter())
        skipped = _own_pids() | _job_pids(running)
        # Where Retep keeps job worktrees. A process left behind by a job is still there.
        retep_folder = paths.true_path(paths.location())
        facts = []
        counts = {}
        for process in running:
            if process.pid in skipped:
                continue
            # Only the name, pid, start time and folder are ever asked for. For a
            # long name, psutil reads the command line itself and may return
            # argv[0], arguments included, so only the start of the name is stored.
            try:
                name = process.name()
                agent = agent_for(name)
                if _is_excluded(name):
                    continue
                started_at = process.create_time()
                if agent is None and context.now - started_at < LONG_RUNNING_SECONDS:
                    continue
                folder = process.cwd()
            except (psutil.Error, OSError):
                continue
            if not folder or paths.is_inside(Path(folder), retep_folder):
                continue
            project = discovery.project_for(Path(folder), context.projects)
            if project is None:
                continue
            if discovery.is_excluded(Path(folder), project, context.config):
                continue
            if _is_retep(process, name):
                continue
            counts[project.id] = counts.get(project.id, 0) + 1
            value = {
                "name": name[:STORED_NAME_LENGTH],
                "pid": process.pid,
                "started_at": started_at,
                "folder": folder,
                "agent": agent,
            }
            fact = Fact(
                id=f"process.running:{project.id}:{counts[project.id]}",
                project_id=project.id,
                collector=self.name,
                kind="process.running",
                value=value,
                source=f"process {process.pid}",
                observed_at=context.now,
            )
            facts.append(fact)
        return facts


def _own_pids() -> set[int]:
    """Return Retep's own process and everything it started."""
    pids = {os.getpid()}
    try:
        for child in psutil.Process().children(recursive=True):
            pids.add(child.pid)
    except psutil.Error:
        pass
    return pids


def _job_pids(running: list[psutil.Process]) -> set[int]:
    """Return every job supervisor and everything it started.

    A supervisor outlives the daemon that started it, and a job in a folder without a
    repository runs in the project itself, so neither of the other rules covers these.
    """
    pids = set()
    for process in running:
        try:
            if not process.name().lower().startswith("python"):
                continue
            if not _runs_supervisor(process):
                continue
            pids.add(process.pid)
            for child in process.children(recursive=True):
                pids.add(child.pid)
        except (psutil.Error, OSError):
            continue
    return pids


def _runs_supervisor(process: psutil.Process) -> bool:
    """Say whether an interpreter was started with `-m` and the supervisor's module.

    Flags may come first, as in `python -P -m retep.supervisor`. The arguments are
    compared here and not kept.
    """
    command = process.cmdline()
    for index in range(1, len(command) - 1):
        if command[index] == "-m":
            return command[index + 1] == SUPERVISOR_MODULE
        # A script's name: what follows belongs to the script, not the interpreter.
        if not command[index].startswith("-"):
            return False
    return False


def agent_for(name: str) -> str | None:
    """Return the agent that a process of this name is, if any."""
    if name in AGENT_NAMES:
        return name
    if CLAUDE_VERSION_NAME.fullmatch(name):
        return "claude"
    return None


def _is_excluded(name: str) -> bool:
    """Shells, waiting and helper processes, and other Retep processes are not work."""
    if name.removeprefix("-") in SHELL_NAMES or name in WAITING_NAMES:
        return True
    if "helper" in name.lower():
        return True
    return name == "retep"


def _is_retep(process: psutil.Process, name: str) -> bool:
    """Say whether a process is Retep, or the uv that launched it.

    The system names a script after its interpreter, so the script's path is compared
    here. It is not kept, and no other argument is looked at.
    """
    try:
        if name == "uv":
            for child in process.children():
                if _runs_retep(child):
                    return True
            return False
        return name.lower().startswith("python") and _runs_retep(process)
    except (psutil.Error, OSError):
        return False


def _runs_retep(process: psutil.Process) -> bool:
    script = process.cmdline()[1:2]
    return bool(script) and os.path.basename(script[0]) == "retep"


register(ProcessesCollector())
