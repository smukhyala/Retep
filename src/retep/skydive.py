"""Opens Skydive, which works on the Mac's own desktop from inside the ChatGPT app.

The app's link for it takes no task and gives nothing back. So a task goes to the clipboard
for the person to paste, and Retep does not know what becomes of it.
"""

import subprocess
import sys

LINK = "codex://skydive"
APP = "com.openai.codex"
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
        # Naming the app keeps another program from answering to the link.
        opened = subprocess.run(
            ["/usr/bin/open", "-b", APP, LINK], capture_output=True, timeout=SECONDS, check=False
        )
        if opened.returncode != 0:
            print("The ChatGPT app, which has Skydive, could not be opened.", file=sys.stderr)
            return 1
        if task:
            subprocess.run(["/usr/bin/pbcopy"], input=task.encode(), timeout=SECONDS, check=True)
    except (OSError, subprocess.SubprocessError):
        print("Skydive could not be opened, or the task could not be copied.", file=sys.stderr)
        return 1
    if as_json:
        commands._print_json({"opened": True, "copied": bool(task)})
    elif task:
        print("Asked the ChatGPT app to open Skydive. Your task is on the clipboard: paste it there.")
    else:
        print("Asked the ChatGPT app to open Skydive.")
    return 0
