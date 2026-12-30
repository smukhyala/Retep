"""Sets Retep up as somebody would who has just found it: by the README, in an empty home.

Everything here is the real thing: the program that `uv tool install` puts there, a daemon that
the setup starts by itself, a terminal and git. Only the vendors' programs are stand-ins. One
thing the README promises is not tried: that uv gets Python 3.13 if it is missing. uv is given the
Python of this test.

What is committed is installed, not what is only in the working folder. It takes a while and
needs the network, so a usual run leaves it out:

    uv run pytest -q -m stranger
"""

import contextlib
import json
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

import psutil
import pytest
from conftest import git, make_repo
from machine import wait_until

from retep.claude_cli import OLDEST

pytestmark = pytest.mark.stranger

CHECKOUT = Path(__file__).parent.parent
ADDRESS = "https://github.com/smukhyala/Retep.git"
# pytest's own temporary folder has too long a path for a home: a socket's may have about 100
# characters. A real home, /Users/ and a name, is shorter than the ones below this.
SHARED = Path("/private/tmp")
# With 20 letters, Claude Code's temporary folder no longer fits below the home.
USER = "maximiliane-stranger"
# The same place as in the program, which is not patched here. A person's own jobs use it too.
SHORT = SHARED / f"r{os.getuid()}"
INSTALL_SECONDS = 300
ANSWER_SECONDS = 60
ENDING_SECONDS = 30
KILL_SECONDS = 5
INTERRUPTIONS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

FOLDERS = "[Y/n, or type other folders] "
WHICH = "Which ones? Numbers, or Enter for none: "
SIGN_IN = "Sign in now? This runs: claude auth login  [Y/n] "
NEXT = "What next? Enter leaves it as it is: "

# Stands in for both agents. A job's task tells it what to do, and it notes each one.
AGENT = """
import json
import os
import sys
from pathlib import Path

arguments = sys.argv[1:]
signed_out = BASE / (NAME + "-is-signed-out")


def say(**values):
    print(json.dumps(values), flush=True)


if arguments == ["--version"]:
    print(VERSION)
    sys.exit()
if arguments == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit()
if arguments[:2] == ["auth", "status"]:
    say(loggedIn=not signed_out.exists())
    sys.exit()
if arguments == ["auth", "login"]:
    input("Press Enter once the browser says that you are signed in. ")
    signed_out.unlink()
    sys.exit()
if arguments[:1] not in (["exec"], ["--print"]) or "/usage" in arguments:
    sys.exit(1)  # It is asked about the plan or its sessions, and does no job.

prompt = sys.stdin.read()
temporary = os.environ.get("CLAUDE_CODE_TMPDIR")
if temporary is not None:
    (Path(temporary) / "kept").write_text("For the length of the job.")
with (BASE / "jobs.jsonl").open("a") as notes:
    notes.write(json.dumps({"agent": NAME, "folder": os.getcwd(), "temporary": temporary}) + "\\n")
summary = "Read the project."
if "Fix a typo" in prompt:
    readme = Path("README.md")
    readme.write_text(readme.read_text().replace("Teh", "The"))
    summary = "Fixed the typo."
report = {
    "outcome": "done", "summary": summary, "requested_profile": None, "reason": None,
    "did": summary, "eli5": summary, "decisions": [],
}
usage = {"input_tokens": 20, "output_tokens": 7}
if NAME == "codex":
    say(type="thread.started", thread_id="made-up")
    say(type="item.completed", item={"type": "agent_message", "text": json.dumps(report)})
    say(type="turn.completed", usage={**usage, "cached_input_tokens": 0})
else:
    usage.update(cache_creation_input_tokens=0, cache_read_input_tokens=0)
    say(type="system", subtype="init", session_id="made-up")
    say(type="result", subtype="success", is_error=False, structured_output=report, usage=usage)
"""


class Terminal:
    """A command in a terminal of its own, and somebody who reads and types there."""

    def __init__(self, command: str, environment: dict[str, str], folder: Path):
        self.command = command
        self.text = ""
        self.code = None
        self._read_to = 0
        self.pid, self._screen = pty.fork()
        if self.pid == 0:
            try:
                termios.tcsetwinsize(0, (40, 160))
                os.chdir(folder)
                os.execve("/bin/sh", ["/bin/sh", "-c", command], environment)
            finally:
                os._exit(127)

    def answer(self, question: str, answer: str) -> None:
        """Wait for a question that was not answered yet, and type a line."""
        end = time.monotonic() + ANSWER_SECONDS
        while question not in self.text[self._read_to :]:
            assert self._read(end), f"{self.command} ended without asking {question!r}:\n{self.text}"
        self._read_to = self.text.index(question, self._read_to) + len(question)
        os.write(self._screen, answer.encode() + b"\n")

    def finish(self) -> str:
        """Wait until the command has ended, and return all that it showed."""
        end = time.monotonic() + ANSWER_SECONDS
        while self._read(end):
            pass
        # It can close its screen and go on.
        assert self._wait(end), f"{self.command} does not end:\n{self.text}"
        return self.text

    def close(self) -> None:
        """Leave, also in the middle."""
        # First, because on a Mac even a killed program waits until somebody has read its last words.
        os.close(self._screen)
        if self.code is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGKILL)
            # If even that does not end it in time, the rest is still cleaned up.
            self._wait(time.monotonic() + KILL_SECONDS)

    def _wait(self, end: float) -> bool:
        """Wait for the command and note its exit code. Return False if it still runs at the end."""
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid != 0:
                self.code = os.waitstatus_to_exitcode(status)
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)

    def _read(self, end: float) -> bool:
        """Take in what is new on the screen. Return False once the command has ended."""
        left = end - time.monotonic()
        assert left > 0, f"{self.command} takes too long:\n{self.text}"
        if not select.select([self._screen], [], [], left)[0]:
            return True
        try:
            piece = os.read(self._screen, 65536)
        except OSError:
            return False
        shown = piece.decode("utf-8", "replace").replace("\r\n", "\n")
        # Without colors and other steering of the terminal.
        self.text += re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", shown)
        return piece != b""


class Stranger:
    """Somebody with a Mac, an empty home and one repository, who does what the README says."""

    def __init__(self, base: Path, cache: Path):
        self.base = base
        self.home = base / USER
        self.repository = self.home / "code" / "engine"
        self.terminals = []
        self.short_was_there = os.path.lexists(SHORT)
        self.jobs_before = []
        if self.short_was_there and not SHORT.is_symlink() and os.access(SHORT, os.R_OK):
            self.jobs_before = os.listdir(SHORT)
        for folder in [self.home, base / "bin", base / "tmp"]:
            folder.mkdir()
        for name in ["git", "uv"]:
            (base / "bin" / name).symlink_to(shutil.which(name))
        # All there is, so nothing of the person who runs this test comes along.
        self.environment = {
            "HOME": str(self.home),
            "USER": USER,
            "LOGNAME": USER,
            "SHELL": "/bin/zsh",
            "TERM": "xterm-256color",
            "LANG": "en_US.UTF-8",
            "TMPDIR": str(base / "tmp"),
            "PATH": f"{self.home}/.local/bin:{base}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            # Where uv would put them anyway. Named, so that they can be nowhere else.
            "UV_TOOL_DIR": str(self.home / ".local" / "share" / "uv" / "tools"),
            "UV_TOOL_BIN_DIR": str(self.home / ".local" / "bin"),
            "UV_CACHE_DIR": str(cache),
            # The Python of this test, or uv would get another one for each home.
            "UV_PYTHON": f"{sys.base_prefix}/bin/python{sys.version_info.major}.{sys.version_info.minor}",
        }
        make_repo(self.repository, commit=False)
        (self.repository / "README.md").write_text("Teh engine turns.\n")
        git(self.repository, "add", "README.md")
        git(self.repository, "commit", "--quiet", "-m", "Begin")

    def has(self, name: str, signed_in: bool = True) -> None:
        """Install the stand-in for one agent."""
        version = ".".join(str(part) for part in OLDEST) + " (Claude Code)"
        known = f"from pathlib import Path\nNAME = {name!r}\nVERSION = {version!r}\nBASE = Path({str(self.base)!r})\n"
        program = self.base / "bin" / name
        program.write_text(f"#!{sys.executable}\n{known}{AGENT}")
        program.chmod(0o755)
        if not signed_in:
            (self.base / f"{name}-is-signed-out").touch()

    def install(self) -> None:
        """Run the README's commands up to the setup itself."""
        *commands, last = readme_blocks()[0]
        assert last.split("#")[0].strip() == "retep init"
        environment = {
            **self.environment,
            # The README's address leads to this checkout, so that its own commit is tried.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{CHECKOUT}.insteadOf",
            "GIT_CONFIG_VALUE_0": ADDRESS,
        }
        done = subprocess.run(
            ["/bin/sh", "-e", "-c", "\n".join(commands)],
            env=environment,
            cwd=self.home,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=INSTALL_SECONDS,
        )
        assert done.returncode == 0, done.stdout
        assert git(self.home / "Retep", "rev-parse", "HEAD") == git(CHECKOUT, "rev-parse", "HEAD")

    def types(self, command: str, *answers: tuple[str, str], code: int = 0) -> str:
        """Type a command in a terminal, answer its questions, and return what it showed."""
        terminal = Terminal(command, self.environment, self.home)
        self.terminals.append(terminal)
        for question, answer in answers:
            terminal.answer(question, answer)
        text = terminal.finish()
        assert terminal.code == code, text
        return text

    def follows(self, commands: list[str], answers: dict[str, tuple[str, str]]) -> str:
        """Type the commands of a part of the README, and return the ID of the job they start.

        answers has a question and its answer for the commands that ask something.
        """
        job_id = None
        for command in commands:
            command = command.replace("<project>", "engine").replace("<id>", str(job_id))
            asked = []
            if command.split()[1] in answers:
                asked.append(answers[command.split()[1]])
            text = self.types(command, *asked)
            if command.startswith("retep run"):
                job_id = started(text)
        return job_id

    def job(self, job_id: str) -> dict:
        return json.loads(self.types(f"retep jobs {job_id} --json"))["job"]

    def notes(self) -> list[dict]:
        """Return what the stand-ins noted, one entry for each job."""
        found = []
        for line in (self.base / "jobs.jsonl").read_text().splitlines():
            found.append(json.loads(line))
        return found

    def processes(self) -> dict[psutil.Process, list[str]]:
        """Return all that runs in or from this stranger's folders, with its command line.

        Any of them may end at any moment, so nothing else should be asked of them unguarded.
        """
        found = {}
        for process in psutil.process_iter():
            folder = ""
            command = []
            with contextlib.suppress(psutil.Error, OSError):
                folder = process.cwd() or ""
            with contextlib.suppress(psutil.Error, OSError):
                command = process.cmdline()
            # Not process.exe(), which for the installed Python is the one that its link leads to.
            for place in [folder, *command[:1]]:
                if Path(place).is_relative_to(self.base):
                    found[process] = command
        return found

    def stop_daemon(self) -> None:
        """End the daemon that the setup started, and look at what it leaves."""
        daemons = []
        for process, command in self.processes().items():
            if command[-2:] == ["daemon", "run"]:
                daemons.append(process)
        assert len(daemons) == 1
        daemons[0].terminate()
        daemons[0].wait(ENDING_SECONDS)
        wait_until(lambda: self.processes() == {})
        assert "Traceback" not in (self.home / ".retep" / "daemon.log").read_text()

    def clean_up(self) -> None:
        """End everything and remove every folder, wherever the test stopped."""
        try:
            for terminal in self.terminals:
                terminal.close()
            end = time.monotonic() + ENDING_SECONDS
            running = self.processes()
            while running:
                assert time.monotonic() < end, f"still running: {list(running.values())}"
                for process in running:
                    with contextlib.suppress(psutil.Error):
                        process.terminate()
                for process in psutil.wait_procs(list(running), KILL_SECONDS)[1]:
                    with contextlib.suppress(psutil.Error):
                        process.kill()
                # One that was ending may have started another.
                running = self.processes()
        finally:
            try:
                self._remove_short_folders()
            finally:
                shutil.rmtree(self.base)

    def _remove_short_folders(self) -> None:
        """Remove what a job of this home left in the shared place, and nothing else there."""
        left = []
        jobs = self.home / ".retep" / "jobs"
        if jobs.is_dir() and SHORT.is_dir() and not SHORT.is_symlink():
            for name in os.listdir(jobs):
                if name not in self.jobs_before:
                    shutil.rmtree(SHORT / name, ignore_errors=True)
                    if os.path.lexists(SHORT / name):
                        left.append(str(SHORT / name))
        if not self.short_was_there:
            # It stays if a job of the person's own has begun to use it.
            with contextlib.suppress(OSError):
                SHORT.rmdir()
        assert left == [], "could not be removed"


def readme_blocks() -> list[list[str]]:
    """Return the commands of each block in the README's part Setup, as they were committed."""
    text = git(CHECKOUT, "show", "HEAD:README.md")
    setup = text.split("\n## Setup\n")[1].split("\n## ")[0]
    blocks = []
    for block in re.findall(r"```sh\n(.*?)```", setup, re.DOTALL):
        blocks.append(block.strip().splitlines())
    return blocks


def started(text: str) -> str:
    """Return the ID of the job that `run` says it started."""
    found = re.search(r"^Watch it: retep watch (\w+)$", text, re.MULTILINE)
    assert found is not None, text
    return found[1]


def skip_unless_short_is_usable() -> None:
    """Skip if Retep would refuse the place for short temporary folders, which is not ours to change.

    On GitHub that is a failure, or nobody would notice that the tests with Claude no longer run.
    """
    if not os.path.lexists(SHORT):
        return
    found = os.lstat(SHORT)
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) & 0o077:
        problem = f"{SHORT} is no folder of this user alone, so Retep does not use it"
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail(problem)
        pytest.skip(problem)


def interrupt(number, frame):
    """End the run, once: another Ctrl-C must not cut off the cleaning up that follows."""
    for one in INTERRUPTIONS:
        signal.signal(one, lambda number, frame: None)
    raise KeyboardInterrupt


@contextlib.contextmanager
def undisturbed():
    """Finish what is inside, and only then let an interruption that came meanwhile count."""
    came = []
    before = {}
    for number in INTERRUPTIONS:
        before[number] = signal.signal(number, lambda number, frame: came.append(number))
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    # If the run is ending already, a second one would keep the rest from being cleaned up.
    if came and before[came[0]] is interrupt:
        interrupt(came[0], None)


@pytest.fixture(scope="module")
def cache():
    """uv's cache for all homes here. The person's own cannot be used without writing to it."""
    before = {}
    for number in INTERRUPTIONS:
        # Otherwise a closed window or a cancelled run would end pytest before it cleans up.
        before[number] = signal.signal(number, interrupt)
    folder = Path(tempfile.mkdtemp(prefix="retep-stranger-cache-", dir=SHARED))
    try:
        yield folder
    finally:
        try:
            with undisturbed():
                shutil.rmtree(folder)
        finally:
            for number, handler in before.items():
                signal.signal(number, handler)


@pytest.fixture
def stranger(cache):
    """Somebody who has not installed Retep yet. Afterwards, nothing of theirs is left."""
    base = Path(tempfile.mkdtemp(prefix="retep-stranger-", dir=SHARED))
    made = None
    try:
        made = Stranger(base, cache)
        yield made
    finally:
        with undisturbed():
            if made is None:
                shutil.rmtree(base)
            else:
                made.clean_up()


def check_fixed(stranger: Stranger, job_id: str, agent: str) -> None:
    """Check that a job fixed the typo, on its own branch only."""
    job = stranger.job(job_id)
    assert (job["state"], job["agent"], job["changed_files"]) == ("succeeded", agent, ["README.md"])
    assert git(stranger.repository, "show", f"retep/{job_id}:README.md") == "The engine turns."
    assert (stranger.repository / "README.md").read_text() == "Teh engine turns.\n"


def check_short_folder(stranger: Stranger, job_id: str) -> None:
    """Check that the last job, Claude's, had a short temporary folder, which is gone by now."""
    note = stranger.notes()[-1]
    assert (note["agent"], note["temporary"]) == ("claude", str(SHORT / job_id))
    assert not (SHORT / job_id).exists()


def test_the_readme_leads_to_finished_jobs(stranger):
    skip_unless_short_is_usable()
    stranger.has("codex")
    stranger.has("claude")
    stranger.install()

    text = stranger.types("retep init", (FOLDERS, ""), (WHICH, "1"))
    lines = text.splitlines()
    assert "  ✓ Codex    signed in" in lines and "  ✓ Claude   signed in" in lines
    assert "Ready: 2 agents, 1 project, agents may work in 1." in lines
    assert "  Retep now runs in the background. To end it: retep daemon stop" in lines

    _, reading, editing = readme_blocks()
    # The screen and the README name the same first task.
    assert f"Try it:  {editing[0].replace('<project>', 'engine')}" in lines
    read = stranger.follows(reading, {})
    job = stranger.job(read)
    assert (job["state"], job["profile"], job["changed_files"]) == ("succeeded", "read", [])
    check_fixed(stranger, stranger.follows(editing, {"review": (NEXT, "")}), "codex")

    by_claude = started(stranger.types('retep run engine "Fix a typo" --solo --agent claude'))
    assert "Fixed the typo." in stranger.types(f"retep watch {by_claude}")
    check_fixed(stranger, by_claude, "claude")
    check_short_folder(stranger, by_claude)
    stranger.stop_daemon()


def test_with_only_codex(stranger):
    stranger.has("codex")
    stranger.install()

    text = stranger.types("retep init", (FOLDERS, ""), (WHICH, "1"))
    assert "  ! Claude   not installed. See https://" in text
    assert "Ready: 1 agent, 1 project, agents may work in 1." in text.splitlines()

    check_fixed(stranger, stranger.follows(readme_blocks()[2], {"review": (NEXT, "")}), "codex")
    stranger.stop_daemon()


def test_with_no_agent(stranger):
    stranger.install()

    text = stranger.types("retep init", (FOLDERS, ""), (WHICH, "1"), code=1)
    assert "  ! Codex    not installed. See https://" in text
    assert "  ! Claude   not installed. See https://" in text
    assert "No agent is ready yet." in text.splitlines()

    assert "engine" in stranger.types("retep projects")
    assert "not installed" in stranger.types('retep run engine "Fix a typo" --solo', code=1)
    stranger.stop_daemon()


def test_with_claude_signed_out(stranger):
    skip_unless_short_is_usable()
    stranger.has("codex")
    stranger.has("claude", signed_in=False)
    stranger.install()

    sign_in = [(SIGN_IN, ""), ("you are signed in. ", "")]
    text = stranger.types("retep init", *sign_in, (FOLDERS, ""), (WHICH, "1"))
    assert text.index("  ! Claude   installed, not signed in") < text.index("  ✓ Claude   signed in")
    assert "Ready: 2 agents, 1 project, agents may work in 1." in text.splitlines()

    job_id = started(stranger.types('retep run engine "Fix a typo" --solo --agent claude'))
    stranger.types(f"retep watch {job_id}")
    check_fixed(stranger, job_id, "claude")
    check_short_folder(stranger, job_id)
    stranger.stop_daemon()
