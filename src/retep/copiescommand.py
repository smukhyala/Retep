"""jobs copies: show what finished jobs left on the disk, and set aside what can go, after a yes."""

import sys

from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands
from retep.copies import NOT_COMBINED, NOT_MERGED, told_not_looked_into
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
        print("None can go yet.")
    if len(ready) < len(copies):
        print(_told_of_kept(copies))
    if not ready:
        _tell_aside(answer["aside"])
        return 0
    print("What git ignores in these is also in your own folder, or in a folder of a tool, which can make its own files again.")
    for copy in ready:
        for told in copy["only_in_agents"]:
            print(clean(f"But look at {copy['id']}: {told}"))
        if copy["not_looked_into"]:
            print(clean(f"{copy['id']}: {told_not_looked_into(copy['not_looked_into'])} If you or an agent put files there, look first."))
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


def _told_of_kept(copies: list[dict]) -> str:
    """Say what to do about the copies that stay."""
    for copy in copies:
        if copy["kept"] is not None and copy["kept"].startswith((NOT_MERGED, NOT_COMBINED)):
            return (
                "One that stays because of its work can go once that is merged."
                " To drop all work of a job: retep review <id>, then discard"
            )
    return "The reason is next to each."


def _tell_aside(aside: dict) -> None:
    """Say what was set aside. None of it is called safe to delete: that was only looked at once, or never."""
    if aside["count"]:
        rows = []
        for group in aside["jobs"]:
            project = clean(group["project_name"] or "of no known job")
            rows.append((clean(group["id"]), project, _copies(group["count"]), size_text(group["size"])))
        parts = []
        add_section(parts, f"SET ASIDE ({len(rows)})", grid(rows))
        Console().print(Group(*parts))
        print()
        folders = "1 folder is" if aside["count"] == 1 else f"{aside['count']} folders are"
        print(f"{folders} set aside, {size_text(aside['size'])}, in {clean(aside['folder'])}")
        print("They can hold work that is nowhere else, such as from discarded or unfinished jobs, or changes made since.")
        print("Retep never deletes them. To free the space, look into each folder, and delete only those you do not need.")


def render_copies(copies: list[dict]) -> Group:
    """Lay out the copies that can go, and those that stay with the reason."""
    ready = []
    kept = []
    has_own = False  # files that git ignores and only the copy of an agent has
    for copy in copies:
        has_own = has_own or bool(copy["only_in_agents"])
        row = (clean(copy["id"]), clean(copy["project_name"]), _copies(copy["count"]), size_text(copy["size"]))
        if copy["kept"] is None:
            ready.append((*row, "merged" if copy["merged"] else "no changes", first_line(copy["prompt"])))
        else:
            kept.append((*row, clean(copy["kept"])))
    parts = [Text("\nEach job worked in its own copy of the project, and each agent of a team in one of its own.")]
    if ready:
        title = f"CAN BE SET ASIDE ({len(ready)})"
        if not has_own:
            title += ", because no work is only there"
        add_section(parts, title, grid(ready))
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
    """Say how many copies these rows stand for, with those of a team's agents."""
    count = 0
    for copy in copies:
        count += copy["count"]
    return _copies(count)


def _copies(count: int) -> str:
    return "1 copy" if count == 1 else f"{count} copies"


def _total(copies: list[dict]) -> int:
    total = 0
    for copy in copies:
        total += copy["size"]
    return total
