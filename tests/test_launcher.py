"""Commands start the daemon by themselves. Real processes, on a temporary machine."""

import fcntl
import os
import plistlib
import subprocess
import time
from pathlib import Path

import psutil
import pytest
from conftest import make_repo
from machine import RETEP, Machine, wait_until
from test_interface import Terminal

from retep import client, commands, daemon, launchd, launcher, paths, processes
from retep import config as settings
from retep.config import Config


@pytest.fixture
def machine(tmp_path, short_home):
    made = Machine(tmp_path, short_home)
    made.allow_autostart()
    make_repo(made.root / "engine")
    settings.save(Config(roots=[made.root], exclude=[]))
    yield made
    made.clean_up()


def pid_of(machine):
    return machine.json("daemon")["pid"]


def test_first_command_starts_the_daemon_and_later_ones_use_it(machine):
    first = machine.cli("projects", "--json")
    assert first.returncode == 0, first.stderr
    assert first.stderr.strip() == "Starting Retep in the background."
    pid = pid_of(machine)
    second = machine.cli("projects")
    assert second.returncode == 0 and second.stderr == ""
    assert pid_of(machine) == pid
    # No terminal owns it, so closing one cannot end it.
    assert os.getsid(pid) == pid


def test_the_interface_shows_what_is_stored_while_the_daemon_starts(machine):
    def open_and_leave(*wanted):
        terminal = Terminal(machine)
        try:
            for text in wanted:
                terminal.wait_for(text)
            terminal.type("\x04")
            assert terminal.exit_code() == 0
        finally:
            os.close(terminal.keyboard)

    # The very first time, there is nothing to show before the daemon has made the database.
    open_and_leave("Starting Retep in the background.", "Retep ·", "retep> ")
    first = pid_of(machine)
    assert machine.cli("status", "--refresh").returncode == 0
    assert machine.cli("daemon", "stop").returncode == 0
    open_and_leave("1 active project: /status", "retep> ", "Retep has started in the background")
    assert pid_of(machine) != first


def test_commands_at_the_same_moment_share_one_daemon(machine):
    started = []
    for number in range(4):
        process = subprocess.Popen(
            [str(RETEP), "projects"],
            env=machine.environment,
            cwd=machine.base,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        started.append(process)
    for process in started:
        output, errors = process.communicate(timeout=60)
        assert process.returncode == 0, errors

    def only_one():
        daemons = []
        for process in machine.processes():
            try:
                if "daemon" in process.cmdline():
                    daemons.append(process.pid)
            except psutil.Error:
                continue
        return daemons == [pid_of(machine)]

    wait_until(only_one)


def test_stop_restart_and_start(machine):
    assert machine.json("daemon") == {"running": False, "pid": None}
    first = machine.json("daemon", "start")["pid"]
    assert machine.json("daemon", "start")["pid"] == first
    second = machine.json("daemon", "restart")["pid"]
    assert second != first and not psutil.pid_exists(first)
    assert machine.json("daemon", "stop") == {"running": False, "pid": None}
    assert not (machine.retep_home / "retep.sock").exists()
    assert machine.cli("daemon", "stop").returncode == 0


def test_a_killed_daemon_is_replaced(machine):
    first = machine.json("daemon", "start")["pid"]
    (daemon,) = [process for process in machine.processes() if process.pid == first]
    daemon.kill()
    wait_until(lambda: not psutil.pid_exists(first))
    assert (machine.retep_home / "retep.sock").exists()
    assert machine.cli("projects").returncode == 0
    assert pid_of(machine) != first


def test_a_daemon_that_cannot_start_says_why(machine):
    machine.retep_home.joinpath("retep.db").write_text("not a database, but long enough to be read\n" * 50)
    begun = time.monotonic()
    result = machine.cli("projects")
    assert result.returncode == 3
    assert "The daemon did not start: " in result.stderr
    assert "not a database" in result.stderr
    assert "Traceback" not in result.stderr
    assert time.monotonic() - begun < launcher.START_SECONDS


def test_without_settings_nothing_is_started(machine):
    settings.file().unlink()
    result = machine.cli("status")
    assert result.returncode == 1
    assert result.stderr.strip() == "Retep is not set up yet. Run: retep init"
    assert not (machine.retep_home / "retep.sock").exists()


def test_the_shell_session_does_not_reach_the_daemon(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "secret")
    monkeypatch.setenv("VIRTUAL_ENV", "/x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/mine")
    monkeypatch.setenv("RETEP_HOME", "relative")
    passed = launcher._environment()
    assert "CLAUDECODE" not in passed and "VIRTUAL_ENV" not in passed
    assert "secret" not in passed.values()
    assert passed["CLAUDE_CONFIG_DIR"] == "/mine"
    assert os.path.isabs(passed["RETEP_HOME"])


def test_too_long_a_path_is_one_clear_line(machine, tmp_path):
    folder = tmp_path / ("x" * 100)
    folder.mkdir()
    (folder / "config.toml").write_text(settings.file().read_text())
    machine.environment["RETEP_HOME"] = str(folder)
    for command in (["projects"], ["daemon", "start"], ["daemon", "run"], ["daemon", "install"]):
        result = machine.cli(*command)
        lines = result.stderr.strip().splitlines()
        assert result.returncode in (1, 3) and len(lines) == 1, (command, result.stderr)
        assert str(folder) in lines[0] and "set RETEP_HOME to a shorter folder" in lines[0]
    machine.environment["RETEP_HOME"] = str(machine.retep_home)


@pytest.mark.parametrize("letters, fits", [(103, True), (104, False)])
def test_the_longest_path_is_what_a_socket_takes(short_home, monkeypatch, letters, fits):
    folder = short_home.resolve() / ("x" * (letters - len(str(short_home.resolve() / "x" / "retep.sock")) + 1))
    monkeypatch.setenv("RETEP_HOME", str(folder))
    folder.mkdir()
    assert len(str(paths.socket_path())) == letters
    if fits:
        launcher.check_path()
        daemon.bind_socket(paths.socket_path()).close()
        return
    with pytest.raises(launcher.LaunchFailed):
        launcher.check_path()
    with pytest.raises(OSError, match="too long"):
        daemon.bind_socket(paths.socket_path())


def test_an_installed_service_is_started_instead(short_home, monkeypatch):
    settings.save(Config(roots=[], exclude=[]))
    kicked = []

    def kick():
        kicked.append(True)
        return True

    monkeypatch.setattr(launchd, "kick", kick)
    monkeypatch.setattr(launcher, "is_running", lambda: bool(kicked))
    monkeypatch.setattr(subprocess, "Popen", None)
    launcher.start()
    assert kicked == [True]


def test_stop_is_refused_while_the_service_would_restart_it(monkeypatch, capsys):
    monkeypatch.setattr(launchd, "is_loaded", lambda: True)
    monkeypatch.setattr(launcher, "stop", None)
    assert commands.dispatch("daemon", ["stop"]) == 1
    assert "retep daemon uninstall" in capsys.readouterr().err


def test_stop_is_refused_for_a_service_with_the_old_name(monkeypatch, capsys):
    folder = Path.home() / "Library" / "LaunchAgents"
    folder.mkdir(parents=True)
    (folder / f"{launchd.OLD_LABEL}.plist").write_bytes(launchd.plist())
    asked = []

    def run(args):
        asked.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(launchd, "run_launchctl", run)
    monkeypatch.setattr(launcher, "stop", None)
    assert commands.dispatch("daemon", ["stop"]) == 1
    assert "retep daemon uninstall" in capsys.readouterr().err
    assert asked == [["print", f"gui/{os.getuid()}/{launchd.OLD_LABEL}"]]


def test_kick_needs_an_installed_service(tmp_path):
    asked = []

    def run(args):
        asked.append(args[0])
        return subprocess.CompletedProcess(args, 0, "", "")

    assert not launchd.kick(folder=tmp_path, run=run)
    assert not launchd.is_loaded(folder=tmp_path, run=run)
    assert asked == []
    file = tmp_path / f"{launchd.LABEL}.plist"
    for damaged in ["x", "<?xml version='1.0'?><plist><dict><key>a"]:
        file.write_text(damaged)
        assert not launchd.is_loaded(folder=tmp_path, run=run)
    assert not launchd.kick(folder=tmp_path, run=run)
    # One that serves another folder cannot help here.
    file.write_bytes(plistlib.dumps({"EnvironmentVariables": {"RETEP_HOME": "/elsewhere"}}))
    assert not launchd.kick(folder=tmp_path, run=run)
    assert asked == []
    file.write_bytes(launchd.plist())
    assert launchd.kick(folder=tmp_path, run=run)
    assert launchd.is_loaded(folder=tmp_path, run=run)
    assert asked == ["kickstart", "print"]


def test_doctor_names_a_daemon_with_other_code(monkeypatch, capsys):
    paths.home()

    class Older:
        def get(self, path):
            if path == "/health":
                return {"ok": True, "pid": 5}
            raise client.RequestFailed("no")

    monkeypatch.setattr(client, "Client", Older)
    monkeypatch.setattr(commands.phonecommands, "checks", lambda: [])
    monkeypatch.setattr(commands.agentcheck, "check_all", lambda: [])
    commands.dispatch("doctor", [])
    assert "another version of Retep; run: retep daemon restart" in capsys.readouterr().out


def test_a_job_cannot_start_the_daemon(machine):
    """It would be the job's own process, and end with it."""
    machine.environment[processes.MARKER] = "/some/attempt"
    result = machine.cli("projects")
    del machine.environment[processes.MARKER]
    assert result.returncode == 3
    assert "A job cannot start Retep's daemon." in result.stderr
    pid = machine.json("daemon", "start")["pid"]
    machine.environment[processes.MARKER] = "/some/attempt"
    assert machine.cli("daemon", "restart").returncode == 3
    del machine.environment[processes.MARKER]
    assert pid_of(machine) == pid


def test_restart_keeps_the_daemon_when_the_settings_are_broken(machine):
    pid = machine.json("daemon", "start")["pid"]
    with settings.file().open("a") as file:
        file.write("max_jobs = = 3\n")
    result = machine.cli("daemon", "restart")
    assert result.returncode == 1 and "config.toml" in result.stderr
    assert pid_of(machine) == pid


def test_commands_wait_for_a_daemon_that_is_still_ending(machine):
    """Its lock is held after its socket has closed, for as long as cleaning up takes."""
    lock = machine.retep_home / "daemon.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        command = [str(RETEP), "projects"]
        waiting = subprocess.Popen(
            command, env=machine.environment, cwd=machine.base, stderr=subprocess.PIPE, text=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        )
        time.sleep(7)
        assert waiting.poll() is None
    errors = waiting.communicate(timeout=30)[1]
    assert waiting.returncode == 0, errors
    assert errors.strip() == "Starting Retep in the background."


def test_trouble_with_starting_is_one_line(machine):
    log = machine.retep_home / "daemon.log"
    log.touch()
    log.chmod(0o400)
    result = machine.cli("projects")
    log.chmod(0o600)
    assert result.returncode == 3
    assert result.stderr.splitlines()[-1].startswith("The daemon could not be started: ")
    assert "Traceback" not in result.stderr
