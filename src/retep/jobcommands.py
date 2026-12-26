"""The commands about jobs. Each takes (args, as_json), prints, and returns an exit code.

commands.COMMANDS lists them. `projects allow` and `projects disallow` are reached through
commands.run_projects, which passes on the arguments after that word.

commands imports this module to build its table, so this module imports commands only
inside functions.

What the daemon sends back is untrusted: it is printed only through render.clean, or
laid out by jobrender.
"""

import json
import re
import shlex
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import quote

from rich.console import Console
from rich.padding import Padding
from rich.text import Text

from retep import client, jobrender, render

POLL_SECONDS = 1.0
# A job in another state gets no more events until it is resumed.
ACTIVE_STATES = ("queued", "running")
# The states a job can be in for each command that takes one. None means any.
STATES_FOR = {
    "jobs": None,
    "logs": None,
    "stop": ["queued", "running", "needs_approval", "interrupted"],
    "resume": ["succeeded", "failed", "needs_approval", "interrupted"],
    "approve": ["needs_approval"],
    "review": ["succeeded", "failed", "cancelled", "needs_approval", "interrupted"],
}
MAX_CHOICES = 8
# Longer than the daemon needs to make the largest worktree: gitio.WRITE_SECONDS for each of a
# few commands.
SUBMIT_TIMEOUT = 1200
# How long to go on watching while the daemon does not answer, as when it is restarted.
RESTART_SECONDS = 30
# How much of an agent's own words the approval shows. More could hide what is asked for.
REQUEST_LENGTH = 500

# Added to a task with --async.
AWAY = (
    "\n\nThe person is away and cannot answer. Where something small is unclear, choose the simplest"
    " option that is easy to undo, go on, and list those choices in your report."
    " Do not go beyond the task or your permissions."
)

def run_allow(args: list[str], as_json: bool) -> int:
    """projects allow <name> [--setup CMD | --no-setup]: ask, then let agents run there."""
    usage = "projects allow <name> [--setup CMD | --no-setup] [--json]"
    words, options = _parse(args, ["--setup"], ["--no-setup"], usage)
    if len(words) != 1 or len(options) > 1:
        raise _usage(usage)
    given = options.get("--setup")
    if given is not None and not given.strip():
        raise _usage(usage)
    daemon_client = client.Client()
    setup = daemon_client.get("/projects/setup?name=" + quote(words[0], safe=""))
    # With --json, stdout carries only the JSON answer.
    out = sys.stderr if as_json else sys.stdout

    if "--setup" in options:
        command = given
    elif "--no-setup" in options:
        command = None
    elif setup["allowed"]:
        command = setup["setup_command"]
    else:
        command = setup["proposed"]
    # What is shown must be exactly what will run.
    if command is not None and render.clean(command) != command:
        print("The setup command must be one line of plain text.", file=sys.stderr)
        return 1

    print(f"Project: {render.clean(setup['name'])}", file=out)
    print(f"Folder:  {render.clean(setup['path'])}", file=out)
    if setup["kind"] == "folder":
        print("This folder has no repository, so jobs there can only read it.", file=out)
    if command is None:
        print("Setup command: none", file=out)
    else:
        print(f"Setup command: {command}", file=out)
        print(
            "It runs before a job's agent starts, with network access and outside the agent's"
            " limits, on the files of the commit the job starts from.",
            file=out,
        )
    if setup["allowed"]:
        print("Agents are already allowed here.", file=out)
    proposed = setup["proposed"]
    if proposed is not None and proposed != command:
        print(f"Retep would propose: {render.clean(proposed)}", file=out)

    agreed = _commands()._ask_yes("Let agents run in this project?", out)
    if agreed is None:
        print("This needs a terminal to answer in. Nothing was changed.", file=sys.stderr)
        return 1
    if not agreed:
        print("Nothing was changed.", file=out)
        if as_json:
            _print_json({"changed": False})
        return 0
    body = {"name": words[0], "setup_command": command}
    answer = daemon_client.post("/projects/allow", body)
    if as_json:
        _print_json(answer)
    else:
        print(f"Agents may now run in {render.clean(answer['name'])}.")
    return 0


def run_disallow(args: list[str], as_json: bool) -> int:
    """projects disallow <name>: refuse future jobs there."""
    if len(args) != 1:
        raise _usage("projects disallow <name> [--json]")
    answer = client.Client().post("/projects/disallow", {"name": args[0]})
    if as_json:
        _print_json(answer)
    else:
        print(f"New jobs in {render.clean(answer['name'])} will be refused.")
    return 0


def run_run(args: list[str], as_json: bool, started: Callable[[str], None] | None = None) -> int:
    """run <project> <task> [--profile P] [--from REF] [--agent A] [--model M] [--follow]: start a job.

    started, if given, is called with the job's ID.
    With --follow, the exit code is 0 only if the job succeeds or Ctrl-C ends the watching.
    """
    usage = "run <project> <task> [--profile P] [--from REF] [--agent A] [--model M] [--follow | --async] [--json]"
    words, options = _parse(args, ["--profile", "--from", "--agent", "--model"], ["--follow", "--async"], usage)
    if len(words) < 2:
        raise _usage(usage)
    task = " ".join(words[1:])
    away = "--async" in options
    if not task.strip() or (away and "--follow" in options):
        raise _usage(usage)
    if away:
        task += AWAY
    body = {
        "project": words[0],
        "prompt": task,
        "profile": options.get("--profile", "edit"),
        "agent": options.get("--agent"),
        "from_ref": options.get("--from"),
        "model": options.get("--model"),
        "origin": "cli",
        "submission_id": _new_submission(),
    }
    daemon_client = client.Client()
    try:
        answer = _submit(daemon_client, body)
    except client.NoAnswer:
        print("The daemon did not answer, but may have accepted the job.", file=sys.stderr)
        print("Before you run this again, check: retep jobs", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        message = "The job may still start. Check: retep jobs. To end it: retep stop <id>"
        print("\n" + message, file=sys.stderr)
        return 130
    job = answer["job"]
    follow = "--follow" in options
    if as_json:
        if follow:
            # One object per line: the job first, then its events.
            print(json.dumps(answer), flush=True)
        else:
            _print_json(answer)
    else:
        _print_started(job)
    if started is not None:
        started(job["id"])
    if follow:
        state = _follow(daemon_client, job["id"], as_json)
        return 0 if state in (None, "succeeded") else 1
    if not as_json:
        print(f"Watch it: retep logs {render.clean(job['id'])} --follow")
        if away:
            _say_away(daemon_client)
    return 0


def _say_away(daemon_client) -> None:
    """Say what could keep a job from going on while the person is away."""
    print("It was told that you are away, so it decides small things itself and lists them.")
    if not daemon_client.get("/notify")["on"]:
        print("To hear when it ends: retep notify on")
    if not daemon_client.get("/awake")["on"]:
        print("A sleeping Mac stops it. To stay awake for jobs: retep awake on")
    print("Leave the lid open and the Mac on power.")


def _new_submission() -> str:
    return uuid.uuid4().hex


def _submit(daemon_client, body: dict) -> dict:
    """Submit a job. Without an answer, ask once more: the same submission makes no second job."""
    try:
        return daemon_client.post("/jobs", body, timeout=SUBMIT_TIMEOUT)
    except client.NoAnswer:
        pass
    try:
        return daemon_client.post("/jobs", body)
    except client.DaemonUnavailable as error:
        raise client.NoAnswer(str(error)) from error


def run_jobs(args: list[str], as_json: bool) -> int:
    """jobs [<project> | <id> | copies]: list jobs, or show one."""
    if args and args[0] == "copies":
        from retep import copiescommand  # It imports this module.

        return copiescommand.run_copies(args[1:], as_json)
    for arg in args:
        if arg.startswith("--"):
            raise _usage("jobs [<project> | <id> | copies] [--json]")
    # A project's name with spaces may come unquoted.
    answer = _jobs_or_job(" ".join(args)) if args else client.Client().get("/jobs")
    if as_json:
        _print_json(answer)
    elif "job" in answer:
        # Without cropping, the terminal wraps long commands, and they can be copied whole.
        Console().print(jobrender.render_job(answer["job"], time.time()), crop=False)
    elif args and not answer["jobs"]:
        name = render.clean(answer["project"])
        print(f"No jobs in {name} yet. Start one: retep run {shlex.quote(name)} <task>")
    else:
        Console().print(jobrender.render_jobs(answer["jobs"], time.time()))
        if answer["jobs"]:
            print("\nOpen one: retep jobs <id>")
    return 0


def _jobs_or_job(name: str) -> dict:
    """Return the job whose ID starts this way, or else the jobs of the project with this name."""
    daemon_client = client.Client()
    in_project = "/jobs?project=" + quote(name, safe="")
    if re.fullmatch(r"[0-9a-f]+", name) is None:
        return daemon_client.get(in_project)
    try:
        return daemon_client.get(_job_path(name))
    except client.RequestFailed as error:
        no_job = error
    try:
        return daemon_client.get(in_project)
    except client.RequestFailed:
        raise no_job from None


def fits(name: str, job: dict) -> bool:
    """Say whether a command that takes a job can be used on this one."""
    states = STATES_FOR[name]
    if name == "resume" and jobrender.is_cleared(job):
        return False
    return states is None or job["state"] in states


def _which(name: str) -> int:
    """Without an ID, list the newest jobs that a command can be used on."""
    jobs = []
    for job in client.Client().get("/jobs")["jobs"]:
        if fits(name, job):
            jobs.append(job)
    if not jobs:
        print(f"There is no job for {name} now. All jobs: retep jobs", file=sys.stderr)
        return 2
    Console().print(jobrender.render_jobs(jobs[:MAX_CHOICES], time.time()))
    print(f"\nWhich one? retep {name} <id>")
    return 2


def run_logs(args: list[str], as_json: bool) -> int:
    """logs <id> [--follow] [--raw]: show what happened in a job."""
    usage = "logs <id> [--follow] [--raw] [--json]"
    words, options = _parse(args, [], ["--follow", "--raw"], usage)
    if not words and not as_json:
        return _which("logs")
    if len(words) != 1:
        raise _usage(usage)
    daemon_client = client.Client()
    if "--raw" in options:
        return _raw(daemon_client, words[0], "--follow" in options)
    if "--follow" in options:
        _follow(daemon_client, words[0], as_json)
        return 0
    answer = daemon_client.get(_job_path(words[0]) + "/events?after=0")
    if as_json:
        _print_json(answer)
    elif answer["events"]:
        _print_events(answer["events"])
    else:
        print("No events yet.")
    return 0


def run_stop(args: list[str], as_json: bool) -> int:
    """stop <id>: stop a job."""
    if not args and not as_json:
        return _which("stop")
    if len(args) != 1:
        raise _usage("stop <id> [--json]")
    answer = client.Client().post(_job_path(args[0]) + "/stop")
    job = answer["job"]
    if as_json:
        _print_json(answer)
    elif job["state"] == "cancelled":
        _print_state(job)
    else:
        print(f"Job {render.clean(job['id'])} has ended already: {render.state_name(job['state'])}.")
        print(render.clean(jobrender.step_after(job["id"], job["state"])))
    return 0


def run_resume(args: list[str], as_json: bool) -> int:
    """resume <id> [message] [--agent A | --after-reset]: give a job another attempt."""
    usage = "resume <id> [message] [--agent A | --after-reset] [--json]"
    words, options = _parse(args, ["--agent"], ["--after-reset"], usage)
    if not words and not options and not as_json:
        return _which("resume")
    if not words or len(options) > 1:
        raise _usage(usage)
    message = " ".join(words[1:])
    if not message.strip():
        message = None
    body = {"message": message, "agent": options.get("--agent")}
    if "--after-reset" in options:
        body["after_reset"] = True
    answer = client.Client().post(_job_path(words[0]) + "/resume", body)
    if as_json:
        _print_json(answer)
    elif answer["job"].get("waits_until"):
        _print_waits(answer["job"])
    else:
        _print_queued_again(answer["job"])
    return 0


def run_approve(args: list[str], as_json: bool) -> int:
    """approve <id>: show what a job asks for, then approve or refuse it."""
    if not args and not as_json:
        return _which("approve")
    if len(args) != 1:
        raise _usage("approve <id> [--json]")
    daemon_client = client.Client()
    shown = daemon_client.get(_job_path(args[0]))
    job = shown["job"]
    if job["state"] != "needs_approval":
        message = f"Job {job['id']} is not waiting for approval: it is {render.state_name(job['state'])}."
        print(render.clean(message), file=sys.stderr)
        return 1
    out = sys.stderr if as_json else sys.stdout
    report = job["report"] or {}
    requested = report.get("requested_profile")
    _print_request(job, report, out)

    if not _has_terminal():
        print("Approval needs a terminal. Nothing was changed.", file=sys.stderr)
        return 1
    if requested is None:
        print("Retep cannot grant this: only you can do it.", file=out)
        print(f"Once done, continue with: retep resume {render.clean(job['id'])}", file=out)
        question = "Type refuse to end the job, or press Enter to leave it: "
    else:
        granted = render.clean(requested)
        question = f"Type approve to grant {granted}, refuse, or press Enter to leave it: "
    answer = _ask(question, out)

    # The whole word is asked for, so that a stray key grants and ends nothing.
    if answer == "refuse":
        action = "refuse"
    elif answer == "approve" and requested is not None:
        action = "approve"
    else:
        print("Nothing was changed.", file=out)
        if as_json:
            _print_json({"changed": False})
        return 0
    # By the job's whole ID, so that it is the job that was shown.
    path = _job_path(job["id"])
    # The job may have been resumed elsewhere meanwhile, and ask for something else now.
    if not _same_request(shown, daemon_client.get(path)):
        print("The job has changed since it was shown. Nothing was changed.", file=sys.stderr)
        return 1
    result = daemon_client.post(path + "/" + action)
    if as_json:
        _print_json(result)
    elif action == "approve":
        _print_queued_again(result["job"])
    else:
        _print_state(result["job"])
    return 0


def _same_request(shown: dict, current: dict) -> bool:
    """Say whether two answers about a job show the same request of the same attempt."""
    for name in ("state", "report"):
        if shown["job"][name] != current["job"][name]:
            return False
    return len(shown["attempts"]) == len(current["attempts"])


def _print_request(job: dict, report: dict, out) -> None:
    """Show a request. What is asked for comes last, next to the question.

    The agent's words are cut and indented, so that they cannot pass for lines of Retep's.
    """
    requested = report.get("requested_profile")
    print(f"Job {render.clean(job['id'])} in {render.clean(job['project_name'])}", file=out)
    parts = [("Task:", job["prompt"]), ("Reason:", report.get("reason") or "none given")]
    if report.get("summary"):
        parts.append(("So far:", report["summary"]))
    console = Console(file=out)
    was_cut = False
    for label, words in parts:
        text = " ".join(render.clean(words).split())
        if len(text) > REQUEST_LENGTH:
            text = text[:REQUEST_LENGTH] + "…"
            was_cut = True
        print(label, file=out)
        console.print(Padding(Text(text, overflow="fold"), (0, 0, 0, 4), expand=False))
    if was_cut:
        print(f"In full: retep jobs {render.clean(job['id'])}", file=out)
    if requested is None:
        print("Asks for something no profile covers.", file=out)
    else:
        now = render.clean(job["profile"])
        print(f"Asks for: {render.clean(requested)} (the job has {now})", file=out)
        print("It is granted to one more attempt only.", file=out)


def _print_started(job: dict) -> None:
    job_id = render.clean(job["id"])
    print(f"Job {job_id} is {render.state_name(job['state'])}.")
    print(f"Runs: {jobrender.agent_name(job)}, with the profile {render.clean(job['profile'])}")
    if job["base_commit"] is not None:
        start = render.clean(job["base_commit"])[:12]
        if job["base_ref"] is not None:
            start = f"{render.clean(job['base_ref'])} at {start}"
        print(f"Starts from: {start}")
    if job["uncommitted"]:
        print(
            f"Warning: uncommitted changes in the main folder ({job['uncommitted']})"
            " are not included."
        )
    if job.get("note"):
        print(render.clean(job["note"]))


def _print_state(job: dict) -> None:
    print(render.clean(f"Job {job['id']}: {render.state_name(job['state'])}"))


def _print_queued_again(job: dict) -> None:
    _print_state(job)
    if job.get("note"):
        print(render.clean(job["note"]))
    print(f"Watch it: retep logs {render.clean(job['id'])} --follow")


def _print_waits(job: dict) -> None:
    job_id = render.clean(job["id"])
    at = render.when(job["waits_until"], time.time())
    print(f"Job {job_id} waits for the {render.clean(job['agent']).capitalize()} plan and goes on by itself: {at}")
    print("If the Mac is asleep or off then, it goes on once Retep runs again.")
    if job.get("note"):
        print(render.clean(job["note"]))
    print(f"Start it now instead: retep resume {job_id}")
    print(f"Stop it for good, so that it cannot be resumed: retep stop {job_id}")


def _print_events(events: list[dict]) -> None:
    console = Console()
    for event in events:
        console.print(jobrender.render_event(event))


def _follow(daemon_client, job_id: str, as_json: bool) -> str | None:
    """Print events as they come, until the job gets no more. Return its state then.

    Ctrl-C only stops watching, and then the answer is None.
    """
    path = _job_path(job_id)
    after = 0
    answer = None
    queued_looks = 0
    try:
        while True:
            answer = _look_again(daemon_client, f"{path}/events?after={after}", answer)
            events = answer["events"]
            if answer["state"] == "queued":
                queued_looks += 1
                # A free place is taken at once, so by the second look there was none.
                if queued_looks == 2 and not as_json:
                    print(f"It is waiting for its turn. For what: retep jobs {job_id}", flush=True)
            if events:
                after = events[-1]["number"]
                if as_json:
                    for event in events:
                        print(json.dumps(event))
                else:
                    _print_events(events)
                sys.stdout.flush()
            # The state was read before the events, so none are left behind.
            if answer["state"] not in ACTIVE_STATES:
                break
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        _print_stopped_watching(job_id)
        return None
    state = answer["state"]
    if not as_json:
        print(render.clean(f"Job {job_id}: {render.state_name(state)}"))
        print(render.clean(jobrender.step_after(job_id, state)))
    return state


def _look_again(daemon_client, path: str, last: dict | None) -> dict:
    """Ask the daemon while watching. Once it has answered, wait out a restart of it."""
    end = time.monotonic() + RESTART_SECONDS
    while True:
        try:
            return daemon_client.get(path)
        except client.DaemonUnavailable:
            if last is None:
                raise
            if time.monotonic() >= end:
                print("The job goes on without Retep's daemon.", file=sys.stderr)
                raise
        time.sleep(POLL_SECONDS)


def _raw(daemon_client, job_id: str, follow: bool) -> int:
    """Print the output of the setup command and the agent, from the files of every attempt.

    The agent's error output follows last, once the job has failed.
    """
    path = _job_path(job_id)
    # How far each file has been printed.
    offsets = {}
    unreadable = set()
    answer = None
    try:
        while True:
            # Asked before reading, so an ended job's files are complete when read.
            answer = _look_again(daemon_client, path, answer)
            active = follow and answer["job"]["state"] in ACTIVE_STATES
            for attempt in answer["attempts"]:
                folder = Path(answer["folder"]) / "attempts" / str(attempt["number"])
                output = folder / "output.jsonl"
                # Setup has ended once the agent's output is there.
                in_setup = active and not output.exists()
                _print_new(folder / "setup.log", offsets, in_setup, unreadable)
                _print_new(output, offsets, active, unreadable)
                if not active and attempt is answer["attempts"][-1]:
                    if answer["job"]["state"] in ("failed", "interrupted"):
                        _print_new(folder / "errors.log", offsets, False, unreadable)
            sys.stdout.flush()
            if not active:
                return 1 if unreadable else 0
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        _print_stopped_watching(job_id)
        return 0


def _print_new(file: Path, offsets: dict, growing: bool, unreadable: set) -> None:
    """Print what a file has gained since the last time."""
    offset = offsets.get(file, 0)
    for line in _lines_from(file, offset, growing, unreadable):
        offset += len(line)
        text = line.decode("utf-8", errors="replace").rstrip("\r\n")
        print(render.clean(text))
    offsets[file] = offset


def _lines_from(output: Path, offset: int, growing: bool, unreadable: set) -> Iterator[bytes]:
    """Yield the file's lines from offset on.

    While the file is growing, a line without its end is left for later. A file that
    cannot be read is reported once and added to unreadable. Trouble with printing the
    lines, such as a closed pipe, is the caller's and does not arrive here.
    """
    try:
        with output.open("rb") as file:
            file.seek(offset)
            for line in file:
                if growing and not line.endswith(b"\n"):
                    break
                yield line
    except FileNotFoundError:
        # The attempt has not started writing.
        pass
    except OSError as error:
        if output not in unreadable:
            unreadable.add(output)
            print(render.clean(f"Cannot read {output}: {error.strerror}."), file=sys.stderr)


def _print_stopped_watching(job_id: str) -> None:
    message = f"Stopped watching. Job {job_id} is not affected; to end it: retep stop {job_id}"
    print(render.clean(message), file=sys.stderr)


def _job_path(job_id: str) -> str:
    """Return the route of a job. Anything but letters and digits could name another route."""
    if not job_id.isalnum():
        raise client.RequestFailed(f"There is no job {job_id}.")
    return "/jobs/" + job_id


def _has_terminal() -> bool:
    return sys.stdin.isatty()


def _ask(question: str, out) -> str:
    """Ask on out and return the answer in lower case. No answer at all is an empty one."""
    print(question, end="", file=out, flush=True)
    try:
        answer = input()
    except (EOFError, KeyboardInterrupt):
        print(file=out)
        return ""
    return answer.strip().lower()


def _parse(
    args: list[str], valued: list[str], switches: list[str], usage: str
) -> tuple[list[str], dict]:
    """Split arguments into plain words and options, given as `--name value` or `--name=value`.

    Only the second form takes a value that starts with two dashes: in the first, the value
    was most likely forgotten. An option's name has no space, so "--x is ignored" is a word.
    After "--", everything is a word.
    """
    words = []
    options = {}
    waiting = list(args)
    while waiting:
        arg = waiting.pop(0)
        if arg == "--":
            words.extend(waiting)
            break
        name, equals, value = arg.partition("=")
        if not arg.startswith("--") or " " in name:
            words.append(arg)
            continue
        if name in switches and not equals:
            options[name] = True
        elif name in valued and equals:
            options[name] = value
        elif name in valued and waiting and not waiting[0].startswith("--"):
            options[name] = waiting.pop(0)
        elif name in valued or name in switches:
            raise _usage(usage)
        else:
            raise _usage(f"{usage} (there is no option {name})")
    return words, options


def _commands():
    from retep import commands

    return commands


def _usage(text: str) -> Exception:
    return _commands().UsageError(text)


def _print_json(value: dict) -> None:
    _commands()._print_json(value)
