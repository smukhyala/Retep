"""The one table of commands, used by both the shell and the prompt."""

import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from retep import (
    claude_cli,
    client,
    codex_cli,
    config,
    jobcommands,
    launchd,
    paths,
    phonecommands,
    render,
)

# Adding or relinking a project waits for a refresh, like status --refresh.
REFRESH_TIMEOUT = 600
NO_ANSWER = "Retep's daemon did not answer in time. It may still be working on the request."
NO_DAEMON = "Retep's daemon is not answering. Start it with: retep daemon run"


@dataclass
class Command:
    """A command. run takes (args, as_json), prints, and returns an exit code."""

    name: str
    help: str
    run: Callable[[list[str], bool], int]


class UsageError(Exception):
    """The arguments do not fit the command."""


def dispatch(name: str, args: list[str]) -> int:
    """Run one command for the shell or the prompt and turn failures into one line."""
    command = COMMANDS.get(name)
    if command is None:
        _complain(f"There is no command named {name}.")
        return 2
    rest = []
    as_json = False
    for arg in args:
        if arg == "--json":
            as_json = True
        else:
            rest.append(arg)
    try:
        return command.run(rest, as_json)
    except UsageError as error:
        _complain(f"Usage: retep {error}")
        return 2
    except client.NoAnswer:
        _complain(NO_ANSWER)
        return 3
    except client.DaemonUnavailable:
        _complain(NO_DAEMON)
        return 3
    except (client.RequestFailed, config.ConfigError) as error:
        _complain(str(error))
        return 1


def run_status(args: list[str], as_json: bool) -> int:
    """Show the current state of projects."""
    for arg in args:
        if arg not in ("--refresh", "--explain"):
            raise UsageError("status [--refresh] [--explain] [--json]")
    daemon_client = client.Client()
    if "--refresh" in args:
        view = daemon_client.post("/refresh", timeout=REFRESH_TIMEOUT)
    else:
        view = daemon_client.get("/status")
    explain = "--explain" in args
    if not as_json:
        Console().print(render.render_status(view, time.time()))
        if not explain:
            return 0
        sys.stdout.flush()
    if explain:
        result = _explanation(daemon_client)
    if as_json:
        if explain:
            view = dict(view)
            view["explanation"] = result
        _print_json(view)
    elif result.get("error"):
        print(_one_line(f"The summary failed: {result['error']}"))
    else:
        Console().print(render.render_explanation(result, view))
    return 0


def _explanation(daemon_client) -> dict:
    """Ask for the summary. A failure is an answer, because the facts still count."""
    try:
        return daemon_client.post("/explain")
    except client.DaemonUnavailable as error:
        message = str(error) or "the daemon did not answer"
    except client.RequestFailed as error:
        message = str(error)
    return {"statements": [], "facts": [], "error": message}


def run_init(args: list[str], as_json: bool) -> int:
    """Approve the folders Retep may look in."""
    if args:
        raise UsageError("init [--json]")
    current = config.load()
    existing = current is not None
    if not existing:
        current = config.suggested()
    roots = []
    for root in current.roots:
        roots.append(str(root))
    exclude = []
    for folder in current.exclude:
        exclude.append(str(folder))
    # With --json, stdout carries only the JSON answer.
    out = sys.stderr if as_json else sys.stdout
    target = config.file()
    print("Retep will look for projects in:", file=out)
    for root in roots:
        print(f"  {_one_line(root)}", file=out)
    print("and will skip:", file=out)
    for folder in exclude:
        print(f"  {_one_line(folder)}", file=out)
    written = False
    if existing:
        print(f"These are already set. Edit {target} to change them.", file=out)
    elif _confirm(f"Write these to {target}?", out):
        config.save(current)
        written = True
        print("Saved. Next: retep daemon run", file=out)
    else:
        print("Nothing was written.", file=out)
    if as_json:
        _print_json({"roots": roots, "exclude": exclude, "written": written})
    return 0


def run_projects(args: list[str], as_json: bool) -> int:
    """List projects, add or reconnect one, or say whether agents may run in one."""
    if args and args[0] == "allow":
        return jobcommands.run_allow(args[1:], as_json)
    if args and args[0] == "disallow":
        return jobcommands.run_disallow(args[1:], as_json)
    if not args:
        answer = client.Client().get("/projects")
    elif args[0] == "add" and len(args) == 2:
        body = {"path": _absolute(args[1])}
        answer = client.Client().post("/projects", body, timeout=REFRESH_TIMEOUT)
    elif args[0] == "relink" and len(args) == 3:
        body = {"name": args[1], "path": _absolute(args[2])}
        answer = client.Client().post("/projects/relink", body, timeout=REFRESH_TIMEOUT)
    else:
        raise UsageError(
            "projects [add <path> | relink <name> <path> | allow <name> [--setup CMD | --no-setup]"
            " | disallow <name>] [--json]"
        )
    if as_json:
        _print_json(answer)
        return 0
    table = Table("Name", "Kind", "Checkouts", "Path", box=None)
    for project in answer["projects"]:
        path = project["path"]
        if project["missing"]:
            path = f"{path} (missing)"
        table.add_row(
            Text(_one_line(project["name"])),
            Text(_one_line(project["kind"])),
            Text(str(project["checkouts"])),
            Text(_one_line(path), overflow="fold"),
        )
    Console().print(table)
    return 0


def run_doctor(args: list[str], as_json: bool) -> int:
    """Check the installation without changing it."""
    if args:
        raise UsageError("doctor [--json]")
    checks = []
    phone_checks = []

    try:
        loaded = config.load()
    except config.ConfigError as error:
        checks.append(_check("config", False, str(error)))
    else:
        if loaded is None:
            checks.append(_check("config", False, "not set up; run: retep init"))
        else:
            checks.append(_check("config", True, f"{len(loaded.roots)} approved folders"))

    try:
        if not paths.location().is_dir():
            # Without the folder there is no socket, and the client would create the folder.
            raise client.DaemonUnavailable
        health = client.Client().get("/health")
    except client.DaemonUnavailable:
        checks.append(_check("daemon", False, "not answering; run: retep daemon run"))
    except client.RequestFailed as error:
        checks.append(_check("daemon", False, str(error)))
    else:
        checks.append(_check("daemon", True, f"running, pid {health['pid']}"))
        phone_checks = phonecommands.checks()

    # Only the file is looked at: the database belongs to the daemon.
    database = paths.location() / "retep.db"
    if database.is_file():
        checks.append(_check("database", True, str(database)))
    else:
        checks.append(_check("database", False, "not created yet; the daemon creates it"))

    git = shutil.which("git")
    checks.append(_check("git", git is not None, git or "not found on PATH"))

    codex = codex_cli.find_codex()
    if codex is None:
        checks.append(_check("codex", False, "not found; status --explain will not work"))
    else:
        checks.append(_check("codex", True, str(codex)))
    claude = claude_cli.find_claude()
    if claude is None:
        checks.append(_check("claude", False, "not found; needed only for jobs with claude"))
    else:
        problem = claude_cli.version_problem(claude)
        checks.append(_check("claude", problem is None, problem or str(claude)))

    for name, ok, detail in phone_checks:
        checks.append(_check(name, ok, detail))

    # A new install has no database, and only --explain needs Codex.
    failed = False
    for check in checks:
        if not check["ok"] and check["name"] in ("config", "daemon", "git", "inbox", "awake"):
            failed = True
    if as_json:
        _print_json({"checks": checks})
    else:
        for check in checks:
            mark = "ok" if check["ok"] else "--"
            print(f"{mark}  {check['name']:<9} {check['detail']}")
    return 1 if failed else 0


def run_daemon(args: list[str], as_json: bool) -> int:
    """Run the daemon, or install or remove its login service.

    Ctrl-C while the daemon runs raises KeyboardInterrupt, once the daemon has cleaned up.
    """
    if len(args) != 1 or args[0] not in ("run", "install", "uninstall"):
        raise UsageError("daemon run|install|uninstall [--json]")
    action = args[0]
    try:
        if action == "run":
            # Imported here so that other commands do not pay for loading the server.
            from retep import daemon

            try:
                daemon.serve()
            except SystemExit as error:
                # serve refuses to start this way. It must not close the prompt.
                if error.code:
                    _complain(str(error.code))
                    return 1
        elif action == "install":
            # Without settings the daemon exits, and launchd would start it again forever.
            if config.load() is None:
                _complain("Retep is not set up. Run `retep init` first.")
                return 1
            out = sys.stderr if as_json else sys.stdout

            def agree(definition: str) -> bool:
                print(definition, file=out)
                return _confirm("Install this service and start it now?", out)

            installed = launchd.install(agree)
            if installed:
                print("Installed.", file=out)
            else:
                print("Nothing was installed.", file=out)
            if as_json:
                _print_json({"installed": installed})
        else:
            launchd.uninstall()
            if as_json:
                _print_json({"installed": False})
            else:
                print("Removed.")
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        _complain(str(error))
        return 1
    return 0


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": _one_line(detail)}


def _confirm(question: str, out) -> bool:
    """Ask on out. Anything but yes, including no answer at all, means no."""
    return _ask_yes(question, out) is True


def _ask_yes(question: str, out) -> bool | None:
    """Ask on out. Return None if the input has ended, as it has without a terminal."""
    print(f"{question} [y/N] ", end="", file=out, flush=True)
    try:
        answer = input()
    except EOFError:
        print(file=out)
        return None
    except KeyboardInterrupt:
        print(file=out)
        return False
    return answer.strip().lower() in ("y", "yes")


def _absolute(text: str) -> str:
    """The daemon has its own working folder, so paths are resolved here."""
    return str(Path(text).expanduser().resolve())


def _one_line(text: str) -> str:
    """Drop line breaks and control characters from text that came from elsewhere."""
    characters = []
    for character in text:
        if character.isprintable():
            characters.append(character)
        else:
            characters.append(" ")
    return "".join(characters)


def _complain(message: str) -> None:
    print(_one_line(message), file=sys.stderr)


def _print_json(value: dict) -> None:
    print(json.dumps(value, indent=2))


COMMANDS: dict[str, Command] = {
    "init": Command("init", "Approve the folders Retep may look in.", run_init),
    "status": Command(
        "status",
        "Show the current state of projects. Options: --refresh, --explain.",
        run_status,
    ),
    "projects": Command(
        "projects",
        "List projects. Also: add <path>, relink <name> <path>, allow <name>, disallow <name>.",
        run_projects,
    ),
    "run": Command(
        "run",
        "Start a job: run <project> <task>. Options: --profile, --from, --agent, --follow.",
        jobcommands.run_run,
    ),
    "jobs": Command("jobs", "List jobs, or show one: jobs <id>.", jobcommands.run_jobs),
    "logs": Command(
        "logs",
        "Show a job's events: logs <id>. Options: --follow, --raw.",
        jobcommands.run_logs,
    ),
    "stop": Command("stop", "Stop a job: stop <id>.", jobcommands.run_stop),
    "resume": Command(
        "resume",
        "Give a job another attempt: resume <id> [message]. Option: --agent.",
        jobcommands.run_resume,
    ),
    "approve": Command(
        "approve",
        "Approve or refuse what a job asks for: approve <id>.",
        jobcommands.run_approve,
    ),
    "inbox": Command(
        "inbox",
        "Take jobs from your phone through iCloud Drive: on [folder], off.",
        phonecommands.run_inbox,
    ),
    "awake": Command(
        "awake",
        "Keep the Mac awake on power, and while a job runs: on, off.",
        phonecommands.run_awake,
    ),
    "doctor": Command("doctor", "Check the installation.", run_doctor),
    "daemon": Command("daemon", "Background service: run, install, uninstall.", run_daemon),
}
