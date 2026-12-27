"""Opens Skydive, OpenAI's app that works on the Mac's own desktop.

It takes no task from other programs and gives nothing back. So a task goes to the clipboard
for the person to paste, and Retep does not know what becomes of it.
"""

import subprocess
import sys

from retep.collectors.sessions import homes

APP = "com.openai.sky.dive"
SECONDS = 15
USAGE = "skydive [<task> [--later] | next] [--json]"


def run_skydive(args: list[str], as_json: bool) -> int:
    """skydive [<task>]: open Skydive, with the task on the clipboard."""
    from retep import commands

    if "--later" in (args[:1] + args[-1:]):
        args = list(args)
        args.remove("--later")
        return _keep(" ".join(args).strip(), as_json)
    if args == ["next"]:
        return _next(as_json)
    if args[:1] == ["--"]:
        args = args[1:]
    elif args and args[0].startswith("-"):
        raise commands.UsageError(USAGE)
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


def _keep(task: str, as_json: bool) -> int:
    """Put a task on the to-do list, for when the person is back at the Mac."""
    from retep import client, commands, launcher

    if not task:
        raise commands.UsageError(USAGE)
    launcher.ensure_running()
    item = client.Client().post("/todos/later", {"text": task})["item"]
    if as_json:
        commands._print_json({"item": item})
    else:
        print("Kept for when you are at your Mac. Then: retep skydive next")
    return 0


def _next(as_json: bool) -> int:
    """Open Skydive with the oldest task that was kept."""
    from retep import client, commands, launcher, todo

    launcher.ensure_running()
    for item in client.Client().get("/todos")["items"]:
        if item["category"] == todo.CATEGORIES[-1]:
            code = run_skydive(["--", item["title"]], as_json)
            if code == 0 and not as_json:
                print(f"When it is done: retep todo complete {item['id']}")
            return code
    if as_json:
        commands._print_json({"opened": False, "copied": False})
    else:
        print("No task is waiting for Skydive.")
    return 0


def _command() -> list[str]:
    # The ChatGPT app holds another copy, and the name alone could open that one.
    installed = homes()[0] / "skydive" / "Skydive.app"
    if installed.is_dir():
        return ["/usr/bin/open", str(installed)]
    return ["/usr/bin/open", "-b", APP]
