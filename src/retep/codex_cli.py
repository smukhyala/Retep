"""Finds the Codex CLI and builds its strict command line."""

import json
import shutil
from pathlib import Path

WORKSPACE_ACCESS = ["read", "write"]

# The sandbox can otherwise read and write the folder every program shares.
SHARED_TEMPORARY = [Path("/tmp"), Path("/private/tmp")]

# Where installed tools live. Only these folders of a prefix are opened: etc and var can
# hold settings and data of other programs.
PACKAGE_PREFIXES = [Path("/usr/local"), Path("/opt/homebrew")]
PACKAGE_FOLDERS = [
    "bin",
    "Cellar",
    "opt",
    "lib",
    "share",
    "include",
    "Frameworks",
    "etc/openssl@3",
    "etc/ca-certificates",
]
DEVELOPER_TOOLS = Path("/Library/Developer/CommandLineTools")


def find_codex() -> Path | None:
    """Return the fully resolved Codex program, or None when it is not installed."""
    found = shutil.which("codex")
    if found is None:
        # The background service may have a shorter PATH than a shell.
        found = shutil.which("codex", path=str(Path.home() / ".local" / "bin"))
    if found is None:
        return None
    return Path(found).resolve()


def tool_folders() -> list[Path]:
    """Return the existing folders of the tools a job needs to run a project."""
    folders = [(Path.home() / ".local" / "share" / "uv" / "python").resolve(), DEVELOPER_TOOLS]
    for prefix in PACKAGE_PREFIXES:
        for name in PACKAGE_FOLDERS:
            folders.append(prefix / name)
    existing = []
    for folder in folders:
        if folder.is_dir():
            existing.append(folder)
    return existing


def build_command(
    codex: Path,
    access: str,
    network: bool,
    schema: Path,
    resume_id: str | None = None,
    ephemeral: bool = False,
    readable: list[Path] | None = None,
    writable: list[Path] | None = None,
    denied: list[Path] | None = None,
    model: str | None = None,
) -> list[str]:
    """Return a command whose prompt comes from stdin. access is "read" or "write".

    The workspace is the folder the caller runs the command in. readable and writable are
    further folders, left out when they do not exist. Nothing can open what is denied.
    The shared temporary folder is always denied.
    """
    if access not in WORKSPACE_ACCESS:
        raise ValueError(f'Access must be "read" or "write", not {access}.')
    if resume_id is not None and (resume_id == "" or resume_id.startswith("-")):
        raise ValueError(f'"{resume_id}" is not a session ID.')

    # The ~/.local/bin link does not work under the permission profile.
    program = codex.resolve()
    if network:
        enabled = "true"
    else:
        enabled = "false"

    command = [
        str(program),
        "exec",
        "--ignore-user-config",
        # Separate from the configuration: a rule of the person's that always allows a command
        # could run it outside the sandbox.
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        "--output-schema",
        str(schema),
        "-c",
        "permissions.retep.filesystem="
        + _filesystem_table(program, access, readable or [], writable or [], denied or []),
        "-c",
        "permissions.retep.network.enabled=" + enabled,
        "-c",
        'default_permissions="retep"',
    ]
    if model is not None:
        command.append("-c")
        command.append("model=" + _quote(model))
    if ephemeral:
        command.append("--ephemeral")
    if resume_id is not None:
        command.append("resume")
        command.append(resume_id)
    command.append("-")
    return command


def _filesystem_table(
    program: Path, access: str, readable: list[Path], writable: list[Path], denied: list[Path]
) -> str:
    """Return the TOML table of everything Codex may or may not read and write."""
    standalone = (Path.home() / ".codex" / "packages" / "standalone").resolve()
    # A path may be named once in the table, so a later rule replaces an earlier one.
    rules = {":minimal": "read", str(_release_folder(program)): "read", str(standalone): "read"}
    for folder in readable:
        if folder.exists():
            rules[str(folder)] = "read"
    for folder in writable:
        if folder.exists():
            rules[str(folder)] = "write"
    for folder in SHARED_TEMPORARY:
        if folder.exists():
            rules[str(folder)] = "deny"
    for path in denied:
        rules[str(path)] = "deny"
    entries = []
    for path, rule in rules.items():
        entries.append(_quote(path) + "=" + _quote(rule))
    entries.append(_quote(":workspace_roots") + "={" + _quote(".") + "=" + _quote(access) + "}")
    return "{" + ", ".join(entries) + "}"


def _release_folder(program: Path) -> Path:
    """Return the folder holding the Codex release, never the home folder or one near it.

    A release keeps its program in bin/. For any other layout, or when that folder
    would open the home folder or a whole folder directly inside it, only the
    program itself is readable.
    """
    if program.parent.name != "bin":
        return program
    folder = program.parent.parent
    home = Path.home().resolve()
    if home.is_relative_to(folder) or folder.parent == home:
        return program
    return folder


def _quote(text: str) -> str:
    """Return text as a TOML string. JSON escapes are valid TOML when non-ASCII is kept."""
    return json.dumps(text, ensure_ascii=False)
