"""The background service: routes and private socket.

Routes, all JSON. This is the contract between daemon, client and commands:

    GET  /health            {"ok": true, "pid": int, "code": str,
                            "agents": {"codex": bool, "claude": bool},
                            "programs": {"codex": str | null, "claude": str | null}}
                            where code is the launcher.code_version() it was started with,
                            agents says which programs the daemon finds, and programs where,
                            without running any
    GET  /status            status.to_dict(StatusView)
    POST /refresh           waits, joining a run in progress; returns the same as GET /status
    GET  /projects          {"projects": [{"id", "name", "kind", "path", "missing",
                            "remote": str | null, "checkouts", "allowed": bool}],
                            "looking": bool}, where checkouts is a count, and allowed says
                            whether agents may run there. Without any project, it waits for the
                            first look since the start. looking says that this takes longer
    POST /projects          body {"path"}; saves it to Config.extra, refreshes, and returns the
                            projects as GET /projects does, without "allowed" and "looking"
    POST /projects/relink   body {"name", "path"}; refreshes, returns the same as POST /projects
    POST /projects/back     body {"name"}; {"page": as projectpage.read, "sessions", "story":
                            {"were", "stopped", "next": [str]} | null, "error": str | null,
                            "parked": {"at", "note"} | null}
    POST /projects/park     body {"name", "note"}; {"project", "at", "note", "story", "error"}, which is kept
    POST /prepare           body {"words"}; what meeting.prepare returns
    POST /learn             {"read": number of messages, "rules": [as learn.read_rules]}
    POST /roles             body {"default_agent": str, "team": {role: agent}}; saves which agent
                            does what, and returns the same. A role left out stays as it is
    POST /explain           {"statements": [{"text", "fact_ids"}], "facts": [Fact], "error": str | null}
                            where facts are the cited ones. A refresh can give their IDs to
                            other facts, so look them up here and not in an earlier status
    POST /ask               body {"question", "personal": bool}; like /explain, with
                            "project_names". Only personal lets goals, and what came from the
                            person's accounts and courses, go to the reasoner
    POST /request           body {"text", "about": the command it was typed after, or null}; like
                            /ask with personal, and "commands": [str], which plainwords checks.
                            About goals, only those go to the reasoner

The routes for jobs are listed in jobroutes, those for phone access in phoneroutes, and
those for the folders Retep looks in in folders, those for Canvas in canvasroutes,
those for Google in googleroutes, those for to-dos in todoroutes, those for goals in goalroutes, those for the night shift in nightroutes, those for finished work, notes and notifications in
workroutes, and those for Granola and school in connectroutes.

A request that cannot be done answers 400 with {"detail": "<one line to show>"}.
"""

import fcntl
import logging
import os
import pwd
import signal
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from retep import collectors  # noqa: F401  (registers the built-in collectors)
from retep import config as settings
from retep import claude_cli, codex_cli, folders, goalfacts, google, granola, keychain, launcher, learn, liveconfig, meeting, nightshift, paths, processes, setupcheck, status, todo, whereleft
from retep.agents import base as agents_base
from retep.awake import KeepAwake, is_on_power, start_caffeinate
from retep.canvasroutes import add_canvas_routes
from retep.channel.folder import FolderChannel
from retep.collectors.google import secret_name as google_secret
from retep.collectors.google import unpack
from retep.collectors.granola import SECRET as GRANOLA_SECRET
from retep.collectors.google import confirmation
from retep.config import Config
from retep.evening import Evening
from retep.explain import ask_input, explain_input
from retep.connectroutes import add_connect_routes
from retep.goalroutes import add_goal_routes, shown as shown_goal
from retep.goalstore import GoalStore
from retep.googleroutes import add_google_routes
from retep.harvester import Harvester
from retep.inbox import Inbox
from retep.jobroutes import add_routes
from retep.jobstore import JobStore
from retep.landing import Landing
from retep.meeting import Reminder
from retep.models import CollectorError, Fact
from retep.later import Later, add_later_routes
from retep.nightroutes import add_night_routes
from retep.nightshift import NightShift
from retep.notifier import Notifier
from retep.phoneroutes import add_phone_routes
from retep.reasoner import base as reasoners
from retep.redact import redact
from retep.refresher import Refresher, refresh_loop
from retep.render import due_items
from retep.runner import Runner
from retep.store import Store
from retep.todoroutes import add_todo_routes
from retep.todostore import TodoStore
from retep.workroutes import add_notify_routes, add_work_routes

REASONER = "codex"
# Allowed twice, for requests and for the refresh loop. A folder that hangs holds up
# Inbox.close for 5 more. launchd kills after 20 seconds.
SHUTDOWN_WAIT = 5

log = logging.getLogger(__name__)


class AlreadyRunning(Exception):
    """Another daemon holds the socket."""


class AddRequest(BaseModel):
    path: str


class RelinkRequest(BaseModel):
    name: str
    path: str


class NameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class PrepareRequest(BaseModel):
    words: str = Field(default="", max_length=200)


class ParkRequest(NameRequest):
    note: str = Field(default="", max_length=2000)


class MarkRequest(BaseModel):
    name: str
    active: bool | None


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    personal: bool = False


class PlainRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    about: str | None = Field(default=None, max_length=40)


class RolesRequest(BaseModel):
    default_agent: str
    team: dict[str, str]


class FolderRequest(BaseModel):
    action: str
    path: str


def create_app(
    store: Store,
    config: Config,
    runner: Runner | None = None,
    jobs: JobStore | None = None,
    inbox: Inbox | None = None,
    awake: KeepAwake | None = None,
    notifier: Notifier | None = None,
    harvester: Harvester | None = None,
    goals: GoalStore | None = None,
    night: NightShift | None = None,
) -> FastAPI:
    """Build the application around an open store.

    The routes for jobs are there only when a runner and its job store are given, and those
    for phone access only with an inbox and a KeepAwake.
    """
    refresher = Refresher(store, config)
    code = launcher.code_version()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        loop = threading.Thread(
            target=refresh_loop, args=(refresher, config, stop), daemon=True
        )
        loop.start()
        try:
            # What a killed daemon left of its checks is cleaned up beside all else.
            setupcheck.start(store.projects())
        except Exception:
            log.exception("the setup checks could not be cleaned up")
        try:
            yield
        finally:
            stop.set()
            # Their commands run in sessions of their own, and would outlive this.
            setupcheck.stop_all()
            reasoners.get_reasoner(REASONER).stop()
            loop.join(SHUTDOWN_WAIT)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def current_view() -> status.StatusView:
        now = time.time()
        view = status.build_status(store, config, now, refresher.running(), jobs)
        if harvester is not None:
            _add_todos(view, store, harvester, now)
        if inbox is not None:
            problem = inbox.state()["error"]
            if problem is not None:
                view.errors.append(CollectorError("inbox", None, problem, now))
        return view

    @app.exception_handler(RequestValidationError)
    def bad_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return _refusal("The request is missing a field or has the wrong type.")

    @app.get("/health")
    def health() -> dict:
        agents = {}
        programs = {}
        for name, program in (("codex", codex_cli.find_codex()), ("claude", claude_cli.find_claude())):
            agents[name] = program is not None
            programs[name] = None if program is None else str(program)
        return {"ok": True, "pid": os.getpid(), "code": code, "agents": agents, "programs": programs}

    def status_now() -> dict:
        answer = status.to_dict(current_view())
        for job in [*answer["jobs"], *answer["to_review"], *answer["ended"]]:
            job["simple"] = config.eli5
        return answer

    @app.get("/status")
    def get_status() -> dict:
        return status_now()

    @app.post("/refresh")
    def post_refresh():
        try:
            refresher.run()
        except Exception as error:
            return _refusal(f"The refresh failed: {_one_line(error)}")
        return status_now()

    @app.get("/projects")
    def get_projects() -> dict:
        # In a new home, the first look may not be over yet.
        is_over = store.projects() != [] or refresher.wait_for_first_look()
        answer = {**_project_list(store), "looking": not is_over}
        if jobs is not None:
            for project in answer["projects"]:
                project["allowed"] = jobs.permission(project["id"])[0]
        return answer

    @app.post("/projects")
    def add_project(body: AddRequest):
        given = Path(body.path).expanduser()
        if not given.is_absolute():
            return _refusal(f"{body.path} is not a full path.")
        try:
            folders.check_is_folder(given)
        except ValueError as error:
            return _refusal(_one_line(error))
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
        # The original's facts are from its old place, and the duplicate's are deleted.
        try:
            refresher.run(after_now=True)
        except Exception as error:
            return _refusal(f"The project was relinked, but the refresh failed: {_one_line(error)}")
        return _project_list(store)

    @app.post("/projects/mark")
    def mark_project(body: MarkRequest):
        try:
            name = store.mark(body.name, body.active)
        except ValueError as error:
            return _refusal(str(error))
        return {"name": name, "active": body.active}

    @app.post("/projects/back")
    def back(body: NameRequest):
        try:
            return whereleft.tell(body.name, time.time(), reasoners.get_reasoner(REASONER))
        except (ValueError, OSError) as error:
            return _refusal(_one_line(error))

    @app.post("/projects/park")
    def park(body: ParkRequest):
        try:
            return whereleft.park(body.name, body.note, time.time(), reasoners.get_reasoner(REASONER))
        except (ValueError, OSError) as error:
            return _refusal(_one_line(error))

    # The notifier marks what it told, so both have to share a lock.
    add_later_routes(app, Later() if notifier is None or notifier.later is None else notifier.later)

    @app.post("/prepare")
    def prepare(body: PrepareRequest):
        events = []
        notes = []
        for fact in store.facts():
            if fact.kind == "google.event":
                events.append(fact.value)
            elif fact.kind == "granola.note":
                notes.append(fact.value)
        todos = [] if harvester is None else harvester.todos.items()
        sources = meeting.Sources(events, notes, todos, _google_account, _granola_notes, config.todo_block, _own_name())
        try:
            return meeting.prepare(body.words.strip(), sources, reasoners.get_reasoner(REASONER), time.time())
        except (ValueError, OSError) as error:
            return _refusal(_one_line(error))

    @app.post("/learn")
    def find_rules():
        messages = learn.gather(time.time())
        if not messages:
            return {"read": 0, "rules": []}
        known = []
        for note in [] if jobs is None else jobs.memories():
            known.append(note["text"])
        names = set()
        for project in store.projects():
            names.add(project.name)
        try:
            rules = learn.find_rules(messages, known, names, reasoners.get_reasoner(REASONER))
        except (reasoners.ReasonerError, OSError) as error:
            return _refusal(_one_line(error))
        return {"read": len(messages), "rules": rules}

    @app.get("/folders")
    def get_folders() -> dict:
        return folders.describe(config, store)

    @app.post("/folders")
    def change_folders(body: FolderRequest):
        try:
            folders.change(config, body.action, body.path)
        except (ValueError, TypeError, OSError, RuntimeError) as error:
            return _refusal(_one_line(error))
        try:
            refresher.run(after_now=True)
        except Exception as error:
            return _refusal(f"The folders were saved, but the refresh failed: {_one_line(error)}")
        return folders.describe(config, store)

    @app.post("/roles")
    def change_roles(body: RolesRequest):
        def apply(latest: Config) -> None:
            for role, name in body.team.items():
                if role not in settings.TEAM:
                    raise ValueError(f"A team has no role {role}.")
                agents_base.get_agent(name)  # Raises ValueError if there is no such agent.
            agents_base.get_agent(body.default_agent)
            latest.default_agent = body.default_agent
            latest.team = {**latest.team, **body.team}

        try:
            liveconfig.change(config, apply)
        except (ValueError, TypeError, OSError) as error:
            return _refusal(_one_line(error))
        return {"default_agent": config.default_agent, "team": config.team}

    @app.post("/explain")
    def explain() -> dict:
        def about() -> tuple[list[Fact], dict[str, str]]:
            return explain_input(current_view())

        answer = reason(about, lambda reasoner, facts, names: reasoner.explain(facts, names))
        del answer["project_names"]
        return answer

    @app.post("/ask")
    def ask(body: AskRequest) -> dict:
        def about() -> tuple[list[Fact], dict[str, str]]:
            done = [] if jobs is None else jobs.jobs()
            notes = [] if jobs is None else jobs.memories()
            todos = [] if harvester is None else harvester.todos.items()
            facts, names = ask_input(
                body.question, current_view(), store.facts(), done, body.personal, notes, todos, config.todo_block
            )
            if body.personal and goals is not None:
                facts.extend(goalfacts.facts_of(goals, time.time()))
            return facts, names

        return reason(about, lambda reasoner, facts, names: reasoner.ask(body.question, facts, names))

    @app.post("/request")
    def request(body: PlainRequest) -> dict:
        suggested = []

        def about() -> tuple[list[Fact], dict[str, str]]:
            own = [] if goals is None else goalfacts.facts_of(goals, time.time())
            if body.about == "goals":
                return own, {}
            done = [] if jobs is None else jobs.jobs()
            notes = [] if jobs is None else jobs.memories()
            todos = [] if harvester is None else harvester.todos.items()
            facts, names = ask_input(
                body.text, current_view(), store.facts(), done, True, notes, todos, config.todo_block
            )
            return facts + own, names

        def put(reasoner, facts: list[Fact], names: dict[str, str]) -> list:
            statements, found = reasoner.request(body.text, body.about, facts, names)
            suggested.extend(found)
            return statements

        # Also without any fact: the first goal may be what is asked for.
        return {**reason(about, put, True), "commands": suggested}

    def reason(about: Callable, put: Callable, always: bool = False) -> dict:
        """Give the reasoner what about returns, and return its answer with the cited facts.

        Without any fact it is not asked, unless always says so.
        """
        names = {}
        try:
            facts, names = about()
            statements = []
            if facts or always:
                statements = put(reasoners.get_reasoner(REASONER), facts, names)
                statements = reasoners.keep_cited(statements, facts)
            answer = []
            cited = set()
            for statement in statements:
                cited.update(statement.fact_ids)
                answer.append({"text": statement.text, "fact_ids": statement.fact_ids})
            used = []
            for fact in facts:
                if fact.id in cited:
                    used.append(asdict(fact))
        except reasoners.ReasonerError as error:
            return {"statements": [], "facts": [], "project_names": names, "error": _one_line(error)}
        except Exception as error:
            log.exception("The reasoner failed")
            return {"statements": [], "facts": [], "project_names": names, "error": _one_line(error)}
        return {"statements": answer, "facts": used, "project_names": names, "error": None}

    add_canvas_routes(app, store, config)
    add_google_routes(app, store, config)
    add_connect_routes(app, store, config)
    if runner is not None and jobs is not None:
        add_routes(app, runner, jobs, store, config, refresher.look)
        add_work_routes(app, runner, jobs, store, config)
    if notifier is not None:
        add_notify_routes(app, notifier, config)
    if harvester is not None:
        add_todo_routes(app, harvester, config)
    if goals is not None:
        add_goal_routes(app, goals)
    if night is not None and jobs is not None:
        add_night_routes(app, night, jobs, config)
    if inbox is not None and awake is not None:
        add_phone_routes(app, inbox, awake, config)

    return app


def _add_todos(view: status.StatusView, store: Store, harvester: Harvester, now: float) -> None:
    """Add the to-dos to the view, and what they and course mail say about its assignments."""
    harvester.follow_canvas(now)
    view.todos = harvester.todos.items()
    off_list = harvester.todos.off_list()
    mails = []
    for fact in store.facts():
        if fact.kind == "google.course_mail":
            mails.append(fact.value)
    for assignment in view.assignments:
        sent = confirmation(assignment["name"], mails) if assignment["elsewhere"] else None
        assignment["submitted_at"] = None if sent is None else sent["at"]
        assignment["off_list"] = assignment.get("url") in off_list


def _due(store: Store, config: Config, harvester: Harvester, now: float) -> list[dict]:
    """Return what is due, as status shows it, without what the person took off the list."""
    view = status.build_status(store, config, now, False)
    _add_todos(view, store, harvester, now)
    assignments = []
    for assignment in view.assignments:
        if not assignment["off_list"]:
            assignments.append(assignment)
    return due_items(view.todos, assignments, now)


def _open_habits(goals: GoalStore, now: float) -> list[str]:
    """Return the titles of the habits that need today and are not logged."""
    today = date.fromtimestamp(now)
    titles = []
    for goal in goals.goals():
        if shown_goal(goals, goal, today)["progress"]["needs_today"]:
            titles.append(goal["title"])
    return titles


def serve() -> None:
    """Run the daemon on the private socket until it is stopped."""
    config = settings.load()
    if config is None:
        raise SystemExit("Retep is not set up. Run `retep init` first.")
    problem = paths.socket_problem()
    if problem is not None:
        raise SystemExit(problem)
    path = paths.socket_path()
    try:
        with _clean_up_on_terminate(), _only_daemon():
            listener = bind_socket(path)
            try:
                store = Store(paths.db_path())
                try:
                    _serve_with_jobs(store, config, listener)
                finally:
                    store.close()
            finally:
                listener.close()
                path.unlink(missing_ok=True)
    except AlreadyRunning:
        raise SystemExit(launcher.ALREADY_RUNNING) from None


def _serve_with_jobs(store: Store, config: Config, listener: socket.socket) -> None:
    """Serve requests while a runner follows jobs. Jobs still running are left to run."""
    jobs = JobStore(paths.db_path())
    try:
        # First, so that jobs which ended while Retep was away count as changes.
        notifier = Notifier(jobs, config)
        runner = Runner(store, jobs, config)
        try:
            runner.start()
            notifier.start()
            _serve_with_phone(store, config, runner, jobs, notifier, listener)
        finally:
            notifier.close()
            runner.close()
    finally:
        jobs.close()


def _serve_with_phone(
    store: Store,
    config: Config,
    runner: Runner,
    jobs: JobStore,
    notifier: Notifier,
    listener: socket.socket,
) -> None:
    """Serve requests while phone jobs are taken and the Mac is kept awake, if turned on."""
    inbox = Inbox(runner, jobs, store, config, FolderChannel)
    awake = KeepAwake(jobs, config, is_on_power, start_caffeinate)
    awake.night = nightshift.is_on
    todos = TodoStore(paths.db_path())
    goals = GoalStore(paths.db_path())
    _settle_lists(config, todos)
    harvester = Harvester(todos, store, config, runner, jobs, REASONER)
    notifier.evening = Evening(
        lambda now: _due(store, config, harvester, now), lambda now: _open_habits(goals, now)
    )
    notifier.later = Later()
    notifier.meetings = Reminder(lambda: _events(store))
    landing = Landing(jobs, store)
    night = NightShift(store, jobs, runner, config, todos, tell=notifier.tell)
    try:
        landing.start()
        inbox.start()
        awake.start()
        harvester.start()
        night.start()
        app = create_app(store, config, runner, jobs, inbox, awake, notifier, harvester, goals, night)
        _make_server(app).run(sockets=[listener])
    finally:
        # The helper goes first: closing the inbox can take seconds.
        try:
            awake.close()
        finally:
            try:
                landing.close()
                # The store it asks is closed next.
                notifier.close()
                harvester.close()
                night.close()
                todos.close()
                goals.close()
            finally:
                inbox.close()


def _settle_lists(config: Config, todos: TodoStore) -> None:
    """Give a home from before its own to-do lists, and save them."""
    if config.lists is not None:
        return
    used = todos.used_lists()
    try:
        liveconfig.change(config, lambda latest: todo.settle_lists(latest, used))
    except (ValueError, TypeError, OSError):
        log.exception("the to-do lists could not be saved")
        # They count for now, and the next change of a setting saves them, or the next start.
        todo.settle_lists(config, used)


class _Listener(socket.socket):
    """Hangs up on programs whose sandbox closes Retep's folder to them.

    A sandbox with network access lets an agent open any socket, whatever its file rules say.
    Through this one it could read the person's mail, approve its own requests, or have a
    setup command run outside its sandbox.
    """

    def accept(self) -> tuple[socket.socket, object]:
        """Return the next connection that may come in."""
        while True:
            connection, address = super().accept()
            if processes.peer_can_read(connection, paths.home().resolve()):
                return connection, address
            connection.close()


def bind_socket(path: Path) -> socket.socket:
    """Return a listening socket only this user can open, replacing a stale one."""
    if path.exists():
        if launcher.listens(path):
            raise AlreadyRunning(str(path))
        path.unlink(missing_ok=True)
    listener = _Listener(socket.AF_UNIX, socket.SOCK_STREAM)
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
    settings = uvicorn.Config(
        app, log_level="warning", timeout_graceful_shutdown=SHUTDOWN_WAIT
    )
    return uvicorn.Server(settings)


def _add_extra(config: Config, folder: Path) -> None:
    """Add a folder to the settings, unless it is there."""

    def add(latest: Config) -> None:
        for existing in latest.extra:
            if existing.resolve() == folder:
                return
        latest.extra = [*latest.extra, folder]

    liveconfig.change(config, add)


def _project_list(store: Store) -> dict:
    result = []
    for project in store.projects():
        if project.hidden:
            continue
        result.append(
            {
                "id": project.id,
                "name": project.name,
                "kind": project.kind,
                "path": str(project.path),
                "missing": project.missing,
                "remote": project.remote_hint,
                "checkouts": len(project.checkouts),
            }
        )
    return {"projects": result}


def _google_account(address: str) -> google.Google:
    kept = keychain.load(google_secret(address))
    if kept is None:
        raise google.GoogleError("There is no sign-in in the Keychain. Run: retep connect google")
    return google.Google(unpack(kept))


def _granola_notes() -> granola.Granola:
    key = keychain.load(GRANOLA_SECRET)
    if key is None:
        raise granola.GranolaError("There is no key in the Keychain. Run: retep connect granola")
    return granola.Granola(key)


def _own_name() -> str:
    """Return the person's name, as this Mac has it."""
    try:
        return pwd.getpwuid(os.getuid()).pw_gecos
    except KeyError:
        return ""


def _events(store: Store) -> list[dict]:
    """Return the events of every calendar, as they were last read."""
    found = []
    for fact in store.facts():
        if fact.kind == "google.event":
            found.append(fact.value)
    return found


def _refusal(detail: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": detail})


def _one_line(error: Exception) -> str:
    text = " ".join(redact(str(error)).split())
    if not text:
        text = type(error).__name__
    return text[:300]
