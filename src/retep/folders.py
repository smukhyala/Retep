"""Changes which folders Retep looks in for projects, and which it skips.

The daemon's routes, all JSON:

    GET  /folders   Folders
    POST /folders   body {"action": "add" | "skip" | "remove", "path": str}
                    Saves to config.toml, refreshes, and returns Folders

    Folders  {"roots": [{"path": str, "projects": int, "problem": str | null}],
              "exclude": [str], "extra": [str]}
             projects counts those found below that folder, and extra holds the folders
             that were added as projects by themselves

A request that cannot be done answers 400 with {"detail": "<one line to show>"}.
"""

import os
from pathlib import Path

from retep import discovery, liveconfig, paths
from retep.config import Config
from retep.store import Store

ACTIONS = ("add", "skip", "remove")


def change(config: Config, action: str, given: str) -> None:
    """Add, skip or remove a folder. ValueError says in one line why that cannot be done."""
    if action not in ACTIONS:
        raise ValueError(f"There is no action {action}.")
    typed = Path(given).expanduser()
    if not typed.is_absolute():
        raise ValueError(f"{given} is not a full path.")
    folder = paths.true_path(typed)

    def apply(latest: Config) -> None:
        if action == "add":
            add(latest, folder)
        elif action == "skip":
            _skip(latest, folder)
        else:
            _remove(latest, folder)

    liveconfig.change(config, apply)


def add(latest: Config, folder: Path) -> None:
    """Add a folder, as paths.true_path spells it, to settings that the caller saves.

    ValueError says in one line why Retep may not look there.
    """
    check_is_folder(folder)
    user = paths.true_path(Path.home())
    if paths.is_inside(user, folder):
        raise ValueError(f"{folder} holds your whole home folder. Choose folders inside it.")
    if paths.is_inside(folder, user / "Library"):
        raise ValueError(f"{folder} holds data of your apps, so Retep does not look there.")
    if paths.is_inside(folder, paths.true_path(paths.location())):
        raise ValueError(f"{folder} is where Retep keeps its own data.")
    problem = _problem(folder)
    if problem is not None:
        raise ValueError(f"{folder}: {problem}.")
    for skipped in latest.exclude:
        if paths.is_inside(folder, _true(skipped)):
            raise ValueError(f"{skipped} is skipped. First: retep folders remove '{skipped}'")
    for root in latest.roots:
        if paths.is_inside(folder, _true(root)):
            raise ValueError(f"Retep already looks there, because of {root}.")
    latest.roots = [*latest.roots, folder]


def check_is_folder(folder: Path) -> None:
    """Raise ValueError, with one line to show, unless this is a folder that can be looked at."""
    try:
        is_folder = folder.is_dir()
    except OSError as error:
        # The reason first, because a long path is cut.
        raise ValueError(f"That folder cannot be read: {error.strerror}: {folder}") from error
    if not is_folder:
        raise ValueError(f"{folder} is not a folder.")


def is_repository(folder: Path) -> bool:
    """Say whether a folder is the top of a repository. Retep never takes a root itself for a project."""
    try:
        return (folder / ".git").exists()
    except OSError:
        return False


def holds_repositories(folder: Path, exclude: list[Path]) -> bool:
    """Say whether Retep would find other repositories in a repository, if it looked there."""
    around = Config(roots=[folder], exclude=exclude, extra=[folder])
    for project in discovery.discover(around, []):
        if project.kind == "git" and project.path != folder:
            return True
    return False


def describe(config: Config, store: Store) -> dict:
    """Return the folders as the routes answer them."""
    projects = []
    for project in store.projects():
        if not project.hidden and not project.missing:
            projects.append(project.path)
    roots = []
    for root in config.roots:
        place = _true(root)
        count = 0
        for path in projects:
            if paths.is_inside(path, place):
                count += 1
        problem = _problem(place)
        if problem is None and count == 0 and is_repository(place):
            problem = "it is one project itself, so add it with: retep projects add"
        roots.append({"path": str(root), "projects": count, "problem": problem})
    exclude = []
    for folder in config.exclude:
        exclude.append(str(folder))
    extra = []
    for folder in config.extra:
        extra.append(str(folder))
    return {"roots": roots, "exclude": exclude, "extra": extra}


def _skip(latest: Config, folder: Path) -> None:
    for skipped in latest.exclude:
        if paths.is_inside(folder, _true(skipped)):
            raise ValueError(f"That is already skipped, because of {skipped}.")
    for root in latest.roots:
        place = _true(root)
        if paths.is_inside(place, folder):
            raise ValueError(f"Retep looks in {root}. To stop that: retep folders remove '{root}'")
        if paths.is_inside(folder, place):
            latest.exclude = [*latest.exclude, folder]
            return
    raise ValueError(f"Retep does not look in {folder} anyway.")


def _remove(latest: Config, folder: Path) -> None:
    roots = _without(latest.roots, folder)
    exclude = _without(latest.exclude, folder)
    extra = _without(latest.extra, folder)
    if roots == latest.roots and exclude == latest.exclude and extra == latest.extra:
        raise ValueError(f"{folder} is on none of the lists. See them with: retep folders")
    latest.roots = roots
    latest.exclude = exclude
    latest.extra = extra


def _without(folders: list[Path], unwanted: Path) -> list[Path]:
    kept = []
    for folder in folders:
        place = _true(folder)
        # The folder may be gone, and its letter case with it.
        if not (paths.is_inside(place, unwanted) and paths.is_inside(unwanted, place)):
            kept.append(folder)
    return kept


def _true(folder: Path) -> Path:
    return paths.true_path(folder.expanduser())


def _problem(folder: Path) -> str | None:
    """Say why a folder cannot be looked into, if so."""
    try:
        with os.scandir(folder):
            return None
    except FileNotFoundError:
        return "it is not there"
    except PermissionError:
        return "macOS or its permissions do not let Retep read it"
    except OSError as error:
        return f"it cannot be read: {error.strerror}"
