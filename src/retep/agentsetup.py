"""The part of `retep init` about the agents: how they stand, signing in, and who does what.

What both parts of the setup ask and show with is here too, because firstsetup imports this module.
"""

import contextlib
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import termios
from pathlib import Path

from rich.console import Console
from rich.text import Text

from retep import agentcheck, client, config, launchd, launcher
from retep.agentcheck import Standing
from retep.agents.base import base_environment
from retep.config import Config
from retep.render import clean

TITLES = {"codex": "Codex", "claude": "Claude"}
MARKS = {"ready": "✓", "unknown": "?"}
# A sign-in opens a browser or shows an address, and may have to go through a proxy. Jobs get
# none of these, and keys and other folders for settings are left out here too.
SIGN_IN_VARIABLES = [
    "BROWSER", "COLORTERM", "LC_CTYPE", "SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY", "TERM_PROGRAM",
    "TERM_PROGRAM_VERSION", "TMPDIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
]  # fmt: skip
# Shows the cursor, ends pasting in brackets, and takes back colors.
PLAIN_SCREEN = "\x1b[?25h\x1b[?2004l\x1b[0m"


class Stopped(Exception):
    """The person ended the setup at a question."""


def roles(standings: list[Standing]) -> tuple[str, dict[str, str]]:
    """Return the default agent and the team for a new home, so that only usable agents have work."""
    usable = usable_names(standings)
    if len(usable) == 1:
        return usable[0], dict.fromkeys(config.TEAM, usable[0])
    return Config.default_agent, dict(config.TEAM)


def show_agents() -> list[Standing]:
    """Show how each agent stands, and offer to sign in to one that is signed out."""
    heading("AGENTS")
    standings = []
    for standing in agentcheck.check_all():
        _show_agent(standing)
        if standing.state == "signed_out":
            command = shlex.join(agentcheck.sign_in_command(standing.name))
            if ask_yes(f"    Sign in now? This runs: {clean(command)}  [Y/n] "):
                _sign_in(standing.name)
                standing = agentcheck.check(standing.name)
                _show_agent(standing)
            if standing.state == "signed_out":
                print(f"    Later: {clean(command)}")
        standings.append(standing)
    if usable_names(standings) == ["claude"]:
        print(f"  {agentcheck.CODEX_ONLY}")
    return standings


def _show_agent(standing: Standing) -> None:
    page = agentcheck.INSTALL[standing.name]
    words = {
        "ready": "signed in",
        "unknown": "could not check whether it is signed in",
        "signed_out": "installed, not signed in",
        "too_old": f"{clean(standing.detail)} See {page}",
        "missing": f"not installed. See {page}",
    }
    print(f"  {MARKS.get(standing.state, '!')} {TITLES[standing.name]:<8} {words[standing.state]}")


def _sign_in(name: str) -> None:
    """Run the vendor's own sign-in in this terminal, with the settings that jobs have."""
    environment = base_environment()
    for variable in SIGN_IN_VARIABLES:
        if variable in os.environ:
            environment[variable] = os.environ[variable]
    # Where the check finds a program that is not on the PATH.
    environment["PATH"] = f"{environment.get('PATH', os.defpath)}:{Path.home() / '.local' / 'bin'}"
    with _kept_terminal():
        try:
            # An empty folder, because a project can have settings that run programs.
            with tempfile.TemporaryDirectory(prefix="retep-sign-in-", ignore_cleanup_errors=True) as folder:
                subprocess.run(agentcheck.sign_in_command(name), env=environment, cwd=folder)
        except OSError as error:
            print(f"    It could not be started: {clean(error.strerror)}")


@contextlib.contextmanager
def _kept_terminal():
    """Leave Ctrl-C to the program that runs meanwhile, and then make the terminal as it was."""
    before = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
    # Not SIG_IGN, which the program would inherit.
    handler = signal.signal(signal.SIGINT, lambda number, frame: None)
    try:
        yield
    finally:
        if before is not None:
            # This also drops what was typed too late, or it would answer the next question.
            termios.tcsetattr(sys.stdin, termios.TCSAFLUSH, before)
            print(PLAIN_SCREEN, end="", flush=True)
        signal.signal(signal.SIGINT, handler)


def offer_roles(settings: Config, standings: list[Standing]) -> None:
    """Offer to move work from an agent that is not ready, or to share it with one that is now."""
    usable = usable_names(standings)
    busy = {settings.default_agent, *settings.team.values()}
    team = dict(settings.team)
    default = settings.default_agent
    for standing in standings:
        if standing.name in busy and standing.name not in usable and usable:
            other = usable[0]
            question = f"{TITLES[standing.name]} is not ready. Let {TITLES[other]} do all the work?"
            if not ask_yes(f"    {question} [Y/n] "):
                print(f"    Nothing was changed. Until {TITLES[standing.name]} is ready, that work may fail.")
                return
            for role, name in settings.team.items():
                if name == standing.name:
                    team[role] = other
            if default == standing.name:
                default = other
        elif standing.state == "ready" and standing.name not in busy and len(busy) == 1 and busy <= set(usable):
            print(f"    {TITLES[busy.pop()]} has all the work in your settings.")
            if not ask_yes("    Share the work between both? [Y/n] "):
                return
            default, team = roles(standings)
    if (default, team) != (settings.default_agent, settings.team):
        start_daemon()
        client.Client().post("/roles", {"default_agent": default, "team": team})


def start_daemon() -> None:
    """Start the daemon unless it runs, and raise if it is of another version."""
    was_running = launcher.is_running()
    launcher.ensure_running(quietly=True)
    # The login service is there because the person asked for it, and is not ended this way.
    if not was_running and launcher.is_running() and launchd.installed_label() is None:
        print("  Retep now runs in the background. To end it: retep daemon stop")
    launcher.check_version()


def as_jobs_find_them(standings: list[Standing]) -> list[Standing]:
    """Start the daemon, and return the standings with "unfound" for each agent that it does not find.

    The daemon starts the jobs, and looks where it looked when it began. One that is no login
    service is started again first, which gives it the PATH of this shell.
    """
    start_daemon()
    lost = _lost(standings)
    may_restart = launchd.installed_label() is None and not os.environ.get(launcher.OFF_SWITCH)
    if lost and may_restart:
        reasons = []
        for name, older in lost.items():
            if older is None:
                reasons.append(f"does not find {TITLES[name]} yet")
            else:
                reasons.append(f"finds an older {TITLES[name]}, {clean(older)}")
        print(
            f"  Retep's background process {' and '.join(reasons)}, so it is started again. Running jobs go on.",
            flush=True,
        )
        launcher.restart(quietly=True)
        lost = _lost(standings)
    found = []
    for standing in standings:
        if standing.name in lost:
            advice = agentcheck.unfound_advice(standing.name, lost[standing.name])
            print(f"  ! {TITLES[standing.name]:<8} {advice}")
            standing = Standing(standing.name, "unfound", advice)
        found.append(standing)
    return found


def _lost(standings: list[Standing]) -> dict[str, str | None]:
    """Return the usable ones of agentcheck.unfound."""
    usable = []
    for standing in standings:
        if agentcheck.is_usable(standing):
            usable.append(standing)
    return agentcheck.unfound(usable, client.Client().get("/health"))


def usable_names(standings: list[Standing]) -> list[str]:
    """Return the agents that can be given work, as far as Retep knows."""
    names = []
    for standing in standings:
        if agentcheck.is_usable(standing):
            names.append(standing.name)
    return names


def ask(question: str) -> str:
    """Return the answer without spaces around it. Ctrl-C and Ctrl-D raise Stopped."""
    try:
        return input(question).strip()
    except (EOFError, KeyboardInterrupt):
        raise Stopped from None


def ask_yes(question: str) -> bool:
    """Ask until the answer is yes or no. Enter is yes, as the question must say."""
    while True:
        answer = ask(question).lower()
        if answer in ("", "y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def heading(text: str) -> None:
    """Begin a part of the screen."""
    print(flush=True)
    Console().print(Text(text, style="bold"))
