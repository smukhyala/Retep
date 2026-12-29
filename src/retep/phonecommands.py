"""The commands about phone access, and eli5.

Each takes (args, as_json), prints, and returns an exit code.

commands imports this module to build its table, so this module imports commands only
inside functions.
"""

import os
import sys
from pathlib import Path

from retep import client, render

# The daemon allows 60 seconds for a folder, and may first finish an earlier request.
SWITCH_TIMEOUT = 200
INBOX_USAGE = "inbox [on [folder] | off] [--json]"
AWAKE_USAGE = "awake [on | off] [--json]"
ELI5_USAGE = "eli5 [on | off] [--json]"


def run_inbox(args: list[str], as_json: bool) -> int:
    """inbox [on [folder] | off]: show or change whether phone jobs are taken."""
    if not args:
        answer = client.Client().get("/inbox")
    elif args[0] == "on" and len(args) <= 2:
        folder = _default_folder()
        if len(args) == 2:
            if not args[1].strip():
                raise _usage(INBOX_USAGE)
            folder = _full_path(args[1])
        return _turn_inbox_on(folder, as_json)
    elif args == ["off"]:
        answer = client.Client().post("/inbox", {"folder": None}, timeout=SWITCH_TIMEOUT)
    else:
        raise _usage(INBOX_USAGE)
    if as_json:
        _commands()._print_json(answer)
        return 0
    _print_inbox(answer)
    if args:
        print("Files in its folder were left as they are.")
        print(
            "Jobs already taken go on, but their results no longer change there."
            " See them with: retep jobs"
        )
    return 0


def _turn_inbox_on(folder: Path, as_json: bool) -> int:
    """Say what turning the inbox on means, ask, and do it."""
    daemon_client = client.Client()
    current = daemon_client.get("/inbox")
    # With --json, stdout carries only the JSON answer.
    out = sys.stderr if as_json else sys.stdout
    print(f"Folder: {render.clean(folder)}", file=out)
    if current["on"]:
        print(f"In use now: {render.clean(current['folder'])}", file=out)
    print(
        "Anyone with access to the iCloud account this folder is in can submit jobs to the"
        " projects you have allowed, to read or edit them.",
        file=out,
    )
    print("Results, and the names of those projects, are written to the folder.", file=out)
    print(
        "Only one Mac may use this folder. A second one would run the same jobs again.", file=out
    )
    agreed = _commands()._ask_yes("Take jobs from this folder?", out)
    if agreed is None:
        print("This needs a terminal to answer in. Nothing was changed.", file=sys.stderr)
        return 1
    if not agreed:
        print("Nothing was changed.", file=out)
        if as_json:
            _commands()._print_json({"changed": False})
        return 0
    print("Trying the folder. If macOS asks whether to allow access, allow it.", file=out)
    answer = daemon_client.post("/inbox", {"folder": str(folder)}, timeout=SWITCH_TIMEOUT)
    if as_json:
        _commands()._print_json(answer)
    else:
        _print_inbox(answer)
    return 0


def run_awake(args: list[str], as_json: bool) -> int:
    """awake [on | off]: show or change whether the Mac is kept awake."""
    if not args:
        answer = client.Client().get("/awake")
    elif args in (["on"], ["off"]):
        answer = client.Client().post("/awake", {"on": args == ["on"]})
    else:
        raise _usage(AWAKE_USAGE)
    if as_json:
        _commands()._print_json(answer)
        return 0
    if not answer["on"]:
        print("Staying awake is off. Turn it on with: retep awake on")
        return 0
    print("Staying awake is on: the Mac does not sleep by itself on power, or while a job runs.")
    print("Closing the lid still puts it to sleep.")
    if answer["error"] is not None:
        print(f"Problem: {render.clean(answer['error'])}")
    elif not args:
        # Right after a change, the daemon may not have acted yet.
        print(f"Now: {_holding(answer)}.")
    return 0


def run_eli5(args: list[str], as_json: bool) -> int:
    """eli5 [on | off]: show or change whether results are explained simply first."""
    if not args:
        answer = client.Client().get("/eli5")
    elif args in (["on"], ["off"]):
        answer = client.Client().post("/eli5", {"on": args == ["on"]})
    else:
        raise _usage(ELI5_USAGE)
    if as_json:
        _commands()._print_json(answer)
    elif answer["on"]:
        print("Results are explained simply. The technical version first: retep eli5 off")
    else:
        print("Results start with the technical version. Simple first: retep eli5 on")
    return 0


def checks() -> list[tuple[str, bool, str]]:
    """Return doctor's name, whether it works, and detail for each feature that is on."""
    found = []
    for name in ("inbox", "awake"):
        try:
            answer = client.Client().get("/" + name)
        except client.DaemonUnavailable:
            found.append((name, False, "the daemon did not answer"))
            continue
        except client.RequestFailed as error:
            found.append((name, False, str(error)))
            continue
        if not answer["on"]:
            continue
        detail = answer["folder"] if name == "inbox" else _holding(answer)
        if answer["error"] is not None:
            detail = f"{detail}: {answer['error']}"
        found.append((name, answer["error"] is None, detail))
    return found


def _print_inbox(answer: dict) -> None:
    if not answer["on"]:
        print("The inbox is off. Turn it on with: retep inbox on")
        return
    print(f"The inbox is on: {render.clean(answer['folder'])}")
    if answer["error"] is not None:
        print(f"Problem: {render.clean(answer['error'])}")


def _holding(answer: dict) -> str:
    if answer["holding"]:
        return "holding off sleep"
    return "not holding off sleep"


def _default_folder() -> Path:
    return Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "Retep"


def _full_path(text: str) -> Path:
    """The daemon has its own working folder. Links stay, because the daemon refuses them."""
    # Unlike Path.expanduser, this takes "~" before a name that is no user's.
    return Path(os.path.abspath(os.path.expanduser(text)))


def _commands():
    from retep import commands

    return commands


def _usage(text: str) -> Exception:
    return _commands().UsageError(text)
