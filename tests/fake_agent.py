"""An agent for tests: a small program that does what a word in its prompt says.

A test asks for a behavior with "fake:<word>" in the task or message. The last such word in
the prompt counts, and without one the agent edits. Tests use the `fake_agent` fixture.

    edit           adds a line to fake.txt, then reports "done"
    nothing        reports "done" without a change
    block          reports "blocked"
    network        reports "needs_approval" for edit+network; edits if it already has that
    person         reports "needs_approval" without a profile
    wait           works until FakeAgent.release() is called, then edits
    hang           never ends by itself
    ignore-term    the same, and ignores SIGTERM
    grandchild     starts a child process, then hangs
    detach         has a command leave a child in a session of its own, then hangs
    leave-child    starts a child process, then edits and ends while the child runs on
    crash          edits, then exits with code 3 and no report
    no-report      edits, then exits with code 0 and no report

With the read profile it never edits. Nothing it starts runs longer than LIFETIME seconds.
"""

import json
import os
import sys
import time
from pathlib import Path

import psutil

from retep.agents.base import Agent, Launch, LaunchRequest, ParsedEvent
from retep.models import Report

LIFETIME = 60

PROGRAM = '''
import json
import os
import re
import signal
import subprocess
import sys
import time

LIFETIME = %d


def say(kind, **values):
    print(json.dumps({"type": kind, **values}), flush=True)


def note(name, value):
    with open(os.path.join(control, name), "a") as handle:
        handle.write(json.dumps(value) + "\\n")


def edit():
    if profile != "read":
        with open("fake.txt", "a") as handle:
            handle.write("fake work\\n")
        say("file", path="fake.txt", change="add")


def finish(outcome, summary, requested_profile=None, reason=None):
    say("usage", input_tokens=10, output_tokens=5)
    say(
        "report",
        outcome=outcome,
        summary=summary,
        requested_profile=requested_profile,
        reason=reason,
    )


def start_child():
    child = subprocess.Popen([sys.executable, __file__, "--child"])
    note("children", child.pid)


if sys.argv[1] == "--detach":
    control = sys.argv[2]
    start_child()
    # As long as a real command takes, so that the supervisor can note the child.
    time.sleep(1)
    sys.exit()

if sys.argv[1] == "--child":
    time.sleep(LIFETIME)
    sys.exit()

control, profile, session = sys.argv[1:]
prompt = sys.stdin.read()
words = re.findall(r"fake:([a-z-]+)", prompt)
word = words[-1] if words else "edit"
if word == "ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if session == "new":
    session = f"session-{os.getpid()}"
note(
    "launches",
    {
        "pid": os.getpid(),
        "session": session,
        "profile": profile,
        "prompt": prompt,
        "folder": os.getcwd(),
        "environment": dict(os.environ),
    },
)
say("session", id=session)
say("message", text=f"Working: {word}")
say("command", command="make test", exit_code=0, output="ok")

if word in ("grandchild", "leave-child"):
    start_child()
if word == "detach":
    command = [sys.executable, __file__, "--detach", control]
    subprocess.run(command, start_new_session=True)
if word in ("hang", "ignore-term", "grandchild", "detach"):
    time.sleep(LIFETIME)
    sys.exit(1)
if word == "wait":
    end = time.monotonic() + LIFETIME
    while not os.path.exists(os.path.join(control, "released")):
        if time.monotonic() > end:
            sys.exit(1)
        time.sleep(0.02)

if word == "network" and profile != "edit+network":
    finish("needs_approval", "Stopped before the install.", "edit+network", "To install a package.")
elif word == "person":
    finish("needs_approval", "Ready to publish.", None, "Only you can publish it.")
elif word == "block":
    finish("blocked", "Could not go on.", None, "The tests need a secret.")
elif word == "nothing":
    finish("done", "Nothing to change.")
else:
    edit()
    if word == "crash":
        print("fake crash", file=sys.stderr)
        sys.exit(3)
    if word != "no-report":
        finish("done", "Edited fake.txt.")
'''


class FakeAgent(Agent):
    """Runs PROGRAM. control is a folder where the program notes what it did."""

    name = "fake"

    def __init__(self, control: Path):
        self.control = control
        self.program = control / "fake_program.py"
        self.program.write_text(PROGRAM.replace("%d", str(LIFETIME)), encoding="utf-8")
        self.missing: str | None = None  # what available() answers
        self.requests: list[LaunchRequest] = []  # every request given to launch()

    def available(self) -> str | None:
        return self.missing

    def launch(self, request: LaunchRequest) -> Launch:
        self.requests.append(request)
        session = request.session_id or "new"
        command = [
            sys.executable,
            str(self.program),
            str(self.control),
            request.profile,
            session,
        ]
        return Launch(command, {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]})

    def read_line(self, line: str) -> list[ParsedEvent]:
        data = _parse(line)
        kind = data.pop("type", None)
        if kind == "message":
            return [ParsedEvent("message", data["text"], {})]
        if kind == "command":
            return [ParsedEvent("command", data.pop("command"), data)]
        if kind == "file":
            return [ParsedEvent("file", data.pop("path"), data)]
        if kind == "usage":
            text = f"{data['input_tokens']} tokens in, {data['output_tokens']} out"
            return [ParsedEvent("usage", text, data)]
        return []

    def session_id(self, line: str) -> str | None:
        data = _parse(line)
        if data.get("type") == "session":
            return data["id"]
        return None

    def report(self, output: Path) -> Report | None:
        found = None
        for line in output.read_text(encoding="utf-8").splitlines():
            data = _parse(line)
            if data.pop("type", None) == "report":
                found = Report(**data)
        return found

    def release(self) -> None:
        """Let agents that were told to wait go on."""
        (self.control / "released").touch()

    def launches(self) -> list[dict]:
        """Return a dict for each start of the program, in order.

        Its keys are pid, session, profile, prompt, folder and environment.
        """
        return self._notes("launches")

    def children(self) -> list[int]:
        """Return the process IDs of the children the program started."""
        return self._notes("children")

    def running(self) -> list[int]:
        """Return the process IDs of the programs and children that are still running."""
        pids = self.children()
        for launch in self.launches():
            pids.append(launch["pid"])
        result = []
        for pid in pids:
            if self._is_ours(pid):
                result.append(pid)
        return result

    def wait_for_launches(self, count: int, seconds: float = 10) -> list[dict]:
        """Wait until the program was started this many times, and return launches()."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            launches = self.launches()
            if len(launches) >= count:
                return launches
            time.sleep(0.02)
        raise AssertionError(f"the fake agent was started {len(self.launches())} times")

    def kill_all(self) -> None:
        """End everything that is still running."""
        for pid in self.running():
            try:
                process = psutil.Process(pid)
                process.kill()
                process.wait(5)
            except psutil.NoSuchProcess:
                pass

    def _notes(self, name: str) -> list:
        file = self.control / name
        if not file.exists():
            return []
        result = []
        for line in file.read_text(encoding="utf-8").splitlines(keepends=True):
            # The last line may still be on its way.
            if line.endswith("\n"):
                result.append(json.loads(line))
        return result

    def _is_ours(self, pid: int) -> bool:
        """A process ID may have been given to another program since."""
        try:
            process = psutil.Process(pid)
            if process.status() == psutil.STATUS_ZOMBIE:
                return False
            return str(self.program) in process.cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            return False


def _parse(line: str) -> dict:
    """Return the JSON object in a line, or an empty one."""
    try:
        data = json.loads(line)
    except ValueError:
        return {}
    if type(data) is not dict:
        return {}
    return data
