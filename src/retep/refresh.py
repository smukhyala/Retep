"""Runs discovery and collectors, and stores the results."""

import json
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from retep.collectors.base import (
    Context,
    MachineCollector,
    ProjectCollector,
    machine_collectors,
    project_collectors,
)
from retep.config import Config
from retep.discovery import discover, unreadable_folder, unreadable_roots
from retep.models import Fact, FoundProject, Project
from retep.paths import is_inside
from retep.redact import redact, redact_value
from retep.store import Store

THREADS = 8
# Collectors that walk files keep the interpreter busy. More at once would make the
# daemon slow to answer while it refreshes.
HEAVY_THREADS = 2
# One look for projects at a time, or an older one could hide what a newer one has found.
_finding = threading.Lock()


def refresh(
    config: Config, store: Store, session_dirs: list[Path], when_found: Callable[[], None] | None = None
) -> None:
    """Bring the store up to date. One failing collector does not stop the others.

    when_found is called once the projects are stored, before anything is collected.
    """
    projects = find_projects(config, store, session_dirs)
    if when_found is not None:
        when_found()
    context = Context(config=config, projects=projects, now=time.time())
    with (
        ThreadPoolExecutor(max_workers=THREADS) as pool,
        ThreadPoolExecutor(max_workers=HEAVY_THREADS) as heavy_pool,
    ):
        runs = []
        for collector in machine_collectors():
            runs.append(pool.submit(_run, store, collector, None, context))
        for collector in project_collectors():
            chosen = pool
            if collector.heavy:
                chosen = heavy_pool
            for project in projects:
                runs.append(chosen.submit(_run, store, collector, project, context))
        try:
            for run in runs:
                run.result()
        except Exception:
            # The store cannot be written, as when Retep is stopping. The rest is no use.
            for run in runs:
                run.cancel()
            raise
    store.set_refreshed(time.time())


def find_projects(config: Config, store: Store, session_dirs: list[Path]) -> list[Project]:
    """Look for projects, store which there are, and return them. Nothing is collected."""
    with _finding:
        found = discover(config, session_dirs)
        unreadable = _unreadable_folders(config, store, found)
        projects = store.sync_projects(found, unreadable)
        _record_unreadable(store, unreadable)
    return projects


def run_machine_collector(config: Config, store: Store, collector: MachineCollector) -> None:
    """Run one collector now, without a whole refresh. Its failure is stored, not raised."""
    _run(store, collector, None, Context(config=config, projects=store.projects(), now=time.time()))


def _unreadable_folders(
    config: Config, store: Store, found: list[FoundProject]
) -> list[Path]:
    """Return the roots that cannot be read, and the folders that keep a project from view.

    A root that does not exist counts only if projects were found under it before, as on a
    disk that is not connected. Otherwise it is a suggested folder the user never made.
    """
    known = store.projects()
    result = []
    for root in unreadable_roots(config):
        relevant = os.path.lexists(root)
        for project in known:
            if is_inside(project.path, root):
                relevant = True
        if relevant:
            result.append(root)

    found_paths = set()
    for item in found:
        found_paths.add(item.path)
    for project in known:
        # A hidden project was already out of view.
        reported = project.hidden or project.path in found_paths
        for folder in result:
            if is_inside(project.path, folder):
                reported = True
        if not reported:
            folder = unreadable_folder(project.path, config)
            if folder is not None:
                result.append(folder)
    return result


def _record_unreadable(store: Store, folders: list[Path]) -> None:
    message = None
    if folders:
        names = []
        for folder in folders:
            names.append(str(folder))
        message = _encodable(redact("cannot read " + ", ".join(names)))
    store.replace_facts("discovery", None, [], message)


def _run(
    store: Store,
    collector: ProjectCollector | MachineCollector,
    project: Project | None,
    context: Context,
) -> None:
    """Run one collector, for one project or the machine, and store the outcome."""
    project_id = None
    if project is not None:
        project_id = project.id
    try:
        if project is None:
            facts = collector.collect(context)
        else:
            facts = collector.collect(project, context)
        for fact in facts:
            _redact_fact(fact)
        store.replace_facts(collector.name, project_id, facts, None)
    except Exception as error:
        store.replace_facts(collector.name, project_id, [], _message(error))


def _message(error: Exception) -> str:
    """Return the first line of an error, redacted, or its type when it has no text."""
    lines = _encodable(redact(str(error))).strip().splitlines()
    if lines:
        return lines[0]
    return type(error).__name__


def _redact_fact(fact: Fact) -> None:
    fact.source = _encodable(redact(fact.source))
    # The round trip leaves only plain JSON types, so no string can escape redaction.
    plain = json.loads(json.dumps(fact.value))
    text = json.dumps(redact_value(plain), ensure_ascii=False)
    fact.value = json.loads(_encodable(text))


def _encodable(text: str) -> str:
    """Replace what UTF-8 cannot hold. One such character would break every answer."""
    return text.encode("utf-8", errors="replace").decode("utf-8")
