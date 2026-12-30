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

from retep import client, jobrender, last, launcher, render, setupcheck
from retep.agents.output import PIECE_START
from retep.models import start_name

POLL_SECONDS = 1.0
# A job in another state gets no more events until it is resumed.
ACTIVE_STATES = ("queued", "running")
# The states a job can be in for each command that takes one. None means any.
STATES_FOR = {
    "jobs": None,
    "logs": None,
    "watch": None,
    "stop": ["queued", "running", "needs_approval", "interrupted"],
    "resume": ["succeeded", "failed", "needs_approval", "interrupted"],
    "approve": ["needs_approval"],
    "review": ["succeeded", "failed", "cancelled", "needs_approval", "interrupted"],
}
MAX_CHOICES = 8
# Longer than the daemon needs to make the largest worktree: gitio.WRITE_SECONDS for each of a
# few commands.
SUBMIT_TIMEOUT = 1200
# A check makes a copy as a job does, runs setup, and then removes the copy again.
CHECK_TIMEOUT = setupcheck.SECONDS + 2 * SUBMIT_TIMEOUT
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

# What a person has to know before agents may work in a project.
SETUP_WARNING = (
    "An agent works on a copy and cannot push or merge. First, a project's setup command",
    "runs as you, with the network and outside that protection. Choose only projects",
    "whose code you trust. Setup also runs for jobs that only read, and in a team once",
    "in each copy.",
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
    try:
        agreed = ask_allow(daemon_client, setup, command, out)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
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
        # A folder without a repository gets no copy, so there is nothing to try.
        if command is not None and setup["kind"] == "git":
            print(f"Try its setup now: retep projects check {render.clean(shlex.quote(words[0]))}")
    return 0


def run_check(args: list[str], as_json: bool) -> int:
    """projects check <name>: try the setup command in a fresh copy, without an agent."""
    if len(args) != 1:
        raise _usage("projects check <name> [--json]")
    daemon_client = client.Client()
    setup = daemon_client.get("/projects/setup?name=" + quote(args[0], safe=""))
    name = render.clean(setup["name"])
    nothing = None
    if setup["kind"] == "folder":
        nothing = f"{name} has no repository, so it has no setup to check."
    elif setup["allowed"] and setup["setup_command"] is None:
        nothing = f"{name} has no setup command."
    if nothing is not None:
        if as_json:
            print(nothing, file=sys.stderr)
            _print_json({"checked": False})
        else:
            print(nothing)
        return 0

    body = {"name": args[0]}
    # Where agents are not allowed, the daemon refuses, and says what to do.
    if setup["allowed"]:
        start = _get_start(daemon_client, args[0], None)
        if _takes_a_yes(start):
            without_terminal = "Setup is not tried. To be asked about it, use a terminal, without --json."
            question = "Try setup on it? [y/N] "
            try:
                agreed = _ask_for_yes(start, args[0], None, as_json, without_terminal, question)
            except KeyboardInterrupt:
                print("\nNothing was tried.", file=sys.stderr)
                return 130
            if agreed is None:
                if as_json:
                    _print_json({"checked": False})
                    return 1
                if not _has_terminal():
                    return 1
                print("Nothing was tried.")
                return 0
            body["setup_commit"] = agreed
        command = render.clean(setup["setup_command"])
        print(
            f"Trying setup in {name}: {command}. This can take a few minutes.",
            file=sys.stderr if as_json else sys.stdout,
            flush=True,
        )
    try:
        answer = daemon_client.post("/projects/check", body, CHECK_TIMEOUT)
    except KeyboardInterrupt:
        # The daemon works on: a request that nobody waits for any more is not ended.
        print("\nThe check goes on without you, and removes its copy when it ends, if it can.", file=sys.stderr)
        print("Until then a second one is refused. To end it now: retep daemon restart", file=sys.stderr)
        return 130
    if as_json:
        _print_json(answer)
    elif answer["ok"]:
        print(f"Setup works in {name} ({answer['seconds']:.0f} s).")
    else:
        print(f"Setup fails in {name}: {render.clean(answer['cause'])}")
        print(f"Its output: {render.clean(answer['log'])}")
    if answer["left"] is not None:
        print(render.clean(answer["left"]), file=sys.stderr)
    return 0 if answer["ok"] else 1


def ask_allow(daemon, setup: dict, command: str | None, out) -> bool | None:
    """Show on out what allowing a project means, with this setup command, and ask.

    setup is the answer of GET /projects/setup. Return None if the input has ended. Raises
    ValueError, before showing anything, for a command that cannot be shown as it is.
    """
    # What is shown must be exactly what will run.
    if command is not None and render.clean(command) != command:
        raise ValueError("The setup command must be one line of plain text.")

    print(f"Project: {render.clean(setup['name'])}", file=out)
    print(f"Folder:  {render.clean(setup['path'])}", file=out)
    if setup["kind"] == "folder":
        print("This folder has no repository, so jobs there can only read it.", file=out)
    if command is None:
        print("Setup command: none", file=out)
    else:
        print(f"Setup command: {command}", file=out)
        print(" ".join(SETUP_WARNING), file=out)
        print("Setup runs on the files of the commit the job starts from.", file=out)
    if setup["allowed"]:
        print("Agents are already allowed here.", file=out)
    proposed = setup["proposed"]
    if proposed is not None and proposed != command:
        print(f"Retep would propose: {render.clean(proposed)}", file=out)
    return _commands()._ask_yes("Let agents run in this project?", out)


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
    """run <project> <task> [--profile P] [--solo] [--limit N] [--from REF] [--agent A] [--model M] [--follow]: start a job.

    A team does a job that may edit, unless --solo asks for one agent.
    started, if given, is called with the job's ID. In a terminal, a project that is not
    allowed yet, and a folder without a repository, are settled with the person first, and
    a job that would start from a commit that is not their own asks whether setup may run
    on that.
    With --follow, the exit code is 0 only if the job succeeds or Ctrl-C ends the watching.
    """
    usage = (
        "run <project> <task> [--profile P] [--solo] [--limit N] [--from REF] [--agent A] [--model M]"
        " [--follow | --async] [--json]"
    )
    valued = ["--profile", "--limit", "--from", "--agent", "--model"]
    words, options = _parse(args, valued, ["--solo", "--follow", "--async"], usage)
    if len(words) < 2:
        raise _usage(usage)
    task = " ".join(words[1:])
    away = "--async" in options
    if not task.strip() or (away and "--follow" in options):
        raise _usage(usage)
    limit = None
    if "--limit" in options:
        limit = read_limit(options["--limit"])
        if limit is None:
            raise _usage(f"{usage} (--limit takes a number of tokens, such as 300k or 1.5M)")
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
    if limit is not None:
        body["token_limit"] = limit
    daemon_client = client.Client()
    try:
        if _has_terminal() and not as_json:
            from retep import runhelp  # It imports this module.

            chosen = runhelp.settle(
                daemon_client, body["project"], body["profile"], body["agent"], body["from_ref"]
            )
            if chosen is None:
                print("Nothing was started.", file=sys.stderr)
                return 1
            body["project"], body["profile"] = chosen
        agreed = _ask_about_setup(daemon_client, body, as_json)
    except KeyboardInterrupt:
        print("\nNothing was started.", file=sys.stderr)
        return 130
    if agreed is not None:
        body["setup_commit"] = agreed
    # Only now is it known, because the person may have been asked and chosen to have it only read.
    if body["profile"] != "read" and "--solo" not in options:
        body["team"] = True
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
        last.note_job(job["id"])
        _print_started(job)
    if started is not None:
        started(job["id"])
    if follow:
        state = _follow(daemon_client, job["id"], as_json)
        return 0 if state in (None, "succeeded") else 1
    if not as_json:
        print(f"Watch it: retep watch {render.clean(job['id'])}")
        if away:
            _say_away(daemon_client)
    return 0


def read_limit(text: str) -> int | None:
    """Return the number of tokens in a text such as 300k, 1.5M or 250000, or None if it is none."""
    found = re.fullmatch(r"([0-9]{1,12})(\.[0-9]{1,3})?([kKmM]?)", text)
    if found is None:
        return None
    whole, part, unit = found.groups()
    if part and not unit:
        return None
    factor = {"": 1, "k": 1000, "m": 1_000_000}[unit.lower()]
    return round(float(whole + (part or "")) * factor) or None


def _ask_about_setup(daemon_client, body: dict, as_json: bool) -> str | None:
    """Return the commit that the person agrees to run setup on, if it takes a yes and they give it.

    This only carries the answer. The daemon looks again at what the job really starts from.
    """
    try:
        start = _get_start(daemon_client, body["project"], body["from_ref"])
    except client.RequestFailed:
        # The submission that follows names the reason.
        return None
    except client.NoAnswer:
        # The daemon decides, or refuses the job.
        print("Retep got no answer on where this starts, so setup will be left out if it cannot be checked.", file=sys.stderr)
        return None
    if not _takes_a_yes(start):
        return None
    without_terminal = "Setup is left out. To be asked about it, use a terminal, without --json."
    question = "Run setup on it? Without it, the agent works with what is there. [y/N] "
    return _ask_for_yes(start, body["project"], body["from_ref"], as_json, without_terminal, question)


def _get_start(daemon_client, project: str, from_ref: str | None) -> dict:
    """Return the daemon's answer on where a job from this ref would start now."""
    path = "/projects/start?name=" + quote(project, safe="")
    if from_ref is not None:
        path += "&from=" + quote(from_ref, safe="")
    try:
        return daemon_client.get(path, client.OPEN_TIMEOUT)
    except client.NoRoute:
        # commands.dispatch has looked for this, but such a daemon would run setup without a yes.
        raise launcher.OtherVersion() from None


def _takes_a_yes(start: dict) -> bool:
    return not start["is_own"] and start["commit"] is not None and start["setup_command"] is not None


def _ask_for_yes(
    start: dict,
    project: str,
    from_ref: str | None,
    as_json: bool,
    without_terminal: str,
    question: str,
) -> str | None:
    """Show what setup would run, and ask the question. Return the commit after a yes.

    Without a terminal to answer in, or with --json, nothing is asked: without_terminal says
    what follows from that.
    """
    can_ask = _has_terminal() and not as_json
    out = sys.stdout if can_ask else sys.stderr
    name = f"What is checked out in {render.clean(project)}"
    if from_ref is not None:
        name = render.clean(from_ref)
        if start_name(from_ref) != from_ref:
            name = start_name(from_ref).capitalize()
    print(f"{name} is not on a branch of your own (commit {render.clean(start['commit'])[:7]}).", file=out)
    command = render.clean(start["setup_command"])
    print(f"Setup would run its code on this Mac, outside the sandbox: {command}", file=out)
    if not can_ask:
        print(without_terminal, file=out)
        return None
    print(question, end="", flush=True)
    try:
        answer = input()
    except EOFError:
        print()
        return None
    if answer.strip().lower() in ("y", "yes"):
        return start["commit"]
    return None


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
        last.note_job(answer["job"]["id"])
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
    elif answer.get("is_team"):
        return _print_logs_of_team(daemon_client, words[0])
    else:
        print("No events yet.")
    return 0


def _print_logs_of_team(daemon_client, job_id: str) -> int:
    """Name the command for the log of each agent of a team, whose own job has none."""
    print("Each agent of this team has a log of its own:")
    rows = []
    for agent in daemon_client.get(_job_path(job_id) + "/watch")["agents"]:
        # One that has not started has no job yet.
        if agent["has_log"]:
            about = f"{render.clean(agent['name'])} · {render.clean(agent['word'])}"
            rows.append((about, f"retep logs {render.clean(agent['id'])}"))
    if rows:
        Console().print(render.grid(rows))
    else:
        print("None has started yet.")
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
        print(f"Job {render.clean(job['id'])} has ended already: {render.job_state(job, time.time())}.")
        print(render.clean(jobrender.step_after(job["id"], job["state"], job.get("ending"))))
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
    if not as_json:
        last.note_job(answer["job"]["id"])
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
        message = f"Job {job['id']} is not waiting for approval: it {render.said_state(job, time.time())}."
        print(render.clean(message), file=sys.stderr)
        return 1
    out = sys.stderr if as_json else sys.stdout
    report = job["report"] or {}
    requested = report.get("requested_profile")
    _print_request(job, report, out)

    if not _has_terminal():
        print("Approval needs a terminal. Nothing was changed.", file=sys.stderr)
        return 1
    if render.telling_ending(job["state"], job.get("ending")) == "question":
        print(f'Answer it with: retep resume {render.clean(job["id"])} "<your answer>"', file=out)
        question = "Type refuse to end the job, or press Enter to leave it: "
    elif requested is None:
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
    if job.get("is_team"):
        print("A team of agents works on it: one plans, others do the work, and others test and review it.")
    print(f"Runs: {jobrender.agent_name(job)}, with the profile {render.clean(job['profile'])}")
    if job.get("token_limit") is not None:
        print(f"It stops at your limit of {job['token_limit']:,} new tokens.")
    if job["base_commit"] is not None:
        start = render.clean(job["base_commit"])[:12]
        if job["base_ref"] is not None:
            start = f"{render.clean(start_name(job['base_ref']))} at {start}"
        print(f"Starts from: {start}")
    if job["uncommitted"]:
        print(
            f"Warning: uncommitted changes in the main folder ({job['uncommitted']})"
            " are not included."
        )
    if job.get("note"):
        print(render.clean(job["note"]))


def _print_state(job: dict) -> None:
    print(render.clean(f"Job {job['id']}: {render.job_state(job, time.time())}"))


def _print_queued_again(job: dict) -> None:
    _print_state(job)
    if job.get("note"):
        print(render.clean(job["note"]))
    print(f"Watch it: retep watch {render.clean(job['id'])}")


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
        # It has only an ID and a number, and is for Retep itself. --json has it.
        if event["kind"] != "command_end":
            console.print(jobrender.render_event(event))


def _follow(daemon_client, job_id: str, as_json: bool) -> str | None:
    """Print events as they come, until the job gets no more. Return its state then.

    Ctrl-C only stops watching, and then the answer is None.
    """
    path = _job_path(job_id)
    after = 0
    answer = None
    queued_looks = 0
    is_told = False
    try:
        while True:
            answer = _look_again(daemon_client, f"{path}/events?after={after}", answer)
            if answer.get("is_team") and not is_told and not as_json:
                print(f"See its agents work: retep watch {job_id}", flush=True)
                is_told = True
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
        print(render.clean(f"Job {job_id}: {render.job_state(answer, time.time())}"))
        print(render.clean(jobrender.step_after(job_id, state, answer.get("ending"))))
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
            if answer["job"].get("is_team"):
                return _print_logs_of_team(daemon_client, job_id)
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
        if text.startswith(PIECE_START):
            continue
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
