"""Runs discovery and collectors, and stores the results."""

import json
import time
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
from retep.discovery import discover
from retep.models import Fact, Project
from retep.redact import redact
from retep.store import Store

THREADS = 8


def refresh(config: Config, store: Store, session_dirs: list[Path]) -> None:
    """Bring the store up to date. One failing collector does not stop the others."""
    found = discover(config, session_dirs)
    projects = store.sync_projects(found)
    context = Context(config=config, projects=projects, now=time.time())
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        runs = []
        for collector in machine_collectors():
            runs.append(pool.submit(_run, store, collector, None, context))
        for collector in project_collectors():
            for project in projects:
                runs.append(pool.submit(_run, store, collector, project, context))
        for run in runs:
            run.result()
    store.set_refreshed(time.time())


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
    lines = redact(str(error)).strip().splitlines()
    if lines:
        return lines[0]
    return type(error).__name__


def _redact_fact(fact: Fact) -> None:
    fact.source = redact(fact.source)
    # The round trip leaves only plain JSON types, so no string can escape redaction.
    fact.value = _redacted(json.loads(json.dumps(fact.value)))


def _redacted(value):
    """Return a copy of a JSON value with every string redacted. Keys are left alone."""
    if type(value) is str:
        return redact(value)
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            result[key] = _redacted(item)
        return result
    if type(value) is list:
        result = []
        for item in value:
            result.append(_redacted(item))
        return result
    return value
