"""Finds Claude Code and builds its strict command line.

Claude Code confines commands with a sandbox, and its own file tools with permission rules.
Both are set here, because neither covers the other.
"""

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

READING_TOOLS = ["Bash", "Read", "Glob", "Grep"]
WRITING_TOOLS = ["Edit", "Write"]

# What programs of the system need. Everything else is closed unless it is named.
SYSTEM_FOLDERS = [
    "/usr/bin",
    "/usr/lib",
    "/usr/libexec",
    "/usr/sbin",
    "/usr/share",
    "/bin",
    "/sbin",
    "/dev",
    "/System",
    "/Library/Apple",
    "/Library/Developer/CommandLineTools",
    "/Library/Frameworks",
    "/private/etc/ssl",
    "/private/var/db/timezone",
    "/private/var/select",
]
# The limits were tried with this version. An older one ignores settings it does not know.
OLDEST = (2, 1, 355)
NO_VERSION = "Claude Code does not say its version."
# These would let a command send messages to the running session.
HIDDEN_VARIABLES = ["CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET"]


def find_claude() -> Path | None:
    """Return the fully resolved Claude Code program, or None when it is not installed."""
    found = shutil.which("claude")
    if found is None:
        # The background service may have a shorter PATH than a shell.
        found = shutil.which("claude", path=str(Path.home() / ".local" / "bin"))
    if found is None:
        return None
    return Path(found).resolve()


def version_problem(claude: Path, read: Callable[[list[str]], str] | None = None) -> str | None:
    """Return one line if this program is too old to keep to the limits, or None.

    read runs a command and returns what it printed, for a caller with a time limit of its own.
    """
    needed = ".".join(str(part) for part in OLDEST)
    try:
        answer = (read or _read_version)([str(claude), "--version"])
    except (OSError, subprocess.SubprocessError):
        return NO_VERSION
    found = re.match(r"(\d+)\.(\d+)\.(\d+)\b", answer)
    if found is None:
        return NO_VERSION
    if (int(found[1]), int(found[2]), int(found[3])) < OLDEST:
        return f"Claude Code {found[0]} is too old. Retep needs {needed} or newer."
    return None


def _read_version(command: list[str]) -> str:
    return subprocess.run(command, capture_output=True, text=True, timeout=20).stdout


def build_command(
    claude: Path, writes: bool, settings: dict, schema: str, resume_id: str | None, model: str | None = None
) -> list[str]:
    """Return a command whose prompt comes from stdin. schema is the JSON Schema itself."""
    if resume_id is not None and (resume_id == "" or resume_id.startswith("-")):
        raise ValueError(f'"{resume_id}" is not a session ID.')
    tools = list(READING_TOOLS)
    if writes:
        tools.extend(WRITING_TOOLS)
    command = [
        str(claude),
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        # Only these tell what a message put out before the whole run is over.
        "--include-partial-messages",
        # Without these, the person's and the project's own settings, hooks and servers would
        # count, and hooks and servers run outside the sandbox.
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--tools",
        ",".join(tools),
        "--permission-prompts",
        "none",
        "--settings",
        json.dumps(settings),
        "--json-schema",
        schema,
    ]
    if model is not None:
        command.append("--model")
        command.append(model)
    if resume_id is not None:
        command.append("--resume")
        command.append(resume_id)
    return command


def build_settings(
    workspace: Path,
    writes: bool,
    network: bool,
    readable: list[Path],
    writable: list[Path],
    protected: list[Path],
    denied: list[Path],
) -> dict:
    """Return the settings that confine Claude Code to a workspace.

    readable and writable are further folders for commands. What is protected can be read but
    not written, and nothing can open what is denied.
    """
    open_paths = list(SYSTEM_FOLDERS)
    for folder in [workspace, *readable, *writable]:
        open_paths.append(str(folder))
    closed = ["/"]
    rules = []
    for path in denied:
        closed.append(str(path))
        # Two slashes mean the root of the disk. This closes writing as well.
        rules.append(f"Read(/{path})")
        rules.append(f"Read(/{path}/**)")
    unwritable = []
    for path in protected:
        unwritable.append(str(path))
        rules.append(f"Edit(/{path})")
        rules.append(f"Edit(/{path}/**)")
    allowed = []
    if writes:
        allowed.extend(WRITING_TOOLS)
    else:
        unwritable.append(str(workspace))
    hosts = []
    if network:
        hosts.append("*")
    hidden = []
    for name in HIDDEN_VARIABLES:
        hidden.append({"name": name, "mode": "deny"})
    writable_texts = []
    for folder in writable:
        writable_texts.append(str(folder))
    return {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "filesystem": {
                "denyRead": closed,
                "allowRead": open_paths,
                "allowWrite": writable_texts,
                "denyWrite": unwritable,
            },
            "network": {"allowedDomains": hosts, "strictAllowlist": True},
            "credentials": {"envVars": hidden},
        },
        "permissions": {
            "blockReadsOutsideWorkingDirectories": True,
            "blockWritesOutsideWorkingDirectories": True,
            "denyInsteadOfPrompting": True,
            "allow": allowed,
            "deny": rules,
        },
    }
