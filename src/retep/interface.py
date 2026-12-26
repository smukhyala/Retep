"""The interface that `retep` opens in a terminal.

It works in the normal screen, line by line: what commands print stays in the terminal's
history, can be copied, and reads the same in an SSH app on a phone.
"""

import re
import sys
import threading
import time

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.text import Text

from retep import banner, client, commands, config, home, launcher, paths, repl
from retep.completion import RetepCompleter
from retep.livestate import LiveState
from retep.redact import redact

STYLE = Style.from_dict(
    {
        "prompt": f"{home.ACCENT} bold",
        "bottom-toolbar": "noreverse #888888",
        "bottom-toolbar.on": f"{home.ACCENT}",
        "bottom-toolbar.off": "#c0605a",
        "bottom-toolbar.needs": "#d0963c bold",
    }
)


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
            complete_while_typing=True,
            bottom_toolbar=self._toolbar,
            style=STYLE,
        )

    def run(self) -> int:
        """Show the overview, then read commands until the person leaves."""
        self.show_home()
        # Once before the prompt, so that it opens with the right bar and completions.
        self.state.look(with_projects=True)
        self.state.start()
        try:
            return repl.run_prompt(self._read, {"home": self._clear_and_show_home})
        finally:
            self.state.close()

    def show_home(self) -> None:
        """Show the overview. The daemon is started if it does not run."""
        console = Console()
        # It is made of colors, and would wrap in a narrow window.
        picture = banner.render(console.width, console.height) if console.color_system is not None else None
        if picture is not None:
            console.print()
            console.print(picture)
        try:
            launcher.ensure_running()
            daemon_client = client.Client()
            view = daemon_client.get("/status")
            jobs = daemon_client.get("/jobs")["jobs"]
            code = daemon_client.get("/health").get("code")
            todos = _todos(daemon_client)
        except launcher.NotSetUp:
            print("Welcome to Retep. First choose where it may look for projects: /init")
            return
        except (
            launcher.LaunchFailed,
            client.DaemonUnavailable,
            client.RequestFailed,
            config.ConfigError,
        ) as error:
            print(commands.one_line(str(error)), file=sys.stderr)
            print("To see what is wrong: /doctor", file=sys.stderr)
            return
        console.print(home.render_home(view, jobs, time.time(), todos))
        if code != launcher.code_version():
            console.print(
                Text("\nThe background service runs another version of Retep. /daemon restart"),
                style="yellow",
            )
        console.print(Text("\n/today says what to do first · /guide explains the rest · /help lists commands", style="dim"))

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
        for job in self.state.jobs():
            counts[job["state"]] = counts.get(job["state"], 0) + 1
        parts = [("class:bottom-toolbar.on", " ● ")]
        running = counts.get("running", 0)
        text = "no jobs running"
        if running:
            text = f"{running} job{'s' if running > 1 else ''} running"
        if counts.get("queued"):
            text += f" · {counts['queued']} queued"
        parts.append(("", text))
        needs = counts.get("needs_approval", 0) + counts.get("interrupted", 0)
        if needs:
            verb = "need" if needs > 1 else "needs"
            parts.append(("", " · "))
            parts.append(("class:bottom-toolbar.needs", f"{needs} {verb} you"))
        return parts


class _History(FileHistory):
    """Keeps typed lines, except one that may hold a token or password."""

    def store_string(self, string: str) -> None:
        if redact(string) != string:
            return
        if re.match(r"\s*(retep\s+)?/?connect\s+\S+\s+\S", string) is None:
            super().store_string(string)


def _todos(daemon_client) -> list[dict]:
    try:
        return daemon_client.get("/todos")["items"]
    except client.RequestFailed:
        return []  # A daemon with older code has none. The rest still shows.


def _history_file():
    """Return the file of typed lines, readable only by this user."""
    file = paths.home() / "history"
    file.touch(mode=0o600)
    file.chmod(0o600)
    return file
