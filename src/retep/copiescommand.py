"""jobs copies: show what finished jobs left on the disk, and set aside what is merged, after a yes."""

import sys

from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands
from retep.render import add_section, clean, first_line, grid

USAGE = "jobs copies [--json]"
# Large copies take a while to measure, and to remove.
TIMEOUT = 600


def run_copies(args: list[str], as_json: bool) -> int:
    """List the copies with their sizes, then set aside those that can go. --json only lists."""
    if args:
        raise jobcommands._usage(USAGE)
    daemon = client.Client()
    answer = daemon.get("/copies", timeout=TIMEOUT)
    copies = answer["copies"]
    if as_json:
        jobcommands._print_json(answer)
        return 0
    if not copies:
        print("No finished job has a copy of its project left.")
        _tell_aside(answer["aside"])
        return 0
    ready = []
    for copy in copies:
        if copy["kept"] is None:
            ready.append(copy)
    Console().print(render_copies(copies))
    print()
    if not ready:
        print("None can go yet. To drop work you do not want: retep review <id>")
        _tell_aside(answer["aside"])
        return 0
    print("What git ignores in these is also in your own folder, or was compiled by Python from what is merged.")
    print("The jobs stay in the list, with their branches, but cannot be resumed.")
    print("Their folders are only moved, so this frees no space by itself.")
    question = f"Set aside {_count(ready)}, about {size_text(_total(ready))}?"
    if not jobcommands._commands()._ask_yes(question, sys.stdout):
        print("Nothing was changed.")
        return 0
    cleared = []
    for copy in ready:
        try:
            # The daemon checks again: something may have changed since.
            job = daemon.post(jobcommands._job_path(copy["id"]) + "/clear", timeout=TIMEOUT)["job"]
        except client.RequestFailed as error:
            print(clean(f"{copy['id']} stays: {error}"), file=sys.stderr)
        else:
            cleared.append(copy)
            print(clean(f"{copy['id']}: {job['note']}"))
    print(f"Set aside {_count(cleared)}, about {size_text(_total(cleared))}.")
    _tell_aside(daemon.get("/copies", timeout=TIMEOUT)["aside"])
    return 0 if len(cleared) == len(ready) else 1


def _tell_aside(aside: dict) -> None:
    """Say what was set aside. None of it is called safe to delete: that was only looked at once, or never."""
    if aside["count"]:
        folders = "1 folder is" if aside["count"] == 1 else f"{aside['count']} folders are"
        print(f"{folders} set aside, {size_text(aside['size'])}, in {clean(aside['folder'])}")
        print("They can hold work that is nowhere else, such as from discarded or unfinished jobs, or changes made since.")
        print("Retep never deletes them. To free the space, look into each folder, and delete only those you do not need.")


def render_copies(copies: list[dict]) -> Group:
    """Lay out the copies that can go, and those that stay with the reason."""
    ready = []
    kept = []
    for copy in copies:
        row = (clean(copy["id"]), clean(copy["project_name"]), size_text(copy["size"]))
        if copy["kept"] is None:
            ready.append((*row, first_line(copy["prompt"])))
        else:
            kept.append((*row, clean(copy["kept"])))
    parts = [Text("\nEach job worked in its own copy of the project.")]
    if ready:
        add_section(parts, f"CAN BE SET ASIDE ({len(ready)}), because their work was merged when Retep looked", grid(ready))
    if kept:
        add_section(parts, f"STAY ({len(kept)})", grid(kept))
    return Group(*parts)


def size_text(size: int) -> str:
    """Say a number of bytes as Finder does."""
    millions = round(size / 1_000_000)
    if size and not millions:
        return "under 1 MB"
    if millions < 1000:
        return f"{millions} MB"
    return f"{size / 1_000_000_000:.1f} GB"


def _count(copies: list[dict]) -> str:
    return f"{len(copies)} {'copy' if len(copies) == 1 else 'copies'}"


def _total(copies: list[dict]) -> int:
    total = 0
    for copy in copies:
        total += copy["size"]
    return total
