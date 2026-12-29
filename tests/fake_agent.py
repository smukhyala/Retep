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
    edit-hang      edits, then never ends by itself
    used-up        edits, then gives up because its plan is used up
    old-report     edits, and reports "done" without an explanation, as agents once did

In a team, FakeAgent.script says what the agent with a role does. Without a script, the word in
the person's task counts for every role, and the result in its report is one with which the job
goes on: a small plan, tests that pass, and an approval.

As soon as it starts, it says that it used 10 tokens in and 5 out.
With the read profile it never edits. Nothing it starts runs longer than LIFETIME seconds.
"""

import json
import os
import sys
import time
from pathlib import Path

import psutil

from retep import paths
from retep.agents.base import Agent, Launch, LaunchRequest, ParsedEvent
from retep.jobstore import JobStore
from retep.models import Report
from retep.planlimit import UsedUp
from retep.tokens import Tokens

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
    for name, text in script.get("files", {}).items():
        with open(name, "w") as handle:
            handle.write(text)
        say("file", path=name, change="add")
    if "shell" in script:
        subprocess.run(["/bin/sh", "-c", script["shell"]], check=True)
    if "files" not in script and "shell" not in script and profile != "read":
        with open("fake.txt", "a") as handle:
            handle.write("fake work\\n")
        say("file", path="fake.txt", change="add")


def finish(outcome, summary, requested_profile=None, reason=None):
    say("usage", input_tokens=10, output_tokens=5)
    explanation = {
        "did": "Did the fake work",
        "eli5": "I wrote one line in a file.",
        "decisions": [{"what": "Wrote one line", "why": "A test needs a change."}],
    }
    if word == "old-report":
        explanation = {}
    report = {
        "outcome": outcome,
        "summary": summary,
        "requested_profile": requested_profile,
        "reason": reason,
        **explanation,
        **script.get("report", {}),
    }
    if "result" in script:
        report["result"] = script["result"]
    say("report", **report)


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

control, profile, session = sys.argv[1:4]
script = {}
if len(sys.argv) > 4:
    with open(sys.argv[4]) as handle:
        script = json.load(handle)
prompt = sys.stdin.read()
words = re.findall(r"fake:([a-z-]+)", prompt)
word = script.get("word") or (words[-1] if words else "edit")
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
        "job": script.get("job"),
        "attempt": script.get("attempt"),
    },
)
say("session", id=session)
say("tokens", input_tokens=10, output_tokens=5)
say("message", text=f"Working: {word}")
for command, exit_code in script.get("commands", [["make test", 0]]):
    say("command", command=command, exit_code=exit_code, output="ok")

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
    if word == "edit-hang":
        note("edited", os.getpid())
        time.sleep(LIFETIME)
        sys.exit(1)
    if word == "used-up":
        say("used-up", resets_at=script.get("resets_at"))
        sys.exit(1)
    if word != "no-report":
        finish("done", "Edited fake.txt.")
'''


# What each role reports without a script.
RESULTS = {
    "orchestrator": {
        "size": "small",
        "done_when": ["It works."],
        "pieces": [
            {"title": "The work", "task": "Do it.", "doing": "doing it", "eli5": "Doing it.", "files": [], "after": []}
        ],
    },
    "tester": {"verdict": "pass", "commands": ["make test"], "problems": [], "why": None},
    "reviewer": {"verdict": "approve", "problems": [], "question": None, "recap": "It is better now."},
}
RESULTS["checker"] = {**RESULTS["tester"], **RESULTS["reviewer"], "tests": "pass"}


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

    def script(self, role: str, *results: dict) -> None:
        """Say what a role does in each of its attempts, the first one first.

        role can name a piece, as in "worker 2". Each entry can have, all of them optional:
        "result", as the role returns it; "word", as in a task; "files", {name: content} to
        write; "shell", a command to run in the copy; "resets_at", for "used-up";
        "commands", [[command, exit code]] that it says it ran; and "report", fields to replace
        in the report. After the last entry, an attempt goes without. It also holds for a Retep
        that runs in another process.
        """
        file = self.control / "scripts.json"
        scripts = json.loads(file.read_text()) if file.exists() else {}
        scripts[role] = results
        file.write_text(json.dumps(scripts))

    def _script_of(self, request: LaunchRequest) -> Path | None:
        """Return the file with what an agent of a team does, or None for any other job."""
        attempt = request.schema.parent
        if attempt.parent.name != "attempts":
            return None
        jobs = JobStore(paths.db_path())
        try:
            job = jobs.job(attempt.parent.parent.name)
        finally:
            jobs.close()
        if job.role is None:
            return None
        file = self.control / "scripts.json"
        scripts = json.loads(file.read_text()) if file.exists() else {}
        results = scripts.get(f"{job.role} {job.piece}") or scripts.get(job.role) or []
        number = int(attempt.name)
        chosen = {"job": job.id, "attempt": number}
        if job.role in RESULTS:
            chosen["result"] = RESULTS[job.role]
        if number <= len(results):
            chosen.update(results[number - 1])
        script = self.control / f"script-{job.id}-{number}.json"
        script.write_text(json.dumps(chosen))
        return script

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
        script = self._script_of(request)
        if script is not None:
            command.append(str(script))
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

    def tokens(self, output: Path, session_id: str | None, ended: bool) -> Tokens | None:
        if not output.exists():
            return None
        for line in output.read_text(encoding="utf-8").splitlines():
            data = _parse(line)
            if data.get("type") == "tokens":
                return Tokens(data["input_tokens"] + data["output_tokens"], 0)
        return None

    def used_up(self, output: Path) -> UsedUp | None:
        for line in output.read_text(encoding="utf-8").splitlines():
            data = _parse(line)
            if data.get("type") == "used-up":
                return UsedUp(data["resets_at"])
        return None

    def release(self) -> None:
        """Let agents that were told to wait go on."""
        (self.control / "released").touch()

    def launches(self) -> list[dict]:
        """Return a dict for each start of the program, in order.

        Its keys are pid, session, profile, prompt, folder and environment, and for an agent of
        a team also job and attempt.
        """
        return self._notes("launches")

    def wait_for_edits(self, count: int, seconds: float = 15) -> None:
        """Wait until this many programs that were told to edit and hang have edited."""
        end = time.monotonic() + seconds
        while len(self._notes("edited")) < count:
            assert time.monotonic() < end, "the fake agent did not edit"
            time.sleep(0.02)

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
