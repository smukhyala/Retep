"""The one table of commands, used by both the shell and the prompt."""

import difflib
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from retep import (
    agentcheck,
    agentsview,
    banner,
    canvascommands,
    client,
    config,
    connectcommands,
    context,
    dayplan,
    firstsetup,
    github,
    gitio,
    goalcommands,
    googlecommands,
    guide,
    handoff,
    jobcommands,
    launchd,
    launcher,
    later,
    learn,
    meeting,
    morning,
    nightcommand,
    notecommands,
    paths,
    phonecommands,
    plainwords,
    projectpage,
    pythonchoice,
    quiet,
    render,
    review,
    scoreboard,
    sessionscommand,
    skydive,
    todocommands,
    usage,
    whereleft,
    yesterday,
)

# Adding or relinking a project waits for a refresh, like status --refresh.
REFRESH_TIMEOUT = 600
FRESH_SECONDS = 60
NARROW = 70  # columns
FRESH_TIMEOUT = 45  # then what is known shows, with its age
OTHER_CODE = "it runs another version of Retep; run: retep daemon restart"
STATUS_USAGE = (
    "status [--refresh] [--explain] | status yesterday | status projects [all]"
    " | status project <name> on|off|auto [--json]"
)
MARKS = {"on": True, "off": False, "auto": None}
MARKED = {
    "on": "is active, and stays so until you change it.",
    "off": "is inactive. Its files and jobs are untouched.",
    "auto": "is active again whenever you work on it.",
}
NO_ANSWER = "Retep's daemon did not answer in time. It may still be working on the request."
NO_DAEMON = "Retep's daemon is not answering. Start it with: retep daemon start"


@dataclass
class Command:
    """A command. run takes (args, as_json), prints, and returns an exit code.

    One that needs the daemon has it started first, if it is not running. It is refused if the
    daemon runs another version, unless any_version says that this has long worked the same way.
    """

    name: str
    help: str
    run: Callable[[list[str], bool], int]
    needs_daemon: bool = True
    any_version: bool = False


class UsageError(Exception):
    """The arguments do not fit the command."""


def dispatch(name: str, args: list[str]) -> int:
    """Run one command for the shell or the prompt and turn failures into one line."""
    command = COMMANDS.get(name)
    if command is None:
        close = difflib.get_close_matches(name, COMMANDS, n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        _complain(f"There is no command named {name}.{hint} All commands: retep help")
        return 2
    rest = []
    as_json = False
    for number, arg in enumerate(args):
        if arg == "--":
            # What follows is text, whatever it looks like.
            rest.extend(args[number:])
            break
        if arg == "--json":
            as_json = True
        else:
            rest.append(arg)
    if "--help" in args[: args.index("--") if "--" in args else None]:
        rest = [name]
        command = COMMANDS["help"]
    return _run(command, rest, as_json)


def request(text: str) -> int:
    """Answer a line that is no command, with failures in one line as for a command."""
    if later.REMIND.match(text) and not text.rstrip().endswith("?"):
        return dispatch("later", [text])
    return _run(Command("", "", lambda args, as_json: plainwords.run_request(args[0], None, as_json)), [text], False)


def _run(command: Command, rest: list[str], as_json: bool) -> int:
    try:
        if command.needs_daemon:
            launcher.ensure_running()
            if not command.any_version:
                launcher.check_version()
            said = plainwords.meant(command.name, rest)
            if said is not None:
                return plainwords.run_request(said, command.name, as_json)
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
    except (launcher.LaunchFailed, launcher.OtherVersion) as error:
        _complain(str(error))
        return 3
    except launcher.NotSetUp as error:
        _complain(str(error))
        return 1
    except (client.RequestFailed, config.ConfigError) as error:
        _complain(str(error))
        return 1


def run_status(args: list[str], as_json: bool) -> int:
    """Show the current state of projects, or choose which of them count as active."""
    if args and args[0] in ("projects", "project"):
        return _status_projects(args[1:], as_json)
    if args == ["yesterday"]:
        return yesterday.run_yesterday(as_json)
    for arg in args:
        if arg not in ("--refresh", "--explain"):
            raise UsageError(STATUS_USAGE)
    daemon_client = client.Client()
    if "--refresh" in args:
        view = daemon_client.post("/refresh", timeout=REFRESH_TIMEOUT)
    else:
        view = fresh_status(daemon_client, say=True)
    explain = "--explain" in args
    if not as_json:
        Console().print(render.render_status(view, time.time()))
        if not explain:
            return 0
        sys.stdout.flush()
    if explain:
        tell_waiting("\nAsking Codex to sum that up…")
        result = _explanation(daemon_client)
    if as_json:
        if explain:
            view = dict(view)
            view["explanation"] = result
        _print_json(view)
    elif result.get("error"):
        print(one_line(f"The summary failed: {result['error']}"))
    else:
        Console().print(render.render_explanation(result, view))
    return 0


def fresh_status(daemon_client, say: bool = False) -> dict:
    """Return what GET /status does, after looking again if that is more than a minute old.

    With say, a terminal is told why that takes a while.
    """
    view = daemon_client.get("/status")
    refreshed_at = view.get("refreshed_at")
    # Before the first look has ended, the view says so itself.
    if refreshed_at is None or time.time() - refreshed_at < FRESH_SECONDS:
        return view
    if say:
        tell_waiting("Looking at your projects again…")
    try:
        return daemon_client.post("/refresh", timeout=FRESH_TIMEOUT)
    except (client.DaemonUnavailable, client.RequestFailed):
        return view  # It shows its age.


def _run_today(args: list[str], as_json: bool) -> int:
    from retep import today  # It imports this module.

    return today.run_today(args, as_json)


def _run_week(args: list[str], as_json: bool) -> int:
    from retep import week  # It imports this module.

    return week.run_week(args, as_json)


def _run_triage(args: list[str], as_json: bool) -> int:
    from retep import triage

    return triage.run_triage(args, as_json)


def _run_do(args: list[str], as_json: bool) -> int:
    from retep import docommand

    return docommand.run_do(args, as_json)


def _run_watch(args: list[str], as_json: bool) -> int:
    from retep import watchcommand  # It imports this module, and what draws on a terminal.

    return watchcommand.run_watch(args, as_json)


def _run_last(args: list[str], as_json: bool) -> int:
    from retep import last

    return last.run_last(args, as_json)


def _run_ask(args: list[str], as_json: bool) -> int:
    from retep import askcommand  # It imports this module.

    return askcommand.run_ask(args, as_json)


def _status_projects(args: list[str], as_json: bool) -> int:
    """List every project as active or inactive, or mark one: <name> on, off or auto."""
    daemon_client = client.Client()
    if args not in ([], ["all"]):
        # A name may have spaces, and come unquoted.
        name = " ".join(args[:-1])
        if not name or args[-1] not in MARKS:
            raise UsageError(STATUS_USAGE)
        answer = daemon_client.post("/projects/mark", {"name": name, "active": MARKS[args[-1]]})
        if as_json:
            _print_json(answer)
        else:
            print(one_line(f"{answer['name']} {MARKED[args[-1]]}"))
        return 0
    view = fresh_status(daemon_client, say=True)
    if as_json:
        active = []
        for project in view["active"]:
            active.append(project["name"])
        _print_json({"active": active, "inactive": view["quiet"], "marked": view["marks"]})
    else:
        Console().print(render.render_project_marks(view, time.time()))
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
    """Set Retep up, or show what is there and ask about what is missing."""
    if args:
        raise UsageError("init [--json]")
    return firstsetup.run(as_json)


def run_projects(args: list[str], as_json: bool) -> int:
    """List projects, show, add or reconnect one, or let agents run in one and try its setup."""
    if args and args[0] == "allow":
        return jobcommands.run_allow(args[1:], as_json)
    if args and args[0] == "disallow":
        return jobcommands.run_disallow(args[1:], as_json)
    if args and args[0] == "check":
        return jobcommands.run_check(args[1:], as_json)
    if not args:
        answer = client.Client().get("/projects")
    elif args[0] == "add" and len(args) > 1:
        # A path with spaces may come unquoted.
        body = {"path": _absolute(" ".join(args[1:]))}
        answer = client.Client().post("/projects", body, timeout=REFRESH_TIMEOUT)
    elif args[0] == "relink" and len(args) == 3:
        body = {"name": args[1], "path": _absolute(args[2])}
        answer = client.Client().post("/projects/relink", body, timeout=REFRESH_TIMEOUT)
    elif args[0] not in ("add", "relink") and not args[0].startswith("-"):
        # A name with spaces may come unquoted.
        return projectpage.run_page(" ".join(args), as_json)
    else:
        raise UsageError(
            "projects [<name> | add <path> | relink <name> <path> | allow <name> [--setup CMD | --no-setup]"
            " | disallow <name> | check <name>] [--json]"
        )
    if as_json:
        _print_json(answer)
        return 0
    if not answer["projects"]:
        if answer.get("looking"):
            print("Retep is still looking for your projects. Try again in a moment.")
        else:
            print("Retep found no projects yet. See where it looks: retep folders")
        return 0
    console = Console()
    # A narrow window has room for the names and the paths alone.
    narrow = console.width < NARROW
    if narrow:
        table = Table("Name", "Path", box=None)
    else:
        table = Table("Name", "Kind", "Checkouts", "Path", box=None)
    home = str(Path.home())
    for project in answer["projects"]:
        path = project["path"]
        if path.startswith(home + "/"):
            path = "~" + path[len(home) :]
        if project["missing"]:
            path = f"{path} (missing)"
        cells = [Text(one_line(project["name"]))]
        if not narrow:
            cells.extend([Text(one_line(project["kind"])), Text(str(project["checkouts"]))])
        table.add_row(*cells, Text(one_line(path), overflow="fold"))
    console.print(table)
    console.print(Text("\nAll about one: retep projects <name>", style="dim"))
    return 0


def run_folders(args: list[str], as_json: bool) -> int:
    """Show the folders Retep looks in, or change them."""
    if not args:
        answer = client.Client().get("/folders")
    elif args and args[0] in ("add", "skip", "remove") and " ".join(args[1:]).strip():
        if not as_json:
            print("Looking through your folders...", flush=True)
        body = {"action": args[0], "path": _absolute(" ".join(args[1:]))}
        answer = client.Client().post("/folders", body, timeout=REFRESH_TIMEOUT)
    else:
        raise UsageError("folders [add <path> | skip <path> | remove <path>] [--json]")
    if as_json:
        _print_json(answer)
        return 0
    print("Retep looks for projects in:")
    for root in answer["roots"]:
        detail = f"{root['projects']} project{'' if root['projects'] == 1 else 's'}"
        if root["problem"] is not None:
            detail = root["problem"]
        print(f"  {one_line(root['path'])}  ({one_line(detail)})")
    if not answer["roots"]:
        print("  no folder. Choose one: retep folders add <path>")
    if answer["exclude"]:
        print("and skips:")
        for folder in answer["exclude"]:
            print(f"  {one_line(folder)}")
    if answer["extra"]:
        print("Added as projects by themselves:")
        for folder in answer["extra"]:
            print(f"  {one_line(folder)}")
    return 0


def run_banner(args: list[str], as_json: bool) -> int:
    """Show the picture at the top of the interface, or choose another."""
    if args == ["off"]:
        banner.remove()
    elif args:
        # A path with spaces may come unquoted.
        try:
            banner.choose(Path(" ".join(args)).expanduser().absolute())
        except banner.BannerError as error:
            _complain(str(error))
            return 1
    if as_json:
        _print_json({"own_picture": banner.file().is_file()})
        return 0
    console = Console()
    picture = banner.render(console.width, console.height)
    if picture is None or console.color_system is None:
        print("This window has too few colors or columns to show it.")
    else:
        console.print(picture)
    if not args:
        print("To show your own picture: retep banner <picture>. The turtle again: retep banner off")
    return 0


def run_help(args: list[str], as_json: bool) -> int:
    """List the commands, or explain one with examples."""
    about = {}
    for command in COMMANDS.values():
        about[command.name] = command.help
    name = args[0].removeprefix("/") if args else None
    if len(args) > 1 or (args and name not in about):
        raise UsageError("help [<command>] [--json]")
    if as_json:
        _print_json({name: about[name]} if args else about)
    elif args:
        Console().print(guide.render_command_help(name, about[name]))
    else:
        Console().print(guide.render_help(about))
    return 0


def run_guide(args: list[str], as_json: bool) -> int:
    """Explain what Retep can do, with examples."""
    if len(args) > 1 or (args and args[0] not in (*guide.TOPICS, "all")):
        raise UsageError(f"guide [{' | '.join(guide.TOPICS)} | all] [--json]")
    names = list(guide.TOPICS) if args in ([], ["all"]) else args
    if as_json:
        topics = {}
        for name in names:
            topics[name] = asdict(guide.TOPICS[name])
        _print_json(topics)
    elif not args:
        Console().print(guide.render_contents())
    else:
        Console().print(guide.render_guide(names))
    return 0


def run_doctor(args: list[str], as_json: bool) -> int:
    """Check the installation without changing it."""
    if args:
        raise UsageError("doctor [--json]")
    checks = []
    phone_checks = []
    # What the daemon says of itself, if it runs.
    health = {}

    try:
        loaded = config.load()
    except config.ConfigError as error:
        checks.append(_check("config", False, str(error)))
    else:
        if loaded is None:
            checks.append(_check("config", False, "not set up; run: retep init"))
        else:
            detail = f"{len(loaded.roots)} approved folder{'' if len(loaded.roots) == 1 else 's'}"
            for root in loaded.roots:
                if not root.is_dir():
                    detail += f"; {root} is not there"
            checks.append(_check("config", True, detail))

    try:
        if not paths.location().is_dir():
            # Without the folder there is no socket, and the client would create the folder.
            raise client.DaemonUnavailable
        health = client.Client().get("/health")
    except client.DaemonUnavailable:
        checks.append(_check("daemon", False, "not running; the next command that needs it starts it"))
    except client.RequestFailed as error:
        checks.append(_check("daemon", False, str(error)))
    else:
        detail = f"running, pid {health['pid']}"
        if health.get("code") != launcher.code_version():
            detail += f"; {OTHER_CODE}"
        checks.append(_check("daemon", True, detail))
        phone_checks = phonecommands.checks()

    # Only the file is looked at: the database belongs to the daemon.
    database = paths.location() / "retep.db"
    if database.is_file():
        checks.append(_check("database", True, str(database)))
    else:
        checks.append(_check("database", False, "not created yet; the daemon creates it"))

    git = shutil.which("git")
    checks.append(_check("git", git is not None, git or "not found on PATH"))
    if git is not None and not gitio.knows_person():
        checks.append(_check("identity", False, gitio.UNKNOWN_PERSON))
    uv = pythonchoice.intel_uv()
    if uv is not None:
        detail = (
            f"{render.clean(str(uv))} is an Intel program, so Retep names Apple Silicon Python to it."
            " For the native one: curl -LsSf https://astral.sh/uv/install.sh | sh"
        )
        checks.append(_check("uv", False, detail))

    standings = agentcheck.check_all()
    unfound = agentcheck.unfound(standings, health)
    usable = []
    # Those that also get jobs, as far as the daemon says.
    startable = []
    for standing in standings:
        if agentcheck.is_usable(standing):
            usable.append(standing.name)
            if standing.name not in unfound:
                startable.append(standing.name)
    for standing in standings:
        detail = standing.detail
        if standing.name == "codex" and usable == ["claude"]:
            detail += f". {agentcheck.CODEX_ONLY}"
        check = _check(standing.name, standing.state == "ready", detail)
        check["state"] = standing.state
        checks.append(check)
    for name, older in unfound.items():
        checks.append(_check("service", False, agentcheck.unfound_advice(name, older)))

    for name, ok, detail in phone_checks:
        checks.append(_check(name, ok, detail))

    # A new install has no database, and one agent is enough.
    failed = not startable
    for check in checks:
        if not check["ok"] and check["name"] in ("config", "daemon", "git", "inbox", "awake"):
            failed = True
    if as_json:
        _print_json({"checks": checks})
    else:
        for check in checks:
            mark = "ok" if check["ok"] else "--"
            if check.get("state") == "unknown":
                mark = "?"
            print(f"{mark:<2}  {check['name']:<9} {check['detail']}")
    return 1 if failed else 0


def run_daemon(args: list[str], as_json: bool) -> int:
    """Say whether the daemon runs, control it, or install or remove its login service.

    Ctrl-C while the daemon runs raises KeyboardInterrupt, once the daemon has cleaned up.
    """
    actions = ("status", "start", "stop", "restart", "run", "install", "uninstall")
    if len(args) > 1 or (args and args[0] not in actions):
        raise UsageError("daemon [start | stop | restart | run | install | uninstall] [--json]")
    action = args[0] if args else "status"
    try:
        if action in ("status", "start", "stop", "restart"):
            return _control_daemon(action, as_json)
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
            launcher.check_path()
            out = sys.stderr if as_json else sys.stdout

            def agree(definition: str) -> bool:
                # It holds names of folders from the person's PATH.
                for line in definition.split("\n"):
                    print(render.clean(line), file=out)
                for name in agentcheck.SIGN_IN:
                    reason = launchd.left_out(name)
                    if reason is not None:
                        print(render.clean(f"The service will not find {name}. {reason}"), file=out)
                if not _confirm("Install this service and start it now?", out):
                    return False
                # One started by a command would keep the service's own from running.
                if not launchd.is_loaded():
                    launcher.stop()
                return True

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


def _control_daemon(action: str, as_json: bool) -> int:
    """Start, stop or restart the background daemon, then say whether it runs."""
    if action == "stop" and launchd.is_loaded():
        _complain("The login service would start it again. Remove that: retep daemon uninstall")
        return 1
    if action == "restart":
        launcher.restart()
    elif action == "stop":
        launcher.stop()
    elif action == "start" and not launcher.is_running():
        launcher.start()
    pid = None
    if launcher.is_running():
        pid = client.Client().get("/health")["pid"]
    if as_json:
        _print_json({"running": pid is not None, "pid": pid})
    elif pid is not None:
        print(f"Retep is running in the background, pid {pid}.")
    else:
        print("Retep is not running. The next command that needs it starts it.")
    return 0


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": ok, "detail": one_line(detail)}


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


def one_line(text: str) -> str:
    """Drop line breaks and control characters from text that came from elsewhere."""
    characters = []
    for character in text:
        if character.isprintable():
            characters.append(character)
        else:
            characters.append(" ")
    return "".join(characters)


def tell_waiting(what: str) -> None:
    """Say what takes a while, to a person only."""
    if sys.stderr.isatty():
        print(what, file=sys.stderr)


def _complain(message: str) -> None:
    print(one_line(message), file=sys.stderr)


def _print_json(value: dict) -> None:
    print(json.dumps(value, indent=2))


COMMANDS: dict[str, Command] = {
    "guide": Command(
        "guide",
        "What you can do here, with examples. Also: " + ", ".join(guide.TOPICS) + ", all.",
        run_guide,
        needs_daemon=False,
    ),
    "help": Command("help", "List all commands, or explain one: help <command>.", run_help, needs_daemon=False),
    "init": Command("init", "Set Retep up: your agents, your projects, and where agents may work. Run it again at any time.", run_init, needs_daemon=False),
    "status": Command(
        "status",
        "Show the current state of projects. What happened lately: status yesterday. Options: --refresh, --explain."
        " Which are active: status projects, status project <name> on|off|auto.",
        run_status,
    ),
    "plan": Command(
        "plan",
        "Split your day: what you do and when, and what agents do meanwhile. Asks before it starts them",
        dayplan.run_plan,
    ),
    "prepare": Command(
        "prepare",
        "Walk into your next meeting prepared: last time, what you promised, and what to raise. Another one: prepare <words of its title>",
        meeting.run_prepare,
    ),
    "projects": Command(
        "projects",
        "List projects, or show one on a page: projects <name>. Also: add <path>, relink <name> <path>, allow <name>, disallow <name>, check <name>.",
        run_projects,
    ),
    "back": Command(
        "back",
        "Where was I? What you were doing in a project, where you stopped, and how to go on: back <project>. Alone, what you left unfinished.",
        whereleft.run_back,
    ),
    "banner": Command(
        "banner",
        "Show your own picture at the top: banner <picture>. The turtle again: banner off.",
        run_banner,
        needs_daemon=False,
    ),
    "folders": Command(
        "folders",
        "Show where Retep looks. Also: add <path>, skip <path>, remove <path>.",
        run_folders,
    ),
    "connect": Command(
        "connect",
        "Show what is connected. Also: canvas, google, granola, school <folder>, and off for each.",
        canvascommands.run_connect,
    ),
    "today": Command(
        "today",
        "Show your day on one screen, and what to do first.",
        _run_today,
    ),
    "week": Command(
        "week",
        "Show the next seven days, day by day: events, what is due, and free time.",
        _run_week,
    ),
    "triage": Command(
        "triage",
        "Decide about late, new and forgotten to-dos, one short answer each.",
        _run_triage,
    ),
    "ask": Command(
        "ask",
        "Ask a question about your projects and jobs. --personal adds your day and goals, as a question without /ask has them.",
        _run_ask,
    ),
    "last": Command("last", "Go back to what you did last: a job, or a question with its answer. Before that: last 2.", _run_last),
    "do": Command("do", "Act on one of the things that today put first: do <number>.", _run_do),
    "work": Command(
        "work",
        "Say what you need to do, and it is sorted into your to-do list: work <in your own words>.",
        todocommands.run_work,
    ),
    "todo": Command(
        "todo",
        "Your to-do list. Also: all, complete <item>, assign date <item> <date>, delete, move, run, week, auto.",
        todocommands.run_todo,
    ),
    "goals": Command(
        "goals",
        "Your habits, goals and resolutions, and how they stand. Also: add <words>, done <goal>, log <goal> <number>, step, edit, drop, open, undo, all.",
        goalcommands.run_goals,
    ),
    "harvest": Command(
        "harvest",
        "Find to-dos in notes you copied. Also: harvest mail <id>, harvest note <id>.",
        todocommands.run_harvest,
    ),
    "remember": Command(
        "remember",
        "Keep a note that every new agent job gets: remember <project> <note>. Option: --everywhere.",
        notecommands.run_remember,
    ),
    "context": Command(
        "context",
        "Print what an agent should know of a project. For the sessions you open: context setup.",
        context.run_context,
        needs_daemon=False,
    ),
    "scoreboard": Command(
        "scoreboard",
        "Codex or Claude: whose work you kept in each project, and which to try next. One alone: scoreboard <project>",
        scoreboard.run_scoreboard,
    ),
    "sessions": Command(
        "sessions",
        "Your earlier Claude and Codex conversations: sessions [<project>], find <words>, or <id> to open one.",
        sessionscommand.run_sessions,
        needs_daemon=False,
    ),
    "forget": Command("forget", "Remove a note: forget <number>.", notecommands.run_forget),
    "school": Command(
        "school",
        "List your courses and the documents changed last, from your school folder.",
        connectcommands.run_school,
    ),
    "morning": Command(
        "morning",
        "Your morning on one screen: what agents did overnight, today by the clock, and one question. The prompt opens with it once a day",
        morning.run_morning,
    ),
    "night": Command(
        "night",
        "Agents work through to-dos you choose while you sleep. In the morning: what is ready to look at. Also: night start, night stop",
        nightcommand.run_night,
    ),
    "notes": Command(
        "notes",
        "List your meeting notes in Granola, or open one: notes <id>.",
        connectcommands.run_notes,
    ),
    "assignments": Command(
        "assignments",
        "List what you have not handed in on Canvas. Option: --refresh.",
        canvascommands.run_assignments,
    ),
    "calendar": Command(
        "calendar",
        "Recap the next day and week. Also: day, week, all, or an <id> to open one. Option: --refresh.",
        googlecommands.run_calendar,
    ),
    "mail": Command(
        "mail",
        "Sum up unread Gmail in Primary, or open one: mail <id>. Options: --all, --refresh.",
        googlecommands.run_mail,
    ),
    "github": Command(
        "github",
        "Show reviews and issues that wait for you, open pull requests and what was last worked on. One project: github <project>.",
        github.run_github,
    ),
    "usage": Command(
        "usage",
        "Show how much is left of your Codex and Claude plans, and which to use first.",
        usage.run_usage,
        needs_daemon=False,
    ),
    "agents": Command(
        "agents",
        "Show every agent at work on this Mac. End a Claude or Codex session: agents stop <id>.",
        agentsview.run_agents,
    ),
    "skydive": Command(
        "skydive",
        "Open the Skydive app, with a task to paste: skydive <task>. For later: --later, then skydive next.",
        skydive.run_skydive,
        needs_daemon=False,
    ),
    "run": Command(
        "run",
        "Start a job: run <project> <task>. A team does it, or with --solo one agent. Options: --profile, --limit, --from, --agent, --model, --follow, --async.",
        jobcommands.run_run,
    ),
    "jobs": Command(
        "jobs",
        "List jobs, those of one project, or show one: jobs [<project> or <id>]. What they left on the disk: jobs copies.",
        jobcommands.run_jobs,
    ),
    "watch": Command(
        "watch",
        "Watch a job: how it stands, who works on it and the tokens used. The newest one, or watch <id>.",
        _run_watch,
    ),
    "review": Command(
        "review",
        "Look at a job's work, test it, then open a pull request, ask for more or drop it: review <id>.",
        review.run_review,
    ),
    "handoff": Command(
        "handoff",
        "Go on with a Claude session in Codex, or the other way: handoff <project or id>. Options: --to, --show.",
        handoff.run_handoff,
    ),
    "later": Command(
        "later",
        "Write down a reminder or a note for yourself: later call the bank tomorrow 9am. Alone, it lists them. later done <number> takes one off",
        later.run_later,
    ),
    "learn": Command(
        "learn",
        "What you keep telling Claude and Codex, found in your conversations. Say yes, and every agent knows it",
        learn.run_learn,
    ),
    "logs": Command(
        "logs",
        "Show a job's events: logs <id>. Options: --follow, --raw.",
        jobcommands.run_logs,
    ),
    "stop": Command("stop", "Stop a job: stop <id>.", jobcommands.run_stop, any_version=True),
    "quiet": Command(
        "quiet",
        "Projects you left without a word: go on, park or drop each. Park keeps where you were for later: quiet park <project> [note]",
        quiet.run_quiet,
    ),
    "resume": Command(
        "resume",
        "Give a job another attempt: resume <id> [message]. Options: --agent, --after-reset.",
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
    "notify": Command(
        "notify",
        "Notifications on this Mac when an agent or a plan needs you: on, off, test.",
        notecommands.run_notify,
    ),
    "eli5": Command(
        "eli5",
        "Show results in simple words first, or the technical version: on, off.",
        phonecommands.run_eli5,
    ),
    "awake": Command(
        "awake",
        "Keep the Mac awake on power, and while a job runs: on, off.",
        phonecommands.run_awake,
    ),
    "doctor": Command("doctor", "Check the installation.", run_doctor, needs_daemon=False),
    "daemon": Command(
        "daemon",
        "Background service. It starts by itself. Also: start, stop, restart, run, install, uninstall.",
        run_daemon,
        needs_daemon=False,
    ),
}
