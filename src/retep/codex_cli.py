"""Finds the Codex CLI and builds its strict command line."""

import json
import shutil
from pathlib import Path

WORKSPACE_ACCESS = ["read", "write"]


def find_codex() -> Path | None:
    """Return the fully resolved Codex program, or None when it is not installed."""
    found = shutil.which("codex")
    if found is None:
        # The background service may have a shorter PATH than a shell.
        found = shutil.which("codex", path=str(Path.home() / ".local" / "bin"))
    if found is None:
        return None
    return Path(found).resolve()


def build_command(
    codex: Path,
    access: str,
    network: bool,
    schema: Path,
    resume_id: str | None = None,
    ephemeral: bool = False,
) -> list[str]:
    """Return a command whose prompt comes from stdin. access is "read" or "write".

    The workspace is the folder the caller runs the command in.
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
        "--skip-git-repo-check",
        "--json",
        "--output-schema",
        str(schema),
        "-c",
        "permissions.retep.filesystem=" + _filesystem_table(program, access),
        "-c",
        "permissions.retep.network.enabled=" + enabled,
        "-c",
        'default_permissions="retep"',
    ]
    if ephemeral:
        command.append("--ephemeral")
    if resume_id is not None:
        command.append("resume")
        command.append(resume_id)
    command.append("-")
    return command


def _filesystem_table(program: Path, access: str) -> str:
    """Return the TOML table of everything Codex may read or write."""
    standalone = (Path.home() / ".codex" / "packages" / "standalone").resolve()
    entries = [_quote(":minimal") + '="read"', _quote(str(_release_folder(program))) + '="read"']
    entries.append(_quote(str(standalone)) + '="read"')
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
