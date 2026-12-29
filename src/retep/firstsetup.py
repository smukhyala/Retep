"""`retep init`: leads from a fresh install to registered agents and projects.

It may be run again at any time. Then it shows what is there, asks only about what is missing,
and removes nothing. Nothing is looked into, and no agent is allowed anywhere, before a yes.
"""

import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from rich.console import Console
from rich.text import Text

from retep import agentcheck, client, config, folders, launcher, paths
from retep.agentcheck import Standing
from retep.agents.base import base_environment
from retep.config import Config
from retep.jobcommands import SETUP_WARNING
from retep.render import ago, clean

# In the home folder. Not Documents or Desktop, for which macOS would ask as well.
FOLDERS = [
    "projects", "Projects", "code", "Code", "dev", "Developer", "src", "repos", "git",
    "workspace", "GitHub", "Claude/Projects",
]  # fmt: skip
TITLES = {"codex": "Codex", "claude": "Claude"}
MARKS = {"ready": "✓", "unknown": "?"}
MOST_LISTED = 10
# A sign-in opens a browser or shows an address, and may have to go through a proxy. Jobs get
# none of these, and keys and other folders for settings are left out here too.
SIGN_IN_VARIABLES = [
    "BROWSER", "COLORTERM", "LC_CTYPE", "SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY", "TERM_PROGRAM",
    "TERM_PROGRAM_VERSION", "TMPDIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
]  # fmt: skip
# Shows the cursor, ends pasting in brackets, and takes back colors.
PLAIN_SCREEN = "\x1b[?25h\x1b[?2004l\x1b[0m"


class Stopped(Exception):
    """The person ended the setup at a question."""


def usual_folders() -> list[Path]:
    """Return those of FOLDERS that are there, each place once. None of them is opened."""
    found = []
    for name in FOLDERS:
        folder = Path.home() / name
        if folder.is_dir():
            # As the disk spells it: a Mac's disk opens Code as code too.
            place = paths.true_path(folder)
            if place not in found:
                found.append(place)
    return found


def roles(standings: list[Standing]) -> tuple[str, dict[str, str]]:
    """Return the default agent and the team for a new home, so that only usable agents have work."""
    usable = _usable(standings)
    if len(usable) == 1:
        return usable[0], dict.fromkeys(config.TEAM, usable[0])
    return Config.default_agent, dict(config.TEAM)


def run(as_json: bool) -> int:
    """Set Retep up with the person. Without a terminal, or with as_json, only save the usual folders."""
    settings = config.load()
    if as_json or not _has_terminal():
        return _run_plain(settings, as_json)
    try:
        return _guide(settings)
    except (Stopped, KeyboardInterrupt):
        print("\nStopped. What you agreed to is kept. Go on with: retep init")
        return 130
    except (launcher.LaunchFailed, launcher.OtherVersion, client.DaemonUnavailable) as error:
        print(f"{clean(error).rstrip('.')}. Your settings are kept. To see what is wrong: retep doctor. Then: retep init")
        return 3


def offer() -> bool:
    """Offer the setup to somebody who opened Retep without one. Return whether there are settings now."""
    try:
        if not _ask_yes("Set up Retep now? [Y/n] "):
            return False
    except Stopped:
        return False
    _commands().dispatch("init", [])
    return config.load() is not None


def _guide(settings: Config | None) -> int:
    """Go through the parts of the screen, one after the other."""
    print("\nRetep keeps track of your projects and lets coding agents work on copies of them.")
    print(f"Everything it knows stays in {_short(paths.location())} on this Mac. More: docs/what-retep-touches.md")
    standings = _show_agents()
    if settings is not None:
        _offer_roles(settings, standings)
    projects = _show_projects(settings, standings)
    allowed = []
    if projects:
        allowed = _show_permissions(projects)
    return _show_end(standings, projects, allowed)


# Agents


def _show_agents() -> list[Standing]:
    """Show how each agent stands, and offer to sign in to one that is signed out."""
    _heading("AGENTS")
    standings = []
    for standing in agentcheck.check_all():
        _show_agent(standing)
        if standing.state == "signed_out":
            command = shlex.join(agentcheck.sign_in_command(standing.name))
            if _ask_yes(f"    Sign in now? This runs: {clean(command)}  [Y/n] "):
                _sign_in(standing.name)
                standing = agentcheck.check(standing.name)
                _show_agent(standing)
            if standing.state == "signed_out":
                print(f"    Later: {clean(command)}")
        standings.append(standing)
    if _usable(standings) == ["claude"]:
        print("  ask, work and harvest need Codex. The rest works with Claude alone.")
    return standings


def _show_agent(standing: Standing) -> None:
    page = agentcheck.INSTALL[standing.name]
    words = {
        "ready": "signed in",
        "unknown": "could not check whether it is signed in",
        "signed_out": "installed, not signed in",
        "too_old": f"{clean(standing.detail)} See {page}",
        "missing": f"not installed. See {page}",
    }
    print(f"  {MARKS.get(standing.state, '!')} {TITLES[standing.name]:<8} {words[standing.state]}")


def _sign_in(name: str) -> None:
    """Run the vendor's own sign-in in this terminal, with the settings that jobs have."""
    environment = base_environment()
    for variable in SIGN_IN_VARIABLES:
        if variable in os.environ:
            environment[variable] = os.environ[variable]
    # Where the check finds a program that is not on the PATH.
    environment["PATH"] = f"{environment.get('PATH', os.defpath)}:{Path.home() / '.local' / 'bin'}"
    with _kept_terminal(), tempfile.TemporaryDirectory(prefix="retep-sign-in-") as folder:
        try:
            # An empty folder, because a project can have settings that run programs.
            subprocess.run(agentcheck.sign_in_command(name), env=environment, cwd=folder)
        except OSError as error:
            print(f"    It could not be started: {clean(error.strerror)}")


@contextlib.contextmanager
def _kept_terminal():
    """Leave Ctrl-C to the program that runs meanwhile, and then make the terminal as it was."""
    before = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
    # Not SIG_IGN, which the program would inherit.
    handler = signal.signal(signal.SIGINT, lambda number, frame: None)
    try:
        yield
    finally:
        if before is not None:
            # This also drops what was typed too late, or it would answer the next question.
            termios.tcsetattr(sys.stdin, termios.TCSAFLUSH, before)
            print(PLAIN_SCREEN, end="", flush=True)
        signal.signal(signal.SIGINT, handler)


def _offer_roles(settings: Config, standings: list[Standing]) -> None:
    """Offer to move work from an agent that is not ready, or to share it with one that is now."""
    usable = _usable(standings)
    busy = {settings.default_agent, *settings.team.values()}
    team = dict(settings.team)
    default = settings.default_agent
    for standing in standings:
        if standing.name in busy and standing.name not in usable and usable:
            other = usable[0]
            print(f"    {TITLES[standing.name]} has work in your settings, and is not ready.")
            if not _ask_yes(f"    Give its work to {TITLES[other]}? [Y/n] "):
                print(f"    Nothing was changed. Until {TITLES[standing.name]} is ready, that work may fail.")
                return
            for role, name in settings.team.items():
                if name == standing.name:
                    team[role] = other
            if default == standing.name:
                default = other
        elif standing.state == "ready" and standing.name not in busy and len(busy) == 1 and busy <= set(usable):
            print(f"    {TITLES[busy.pop()]} has all the work in your settings.")
            if not _ask_yes("    Share the work between both? [Y/n] "):
                return
            default, team = roles(standings)
    if (default, team) != (settings.default_agent, settings.team):
        _start_daemon()
        client.Client().post("/roles", {"default_agent": default, "team": team})


# Projects


def _show_projects(settings: Config | None, standings: list[Standing]) -> list[dict] | None:
    """Settle where to look, and return the projects, the last changed first. None: not known yet."""
    _heading("PROJECTS")
    if settings is not None and (settings.roots or settings.extra):
        for folder in [*settings.roots, *settings.extra]:
            gone = "" if folder.is_dir() else "  (it is not there)"
            print(f"  Retep looks in {_short(folder)}{gone}")
    elif not _choose_folders(settings, standings):
        # There is nothing to look for, so nothing is started.
        return []
    _start_daemon()
    try:
        answer = client.Client().get("/projects")
    except client.NoAnswer:
        answer = {"projects": [], "looking": True}
    if answer.get("looking"):
        print("  Retep goes on looking. See them soon: retep projects")
        return None
    projects = _by_last_change(answer["projects"])
    print(f"  Found {_count(len(projects), 'project')}.")
    return projects


def _choose_folders(settings: Config | None, standings: list[Standing]) -> bool:
    """Ask for folders and save them, in a new home with all other settings. Return whether there are any."""
    if settings is not None:
        chosen = _ask_folders(settings, False)
        if chosen.roots:
            print("  Looking through them...", flush=True)
            _start_daemon()
        for folder in chosen.roots:
            body = {"action": "add", "path": str(folder)}
            client.Client().post("/folders", body, timeout=_commands().REFRESH_TIMEOUT)
        return bool(chosen.roots)
    settings = config.suggested()
    settings.default_agent, settings.team = roles(standings)
    chosen = _ask_folders(replace(settings, roots=[]), True)
    config.save(chosen)
    if launcher.is_running():
        # It has the settings of a file that was deleted since.
        launcher.stop()
    if chosen.roots:
        print("  Looking through them...", flush=True)
    return bool(chosen.roots)


def _ask_folders(settings: Config, is_new: bool) -> Config:
    """Ask which folders to look in, and return the settings with those. Until then none is opened.

    In a new home, what is skipped goes with the usual folders, and not with those typed.
    """
    others = replace(settings, exclude=[]) if is_new else settings
    offered = usual_folders()
    if offered:
        names = []
        for folder in offered:
            names.append(_short(folder))
        which = "This usual folder is" if len(names) == 1 else "These usual folders are"
        print(f"  {which} on this Mac:  {'  '.join(names)}")
        for folder in settings.exclude:
            print(f"  It would skip {_short(folder)}")
        question = (
            f"  May Retep look for projects in {'it' if len(names) == 1 else 'them'}?"
            " It reads names, git history and dates. [Y/n, or type other folders] "
        )
    else:
        print("  None of the usual folders for projects is on this Mac.")
        question = "  Where are yours? Retep reads names, git history and dates. [Type folders, or Enter for none] "
    while True:
        typed = _ask(question)
        if typed.lower() in ("n", "no"):
            return others
        if typed.lower() in ("", "y", "yes"):
            return _with_offered(settings, offered)
        try:
            return _with_typed(others, typed)
        except ValueError as error:
            print(f"  {clean(error)}")


def _with_offered(settings: Config, offered: list[Path]) -> Config:
    """Add the usual folders. One that cannot be looked into is named and left out."""
    chosen = replace(settings)
    for folder in offered:
        try:
            folders.add(chosen, folder)
        except ValueError as error:
            print(f"  {clean(error)}")
    return chosen


def _with_typed(settings: Config, typed: str) -> Config:
    """Add folders separated by commas. ValueError says in one line which one cannot be."""
    chosen = replace(settings)
    for quoted, plain in re.findall(r"""\s*(?:("[^"]*"|'[^']*')\s*(?=,|$)|([^,]+))""", typed):
        # Dragged into the terminal, a folder has a backslash before each space.
        text = quoted[1:-1] if quoted else re.sub(r"\\(.)", r"\1", plain.strip())
        if not text.strip():
            continue
        try:
            folder = paths.true_path(Path(text).expanduser().absolute())
        except (RuntimeError, ValueError, OSError):
            raise ValueError(f"{text} is not a folder.") from None
        folders.add(chosen, folder)
    if not chosen.roots:
        raise ValueError("Type a folder, such as ~/work.")
    return chosen


def _by_last_change(projects: list[dict]) -> list[dict]:
    """Return the projects that are there, the last changed first, each with "changed"."""
    view = client.Client().get("/status")
    changed = dict(view["quiet_last_active"])
    for project in view["active"]:
        changed[project["name"]] = project["last_active"]
    present = []
    for project in projects:
        if not project["missing"]:
            present.append({**project, "changed": changed.get(project["name"], 0)})
    return sorted(present, key=lambda project: project["changed"], reverse=True)


# Where agents may work


def _show_permissions(projects: list[dict]) -> list[str]:
    """Return the names of the projects where agents may work, after asking if there are none yet."""
    allowed = []
    repositories = []
    for project in projects:
        if project["allowed"]:
            allowed.append(project["name"])
        elif project["kind"] == "git":
            repositories.append(project)
    if not allowed and not repositories:
        return []
    _heading("WHERE AGENTS MAY WORK")
    if allowed:
        more = f" and {len(allowed) - MOST_LISTED} more" if len(allowed) > MOST_LISTED else ""
        print(f"  {clean(', '.join(allowed[:MOST_LISTED]))}{more}")
        print("  Another one: retep projects allow <name>")
        return allowed
    for line in SETUP_WARNING:
        print(f"  {line}")
    shown = _show_choices(repositories)
    if not shown:
        return []
    chosen = None
    while chosen is None:
        chosen = numbers(_ask("  Which ones? Numbers, or Enter for none: "), len(shown))
        if chosen is None:
            print(f"  Choose numbers from 1 to {len(shown)}, such as: 1 2")
    for number in chosen:
        if _allow(shown[number - 1]):
            allowed.append(shown[number - 1]["name"])
    return allowed


def _show_choices(repositories: list[dict]) -> list[dict]:
    """List what can be chosen by number. Return for each what GET /projects/setup answered."""
    shown = []
    hidden = []
    rows = []
    now = time.time()
    for project in repositories[:MOST_LISTED]:
        try:
            setup = client.Client().get(_setup_path(project["name"]))
        except client.RequestFailed:
            continue  # It has gone meanwhile.
        command = setup["proposed"]
        # What is shown must be exactly what will run.
        if command is not None and clean(command) != command:
            hidden.append(setup)
            continue
        shown.append(setup)
        changed = f"changed {ago(project['changed'], now)}" if project["changed"] else ""
        about = "no setup" if command is None else f"setup: {command}"
        rows.append((clean(setup["name"]), _short(setup["path"]), changed, about))
    widths = [0, 0, 0]
    for row in rows:
        for column in range(3):
            widths[column] = max(widths[column], len(row[column]))
    for number, (name, path, changed, about) in enumerate(rows, 1):
        line = f"  {number:>2}  {name:<{widths[0]}}  {path:<{widths[1]}}  {changed:<{widths[2]}}"
        if len(f"{line}  {about}") <= shutil.get_terminal_size().columns:
            print(f"{line}  {about}")
        else:
            print(f"{line.rstrip()}\n      {about}")
    for setup in hidden:
        name = clean(setup["name"])
        print(f"  {name}: its setup command cannot be shown here. See: retep projects allow {shlex.quote(name)}")
    if len(repositories) > MOST_LISTED:
        print(f"  {len(repositories) - MOST_LISTED} more: retep projects allow <name>")
    return shown


def numbers(typed: str, last: int) -> list[int] | None:
    """Read numbers such as "1 2", "1,2" or "1-2". None is an answer with something else in it."""
    if typed.strip().lower() in ("n", "no", "none"):
        return []
    chosen = []
    for word in re.sub(r"\s*-\s*", "-", typed).replace(",", " ").split():
        match = re.fullmatch(r"([0-9]{1,3})(?:-([0-9]{1,3}))?", word)
        if match is None:
            return None
        first = int(match[1])
        end = int(match[2] or match[1])
        if not 1 <= first <= end <= last:
            return None
        for number in range(first, end + 1):
            if number not in chosen:
                chosen.append(number)
    return chosen


def _allow(shown: dict) -> bool:
    """Let agents work in a project as it was shown, with that very command."""
    name = clean(shown["name"])
    try:
        if client.Client().get(_setup_path(shown["name"]))["path"] != shown["path"]:
            print(f"  {name} is no longer the folder shown, so no agent may work there.")
            return False
        body = {"name": shown["name"], "setup_command": shown["proposed"]}
        client.Client().post("/projects/allow", body)
    except client.RequestFailed as error:
        print(f"  {name}: {clean(error)}")
        return False
    return True


# The end


def _show_end(standings: list[Standing], projects: list[dict] | None, allowed: list[str]) -> int:
    """Say what is ready and what to do next. Return the exit code. projects is None if not known yet."""
    usable = _usable(standings)
    unknown = []
    for standing in standings:
        if standing.state == "unknown":
            unknown.append(TITLES[standing.name])
    print()
    if usable:
        ready = "Ready"
        if unknown:
            ready += f", if {' and '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} signed in"
        counts = [_count(len(usable), "agent")]
        if projects is not None:
            counts.append(_count(len(projects), "project"))
        if projects:
            counts.append(f"agents may work in {len(allowed) or 'none'}")
        print(f"{ready}: {', '.join(counts)}.")
    else:
        print("No agent is ready yet.")
        print("Install Codex or Claude and sign in, as said above. Then: retep init")
    has_repository = False
    for project in projects or []:
        has_repository = has_repository or project["kind"] == "git"
    if allowed and usable:
        print(f'Try it:  retep run {shlex.quote(clean(allowed[0]))} "Fix a typo in the README"')
    elif has_repository and not allowed:
        print("Let agents work in a project:  retep projects allow <name>")
    elif projects is not None and not has_repository:
        print("Agents need a project with a git repository. Add one:  retep projects add <path>")
        print("Or a folder with several:  retep folders add <path>")
    print("Later:   retep connect (calendar, mail, Canvas) · retep guide")
    return 0 if usable else 1


# Without a conversation


def _run_plain(settings: Config | None, as_json: bool) -> int:
    """Show the folders, and save them after a yes. With as_json, also say how the agents stand."""
    commands = _commands()
    existing = settings is not None
    if not existing:
        settings = config.suggested()
    # With --json, stdout carries only the JSON answer.
    out = sys.stderr if as_json else sys.stdout
    if settings.roots:
        print("Retep will look for projects in:", file=out)
    else:
        print("Retep has no folder to look in yet. You choose it in the next step.", file=out)
    roots = []
    for root in settings.roots:
        roots.append(str(root))
        print(f"  {clean(root)}{'' if root.is_dir() else '  (it is not there)'}", file=out)
    exclude = []
    if settings.exclude:
        print("and will skip:", file=out)
    for folder in settings.exclude:
        exclude.append(str(folder))
        print(f"  {clean(folder)}", file=out)
    written = False
    if existing:
        print("These are already set. To change them: retep folders", file=out)
    elif commands._confirm(f"Write these settings to {config.file()}?", out):
        config.save(settings)
        written = True
        if settings.roots:
            print("Saved. Next: retep status", file=out)
        else:
            print("Saved. Now choose a folder: retep folders add <path>", file=out)
    else:
        print("Nothing was written.", file=out)
    if as_json:
        agents = []
        for standing in agentcheck.check_all():
            agents.append({"name": standing.name, "state": standing.state})
        commands._print_json({"roots": roots, "exclude": exclude, "written": written, "agents": agents})
    return 0


# Helpers


def _start_daemon() -> None:
    launcher.ensure_running(quietly=True)
    launcher.check_version()


def _usable(standings: list[Standing]) -> list[str]:
    names = []
    for standing in standings:
        if agentcheck.is_usable(standing):
            names.append(standing.name)
    return names


def _ask(question: str) -> str:
    try:
        return input(question).strip()
    except (EOFError, KeyboardInterrupt):
        raise Stopped from None


def _ask_yes(question: str) -> bool:
    """Ask until the answer is yes or no. Enter is yes, as the question must say."""
    while True:
        answer = _ask(question).lower()
        if answer in ("", "y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def _heading(text: str) -> None:
    print(flush=True)
    Console().print(Text(text, style="bold"))


def _short(path: Path | str) -> str:
    """Return a path for the screen, with ~ for the home folder."""
    for home in (Path.home(), paths.true_path(Path.home())):
        if Path(path).is_relative_to(home):
            return clean(Path("~") / Path(path).relative_to(home))
    return clean(path)


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _setup_path(name: str) -> str:
    return "/projects/setup?name=" + quote(name, safe="")


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _commands():
    from retep import commands  # It imports this module.

    return commands
