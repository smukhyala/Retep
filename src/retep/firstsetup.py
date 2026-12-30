"""`retep init`: leads from a fresh install to registered agents and projects.

It may be run again at any time. Then it shows what is there, asks only about what is missing,
and removes nothing. Nothing is looked into, and no agent is allowed anywhere, before a yes.
"""

import re
import shlex
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from retep import agentcheck, client, config, folders, gitio, launchd, launcher, paths
from retep.agentcheck import Standing
from retep.agentsetup import (
    TITLES,
    Stopped,
    as_jobs_find_them,
    ask,
    ask_yes,
    heading,
    offer_roles,
    roles,
    show_agents,
    start_daemon,
    usable_names,
)
from retep.config import Config
from retep.jobcommands import SETUP_WARNING
from retep.render import ago, clean

MOST_LISTED = 10
TOUCHES = "https://github.com/smukhyala/Retep/blob/main/docs/what-retep-touches.md"


def run(as_json: bool) -> int:
    """Set Retep up with the person. Without a terminal, or with as_json, only save the usual folders."""
    settings = config.load()
    try:
        if as_json or not _has_terminal():
            return _run_plain(settings, as_json)
        return _run_guided(settings)
    except OSError as error:
        # Such as a full disk, when the settings are saved.
        print(f"Setup cannot go on: {clean(error)}. Solve that. Then: retep init", file=sys.stderr)
        return 1


def _run_guided(settings: Config | None) -> int:
    """Go through the screen, and say how to go on if it ends early."""
    try:
        # Before any question, because nothing can be done there.
        launcher.check_path()
        return _guide(settings)
    except (Stopped, KeyboardInterrupt):
        print("\nStopped. What you agreed to is kept. Go on with: retep init")
        return 130
    except launcher.OtherVersion:
        if launcher.own_version() == launcher.code_version():
            what = "The background service runs another version of Retep. Run: retep daemon restart"
        else:
            # The interface has been open since before an update, and a restart does not change it.
            what = "This window runs an older version of Retep. Leave it with /quit, open retep again"
        print(f"{what}, then: retep init")
        return 3
    except (launcher.LaunchFailed, client.DaemonUnavailable) as error:
        what = clean(error).rstrip(".")
        if paths.socket_problem() is None:
            what += ". Your settings are kept. To see what is wrong: retep doctor"
        print(f"{what}. Then: retep init")
        return 3


def offer() -> bool:
    """Offer the setup to somebody who opened Retep without one. Return whether there are settings now."""
    try:
        if not ask_yes("Set up Retep now? [Y/n] "):
            return False
    except Stopped:
        return False
    _commands().dispatch("init", [])
    return config.load() is not None


def _guide(settings: Config | None) -> int:
    """Go through the parts of the screen, one after the other."""
    print("\nRetep keeps track of your projects and lets coding agents work on copies of them.")
    print(f"Its data is in {_short(paths.location())}. What an agent reads goes to OpenAI or Anthropic.")
    print(f"All it reads, sends and starts: {TOUCHES}")
    standings = show_agents()
    if settings is not None:
        standings = as_jobs_find_them(standings)
        offer_roles(settings, standings)
    heading("PROJECTS")
    has_folders = _settle_folders(settings, standings)
    if settings is None and (has_folders or launchd.installed_label() is not None):
        standings = _match_roles(as_jobs_find_them(standings))
    # Without a folder there is nothing to look for.
    projects = _find_projects() if has_folders else []
    allowed = []
    if projects:
        allowed = _show_permissions(projects)
        _tell_unknown_person(projects, allowed)
    return _show_end(standings, projects, allowed)


# Projects


def _settle_folders(settings: Config | None, standings: list[Standing]) -> bool:
    """Show where Retep looks, or ask for it. Return whether there is any folder."""
    if settings is None or not (settings.roots or settings.extra):
        return _choose_folders(settings, standings)
    shown = []
    for folder in [*settings.roots, *settings.extra]:
        # One can be both.
        if folder not in shown:
            shown.append(folder)
            print(f"  Retep looks in {_short(folder)}{_trouble(folder)}")
    return True


def _match_roles(standings: list[Standing]) -> list[Standing]:
    """In a new home, take the work from an agent that turned out to be unfound."""
    default, team = roles(standings)
    settings = config.load()
    if (default, team) != (settings.default_agent, settings.team):
        client.Client().post("/roles", {"default_agent": default, "team": team})
    return standings


def _find_projects() -> list[dict] | None:
    """Return the projects, the last changed first. None: not known yet."""
    start_daemon()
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
        if chosen.roots or chosen.extra:
            print("  Looking through them...", flush=True)
            start_daemon()
        for folder in chosen.roots:
            body = {"action": "add", "path": str(folder)}
            client.Client().post("/folders", body, timeout=_commands().REFRESH_TIMEOUT)
        for folder in chosen.extra:
            client.Client().post("/projects", {"path": str(folder)}, timeout=_commands().REFRESH_TIMEOUT)
        return bool(chosen.roots or chosen.extra)
    settings = config.suggested()
    settings.default_agent, settings.team = roles(standings)
    chosen = _ask_folders(replace(settings, roots=[]), True)
    config.save(chosen)
    if launcher.is_running():
        # It has the settings of a file that was deleted since.
        launcher.stop()
    if chosen.roots or chosen.extra:
        print("  Looking through them...", flush=True)
    return bool(chosen.roots or chosen.extra)


def _ask_folders(settings: Config, is_new: bool) -> Config:
    """Ask which folders to look in, and return the settings with those. Until then none is opened.

    In a new home, what is skipped goes with the usual folders, and not with those typed.
    """
    others = replace(settings, exclude=[]) if is_new else settings
    offered = config.usual_folders()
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
        typed = ask(question)
        if typed.lower() in ("n", "no"):
            return others
        if typed.lower() in ("", "y", "yes"):
            return _with_offered(settings, offered)
        try:
            return _with_typed(others, typed)
        except ValueError as error:
            print(f"  {clean(error)}")


def _with_offered(settings: Config, offered: list[Path]) -> Config:
    """Add the usual folders. One that cannot be looked into is named and left out.

    One that is a repository itself is a project too, beside those found in it.
    """
    chosen = replace(settings)
    for folder in offered:
        try:
            folders.add(chosen, folder)
        except ValueError as error:
            print(f"  {clean(error)}")
            continue
        if folders.is_repository(folder):
            chosen.extra = [*chosen.extra, folder]
    return chosen


def _with_typed(settings: Config, typed: str) -> Config:
    """Add folders separated by commas. ValueError says in one line which one cannot be.

    One that is a repository itself is added as a project, as `retep projects add` does. Retep
    looks in it too if it holds others.
    """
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
        if folder in chosen.extra:
            continue
        roots = chosen.roots
        folders.add(chosen, folder)
        if folders.is_repository(folder):
            # In a large one this takes a while.
            print(f"  Looking through {_short(folder)}...", flush=True)
            if not folders.holds_repositories(folder, chosen.exclude):
                chosen.roots = roots
            chosen.extra = [*chosen.extra, folder]
    if not chosen.roots and not chosen.extra:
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
    heading("WHERE AGENTS MAY WORK")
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
        chosen = numbers(ask("  Which ones? Numbers, or Enter for none: "), len(shown))
        if chosen is None:
            print(f"  Choose numbers from 1 to {len(shown)}, such as: 1 2")
    for number in chosen:
        if _allow(shown[number - 1]):
            allowed.append(shown[number - 1]["name"])
    return allowed


def _tell_unknown_person(projects: list[dict], allowed: list[str]) -> None:
    """Say it once if git has no name and email for the commits in a project where agents may work."""
    looked = 0
    for project in projects:
        if project["kind"] == "git" and project["name"] in allowed and looked < MOST_LISTED:
            looked += 1
            if not gitio.knows_person(Path(project["path"])):
                print(f"  {gitio.UNKNOWN_PERSON}")
                return


def _show_choices(repositories: list[dict]) -> list[dict]:
    """List what can be chosen by number. Return for each what GET /projects/setup answered.

    One without a commit has no number, and its "has_commit" is set to False in repositories.
    """
    shown = []
    hidden = []
    rows = []
    # Rows of what has no commit, below those with a number.
    others = []
    now = time.time()
    for project in repositories[:MOST_LISTED]:
        try:
            setup = client.Client().get(_setup_path(project["name"]))
        except client.RequestFailed:
            continue  # It has gone meanwhile.
        changed = f"changed {ago(project['changed'], now)}" if project["changed"] else ""
        if not setup["has_commit"]:
            project["has_commit"] = False
            others.append((clean(setup["name"]), _short(setup["path"]), changed, "no commit yet"))
            continue
        command = setup["proposed"]
        # What is shown must be exactly what will run.
        if command is not None and clean(command) != command:
            hidden.append(setup)
            continue
        shown.append(setup)
        about = "no setup" if command is None else f"setup: {command}{_missing(setup['missing_program'])}"
        rows.append((clean(setup["name"]), _short(setup["path"]), changed, about))
    widths = [0, 0, 0]
    for row in [*rows, *others]:
        for column in range(3):
            widths[column] = max(widths[column], len(row[column]))
    for number, (name, path, changed, about) in enumerate([*rows, *others], 1):
        shown_number = number if number <= len(rows) else ""
        line = f"  {shown_number:>2}  {name:<{widths[0]}}  {path:<{widths[1]}}  {changed:<{widths[2]}}"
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


def _missing(program: str | None) -> str:
    """Return what to add to a setup command on the screen if the daemon does not find its program."""
    if program is None:
        return ""
    if shutil.which(program) is None:
        return f"  ({clean(program)} is not installed)"
    return f"  (Retep's background service does not find {clean(program)})"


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
        body = {"name": shown["name"], "setup_command": shown["proposed"], "path": shown["path"]}
        client.Client().post("/projects/allow", body)
    except client.RequestFailed as error:
        print(f"  {name}: {clean(error)}")
        return False
    return True


# The end


def _show_end(standings: list[Standing], projects: list[dict] | None, allowed: list[str]) -> int:
    """Say what is ready and what to do next. Return the exit code. projects is None if not known yet."""
    usable = usable_names(standings)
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
        if any(standing.state == "unfound" for standing in standings):
            print("Do what is said above. Then: retep init")
        else:
            print("Install Codex or Claude and sign in, as said above. Then: retep init")
    # Without a repository, a project can only be read.
    repositories = []
    for project in projects or []:
        if project["kind"] == "git":
            repositories.append(project)
    to_try = _first_to_try(repositories, allowed)
    without_commit = []
    for project in repositories:
        if project.get("has_commit") is False:
            without_commit.append(project)
    if to_try is not None:
        if usable:
            name = shlex.quote(clean(to_try["name"]))
            print(f'Try it:  retep run {name} "Fix a typo in the README" --solo --limit 300k')
            if to_try["setup_command"] is not None:
                print(f"Setup:   retep projects check {name}  (tries its setup command, without an agent)")
    elif repositories and len(without_commit) == len(repositories):
        project = without_commit[0]
        print(f"An agent starts from the last commit, and {clean(project['name'])} has none yet. Make the first one:")
        print(f'  cd {_typed(project["path"])} && git add <files> && git commit -m "First commit"')
        print("Then: retep init")
    elif repositories:
        print("Let agents work in a project:  retep projects allow <name>")
    elif projects is not None:
        print("Agents need a project with a git repository. Add one:  retep projects add <path>")
        print("Or a folder with several:  retep folders add <path>")
    print("Later:   retep connect (calendar, mail, Canvas) · retep guide")
    return 0 if usable else 1


def _first_to_try(repositories: list[dict], allowed: list[str]) -> dict | None:
    """Return the first allowed project with a commit, as GET /projects/setup answers, or None.

    For those without one, "has_commit" is set to False in repositories.
    """
    by_name = {}
    for project in repositories:
        by_name[project["name"]] = project
    names = []
    for name in allowed:
        if name in by_name:
            names.append(name)
    for name in names[:MOST_LISTED]:
        try:
            setup = client.Client().get(_setup_path(name))
        except client.RequestFailed:
            continue  # It has gone meanwhile.
        if setup["has_commit"]:
            return setup
        by_name[name]["has_commit"] = False
    return None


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
        print(f"  {clean(root)}{_trouble(root)}", file=out)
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


def _short(path: Path | str) -> str:
    """Return a path for the screen, with ~ for the home folder."""
    for home in (Path.home(), paths.true_path(Path.home())):
        if Path(path).is_relative_to(home):
            return clean(Path("~") / Path(path).relative_to(home))
    return clean(path)


def _typed(path: str) -> str:
    """Return a path for a command to copy. In quotation marks, a shell does not read ~."""
    short = _short(path)
    return short if shlex.quote(short.removeprefix("~")) == short.removeprefix("~") else shlex.quote(clean(path))


def _trouble(folder: Path) -> str:
    """Return what to add to a folder on the screen if it is not there or cannot be looked at."""
    try:
        return "" if folder.is_dir() else "  (it is not there)"
    except OSError as error:
        return f"  (it cannot be read: {error.strerror})"


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _setup_path(name: str) -> str:
    return "/projects/setup?name=" + quote(name, safe="")


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _commands():
    from retep import commands  # It imports this module.

    return commands
