import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from retep import launchd, paths


class FakeLaunchctl:
    """Tracks whether the service is loaded. Chosen exit codes come first."""

    def __init__(self, codes: dict[str, list[int]] | None = None, loaded: bool = False):
        self.codes = codes or {}
        self.loaded = loaded
        self.calls = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(args)
        verb = args[0]
        queued = self.codes.get(verb)
        if queued:
            code = queued.pop(0)
        elif verb == "bootstrap":
            code = 5 if self.loaded else 0
        else:
            code = 0 if self.loaded else 113
        if code == 0 and verb == "bootstrap":
            self.loaded = True
        if code == 0 and verb == "bootout":
            self.loaded = False
        return subprocess.CompletedProcess(args, code, "", "boom\n")

    def verbs(self) -> list[str]:
        verbs = []
        for call in self.calls:
            verbs.append(call[0])
        return verbs


@pytest.fixture(autouse=True)
def no_real_launchctl(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to start a real process")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(launchd, "RETRY_SECONDS", 0)


@pytest.fixture
def agents(tmp_path) -> Path:
    return tmp_path / "LaunchAgents"


def agree(definition: str) -> bool:
    return True


def target() -> str:
    return "gui/" + str(os.getuid()) + "/com.sanjay.retep"


def test_plist_values():
    data = plistlib.loads(launchd.plist())
    assert data["Label"] == "com.sanjay.retep" and data["RunAtLoad"] and data["KeepAlive"]
    program = str(Path(sys.executable).parent / "retep")
    assert data["ProgramArguments"] == [program, "daemon", "run"]
    folders = data["EnvironmentVariables"]["PATH"].split(":")
    assert str(Path.home() / ".local" / "bin") in folders
    for folder in ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]:
        assert folder in folders
    assert data["EnvironmentVariables"]["RETEP_HOME"] == str(paths.home().resolve())
    assert data["StandardOutPath"] == str(paths.home().resolve() / "daemon.log")
    assert data["StandardErrorPath"] == str(paths.home().resolve() / "daemon.log")
    assert data["Umask"] == 0o077


def test_plist_omits_retep_home_when_not_overridden(monkeypatch):
    monkeypatch.delenv("RETEP_HOME")
    data = plistlib.loads(launchd.plist())
    assert "RETEP_HOME" not in data["EnvironmentVariables"]


def test_install_prints_plist_and_needs_confirmation(agents):
    shown = []

    def refuse(text: str) -> bool:
        shown.append(text)
        return False

    launchctl = FakeLaunchctl()
    assert launchd.install(refuse, folder=agents, run=launchctl) is False
    assert shown == [launchd.plist().decode()]
    assert not agents.exists()
    assert not paths.location().exists()
    assert launchctl.calls == []


def test_install_writes_plist_and_starts_service(agents):
    launchctl = FakeLaunchctl()
    assert launchd.install(agree, folder=agents, run=launchctl) is True
    path = agents / "com.sanjay.retep.plist"
    assert path.read_bytes() == launchd.plist()
    assert list(agents.iterdir()) == [path]
    domain = "gui/" + str(os.getuid())
    assert launchctl.calls == [
        ["bootout", target()],
        ["print", target()],
        ["bootstrap", domain, str(path)],
    ]
    assert paths.location().is_dir()


def test_default_folder_is_under_home():
    launchd.install(agree, run=FakeLaunchctl())
    assert (Path.home() / "Library" / "LaunchAgents" / "com.sanjay.retep.plist").is_file()


def test_default_runner_can_be_replaced(agents, monkeypatch):
    launchctl = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run_launchctl", launchctl)
    launchd.install(agree, folder=agents)
    launchd.uninstall(folder=agents)
    assert launchctl.verbs() == ["bootout", "print", "bootstrap", "bootout"]


def test_install_retries_while_old_service_is_leaving(agents):
    launchctl = FakeLaunchctl({"print": [0, 0], "bootstrap": [5]}, loaded=True)
    assert launchd.install(agree, folder=agents, run=launchctl) is True
    expected = ["bootout", "print", "print", "print", "bootstrap", "bootstrap"]
    assert launchctl.verbs() == expected


def test_install_changes_nothing_when_old_service_will_not_stop(agents):
    agents.mkdir()
    path = agents / "com.sanjay.retep.plist"
    path.write_bytes(b"old")
    launchctl = FakeLaunchctl({"bootout": [5]}, loaded=True)
    with pytest.raises(launchd.LaunchdError, match="did not stop"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert path.read_bytes() == b"old"
    assert "bootstrap" not in launchctl.verbs()


def test_failed_reinstall_keeps_the_earlier_definition(agents):
    agents.mkdir()
    path = agents / "com.sanjay.retep.plist"
    path.write_bytes(b"old")
    launchctl = FakeLaunchctl({"bootstrap": [5] * launchd.START_ATTEMPTS}, loaded=True)
    with pytest.raises(launchd.LaunchdError, match="earlier definition was kept"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert path.read_bytes() == b"old"


def test_install_refuses_when_the_program_is_missing(agents, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    launchctl = FakeLaunchctl()
    with pytest.raises(launchd.LaunchdError, match="does not exist"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert launchctl.calls == [] and not agents.exists()


def test_launchctl_timeout_becomes_one_error(monkeypatch):
    commands = []

    def hang(command, **options):
        commands.append(command)
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    with pytest.raises(launchd.LaunchdError, match="print did not finish"):
        launchd.run_launchctl(["print", "x"])
    assert commands == [["/bin/launchctl", "print", "x"]]


def test_failed_install_leaves_no_plist(agents):
    launchctl = FakeLaunchctl({"bootstrap": [5] * launchd.START_ATTEMPTS})
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert list(agents.iterdir()) == []


def test_uninstall_stops_service_and_removes_plist(agents):
    launchd.install(agree, folder=agents, run=FakeLaunchctl())
    launchctl = FakeLaunchctl(loaded=True)
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.calls == [["bootout", target()]]
    assert list(agents.iterdir()) == []


def test_uninstall_when_not_installed_succeeds(agents):
    launchctl = FakeLaunchctl({"bootout": [3], "print": [113]})
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.verbs() == ["bootout", "print"]


def test_uninstall_keeps_plist_when_service_will_not_stop(agents):
    launchd.install(agree, folder=agents, run=FakeLaunchctl())
    launchctl = FakeLaunchctl({"bootout": [5]}, loaded=True)
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.uninstall(folder=agents, run=launchctl)
    assert (agents / "com.sanjay.retep.plist").is_file()
