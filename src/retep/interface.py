"""The interface that `retep` opens in a terminal.

It works in the normal screen, line by line: what commands print stays in the terminal's
history, can be copied, and reads the same in an SSH app on a phone.
"""

import logging
import re
import sqlite3
import sys
import threading
import time

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from rich.console import Console, Group, RenderableType
from rich.text import Text

from retep import banner, client, commands, config, docommand, firstsetup, home, last, launcher, morning, paths, repl, tokens
from retep.completion import RetepCompleter
from retep.livestate import LiveState
from retep.redact import redact

STYLE = Style.from_dict(
    {
        "prompt": f"{home.ACCENT} bold",
        "bottom-toolbar": "noreverse #888888",
        "bottom-toolbar.on": f"{home.ACCENT}",
        "bottom-toolbar.off": home.TROUBLE,
        "bottom-toolbar.needs": f"{home.NEEDS} bold",
    }
)
log = logging.getLogger(__name__)
PROMPT_LINES = 3  # an empty one, the prompt and the bar


class Notices:
    """Prints lines above the prompt, or keeps them until there is one again.

    A command's own output is therefore never interrupted.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._at_prompt = False
        self._waiting: list[str] = []

    def add(self, line: str) -> None:
        """Show a line now, or before the next prompt. Any thread may call this."""
        with self._lock:
            if self._at_prompt:
                self._print(line)
            else:
                self._waiting.append(line)

    def open(self) -> None:
        """Show what has waited. Later lines are shown at once, until close."""
        with self._lock:
            for line in self._waiting:
                self._print(line)
            self._waiting = []
            self._at_prompt = True

    def close(self) -> None:
        """Keep lines from now on."""
        with self._lock:
            self._at_prompt = False

    def _print(self, line: str) -> None:
        Console().print(Text("● " + line, style=home.ACCENT), soft_wrap=True)


class Interface:
    """One open interface."""

    def __init__(self):
        self.notices = Notices()
        self.state = LiveState(self.notices.add, self._redraw)
        self.session = PromptSession(
            history=_History(str(_history_file())),
            auto_suggest=AutoSuggestFromHistory(),
            completer=RetepCompleter(self.state),
            # Not before the first letter: the room for the list would push the overview away.
            complete_while_typing=Condition(lambda: bool(self.session.default_buffer.text)),
            bottom_toolbar=self._toolbar,
            style=STYLE,
        )

    def run(self) -> int:
        """Show the overview, then read commands until the person leaves."""
        launcher.own_version()  # Before an update can change the files.
        self.show_home(is_opening=True)
        self.state.start()
        try:
            return repl.run_prompt(self._read, {"home": self._clear_and_show_home})
        finally:
            self.state.close()

    def show_home(self, is_opening: bool = False) -> None:
        """Show the overview from what is stored. Nothing here waits for the daemon.

        On opening, it begins with what the person did last.
        """
        try:
            now = time.time()
            stored = self._read_stored(now)
        except launcher.NotSetUp:
            self._show_picture(Console(), 2)
            print("Welcome to Retep.")
            if is_opening and firstsetup.offer():
                self.show_home(is_opening=True)
            else:
                print("To set it up: /init")
            return
        except (
            launcher.LaunchFailed, client.DaemonUnavailable, client.RequestFailed, config.ConfigError,
            RuntimeError, sqlite3.Error, OSError,
        ) as error:
            self._show_picture(Console(), 2)
            print(commands.one_line(str(error)), file=sys.stderr)
            print("To see what is wrong: /doctor", file=sys.stderr)
            return
        if is_opening:
            stored["last"] = last.lines(stored["jobs"], now)
        # So that /do goes by the list on the screen.
        docommand.keep(stored["first"], now)
        names = []
        for project in stored["view"]["active"]:
            names.append(project["name"])
        self.state.begin(stored["jobs"], names + stored["view"]["quiet"], launcher.is_running())
        console = Console()
        if is_opening and self._show_morning(console, now):
            threading.Thread(target=self._wake, daemon=True).start()
            return
        room = console.height - PROMPT_LINES - _lines(console, _picture(console, 0))
        limit = home.MAX_LISTED
        while limit > home.MIN_LISTED and _lines(console, home.render_home(stored, now, limit)) > room:
            limit -= 1
        overview = home.render_home(stored, now, limit)
        self._show_picture(console, _lines(console, overview))
        console.print(overview)
        threading.Thread(target=self._wake, daemon=True).start()

    def _show_morning(self, console: Console, now: float) -> bool:
        """Show the morning instead of the overview, once a day. Say whether it was shown."""
        try:
            if not morning.is_due(now):
                return False
            # First, so that trouble with it does not come back at every opening of the day.
            morning.note_shown(now)
            shown = morning.render_morning(morning.read_stored(now), now, console.width)
        except Exception as error:
            # The overview has all that presses. Only the kind is logged: the text may hold private words.
            log.warning("the morning could not be shown: %s", type(error).__name__)
            return False
        console.print(shown)
        return True

    def _read_stored(self, now: float) -> dict:
        try:
            return home.read(now)
        except (RuntimeError, sqlite3.Error):
            # Only the daemon makes the database, and brings an old one up to date.
            launcher.ensure_running()
            client.Client().get("/health")
            return home.read(now)

    def _show_picture(self, console: Console, lines_below: int) -> None:
        picture = _picture(console, lines_below)
        if picture is not None:
            console.print(picture)

    def _wake(self) -> None:
        """Start the daemon if it does not run, and say above the prompt what is wrong with it."""
        try:
            was_running = launcher.is_running()
            launcher.ensure_running(quietly=True)
            code = client.Client().get("/health").get("code")
        except (
            launcher.NotSetUp, launcher.LaunchFailed, client.DaemonUnavailable, client.RequestFailed,
            config.ConfigError, OSError,
        ) as error:
            self.notices.add(commands.one_line(str(error)) + " To see what is wrong: /doctor")
            return
        if code != launcher.own_version():
            self.notices.add("The background service runs another version of Retep. /daemon restart")
        elif not was_running:
            self.notices.add("Retep has started in the background and is looking again. /home shows what is new")

    def _clear_and_show_home(self) -> None:
        Console().clear()
        self.show_home()

    def _read(self, message: str) -> str:
        print()
        # Within patch_stdout, a line printed by another thread appears above the prompt.
        with patch_stdout(raw=True):
            self.notices.open()
            try:
                return self.session.prompt([("class:prompt", message)])
            finally:
                self.notices.close()

    def _redraw(self) -> None:
        # Safe from any thread, and without effect while no prompt is shown.
        self.session.app.invalidate()

    def _toolbar(self) -> list[tuple[str, str]]:
        if not self.state.running():
            return [("class:bottom-toolbar.off", " ○ "), ("", "not running")]
        counts = {}
        used = 0
        for job in self.state.jobs():
            counts[job["state"]] = counts.get(job["state"], 0) + 1
            if job["state"] == "running":
                # Not there in what was stored, before the daemon has answered.
                used += job.get("new_tokens") or 0
        parts = [("class:bottom-toolbar.on", " ● ")]
        running = counts.get("running", 0)
        text = "no jobs running"
        if running:
            text = f"{running} job{'s' if running > 1 else ''} running"
            if used:
                text += f" · {tokens.short(used)} tokens"
        if counts.get("queued"):
            text += f" · {counts['queued']} queued"
        parts.append(("", text))
        needs = counts.get("needs_approval", 0) + counts.get("interrupted", 0)
        if needs:
            verb = "need" if needs > 1 else "needs"
            parts.append(("", " · "))
            parts.append(("class:bottom-toolbar.needs", f"{needs} {verb} you"))
        return parts


def _picture(console: Console, lines_below: int) -> Group | None:
    """Return the picture between two empty lines, as large as what comes below it allows."""
    if console.color_system is None:
        return None
    # It is made of colors, and would wrap in a narrow window.
    height = console.height - PROMPT_LINES - 2 - lines_below + banner.LINES_BELOW if lines_below else 0
    picture = banner.render(console.width, height)
    return None if picture is None else Group(Text(""), picture, Text(""))


def _lines(console: Console, shown: RenderableType | None) -> int:
    """Return how many lines something takes in this window."""
    return 0 if shown is None else len(console.render_lines(shown, pad=False))


class _History(FileHistory):
    """Keeps typed lines, except one that may hold a token or password."""

    def store_string(self, string: str) -> None:
        if redact(string) != string:
            return
        if re.match(r"\s*(retep\s+)?/?connect\s+\S+\s+\S", string) is None:
            super().store_string(string)


def _history_file():
    """Return the file of typed lines, readable only by this user."""
    file = paths.home() / "history"
    file.touch(mode=0o600)
    file.chmod(0o600)
    return file
