"""What `run` settles with the person before it starts a job, so that it need not refuse.

jobcommands calls settle in a terminal only. This module imports jobcommands, so
jobcommands imports this one only inside a function.

What the daemon sends back is untrusted: it is printed only through render.clean.
"""

import sys
from pathlib import Path
from urllib.parse import quote

from retep import client, jobcommands, paths, render
from retep.models import PROFILES


def repositories_in(folder: str, projects: list[dict]) -> list[dict]:
    """Return the git projects inside folder that are not missing, by name."""
    found = []
    for project in projects:
        if project["kind"] != "git" or project["missing"]:
            continue
        if paths.is_inside(Path(project["path"]), Path(folder)):
            found.append(project)
    return sorted(found, key=_by_name)


def settle(
    daemon: client.Client, name: str, profile: str, agent: str | None = None, from_ref: str | None = None
) -> tuple[str, str] | None:
    """Return the project and profile to start a job with, or None if nothing is to start.

    In a folder without a repository, a job that is to edit is offered the repositories
    inside, or the folder for reading. A project that is not allowed yet is asked about, but
    not if the job would be refused all the same, for its agent or for from_ref.
    What cannot be looked up, and a profile that does not exist, are returned as given:
    the daemon refuses the job and says why.
    """
    if profile not in PROFILES:
        return name, profile
    try:
        setup = _setup(daemon, name, agent)
        if setup["kind"] == "folder" and profile != "read":
            chosen = _choose(setup, daemon.get("/projects")["projects"])
            if chosen is None:
                return None
            name = chosen
            if chosen == setup["name"]:
                profile = "read"
            else:
                setup = _setup(daemon, chosen, agent)
    except (client.RequestFailed, client.NoAnswer):
        return name, profile
    problem = setup["agent_problem"]
    if problem is None and setup["kind"] == "folder" and from_ref is not None:
        problem = f"{setup['name']} has no repository to start another version from. Leave out --from."
    if problem is not None:
        print(render.clean(problem), file=sys.stderr)
        return None
    if not setup["allowed"] and not _allow(daemon, setup):
        return None
    return name, profile


def _setup(daemon, name: str, agent: str | None) -> dict:
    path = "/projects/setup?name=" + quote(name, safe="")
    if agent is not None:
        path += "&agent=" + quote(agent, safe="")
    return daemon.get(path)


def _by_name(project: dict) -> str:
    return project["name"].casefold()


def _choose(setup: dict, projects: list[dict]) -> str | None:
    """Ask where a job that is to edit goes instead of this folder. None starts nothing.

    The folder itself comes last, and choosing it means only reading.
    """
    names = []
    for project in repositories_in(setup["path"], projects):
        names.append(project["name"])
    names.append(setup["name"])
    print(f"{render.clean(setup['name'])} has no repository, so agents can only read it.")
    for number, name in enumerate(names, start=1):
        only = ", only reading" if number == len(names) else ""
        print(f"{number}  {render.clean(name)}{only}")
    try:
        answer = input("Which one? Enter starts nothing: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    for number, name in enumerate(names, start=1):
        if answer == str(number):
            return name
    return None


def _allow(daemon, setup: dict) -> bool:
    """Ask as `projects allow` does, with the proposed command, and allow after a yes."""
    command = setup["proposed"]
    try:
        agreed = jobcommands.ask_allow(daemon, setup, command, sys.stdout)
    except ValueError as error:
        print(error, file=sys.stderr)
        return False
    if not agreed:
        return False
    answer = daemon.post("/projects/allow", {"name": setup["name"], "setup_command": command})
    print(f"Agents may now run in {render.clean(answer['name'])}.")
    return True
