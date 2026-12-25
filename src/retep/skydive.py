"""Opens Skydive, OpenAI's app that works on the Mac's own desktop.

It takes no task from other programs and gives nothing back. So a task goes to the clipboard
for the person to paste, and Retep does not know what becomes of it.
"""

import subprocess
import sys

from retep.collectors.sessions import homes

APP = "com.openai.sky.dive"
SECONDS = 15


def run_skydive(args: list[str], as_json: bool) -> int:
    """skydive [<task>]: open Skydive, with the task on the clipboard."""
    from retep import commands

    if args[:1] == ["--"]:
        args = args[1:]
    elif args and args[0].startswith("-"):
        raise commands.UsageError("skydive [<task>] [--json]")
    task = " ".join(args).strip()
    try:
        opened = subprocess.run(_command(), capture_output=True, timeout=SECONDS, check=False)
        if opened.returncode != 0:
            print("Skydive could not be opened. Open it once from the ChatGPT app, which installs it.", file=sys.stderr)
            return 1
        if task:
            subprocess.run(["/usr/bin/pbcopy"], input=task.encode(), timeout=SECONDS, check=True)
    except (OSError, subprocess.SubprocessError):
        print("Skydive could not be opened, or the task could not be copied.", file=sys.stderr)
        return 1
    if as_json:
        commands._print_json({"opened": True, "copied": bool(task)})
    elif task:
        print("Opened Skydive. Your task is on the clipboard: paste it there.")
    else:
        print("Opened Skydive.")
    return 0


def _command() -> list[str]:
    # The ChatGPT app holds another copy, and the name alone could open that one.
    installed = homes()[0] / "skydive" / "Skydive.app"
    if installed.is_dir():
        return ["/usr/bin/open", str(installed)]
    return ["/usr/bin/open", "-b", APP]
