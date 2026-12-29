import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import make_script

from retep import launchd, paths

NEW = "io.github.smukhyala.retep"
OLD = "com.sanjay.retep"


class FakeLaunchctl:
    """Tracks which services are loaded. Chosen exit codes come first.

    They are given for a verb, or for a verb and a label. loaded=True means the one with the
    new name. broken holds verbs that never finish.
    """

    def __init__(
        self,
        codes: dict[str, list[int]] | None = None,
        loaded: bool = False,
        labels: tuple[str, ...] = (),
        broken: tuple[str, ...] = (),
    ):
        self.codes = codes or {}
        self.labels = set(labels)
        if loaded:
            self.labels.add(launchd.LABEL)
        self.broken = broken
        self.calls = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(args)
        verb = args[0]
        label = args[-1].rsplit("/", 1)[-1].removesuffix(".plist")
        if verb in self.broken:
            raise launchd.LaunchdError(f"launchctl {verb} did not finish.")
        queued = self.codes.get(f"{verb} {label}") or self.codes.get(verb)
        if queued:
            code = queued.pop(0)
        elif verb == "bootstrap":
            code = 5 if label in self.labels else 0
        else:
            code = 0 if label in self.labels else 113
        if code == 0 and verb == "bootstrap":
            # launchd goes by what the file says, at the time it reads it.
            assert plistlib.loads(Path(args[-1]).read_bytes())["Label"] == label
            self.labels.add(label)
            # Two services would start two daemons.
            assert len(self.labels) == 1
        if code == 0 and verb == "bootout":
            self.labels.discard(label)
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


def target(label: str = NEW) -> str:
    return "gui/" + str(os.getuid()) + "/" + label


def write_service(folder: Path, label: str, home: str | None = None) -> Path:
    """Write a definition as an earlier install left it, by default for this test's RETEP_HOME."""
    folder.mkdir(exist_ok=True)
    definition = plistlib.loads(launchd.plist())
    definition["Label"] = label
    if home is not None:
        definition["EnvironmentVariables"]["RETEP_HOME"] = home
    path = folder / (label + ".plist")
    path.write_bytes(plistlib.dumps(definition))
    return path


def contents(folder: Path) -> dict[str, bytes]:
    found = {}
    for path in folder.iterdir():
        found[path.name] = path.read_bytes()
    return found


def test_plist_values():
    data = plistlib.loads(launchd.plist())
    assert data["Label"] == NEW and data["RunAtLoad"] and data["KeepAlive"]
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
    path = agents / (NEW + ".plist")
    assert path.read_bytes() == launchd.plist()
    assert list(agents.iterdir()) == [path]
    domain = "gui/" + str(os.getuid())
    assert launchctl.calls == [
        ["bootout", target()],
        ["print", target()],
        ["bootout", target(OLD)],
        ["print", target(OLD)],
        ["bootstrap", domain, str(path)],
    ]
    assert paths.location().is_dir()


def test_default_folder_is_under_home():
    launchd.install(agree, run=FakeLaunchctl())
    assert (Path.home() / "Library" / "LaunchAgents" / (NEW + ".plist")).is_file()


def test_default_runner_can_be_replaced(agents, monkeypatch):
    launchctl = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run_launchctl", launchctl)
    launchd.install(agree, folder=agents)
    launchd.uninstall(folder=agents)
    assert launchctl.verbs() == [
        "bootout", "print", "bootout", "print", "bootstrap", "bootout", "bootout", "print",
    ]


def test_install_retries_while_old_service_is_leaving(agents):
    launchctl = FakeLaunchctl({"print": [0, 0], "bootstrap": [5]}, loaded=True)
    assert launchd.install(agree, folder=agents, run=launchctl) is True
    expected = ["bootout", "print", "print", "print", "bootout", "print", "bootstrap", "bootstrap"]
    assert launchctl.verbs() == expected


def test_install_changes_nothing_when_the_earlier_service_will_not_stop(agents):
    agents.mkdir()
    path = agents / (NEW + ".plist")
    path.write_bytes(b"old")
    launchctl = FakeLaunchctl({"bootout": [5]}, loaded=True)
    with pytest.raises(launchd.LaunchdError, match="did not stop"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert path.read_bytes() == b"old"
    assert "bootstrap" not in launchctl.verbs()


def test_failed_reinstall_keeps_the_earlier_definition(agents):
    agents.mkdir()
    path = agents / (NEW + ".plist")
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
    assert launchctl.calls == [
        ["bootout", target()],
        ["bootout", target(OLD)],
        ["print", target(OLD)],
    ]
    assert list(agents.iterdir()) == []


def test_uninstall_when_not_installed_succeeds(agents):
    launchctl = FakeLaunchctl({"bootout": [3], "print": [113]})
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.verbs() == ["bootout", "print", "bootout", "print"]


def test_uninstall_keeps_plist_when_service_will_not_stop(agents):
    launchd.install(agree, folder=agents, run=FakeLaunchctl())
    launchctl = FakeLaunchctl({"bootout": [5]}, loaded=True)
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.uninstall(folder=agents, run=launchctl)
    assert (agents / (NEW + ".plist")).is_file()


def test_the_names():
    assert (launchd.LABEL, launchd.OLD_LABEL) == (NEW, OLD)


def test_a_service_with_the_old_name_goes_on_working(agents):
    path = write_service(agents, OLD)
    before = contents(agents)
    launchctl = FakeLaunchctl(labels=(OLD,))
    assert launchd.installed_label(agents) == OLD
    assert launchd.is_loaded(folder=agents, run=launchctl)
    assert launchd.kick(folder=agents, run=launchctl)
    assert launchctl.calls == [["print", target(OLD)], ["kickstart", target(OLD)]]
    assert contents(agents) == before and list(agents.iterdir()) == [path]


def test_installed_label_goes_by_the_home(agents):
    assert launchd.installed_label(agents) is None
    write_service(agents, OLD)
    new = write_service(agents, NEW)
    assert launchd.installed_label(agents) == NEW
    write_service(agents, NEW, "/elsewhere")
    assert launchd.installed_label(agents) == OLD
    new.write_bytes(b"damaged")
    assert launchd.installed_label(agents) == OLD
    write_service(agents, OLD, "/elsewhere")
    assert launchd.installed_label(agents) is None
    launchctl = FakeLaunchctl(labels=(OLD, NEW))
    assert not launchd.is_loaded(folder=agents, run=launchctl)
    assert not launchd.kick(folder=agents, run=launchctl)
    assert launchctl.calls == []


def test_only_one_of_two_services_is_started(agents):
    write_service(agents, OLD)
    write_service(agents, NEW)
    launchctl = FakeLaunchctl(labels=(OLD, NEW))
    assert launchd.kick(folder=agents, run=launchctl)
    assert launchctl.calls == [["kickstart", target()]]


def test_the_old_one_counts_when_only_that_is_loaded(agents):
    """Else a daemon would be started beside it, and `daemon stop` would not say that it comes back."""
    write_service(agents, OLD)
    write_service(agents, NEW)
    launchctl = FakeLaunchctl(labels=(OLD,))
    assert launchd.is_loaded(folder=agents, run=launchctl)
    assert launchd.kick(folder=agents, run=launchctl)
    assert launchctl.calls[-1] == ["kickstart", target(OLD)]


@pytest.mark.parametrize("loaded", [(OLD,), ()])
def test_install_takes_the_place_of_the_old_name(agents, loaded):
    write_service(agents, OLD)
    launchctl = FakeLaunchctl(labels=loaded)
    assert launchd.install(agree, folder=agents, run=launchctl) is True
    assert launchctl.labels == {NEW}
    assert contents(agents) == {NEW + ".plist": launchd.plist()}
    verbs = launchctl.verbs()
    assert launchctl.calls.index(["bootout", target(OLD)]) < verbs.index("bootstrap")


def test_install_takes_the_place_of_both(agents):
    write_service(agents, OLD)
    write_service(agents, NEW)
    launchctl = FakeLaunchctl(labels=(OLD, NEW))
    assert launchd.install(agree, folder=agents, run=launchctl) is True
    assert launchctl.labels == {NEW}
    assert contents(agents) == {NEW + ".plist": launchd.plist()}


def test_a_no_leaves_the_old_name_alone(agents):
    write_service(agents, OLD)
    before = contents(agents)
    launchctl = FakeLaunchctl(labels=(OLD,))
    assert launchd.install(lambda definition: False, folder=agents, run=launchctl) is False
    assert contents(agents) == before and launchctl.calls == []


def test_the_old_file_is_gone_before_the_new_service_starts(agents):
    """If Retep ends in between, a login must not start both."""
    write_service(agents, OLD)
    seen = []

    class Watching(FakeLaunchctl):
        def __call__(self, args):
            if args[0] == "bootstrap":
                seen.append(sorted(contents(agents)))
            return super().__call__(args)

    launchd.install(agree, folder=agents, run=Watching(labels=(OLD,)))
    assert seen == [[NEW + ".plist"]]


@pytest.mark.parametrize("labels", [(OLD,), (NEW,), (OLD, NEW)])
def test_a_failed_start_puts_back_what_was_there(agents, labels):
    for label in labels:
        write_service(agents, label)
    before = contents(agents)
    launchctl = FakeLaunchctl({"bootstrap": [5] * launchd.START_ATTEMPTS}, labels=labels)
    with pytest.raises(launchd.LaunchdError, match="boom The earlier definition was kept, but is stopped"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert contents(agents) == before and launchctl.labels == set()


def test_a_start_that_does_not_finish_leaves_no_service_behind(agents):
    """launchd may have loaded the new one all the same."""
    write_service(agents, OLD)
    before = contents(agents)

    class Late(FakeLaunchctl):
        def __call__(self, args):
            result = super().__call__(args)
            if args[0] == "bootstrap":
                raise launchd.LaunchdError("launchctl bootstrap did not finish.")
            return result

    launchctl = Late(labels=(OLD,))
    with pytest.raises(launchd.LaunchdError, match="did not finish. The earlier definition was kept"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert contents(agents) == before and launchctl.labels == set()


def test_install_changes_nothing_when_the_old_name_will_not_stop(agents):
    write_service(agents, OLD)
    before = contents(agents)
    launchctl = FakeLaunchctl({"bootout " + OLD: [5]}, labels=(OLD,))
    with pytest.raises(launchd.LaunchdError, match="did not stop"):
        launchd.install(agree, folder=agents, run=launchctl)
    assert contents(agents) == before and launchctl.labels == {OLD}


@pytest.mark.parametrize("label", [OLD, NEW])
def test_install_stops_nothing_when_a_definition_cannot_be_read(agents, label):
    path = write_service(agents, label)
    path.chmod(0)
    launchctl = FakeLaunchctl(labels=(label,))
    with pytest.raises(PermissionError):
        launchd.install(agree, folder=agents, run=launchctl)
    assert launchctl.calls == [] and list(agents.iterdir()) == [path]


def test_a_folder_that_cannot_be_written_keeps_the_old_definition(agents):
    write_service(agents, OLD)
    before = contents(agents)
    agents.chmod(0o500)
    try:
        with pytest.raises(launchd.LaunchdError, match="Permission denied.*is stopped"):
            launchd.install(agree, folder=agents, run=FakeLaunchctl(labels=(OLD,)))
    finally:
        agents.chmod(0o700)
    assert contents(agents) == before


@pytest.mark.parametrize("labels", [(OLD,), (NEW,), (OLD, NEW)])
def test_uninstall_removes_either_name_and_both(agents, labels):
    for label in labels:
        write_service(agents, label)
    launchctl = FakeLaunchctl(labels=labels)
    launchd.uninstall(folder=agents, run=launchctl)
    assert launchctl.labels == set() and list(agents.iterdir()) == []


def test_uninstall_keeps_the_old_name_when_it_will_not_stop(agents):
    path = write_service(agents, OLD)
    launchctl = FakeLaunchctl({"bootout " + OLD: [5]}, labels=(OLD,))
    with pytest.raises(launchd.LaunchdError, match="boom"):
        launchd.uninstall(folder=agents, run=launchctl)
    assert list(agents.iterdir()) == [path]


def fixed_folders() -> list[str]:
    return [
        str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
    ]


def make_programs(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True)
    for name in names:
        make_script(folder / name, "exit 0")
    return folder


def test_search_path_begins_where_the_shell_finds_the_programs(tmp_path, monkeypatch):
    real = make_programs(tmp_path / "v22", "node", "npm", "codex")
    current = tmp_path / "current"
    current.symlink_to(real)
    claude = make_programs(tmp_path / "claude", "claude")
    uv = make_programs(tmp_path / "uv", "uv", "node")
    unrelated = make_programs(tmp_path / "unrelated", "other")
    monkeypatch.setenv("PATH", f"{unrelated}:{uv}:{claude}:{current}")
    expected = [str(current), str(claude), str(uv), *fixed_folders()]
    assert launchd.search_path() == expected
    data = plistlib.loads(launchd.plist())
    assert data["EnvironmentVariables"]["PATH"] == ":".join(expected)


def test_search_path_names_each_folder_once(monkeypatch):
    home = make_programs(Path.home() / ".local" / "bin", "claude", "uv")
    monkeypatch.setenv("PATH", str(home))
    assert launchd.search_path() == fixed_folders()
    monkeypatch.setenv("PATH", "")
    assert launchd.search_path() == fixed_folders()


def test_search_path_leaves_out_a_relative_folder(tmp_path, monkeypatch):
    make_programs(tmp_path / "tools", "claude")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "tools")
    assert launchd.search_path() == fixed_folders()


@pytest.mark.parametrize("mode", [0o777, 0o1777, 0o775, 0o757])
def test_search_path_leaves_out_what_others_can_write_to(tmp_path, monkeypatch, mode):
    """The service would run a program that somebody else put there."""
    folder = make_programs(tmp_path / "shared", "claude")
    folder.chmod(mode)
    link = tmp_path / "link"
    link.symlink_to(folder)
    for named in [folder, link]:
        monkeypatch.setenv("PATH", str(named))
        assert launchd.search_path() == fixed_folders()
    folder.chmod(0o755)
    assert launchd.search_path() == [str(link), *fixed_folders()]


def test_search_path_leaves_out_a_folder_of_somebody_else(tmp_path, monkeypatch):
    folder = make_programs(tmp_path / "theirs", "claude")
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setattr(os, "getuid", lambda: folder.stat().st_uid + 1)
    assert launchd.search_path() == fixed_folders()
