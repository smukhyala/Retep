"""A temporary user of the installed `retep` program, for the end-to-end tests.

HOME, RETEP_HOME, PATH and the approved root are all temporary. PATH holds a fake Codex and
git, and the daemon only sees processes the test started.
"""

import json
import os
import pty
import signal
import subprocess
import sys
import time
from pathlib import Path
from shutil import copyfile, which

import psutil

RETEP = Path(sys.executable).parent / "retep"
START_SECONDS = 20
STOP_SECONDS = 20

# Python runs a sitecustomize module at startup. This one limits the process list.
PROCESS_GUARD = """
import os
import psutil

def started_by_the_test(*args, **kwargs):
    test = psutil.Process(int(os.environ["RETEP_TEST_PID"]))
    return iter(test.children(recursive=True))

psutil.process_iter = started_by_the_test
"""

# Codex's answer: one statement citing a real commit fact, and one citing nothing real.
FAKE_CODEX = """
import json
import os
import sys

if sys.argv[1:] == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit()
prompt = sys.stdin.read()
with open(PROMPT_FILE, "w") as handle:
    handle.write(prompt)
if os.path.exists(PROMPT_FILE + ".fail"):
    sys.exit(7)
data = prompt.split("<facts>")[-1].split("</facts>")[0]
cited = None
for fact in json.loads(data):
    if fact["kind"] == "git.commit" and fact["project"] == "engine":
        cited = fact["id"]
statements = [
    {"text": "The engine parser is in progress.", "fact_ids": [cited]},
    {"text": "An invented claim.", "fact_ids": ["made-up"]},
]
item = {"type": "agent_message", "text": json.dumps({"statements": statements})}
print(json.dumps({"type": "item.completed", "item": item}))
"""


def accept_interrupts() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class Machine:
    """A temporary user with projects, a fake Codex and a daemon to start and stop."""

    def __init__(self, base: Path, retep_home: Path):
        self.base = base.resolve()
        self.home = self.base / "user"
        self.root = self.home / "work"
        self.retep_home = retep_home
        self.prompt = self.base / "prompt.txt"
        self.log = self.base / "daemon.log"
        self.daemon = None
        self.agent = None
        self._make_programs()
        self.environment = {
            "HOME": str(self.home),
            "RETEP_HOME": str(retep_home),
            "PATH": str(self.base / "bin"),
            "PYTHONPATH": str(self.base / "guard"),
            "TMPDIR": str(self.base / "tmp"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "RETEP_NO_AUTOSTART": "1",
            "COLUMNS": "200",
            "LANG": "en_US.UTF-8",
            "RETEP_TEST_PID": str(os.getpid()),
        }

    def _make_programs(self) -> None:
        for name in ["bin", "guard", "tmp", "agents"]:
            (self.base / name).mkdir()
        self.home.mkdir()
        (self.base / "guard" / "sitecustomize.py").write_text(PROCESS_GUARD)
        # PATH holds only these two programs, so a real Codex can never be found.
        codex = self.base / "bin" / "codex"
        # Codex gets few variables from the daemon, so the path is written into the script.
        prompt_file = f"PROMPT_FILE = {str(self.prompt)!r}"
        codex.write_text(f"#!{sys.executable}\n{prompt_file}\n{FAKE_CODEX}")
        codex.chmod(0o755)
        wrapper = self.base / "bin" / "git"
        wrapper.write_text(f'#!/bin/sh\nexec "{which("git")}" "$@"\n')
        wrapper.chmod(0o755)

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        """Run the installed `retep` program."""
        command = [str(RETEP)]
        command.extend(args)
        return subprocess.run(
            command,
            env=self.environment,
            cwd=self.base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def cli_with_terminal(self, answer: str, *args: str) -> subprocess.CompletedProcess:
        """Run the `retep` program with a terminal as its input, and type a line there."""
        command = [str(RETEP)]
        command.extend(args)
        keyboard, terminal = pty.openpty()
        try:
            os.write(keyboard, answer.encode() + b"\n")
            return subprocess.run(
                command,
                env=self.environment,
                cwd=self.base,
                stdin=terminal,
                capture_output=True,
                text=True,
                timeout=60,
            )
        finally:
            os.close(terminal)
            os.close(keyboard)

    def json(self, *args: str) -> dict:
        """Run a command with --json and return its answer."""
        result = self.cli(*args, "--json")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def start_daemon(self) -> None:
        with self.log.open("w") as log:
            self.daemon = subprocess.Popen(
                [str(RETEP), "daemon", "run"],
                env=self.environment,
                cwd=self.base,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                # A test run in the background ignores Ctrl-C, and would pass that on.
                preexec_fn=accept_interrupts,
            )
        deadline = time.monotonic() + START_SECONDS
        while self.cli("projects").returncode != 0:
            assert self.daemon.poll() is None, self.log.read_text()
            assert time.monotonic() < deadline, self.log.read_text()
            time.sleep(0.1)
        # Without the guard the daemon would look at this Mac's own processes.
        assert "sitecustomize" not in self.log.read_text()

    def stop_daemon(self, number: int = signal.SIGTERM) -> None:
        self.daemon.send_signal(number)
        self.daemon.wait(STOP_SECONDS)

    def start_agent(self, folder: Path) -> None:
        """Run a harmless process whose name is claude."""
        program = self.base / "agents" / "claude"
        # A copy, because macOS names a linked program after the file it points to.
        # Not a copy of /bin/sleep: macOS kills copied system programs.
        copyfile(Path(sys.executable).resolve(), program)
        program.chmod(0o755)
        environment = {
            "PYTHONHOME": sys.base_prefix,
            "DYLD_LIBRARY_PATH": str(Path(sys.base_prefix) / "lib"),
        }
        self.agent = subprocess.Popen(
            [str(program), "-S", "-c", "import time; print('ready', flush=True); time.sleep(120)"],
            cwd=folder,
            env=environment,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.agent.stdout.readline() == "ready\n"

    def processes(self) -> list[psutil.Process]:
        """Return every process working in this machine's folders, whoever its parent is.

        The daemon, its supervisors, and what agents start all do, unless they move away.
        """
        folders = [self.base, self.retep_home.resolve()]
        found = []
        for process in psutil.process_iter():
            try:
                working = Path(process.cwd())
            except (psutil.Error, OSError, TypeError):
                continue
            for folder in folders:
                if working.is_relative_to(folder):
                    found.append(process)
        return found

    def allow_autostart(self) -> None:
        """Let commands start the daemon themselves, as they do for a person."""
        del self.environment["RETEP_NO_AUTOSTART"]

    def clean_up(self) -> None:
        if "RETEP_NO_AUTOSTART" not in self.environment:
            self.cli("daemon", "stop")
        for process in [self.daemon, self.agent]:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
        if self.agent is not None:
            self.agent.stdout.close()


def wait_until(condition) -> None:
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.05)
