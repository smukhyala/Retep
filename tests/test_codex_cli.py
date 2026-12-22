"""The strict Codex command line. No test runs a real Codex."""

import tomllib
from pathlib import Path

import pytest

from retep import codex_cli
from retep.codex_cli import build_command, find_codex, tool_folders

SCHEMA = Path("/tmp/schema.json")


def make_program(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def release_codex(folder: Path, release_name: str = "0.173.0") -> Path:
    releases = folder / ".codex" / "packages" / "standalone" / "releases"
    return make_program(releases / release_name / "bin" / "codex")


def settings(command: list[str]) -> dict:
    """Parse every -c override the way Codex does, as TOML."""
    lines = []
    for index, part in enumerate(command):
        if part == "-c":
            lines.append(command[index + 1])
    return tomllib.loads("\n".join(lines))


def filesystem(command: list[str]) -> dict:
    return settings(command)["permissions"]["retep"]["filesystem"]


@pytest.fixture
def codex() -> Path:
    return release_codex(Path.home())


def test_command_is_strict(codex):
    command = build_command(codex, "read", False, SCHEMA)
    assert "--ignore-user-config" in command and 'default_permissions="retep"' in command
    for part in command:
        assert "bypass" not in part and "danger" not in part
        assert part != "--sandbox" and part != "--full-auto"


@pytest.mark.parametrize("session", [None, "thread-1"])
def test_rules_that_allow_commands_are_not_loaded(codex, session):
    command = build_command(codex, "write", False, SCHEMA, resume_id=session)
    # An option of exec has to stand before "resume".
    assert command.index("--ignore-rules") < command.index("-c")


def test_read_command_matches_the_trial(codex):
    command = build_command(codex, "read", False, SCHEMA)
    assert command[:8] == [
        str(codex.resolve()),
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        "--output-schema",
        str(SCHEMA),
    ]
    assert command[-1] == "-"
    assert "resume" not in command and "--ephemeral" not in command
    assert settings(command)["permissions"]["retep"]["network"] == {"enabled": False}
    release = codex.resolve().parent.parent
    standalone = (Path.home() / ".codex" / "packages" / "standalone").resolve()
    assert filesystem(command) == {
        ":minimal": "read",
        str(release): "read",
        str(standalone): "read",
        "/tmp": "deny",
        "/private/tmp": "deny",
        ":workspace_roots": {".": "read"},
    }


def test_write_access_and_network(codex):
    command = build_command(codex, "write", True, SCHEMA)
    assert filesystem(command)[":workspace_roots"] == {".": "write"}
    assert settings(command)["permissions"]["retep"]["network"] == {"enabled": True}
    writable = []
    for key, value in filesystem(command).items():
        if value == "write":
            writable.append(key)
    assert writable == []


def test_unknown_access_is_refused(codex):
    with pytest.raises(ValueError):
        build_command(codex, "full", False, SCHEMA)


def test_ephemeral_and_resume(codex):
    command = build_command(codex, "read", False, SCHEMA, resume_id="abc-123", ephemeral=True)
    assert "--ephemeral" in command
    assert command[-3:] == ["resume", "abc-123", "-"]
    assert 'default_permissions="retep"' in command[: command.index("resume")]


@pytest.mark.parametrize("resume_id", ["--last", ""])
def test_resume_id_must_look_like_an_id(codex, resume_id):
    with pytest.raises(ValueError):
        build_command(codex, "read", False, SCHEMA, resume_id=resume_id)


def test_command_uses_resolved_path(codex, tmp_path):
    link = tmp_path / "codex"
    link.symlink_to(codex)
    command = build_command(link, "read", False, SCHEMA)
    assert command[0] == str(codex.resolve())
    assert str(codex.resolve().parent.parent) in filesystem(command)


def test_paths_with_quotes_stay_valid_toml():
    codex = release_codex(Path.home(), 'odd "name" \\ \U0001f422')
    command = build_command(codex, "read", False, SCHEMA)
    assert str(codex.resolve().parent.parent) in filesystem(command)


@pytest.mark.parametrize("location", ["bin/codex", ".local/bin/codex", "codex"])
def test_a_program_near_home_never_opens_home(location):
    codex = make_program(Path.home() / location)
    table = filesystem(build_command(codex, "read", False, SCHEMA))
    assert table[str(codex.resolve())] == "read"
    home = Path.home().resolve()
    for key, rule in table.items():
        if key.startswith("/") and rule != "deny":
            assert not home.is_relative_to(key)
            assert Path(key) != home / ".local"


def test_find_codex_returns_the_resolved_program(codex, tmp_path, monkeypatch):
    folder = tmp_path / "on-path"
    folder.mkdir()
    (folder / "codex").symlink_to(codex)
    monkeypatch.setenv("PATH", str(folder))
    assert find_codex() == codex.resolve()


def test_find_codex_looks_in_local_bin(codex, tmp_path, monkeypatch):
    local = Path.home() / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "codex").symlink_to(codex)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert find_codex() == codex.resolve()


def test_find_codex_when_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert find_codex() is None


def test_explain_command_still_works(codex, monkeypatch):
    """No tool folders, nothing writable, and the shared temporary folder is closed."""
    (Path.home() / ".local" / "share" / "uv" / "python").mkdir(parents=True)
    command = build_command(codex, "read", False, SCHEMA, ephemeral=True)
    table = filesystem(command)
    assert len(table) == 6
    assert table["/tmp"] == "deny" and table["/private/tmp"] == "deny"
    assert table[":workspace_roots"] == {".": "read"}
    assert "write" not in table.values()
    assert command[-2:] == ["--ephemeral", "-"]


def test_shared_temporary_folder_that_is_missing_is_left_out(codex, tmp_path, monkeypatch):
    monkeypatch.setattr(codex_cli, "SHARED_TEMPORARY", [tmp_path / "gone"])
    assert str(tmp_path / "gone") not in filesystem(build_command(codex, "read", False, SCHEMA))


def test_extra_entries_exist_and_the_strictest_wins(codex, tmp_path):
    there = tmp_path / "there"
    there.mkdir()
    both = tmp_path / "both"
    both.mkdir()
    command = build_command(
        codex,
        "read",
        False,
        SCHEMA,
        readable=[there, tmp_path / "gone", both],
        writable=[both],
        denied=[both, tmp_path / ".env"],
    )
    table = filesystem(command)
    assert table[str(there)] == "read"
    assert str(tmp_path / "gone") not in table
    assert table[str(both)] == "deny"
    assert table[str(tmp_path / ".env")] == "deny"


def test_tool_folders_are_those_of_the_trial(tmp_path, monkeypatch):
    assert codex_cli.PACKAGE_PREFIXES == [Path("/usr/local"), Path("/opt/homebrew")]
    assert codex_cli.PACKAGE_FOLDERS == [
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
    assert codex_cli.DEVELOPER_TOOLS == Path("/Library/Developer/CommandLineTools")
    local = tmp_path / "local"
    for name in codex_cli.PACKAGE_FOLDERS:
        (local / name).mkdir(parents=True)
    (local / "var").mkdir()
    brew = tmp_path / "brew"
    (brew / "bin").mkdir(parents=True)
    (brew / "lib").write_text("a file, not a folder")
    developer = tmp_path / "developer"
    developer.mkdir()
    python = Path.home() / ".local" / "share" / "uv" / "python"
    python.mkdir(parents=True)
    monkeypatch.setattr(codex_cli, "PACKAGE_PREFIXES", [local, brew, tmp_path / "gone"])
    monkeypatch.setattr(codex_cli, "DEVELOPER_TOOLS", developer)
    expected = [python.resolve(), developer]
    for name in codex_cli.PACKAGE_FOLDERS:
        expected.append(local / name)
    expected.append(brew / "bin")
    assert tool_folders() == expected
    developer.rmdir()
    python.rmdir()
    assert developer not in tool_folders() and python.resolve() not in tool_folders()
