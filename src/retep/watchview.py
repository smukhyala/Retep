"""Lays out one job for /watch: how it stands, who works on it, and what it used.

Its input is the JSON of GET /jobs/{id}/watch, described in jobroutes. As in render, its texts
only reach Text objects, after diagram.plain(). An agent's words are always indented, so that
they cannot pass for Retep's.
"""

from rich.cells import cell_len
from rich.console import Console, Group
from rich.text import Text

from retep import diagram, jobrender, tokens

MIN_WIDTH = 20  # a window narrower than this cuts the lines
MAX_SPEAKER = 12
# The places of the parts of the view that give way in a low window.
RECAP, PICTURE, AGENT = 1, 2, 3
MORE = "… more: all of it is printed at the end"  # in place of what a low window has no room for


def render(
    snapshot: dict,
    plans: list[dict] | None,
    width: int,
    chosen: str | None,
    opened: bool,
    height: int | None = None,
) -> Group:
    """Return the view, in lines of at most width cells.

    plans is what usage.read_plans returns, as dicts, or None while it is not known. chosen is
    the ID of the agent whose explanation to show, and opened adds that agent's details. With
    a height, the view has at most so many lines. It loses the end of the explanations first,
    then the graph for a tree, then the end of that, and the tokens and the next step last.
    """
    width = max(width, MIN_WIDTH)
    headline = _wrapped(snapshot["headline"], width, style="bold")
    recap = _recap(snapshot["recap_parts"], width)
    picture = []
    if snapshot["agents"]:
        picture = list(diagram.draw(snapshot, width, chosen).split("\n"))
    agent = []
    chosen_agent = shown(snapshot["agents"], chosen)
    if chosen_agent is not None:
        agent = _agent(chosen_agent, snapshot["recap_parts"], width, opened)
    used = _used(snapshot, width) + _left(plans or [], width)
    step = []
    if snapshot["next"] is not None:
        step = _next(snapshot["next"], width)
    blocks = [headline, recap, picture, agent, used, step]
    if height is None:
        return Group(*_stacked(*blocks))
    for place in (AGENT, RECAP):
        blocks[place] = _shortened(blocks[place], _stacked(*blocks), height)
    if picture and len(_stacked(*blocks)) > height:
        blocks[PICTURE] = list(diagram.draw(snapshot, width, chosen, True).split("\n"))
        is_marked = bool(recap) and blocks[RECAP][-1].plain == MORE
        if is_marked and len(blocks[AGENT]) == 1 and len(_stacked(*blocks)) > height:
            blocks[AGENT] = []  # One mark says it.
        blocks[PICTURE] = _shortened(blocks[PICTURE], _stacked(*blocks), height)
    for place in (AGENT, RECAP, PICTURE):
        if len(_stacked(*blocks)) > height:
            blocks[place] = []
    return Group(*_stacked(*blocks)[:height])


def _stacked(*blocks: list[Text]) -> list[Text]:
    """Return the lines of all blocks, with an empty one between two blocks."""
    lines = []
    for block in blocks:
        if lines:
            _add(lines, block)
        else:
            lines.extend(block)
    return lines


def _shortened(block: list[Text], view: list[Text], height: int) -> list[Text]:
    """Return a block without as much of its end as the view is too high, and say so there."""
    too_many = len(view) - height
    if too_many <= 0 or len(block) < 2:  # The mark takes a line as well.
        return block
    kept = block[: max(len(block) - too_many - 1, 0)]
    while kept and not kept[-1].plain:
        kept.pop()
    return [*kept, Text(MORE, style="dim", no_wrap=True)]


def _add(parts: list[Text], lines: list[Text]) -> None:
    """Add lines after an empty one."""
    if lines:
        parts.append(Text(""))
        parts.extend(lines)


def _wrapped(value: str, width: int, start: str = "", style: str = "") -> list[Text]:
    """Return a text in lines that fit, all of them indented as far as start reaches."""
    indent = cell_len(start)
    console = Console()  # only asked how to wrap; it prints nothing
    result = []
    for written in value.strip().split("\n"):
        text = Text(diagram.plain(written).rstrip(), style=style)
        for piece in text.wrap(console, width - indent, overflow="fold"):
            piece.rstrip()
            if piece.plain:
                line = Text(" " * indent if result else start, no_wrap=True)
                line.append_text(piece)
                result.append(line)
            elif result:
                result.append(Text(""))
    while result and not result[-1].plain:
        result.pop()
    return result


def _recap(told: list[dict], width: int) -> list[Text]:
    """Return the recap: Retep's words as they are, an agent's after its name and indented."""
    lines = []
    own = []
    speaker = None
    has_paragraphs = False
    for part in told:
        if part["by"] is None:
            own.append(part["text"])
            speaker = None
            continue
        if own:
            lines.extend(_wrapped(" ".join(own), width))
            own = []
        name = diagram.cut(diagram.plain(part["by"]).strip().capitalize(), MAX_SPEAKER)
        start = f"  {name}: "
        if part["by"] == speaker:
            start = " " * cell_len(start)
        said = _wrapped(part["text"], width, start)
        if said:  # Or the next part would stand there without a name.
            if part["by"] == speaker and has_paragraphs:
                lines.append(Text(""))
            lines.extend(said)
            speaker = part["by"]
            has_paragraphs = "\n\n" in part["text"]
    if own:
        lines.extend(_wrapped(" ".join(own), width))
    return lines


def shown(agents: list[dict], chosen: str | None) -> dict | None:
    """Return the chosen agent, or else one that needs the person, or else one that works."""
    for agent in agents:
        if chosen is not None and agent["id"] == chosen:
            return agent
    for state in ("needs_you", "working"):
        for agent in agents:
            if agent["state"] == state:
                return agent
    return None


def _agent(agent: dict, recap: list[dict], width: int, opened: bool) -> list[Text]:
    """Return what one agent does and why, without what the recap says already."""
    lines = [Text(diagram.cut(_heading(agent), width), style="bold", no_wrap=True)]
    told = []
    for part in recap:
        told.append(part["text"])
    if not _is_in(agent["about"], told):
        lines.extend(_wrapped(agent["about"], width, "  "))
        told.append(agent["about"])
    activity = agent.get("activity") or ""  # An older daemon does not send it.
    if not _is_in(activity, told):
        lines.extend(_wrapped(activity, width, "  Last: "))
    if not opened:
        return lines
    details = []
    if not _is_in(agent.get("eli5") or "", told):
        details.append(("In short", [agent["eli5"]]))
    decisions = jobrender.decision_lines(agent["decisions"])
    if decisions:
        details.append(("Decisions", decisions))
    if not _is_in(agent["summary"], told):
        details.append(("In detail", [agent["summary"]]))
    for title, texts in details:
        body = []
        for text in texts:
            body.extend(_wrapped(text, width, "    "))
        if body:
            _add(lines, [Text("  " + title, style="bold"), *body])
    if diagram.count(agent) != "-":
        counted = diagram.count(agent)
        if agent["new_tokens"] is not None:
            counted += " new"
        if agent["cached_tokens"] is not None:
            counted += f", {tokens.short(agent['cached_tokens'])} re-read"
        _add(lines, _wrapped(f"Tokens: {counted}", width, "  "))
    if agent["role"] is not None and agent.get("has_log"):
        command = f"  Its log: retep logs {diagram.plain(agent['id'])}"
        lines.append(Text(command, no_wrap=True, overflow="ignore"))
    return lines


def _is_in(text: str, told: list[str]) -> bool:
    """Say whether a text was told already, also as a part of a longer one. An empty one was."""
    for other in told:
        if text.strip() in other:
            return True
    return not text.strip()


def _heading(agent: dict) -> str:
    """Say in one line who an agent is and what it does."""
    name = diagram.cut(diagram.plain(agent["name"]).strip(), diagram.MAX_NAME)
    label = diagram.plain(agent["label"]).strip()
    if agent["state"] == "working" and agent["doing"] and label:
        return f"{name} is {label}"
    parts = [name, diagram.state_word(agent)]
    if label and label != parts[1]:
        parts.append(label)
    return " · ".join(parts)


def _used(snapshot: dict, width: int) -> list[Text]:
    """Return the tokens of the whole job, and of each program if there are several."""
    used = snapshot["tokens"]
    state = snapshot["state"]
    amount = tokens.short(used["new"])
    counted = used.get("counted", used["new"])  # An older daemon does not send it.
    if used["limit"] is None:
        amount += " tokens"
    elif counted == used["new"]:
        amount += f" of {tokens.short(used['limit'])} tokens"
    else:
        # The limit begins anew when the person says what to do next.
        amount += f" tokens, {tokens.short(counted)} of {tokens.short(used['limit'])} since you said how to go on"
    if not used["complete"]:
        # Only a program that still runs can bring a number that is missing.
        if used["new"] == 0:
            amount = "counting" if state == "working" else "not counted"
        else:
            amount += ", still counting" if state == "working" else ", not all counted"
    pieces = ["Used:" if state in ("done", "failed") else "Used so far:"]
    pieces[0] += " " + amount
    if len(used["by_agent"]) > 1:
        for name, number in sorted(used["by_agent"].items()):
            pieces.append(f"{diagram.plain(name).capitalize()} {tokens.short(number)}")
    return _in_a_row(pieces, 4, width)


def _left(plans: list[dict], width: int) -> list[Text]:
    """Return what is left of each plan that could be read, by the window that is most used."""
    pieces = []
    for plan in plans:
        used = None
        for window in plan["windows"]:
            if window["general"] and (used is None or window["used"] > used):
                used = window["used"]
        if used is not None:
            left = min(max(100 - used, 0), 100)
            pieces.append(f"{diagram.plain(plan['agent']).capitalize()} {left:.0f}%")
    if not pieces:
        return []
    pieces[0] = "Left for your whole account: " + pieces[0]
    return _in_a_row(pieces, 3, width)


def _in_a_row(pieces: list[str], gap: int, width: int) -> list[Text]:
    """Return short texts side by side, and those that do not fit on further lines."""
    lines = [pieces[0]]
    for piece in pieces[1:]:
        if cell_len(lines[-1]) + gap + cell_len(piece) <= width:
            lines[-1] += " " * gap + piece
        else:
            lines.append("  " + piece)
    result = []
    for line in lines:
        if cell_len(line) <= width:
            result.append(Text(line, style="dim", no_wrap=True))
            continue
        for piece in _wrapped(line, width - 2):
            result.append(Text(("  " if result else "") + piece.plain, style="dim", no_wrap=True))
    return result


def _next(step: dict, width: int) -> list[Text]:
    """Return what to do next, with its command whole, so that it can be copied."""
    words = diagram.plain(step["words"]).strip() + ":"
    command = "retep " + diagram.plain(step["command"])
    if cell_len(words) + 1 + cell_len(command) <= width:
        return [Text(f"{words} {command}", no_wrap=True, overflow="ignore")]
    return [*_wrapped(words, width), Text("  " + command, no_wrap=True, overflow="ignore")]
