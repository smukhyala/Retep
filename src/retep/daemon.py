"""The background service: routes, private socket and refresh loop.

Routes, all JSON. This is the contract between daemon, client and commands:

    GET  /health            {"ok": true, "pid": int}
    GET  /status            status.to_dict(StatusView)
    POST /refresh           waits, joining a run in progress; returns the same as GET /status
    GET  /projects          {"projects": [{"id", "name", "kind", "path", "missing", "checkouts"}]}
                            where checkouts is a count
    POST /projects          body {"path"}; saves it to Config.extra, refreshes, returns GET /projects
    POST /projects/relink   body {"name", "path"}; returns GET /projects
    POST /explain           {"statements": [{"text", "fact_ids"}], "error": str | null}

A request that cannot be done answers 400 with {"detail": "<one line to show>"}.
"""

import fcntl
import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from retep import collectors  # noqa: F401  (registers the built-in collectors)
from retep import config as settings
from retep import paths, refresh, status
from retep.collectors import sessions
from retep.config import Config
from retep.models import Fact
from retep.reasoner import base as reasoners
from retep.redact import redact
from retep.store import Store

REASONER = "codex"
EXPLAINED_PROJECTS = 15
SHUTDOWN_WAIT = 5

log = logging.getLogger(__name__)


class AlreadyRunning(Exception):
    """Another daemon holds the socket."""


class AddRequest(BaseModel):
    path: str


class RelinkRequest(BaseModel):
    name: str
    path: str


class _Run:
    """One refresh, which any number of callers may wait for."""

    def __init__(self):
        self.done = threading.Event()
        self.error: Exception | None = None


class Refresher:
    """Runs refreshes one at a time and lets callers share them."""

    def __init__(self, store: Store, config: Config):
        self._store = store
        self._config = config
        self._lock = threading.Lock()
        self._current: _Run | None = None

    def running(self) -> bool:
        """Say whether a refresh is in progress."""
        with self._lock:
            return self._current is not None

    def run(self, after_now: bool = False) -> None:
        """Refresh and wait, joining a run in progress.

        With after_now, a run that had already started is waited out first, so the
        result includes changes made before this call.
        """
        with self._lock:
            earlier = self._current
        if after_now and earlier is not None:
            earlier.done.wait()
        with self._lock:
            current = self._current
            owner = current is None
            if owner:
                current = _Run()
                self._current = current
        if owner:
            self._perform(current)
        else:
            current.done.wait()
        if current.error is not None:
            raise current.error

    def _perform(self, current: _Run) -> None:
        try:
            refresh.refresh(self._config, self._store, _session_dirs())
        except Exception as error:
            log.exception("refresh failed")
            current.error = error
        finally:
            with self._lock:
                self._current = None
            current.done.set()


def create_app(store: Store, config: Config) -> FastAPI:
    """Build the application around an open store."""
    refresher = Refresher(store, config)
    adding = threading.Lock()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        loop = threading.Thread(
            target=_refresh_loop, args=(refresher, config, stop), daemon=True
        )
        loop.start()
        try:
            yield
        finally:
            stop.set()
            loop.join(SHUTDOWN_WAIT)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def current_view() -> status.StatusView:
        return status.build_status(store, config, time.time(), refresher.running())

    @app.exception_handler(RequestValidationError)
    def bad_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return _refusal("The request is missing a field or has the wrong type.")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "pid": os.getpid()}

    @app.get("/status")
    def get_status() -> dict:
        return status.to_dict(current_view())

    @app.post("/refresh")
    def post_refresh():
        try:
            refresher.run()
        except Exception as error:
            return _refusal(f"The refresh failed: {_one_line(error)}")
        return status.to_dict(current_view())

    @app.get("/projects")
    def get_projects() -> dict:
        return _project_list(store)

    @app.post("/projects")
    def add_project(body: AddRequest):
        given = Path(body.path).expanduser()
        if not given.is_absolute():
            return _refusal(f"{body.path} is not a full path.")
        if not given.is_dir():
            return _refusal(f"{body.path} is not a folder.")
        with adding:
            try:
                _add_extra(config, given.resolve())
            except (ValueError, TypeError, OSError) as error:
                return _refusal(f"config.toml could not be read or saved: {_one_line(error)}")
        try:
            refresher.run(after_now=True)
        except Exception as error:
            return _refusal(f"The path was saved, but the refresh failed: {_one_line(error)}")
        return _project_list(store)

    @app.post("/projects/relink")
    def relink_project(body: RelinkRequest):
        try:
            store.relink(body.name, Path(body.path).expanduser())
        except ValueError as error:
            return _refusal(str(error))
        return _project_list(store)

    @app.post("/explain")
    def explain() -> dict:
        try:
            facts, names = _explain_input(current_view())
            statements = []
            if facts:
                reasoner = reasoners.get_reasoner(REASONER)
                statements = reasoner.explain(facts, names)
                statements = reasoners.keep_cited(statements, facts)
            answer = []
            for statement in statements:
                answer.append({"text": statement.text, "fact_ids": statement.fact_ids})
        except reasoners.ReasonerError as error:
            return {"statements": [], "error": _one_line(error)}
        except Exception as error:
            log.exception("explain failed")
            return {"statements": [], "error": _one_line(error)}
        return {"statements": answer, "error": None}

    return app


def serve() -> None:
    """Run the daemon on the private socket until it is stopped."""
    config = settings.load()
    if config is None:
        raise SystemExit("Retep is not set up. Run `retep init` first.")
    path = paths.socket_path()
    try:
        with _clean_up_on_terminate(), _only_daemon():
            listener = bind_socket(path)
            try:
                store = Store(paths.db_path())
                try:
                    _make_server(create_app(store, config)).run(sockets=[listener])
                finally:
                    store.close()
            finally:
                listener.close()
                path.unlink(missing_ok=True)
    except AlreadyRunning:
        raise SystemExit("The Retep daemon is already running.") from None


def bind_socket(path: Path) -> socket.socket:
    """Return a listening socket only this user can open, replacing a stale one."""
    if path.exists():
        if _answers(path):
            raise AlreadyRunning(str(path))
        path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o077)
    try:
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen()
    except OSError:
        listener.close()
        raise
    finally:
        os.umask(previous)
    return listener


def _answers(path: Path) -> bool:
    """Say whether something is listening on the socket."""
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1)
    try:
        probe.connect(str(path))
    except (ConnectionRefusedError, FileNotFoundError):
        return False
    except TimeoutError:
        return True
    finally:
        probe.close()
    return True


@contextmanager
def _only_daemon() -> Iterator[None]:
    """Hold a file lock, so two daemons starting together cannot both take the socket."""
    with open(paths.home() / "daemon.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning("daemon.lock is held") from None
        yield


@contextmanager
def _clean_up_on_terminate() -> Iterator[None]:
    """Let serve() close the store and socket on SIGTERM, then end the process.

    uvicorn sends itself the signal again after it has shut down, which by default
    would end the process before serve() has cleaned up.
    """
    if threading.current_thread() is not threading.main_thread():
        # Only the main thread may set signal handlers.
        yield
        return
    received = []

    def leave(number: int, frame) -> None:
        received.append(number)
        raise SystemExit(0)

    previous = signal.signal(signal.SIGTERM, leave)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        if received:
            # A normal exit would first wait for every collector still in the queue.
            signal.raise_signal(signal.SIGTERM)


def _make_server(app: FastAPI) -> uvicorn.Server:
    return uvicorn.Server(uvicorn.Config(app, log_level="warning"))


def _refresh_loop(refresher: Refresher, config: Config, stop: threading.Event) -> None:
    """Refresh now and then every refresh_seconds until told to stop."""
    while not stop.is_set():
        try:
            refresher.run()
        except Exception:
            pass  # Already logged. The next round tries again.
        stop.wait(config.refresh_seconds)


def _session_dirs() -> list[Path]:
    """Return every agent session folder. An old session still marks its folder a project."""
    codex_home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    claude_home = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return sessions.session_dirs(Path(codex_home), Path(claude_home), 0.0)


def _add_extra(config: Config, folder: Path) -> None:
    """Add a folder to the settings on disk, keeping edits the user made by hand."""
    latest = settings.load()
    if latest is None:
        # A copy, so a failed save leaves the running settings as they were.
        latest = replace(config)
    known = False
    for existing in latest.extra:
        if existing.resolve() == folder:
            known = True
    if not known:
        extra = list(latest.extra)
        extra.append(folder)
        latest.extra = extra
        settings.save(latest)
    # The refresher shares this object. Exclusions go first, so they apply soonest.
    config.exclude = latest.exclude
    config.roots = latest.roots
    config.extra = latest.extra
    config.refresh_seconds = latest.refresh_seconds
    config.active_days = latest.active_days


def _project_list(store: Store) -> dict:
    result = []
    for project in store.projects():
        result.append(
            {
                "id": project.id,
                "name": project.name,
                "kind": project.kind,
                "path": str(project.path),
                "missing": project.missing,
                "checkouts": len(project.checkouts),
            }
        )
    return {"projects": result}


def _explain_input(view: status.StatusView) -> tuple[list[Fact], dict[str, str]]:
    """Return redacted facts and names for the most recently active projects."""
    ids_by_name = {}
    for project_id, name in view.project_names.items():
        ids_by_name[name] = project_id
    chosen = set()
    facts = []
    seen = set()
    for project in view.active[:EXPLAINED_PROJECTS]:
        chosen.add(ids_by_name.get(project.name))
        for fact in project.facts:
            seen.add(fact.id)
            facts.append(_redacted(fact))
    chosen.discard(None)
    for fact in view.running:
        if fact.project_id in chosen and fact.id not in seen:
            facts.append(_redacted(fact))
    names = {}
    for project_id in chosen:
        names[project_id] = redact(view.project_names[project_id])
    return facts, names


def _redacted(fact: Fact) -> Fact:
    return Fact(
        id=fact.id,
        project_id=fact.project_id,
        collector=fact.collector,
        kind=fact.kind,
        value=_redacted_value(fact.value),
        source=redact(fact.source),
        observed_at=fact.observed_at,
    )


def _redacted_value(value):
    """Redact every string in a JSON value."""
    match value:
        case str():
            return redact(value)
        case dict():
            cleaned = {}
            for key, item in value.items():
                cleaned[key] = _redacted_value(item)
            return cleaned
        case list():
            items = []
            for item in value:
                items.append(_redacted_value(item))
            return items
    return value


def _refusal(detail: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": detail})


def _one_line(error: Exception) -> str:
    text = " ".join(redact(str(error)).split())
    if not text:
        text = type(error).__name__
    return text[:300]
