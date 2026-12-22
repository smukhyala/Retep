"""Proposes the command that installs a project's dependencies."""

from pathlib import Path

PIP_COMMAND = "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"

# In each list the first file found wins.
PYTHON_RULES = [
    ("uv.lock", "uv sync"),
    ("poetry.lock", "poetry install"),
    ("requirements.txt", PIP_COMMAND),
]
NODE_RULES = [
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
    ("yarn.lock", "yarn install --immutable"),
    ("package-lock.json", "npm ci"),
]


def propose(folder: Path) -> str | None:
    """Return one shell command that suits the lockfiles in folder, or None.

    Only the names of files at the top of folder are looked at. A project with
    both Python and Node files gets the Python command first.
    """
    commands = []
    for rules in [PYTHON_RULES, NODE_RULES]:
        command = _first_match(folder, rules)
        if command is not None:
            commands.append(command)
    if not commands:
        return None
    return " && ".join(commands)


def _first_match(folder: Path, rules: list[tuple[str, str]]) -> str | None:
    for name, command in rules:
        if (folder / name).is_file():
            return command
    return None
