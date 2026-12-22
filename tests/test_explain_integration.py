"""The Codex reasoner with the real codex_cli module. Only the Codex program is fake."""

import json
import sys
import tomllib
from pathlib import Path

import pytest

from retep.models import Fact
from retep.reasoner.base import ReasonerError, Statement, get_reasoner

# It checks its own command line, as the real program would, before it answers.
FAKE_CODEX = """
import json
import os
import sys

arguments = sys.argv[1:]
schema = arguments[arguments.index("--output-schema") + 1]
with open(schema) as handle:
    json.load(handle)
seen = {
    "program": sys.argv[0],
    "argv": arguments,
    "files": os.listdir("."),
    "stdin": sys.stdin.read(),
}
folder = os.path.dirname(sys.argv[0])
with open(os.path.join(folder, "seen.json"), "w") as handle:
    json.dump(seen, handle)
with open(os.path.join(folder, "events.jsonl")) as handle:
    sys.stdout.write(handle.read())
"""


@pytest.fixture
def installed(monkeypatch):
    """Install a fake release the way Codex does, reached through ~/.local/bin."""
    releases = Path.home() / ".codex" / "packages" / "standalone" / "releases"
    program = releases / "0.173.0" / "bin" / "codex"
    program.parent.mkdir(parents=True)
    program.write_text("#!" + sys.executable + "\n" + FAKE_CODEX)
    program.chmod(0o755)
    local = Path.home() / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "codex").symlink_to(program)
    # Only the temporary folder is searched, so a real Codex can never be found.
    monkeypatch.setenv("PATH", str(local))
    return program.resolve()


def commit_fact() -> Fact:
    value = {"subject": "Add parser", "at": 100.0}
    return Fact("git.commit:p1:0", "p1", "git", "git.commit", value, "git log", 100.0)


def test_explain_runs_the_strict_command_and_returns_cited_statements(installed):
    entries = [
        {"text": "The parser is in progress.", "fact_ids": ["git.commit:p1:0"]},
        {"text": "Invented.", "fact_ids": ["nope"]},
    ]
    item = {"type": "agent_message", "text": json.dumps({"statements": entries})}
    event = json.dumps({"type": "item.completed", "item": item})
    (installed.parent / "events.jsonl").write_text(event + "\n")

    statements = get_reasoner("codex").explain([commit_fact()], {"p1": "app"})

    assert statements == [Statement("The parser is in progress.", ["git.commit:p1:0"])]
    seen = json.loads((installed.parent / "seen.json").read_text())
    assert seen["program"] == str(installed)
    assert seen["files"] == []
    assert "Add parser" in seen["stdin"]
    arguments = seen["argv"]
    assert arguments[0] == "exec" and arguments[-1] == "-"
    assert "--ignore-user-config" in arguments and "--ephemeral" in arguments
    overrides = []
    for index, argument in enumerate(arguments):
        assert "Add parser" not in argument
        if argument == "-c":
            overrides.append(arguments[index + 1])
    settings = tomllib.loads("\n".join(overrides))
    profile = settings["permissions"]["retep"]
    assert settings["default_permissions"] == "retep"
    assert profile["network"] == {"enabled": False}
    assert profile["filesystem"][":workspace_roots"] == {".": "read"}
    assert "write" not in json.dumps(profile["filesystem"])


def test_explain_without_codex_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ReasonerError, match="not installed"):
        get_reasoner("codex").explain([commit_fact()], {"p1": "app"})
