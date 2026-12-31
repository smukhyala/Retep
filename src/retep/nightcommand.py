"""The command night: what agents could do tonight, and in the morning what they did."""

import time
from datetime import datetime, timedelta

from rich.console import Console, Group
from rich.text import Text

from retep import client, jobcommands, nightshift
from retep.render import add_section, clean, due_when, first_line, grid

USAGE = "night [start | stop] [--until <hour>] [--limit <tokens for each job>] [--json]"
MORNING = 7  # o'clock
PLANS_TIMEOUT = 60
TITLE = 90


def run_night(args: list[str], as_json: bool) -> int:
    """night: offer to-dos for tonight, show the shift that is on, or what the last one did."""
    words, options = jobcommands._parse(args, ["--until", "--limit"], [], USAGE)
    if len(words) > 1 or (words and words[0] not in ("start", "stop")) or (words == ["stop"] and options):
        raise jobcommands._usage(USAGE)
    hour = _hour(options.get("--until", str(MORNING)))
    limit = None
    if "--limit" in options:
        limit = jobcommands.read_limit(options["--limit"])
        if limit is None:
            raise jobcommands._usage(f"{USAGE} (--limit takes a number of tokens, such as 300k or 1.5M)")
    daemon = client.Client()
    now = time.time()
    if words == ["stop"]:
        return _stop(daemon, as_json)
    answer = daemon.get("/night")
    if as_json:
        jobcommands._print_json(answer)
        return 0
    night = answer["night"]
    is_on = night is not None and night["ended_at"] is None
    is_recent = night is not None and not is_on and now - night["ended_at"] < nightshift.SHOWN_SECONDS
    if is_on or (is_recent and not words and not options):
        Console().print(render_night(night, now))
        return 0
    return _offer(daemon, answer["offered"], next_hour(hour, now), limit, now)


def _hour(text: str) -> int:
    if not (text.isascii() and text.isdecimal()) or int(text) > 23:
        raise jobcommands._usage(f"{USAGE} (--until takes an hour from 0 to 23, such as 7)")
    return int(text)


def next_hour(hour: int, now: float) -> float:
    """Return the next time that a clock shows this full hour."""
    then = datetime.fromtimestamp(now).replace(hour=hour, minute=0, second=0, microsecond=0)
    if then.timestamp() <= now:
        then += timedelta(days=1)
    return then.timestamp()


def _stop(daemon, as_json: bool) -> int:
    answer = daemon.post("/night/stop")
    if as_json:
        jobcommands._print_json(answer)
    elif not answer["stopped"]:
        print("No night shift is on.")
    elif answer["night"]["ended_at"] is None:
        print("No more jobs start. The one at work goes on. To stop that too: retep jobs, then retep stop <id>")
    else:
        print("The night shift is over.")
    return 0


def _offer(daemon, offered: list[dict], until: float, limit: int | None, now: float) -> int:
    if not offered:
        print("No to-do fits a night shift. It takes open ones that you typed, about a repository where agents may work.")
        print("Add one, and name its project: retep todo add <what to do in which project>")
        print("Let agents work in a project: retep projects allow <project>")
        return 0
    rows = []
    for item in offered:
        rows.append((str(item["id"]), clean(item["project"]), due_when(item, now), first_line(item["title"], TITLE)))
    parts = []
    add_section(parts, "FOR TONIGHT", grid(rows))
    plans = []
    for plan in daemon.get("/night/plans", timeout=PLANS_TIMEOUT)["plans"]:
        left = "not known" if plan["left"] is None else f"{plan['left']:.0f}% left"
        plans.append(f"{clean(plan['agent']).title()} {left}")
    if plans:
        parts.append(Text("\nYour plans: " + " · ".join(plans)))
    clock = time.strftime("%H:%M", time.localtime(until))
    parts.append(
        Text(
            f"\nA team does one after the other until {clock}, each on a branch of its own. Nothing is merged or pushed."
            f" {nightshift.KEPT}% of a plan stays for your day, unless it resets before the morning."
            "\nLeave the Mac on power with its lid open.",
            style="dim",
        )
    )
    Console().print(Group(*parts))
    chosen = choose("Start? Enter for all, numbers for some, n for none: ", offered)
    if not chosen:
        print("Nothing was started.")
        return 0
    daemon.post("/night", {"todos": chosen, "until": until, "token_limit": limit})
    many = "1 to-do" if len(chosen) == 1 else f"{len(chosen)} to-dos"
    print(f"The night shift is on, with {many}. Good night. In the morning: retep night")
    return 0


def choose(question: str, offered: list[dict]) -> list[int]:
    """Ask which of these to-dos agents should do, and return their numbers. None without a terminal."""
    known = []
    for item in offered:
        known.append(item["id"])
    if not jobcommands._has_terminal():
        print("To start agents, run this in a terminal.")
        return []
    try:
        typed = input(question).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return []
    return known if typed in ("", "y", "yes", "all") else _numbers(typed, known)


def _numbers(typed: str, known: list[int]) -> list[int]:
    """Return the to-dos that were typed, or none of them if anything else was."""
    chosen = []
    for word in typed.replace(",", " ").split():
        number = word.lstrip("#")
        if not (number.isascii() and number.isdecimal()) or int(number) not in known:
            return []
        chosen.append(int(number))
    return chosen


def render_night(night: dict, now: float) -> Group:
    """Lay out a shift: how it stands, each to-do with what came of it, and what to do next."""
    clock = time.strftime("%H:%M", time.localtime(night["until"]))
    if night["ended_at"] is not None:
        parts = [Text("\nThe night shift is over. " + night["why"], style="bold")]
    elif night["stopping"]:
        parts = [Text("\nThe night shift ends with the job at work.", style="bold")]
    else:
        parts = [Text(f"\nThe night shift is on until {clock}.", style="bold")]
        if night["waits_until"] is not None and night["waits_until"] > now:
            back = time.strftime("%H:%M", time.localtime(night["waits_until"]))
            parts.append(Text(f"It waits for your plans, and looks again at {back}."))
    rows, reviews = result_rows(night)
    add_section(parts, "TO-DOS", grid(rows))
    if reviews:
        add_section(parts, "LOOK AT", grid(reviews))
    if night["ended_at"] is None:
        parts.append(Text("\nStart no more: retep night stop · Follow it: retep watch", style="dim"))
    else:
        parts.append(Text("\nAnother one: retep night start", style="dim"))
    return Group(*parts)


def result_rows(night: dict) -> tuple[list[tuple[str, ...]], list[tuple[str, str]]]:
    """Return project, state and title of each to-do, and the commands that show what waits for the person."""
    rows = []
    reviews = []
    for item in night["items"]:
        result = item["result"]
        title = first_line(item["title"], TITLE)
        if result is None:
            state = "left out" if item["skipped"] else "not started"
            if item["skipped"]:
                title += "  · " + first_line(item["skipped"], 200)
        else:
            state = clean(result["state"])
            if result["did"]:
                title += "  · " + first_line(result["did"], TITLE)
            if result["waits_for_you"]:
                reviews.append((f"retep review {clean(item['job'])}", first_line(item["title"], 50)))
        rows.append((clean(item["project"]), state, title))
    return rows, reviews
