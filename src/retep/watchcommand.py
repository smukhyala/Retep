"""The command `watch`: one job on the screen while it runs, and its recap once it has ended.

It only asks the daemon, and never starts, stops or changes anything. While a job runs in a
terminal, prompt_toolkit redraws the view in place. In the end it is erased, and the last view
is printed once, so that it stays in the terminal's history like any other output.

What the daemon sends back is untrusted. watchview cleans it, and prompt_toolkit gets it only
as Rich has written it.
"""

import asyncio
import io
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict

from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output import ColorDepth
from rich.console import Console
from rich.text import Text

from retep import client, commands, diagram, jobcommands, jobrender, last, render, usage, watchview

POLL_SECONDS = 1.0
PLAN_SECONDS = 3.0  # how long the last view stays for the plans, once the job has ended
# The states of a snapshot in which its job goes on by itself.
ACTIVE = ("waiting", "working")
KEYS = "←→ choose   Enter details   q leave"
SILENT = "Retep does not answer. Shown as it was."
COLORS = {
    "truecolor": ColorDepth.DEPTH_24_BIT,
    "256": ColorDepth.DEPTH_8_BIT,
    "standard": ColorDepth.DEPTH_4_BIT,
}


def run_watch(args: list[str], as_json: bool) -> int:
    """watch [<id>]: show a job until it ends or the person leaves, or once if it has ended."""
    if len(args) > 1 or (args and args[0].startswith("-")):
        raise commands.UsageError("watch [<id>] [--json]")
    daemon_client = client.Client()
    if args:
        job_id = args[0]
    else:
        job = newest(daemon_client.get("/jobs")["jobs"])
        if job is None:
            out = sys.stderr if as_json else sys.stdout
            Console(file=out).print(jobrender.render_jobs([], time.time()))
            if as_json:
                commands._print_json({"id": None})
            return 0
        job_id = job["id"]
    snapshot = daemon_client.get(_path(job_id))
    if as_json:
        commands._print_json(snapshot)
        return 0
    last.note_job(snapshot["id"])
    if snapshot["state"] not in ACTIVE or not _has_screen():
        _print(snapshot, [], None, False)
        return 0
    view = LiveView(daemon_client, snapshot)
    view.run()
    # Once, so that all that follows is about the same moment.
    snapshot = view.snapshot
    error = view.error
    _print(snapshot, view.plans(), view.chosen, view.opened)
    if error is not None:
        raise error
    if snapshot["state"] in ACTIVE:
        print(f"\nThe job goes on. Back to it: retep watch {render.clean(snapshot['id'])}")
    return 0


def newest(jobs: list[dict]) -> dict | None:
    """Return the newest running job, or else the newest one. jobs is newest first."""
    for job in jobs:
        if job["state"] == "running":
            return job
    return jobs[0] if jobs else None


def _path(job_id: str) -> str:
    return jobcommands._job_path(job_id) + "/watch"


def _has_screen() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _print(snapshot: dict, plans: list[dict], chosen: str | None, opened: bool) -> None:
    """Print the whole view, however high it is.

    Nobody can press Enter in it. So once the job has ended, its only agent has its details
    open, and a team, whose details would be too much, names the command that shows them.
    """
    has_ended = snapshot["state"] not in ACTIVE
    agents = snapshot["agents"]
    if has_ended and len(agents) == 1:
        chosen = agents[0]["id"]
        opened = True
    console = Console()
    view = watchview.render(snapshot, plans, console.width, chosen, opened)
    # Without cropping, the terminal wraps a long command, and it can be copied whole.
    console.print(view, crop=False)
    if has_ended and len(agents) > 1:
        print(f"\nThe whole report: retep jobs {render.clean(snapshot['id'])}")


class LiveView:
    """A job that is redrawn in place until it ends or the person leaves.

    Threads ask the daemon and the vendors' programs, so that the keys never wait for them.
    """

    def __init__(self, daemon_client: client.Client, snapshot: dict):
        self.snapshot = snapshot
        self.chosen: str | None = None
        self.opened = False
        self.error: Exception | None = None  # what ended the view, if it was no person and no job
        self.readings: dict[str, threading.Thread] = {}  # the last one of each agent's plan
        self._client = daemon_client
        self._path = _path(snapshot["id"])
        self._plans: dict[str, dict] = {}
        self._is_silent = False
        self._left = threading.Event()
        # Held to take in an answer and to leave, so that nothing changes after that.
        self._taking = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._screen: Application | None = None

    def run(self) -> None:
        """Show the job, and return once it has ended or the person has left."""
        self._screen = Application(
            layout=Layout(Window(FormattedTextControl(self._formatted, show_cursor=False))),
            key_bindings=self._keys(),
            color_depth=COLORS.get(Console().color_system),
            full_screen=False,
            erase_when_done=True,
        )
        try:
            self._screen.run(pre_run=self._begin)
        except EOFError:
            pass  # The terminal is gone, which is one more way to leave.
        finally:
            self.leave()

    def leave(self) -> None:
        """Take in nothing more. An answer that is still under way changes nothing."""
        with self._taking:
            self._left.set()

    def look(self) -> bool:
        """Ask the daemon once, and say whether there is anything new to show."""
        latest = self.snapshot
        is_silent = False
        try:
            latest = self._client.get(self._path)
        except client.DaemonUnavailable:
            is_silent = True  # As while it is restarted. The job goes on without it.
        with self._taking:
            if self._left.is_set():
                return False
            is_new = (latest, is_silent) != (self.snapshot, self._is_silent)
            self.chosen = _same_place(self.chosen, self.snapshot["agents"], latest["agents"])
            self.snapshot = latest
            self._is_silent = is_silent
        return is_new

    def read_plans(self) -> None:
        """Begin to ask each program what is left of its plan. No model runs for that."""
        for reader in usage.READERS:
            self._begin_reading(reader)

    def _begin_reading(self, reader: usage.PlanReader) -> bool:
        """Ask one program, unless it is still being asked, and say whether that was begun."""
        earlier = self.readings.get(reader.agent)
        if earlier is not None and earlier.is_alive():
            return False
        # Not by usage.read_plans, whose threads Python waits for before it ends.
        reading = threading.Thread(target=self._read_plan, args=(reader,), daemon=True)
        self.readings[reader.agent] = reading
        reading.start()
        return True

    def plans(self) -> list[dict]:
        """Return the plans that are known by now."""
        known = []
        for reader in usage.READERS:
            if reader.agent in self._plans:
                known.append(self._plans[reader.agent])
        return known

    def move(self, step: int, columns: int) -> None:
        """Choose the next agent of the picture, or with -1 the one before."""
        order = diagram.order(self.snapshot, columns)
        if not order:
            return
        if self.chosen in order:
            place = order.index(self.chosen) + step
        else:
            place = 0 if step > 0 else len(order) - 1
        self.chosen = order[min(max(place, 0), len(order) - 1)]

    def toggle(self, columns: int) -> None:
        """Open or close the details of the chosen agent, or else choose one and open them."""
        order = diagram.order(self.snapshot, columns)
        if self.chosen in order:
            self.opened = not self.opened
        elif order:
            shown = watchview.shown(self.snapshot["agents"], None)
            self.chosen = order[-1] if shown is None else shown["id"]
            self.opened = True

    def text(self, columns: int, rows: int) -> str:
        """Return the view for a window of this size, with Rich's codes for its colors."""
        foot = [SILENT] if self._is_silent else []
        foot.append(KEYS)
        output = io.StringIO()
        console = Console(file=output, force_terminal=True, width=columns)
        room = max(rows - len(foot) - 1, 1)
        console.print(
            watchview.render(self.snapshot, self.plans(), columns, self.chosen, self.opened, room)
        )
        console.print()
        for line in foot:
            console.print(Text(diagram.cut(line, columns), style="dim"))
        return output.getvalue().removesuffix("\n")

    def _formatted(self) -> ANSI:
        size = self._screen.output.get_size()
        return ANSI(self.text(size.columns, size.rows))

    def _keys(self) -> KeyBindings:
        keys = KeyBindings()

        @keys.add("right")
        @keys.add("down")
        def after(event) -> None:
            self.move(1, event.app.output.get_size().columns)

        @keys.add("left")
        @keys.add("up")
        def before(event) -> None:
            self.move(-1, event.app.output.get_size().columns)

        @keys.add("enter")
        def details(event) -> None:
            self.toggle(event.app.output.get_size().columns)

        @keys.add("q")
        @keys.add("c-c")
        @keys.add("escape", eager=True)
        @keys.add("<sigint>")
        def leave(event) -> None:
            self.leave()
            _leave(event.app)

        return keys

    def _begin(self) -> None:
        """Start to follow the job, once the screen can take what is found."""
        self._loop = self._screen.loop
        threading.Thread(target=self._follow, daemon=True).start()

    def _follow(self) -> None:
        """Ask again and again, until the job has ended or the person has left."""
        self.read_plans()
        try:
            while self.snapshot["state"] in ACTIVE and not self._left.wait(POLL_SECONDS):
                if self.look():
                    self._on_screen(Application.invalidate)
        except Exception as error:
            with self._taking:
                if not self._left.is_set():
                    self.error = error  # For the command to tell, as others do.
        else:
            self._wait_for_plans()
        self._on_screen(_leave)

    def _wait_for_plans(self) -> None:
        """Ask for the plans as the job left them. The end of the job is on the screen by now.

        A program that still answers an earlier question is asked again once it has, if there
        is time left. Of one that takes too long, what it said before stays.
        """
        end = time.monotonic() + PLAN_SECONDS
        due = list(usage.READERS)
        while time.monotonic() < end and not self._left.is_set():
            still_due = []
            for reader in due:
                if not self._begin_reading(reader):
                    still_due.append(reader)
            due = still_due
            is_reading = False
            for reading in self.readings.values():
                if reading.is_alive():
                    is_reading = True
            if not is_reading and not due:
                return
            self._left.wait(0.05)

    def _read_plan(self, reader: usage.PlanReader) -> None:
        try:
            self._plans[reader.agent] = asdict(reader.read())
        except Exception:
            return  # Then its number is left out. `usage` says why.
        self._on_screen(Application.invalidate)

    def _on_screen(self, action: Callable[[Application], None]) -> None:
        """Have the thread that draws do something with the screen, unless it is closed."""
        if self._loop is None:
            return
        try:
            self._loop.call_soon_threadsafe(action, self._screen)
        except RuntimeError:
            pass  # It has just been closed.


def _same_place(chosen: str | None, before: list[dict], agents: list[dict]) -> str | None:
    """Return the ID that a chosen agent has now. In a team, it gets another with its job."""
    for old in before:
        if old["id"] == chosen and old["role"] is not None:
            for agent in agents:
                if (agent["role"], agent["piece"]) == (old["role"], old["piece"]):
                    return agent["id"]
    return chosen


def _leave(screen: Application) -> None:
    # Just after it has closed, it is neither running nor done.
    if screen.is_running and not screen.is_done:
        screen.exit()
