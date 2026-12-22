"""The only place that runs git."""

import os
import subprocess
from pathlib import Path

from retep.redact import redact

# These would make git look at a repository other than the one at the given path.
REPOSITORY_VARIABLES = ["GIT_COMMON_DIR", "GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"]


class GitError(Exception):
    """A git command failed or timed out. The message is one line, fit to show."""


def run_git(path: Path, args: list[str], timeout: float = 10) -> str:
    """Run a read-only git command in path and return its output unchanged."""
    # A repository's own configuration can name a program for git to run as fsmonitor.
    command = ["git", "-c", "core.fsmonitor=false", "-C", str(path)]
    command.extend(args)
    environment = dict(os.environ)
    for name in REPOSITORY_VARIABLES:
        environment.pop(name, None)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["LC_ALL"] = "C"
    try:
        result = subprocess.run(
            command,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise GitError(f"git {args[0]} timed out after {timeout:g} s") from error
    except OSError as error:
        raise GitError(f"git could not be started: {error}") from error
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        reason = f"exit code {result.returncode}"
        if lines:
            reason = redact(lines[0])
        raise GitError(f"git {args[0]} failed: {reason}")
    return result.stdout
