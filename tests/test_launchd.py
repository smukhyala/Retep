import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from retep import launchd, paths


class FakeLaunchctl:
    """Records launchctl arguments and answers with chosen exit codes."""

    def __init__(self, codes: dict[str, list[int]] | None = None):
        self.codes = codes or {}
        self.calls = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(args)
        code = 0
        queued = self.codes.get(args[0])
        if queued:
            code = queued.pop(0)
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


def target() -> str:
    return "gui/" + str(os.getuid()) + "/com.sanjay.retep"


def test_plist_values():
    data = plistlib.loads(launchd.plist())
    assert data["Label"] == "com.sanjay.retep" and data["RunAtLoad"] and data["KeepAlive"]
    program = str(Path(sys.executable).parent / "retep")
    assert data["ProgramArguments"] == [program, "daemon", "run"]
    folders = data["EnvironmentVariables"]["PATH"].split(":")
    assert str(Path.home() / ".local" / "bin") in folders
    for folder in ["/usr/local/bin", "/usr/bin", "/bin"]:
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
    assert launchctl.calls == []


def test_install_writes_plist_and_starts_service(agents):
    launchctl = FakeLaunchctl()
    assert launchd.install(folder=agents, run=launchctl) is True
    path = agents / "com.sanjay.retep.plist"
    assert path.read_bytes() == launchd.plist()
    assert list(agents.iterdir()) == [path]
    domain = "gui/" + str(os.getuid())
    assert launchctl.calls == [["bootout", target()], ["bootstrap", domain, str(path)]]


def test_default_folder_is_under_home():
    launchd.install(run=FakeLaunchctl())
    assert (Path.home() / "Library" / "LaunchAgents" / "com.sanjay.retep.plist").is_file()


def test_default_runner_can_be_replaced(agents, monkeypatch):
    launchctl = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run_launchctl", launchctl)
    launchd.install(folder=agents)
    launchd.uninstall(folder=agents)
    assert launchctl.verbs() == ["bootout", "bootstrap", "bootout"]


def test_install_retries_while_old_service_is_leaving(agents):
    launchctl = FakeLaunchctl({"bootstrap": [5, 5]})
    assert launchd.install(folder=agents, run=launchctl) is True
    assert launchctl.verbs() == ["bootout", "bootstrap", "bootstrap", "bootstrap"]


def test_failed_install_leaves_no_plist(agents):
    launchctl = FakeLaunchctl({"bootstrap": [5] * launchd.ATTEMPTS})
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.install(folder=agents, run=launchctl)
    assert list(agents.iterdir()) == []


def test_uninstall_stops_service_and_removes_plist(agents):
    launchd.install(folder=agents, run=FakeLaunchctl())
    launchctl = FakeLaunchctl()
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.calls == [["bootout", target()]]
    assert list(agents.iterdir()) == []


def test_uninstall_when_not_installed_succeeds(agents):
    launchctl = FakeLaunchctl({"bootout": [3], "print": [113]})
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.verbs() == ["bootout", "print"]


def test_uninstall_keeps_plist_when_service_will_not_stop(agents):
    launchd.install(folder=agents, run=FakeLaunchctl())
    launchctl = FakeLaunchctl({"bootout": [5]})
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.uninstall(folder=agents, run=launchctl)
    assert (agents / "com.sanjay.retep.plist").is_file()
