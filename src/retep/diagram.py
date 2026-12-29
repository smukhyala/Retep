"""Draws who works on what: a graph from left to right, or a tree where that does not fit.

Its input is a snapshot, as snapshot.build returns it. Its texts are untrusted, and only reach
Text objects after plain().
"""

from rich.cells import cell_len, set_cell_size
from rich.text import Text

from retep import home, jobrender, tokens
from retep.render import clean, state_name

SHAPES = {"waiting": "○", "working": "◐", "done": "●", "failed": "✕", "needs_you": "!"}
STYLES = {
    "waiting": "dim",
    "working": home.ACCENT,
    "done": home.ACCENT,
    "failed": f"{home.TROUBLE} bold",
    "needs_you": f"{home.NEEDS} bold",
}
# The order in which a team works, for a snapshot that has no links.
ROLES = ("orchestrator", "worker", "tester", "reviewer")
FIXES = 2  # how many rounds of fixes a team gets
GRAPH_WIDTH = 80  # below this, it is always a tree
# On which lines agents side by side stand, from the line in the middle that joins them.
LINES = {1: (0,), 2: (-2, 2), 3: (-3, 0, 3), 4: (-5, -2, 1, 4)}
MAX_NAME = 20
MAX_LABEL = 40
MIN_LABEL = 8  # with less room than this, a cut label says nothing
MAX_DEPTH = 5  # a deeper tree is shown as a plain list
# A joiner is measured as if it hid the next letter, and terminals differ on the other one.
UNMEASURED = str.maketrans("", "", "\u200d\ufe0f")


def draw(snapshot: dict, width: int, chosen: str | None, as_tree: bool = False) -> Text:
    """Return the agents of a snapshot as a graph, or as a tree if that does not fit.

    chosen is the ID of the agent to mark, or None. No line is wider than width. as_tree asks
    for the tree in any case, which is lower, and has the agents in the same order.
    """
    picture = Text("\n").join(_laid_out(snapshot, width, chosen, as_tree)[0])
    picture.no_wrap = True
    return picture


def order(snapshot: dict, width: int) -> list[str]:
    """Return the IDs of the agents in the order in which draw shows them at this width."""
    result = []
    for place in _laid_out(snapshot, width, None)[1]:
        result.append(snapshot["agents"][place]["id"])
    return result


def _laid_out(
    snapshot: dict, width: int, chosen: str | None, as_tree: bool = False
) -> tuple[list[Text], list[int]]:
    """Return the lines of the picture, and the places of the agents in reading order."""
    agents = snapshot["agents"]
    if not agents:
        return [], []
    links, whole = _links(agents, snapshot["links"])
    if width >= GRAPH_WIDTH and whole and not as_tree:
        columns = _columns(agents, links)
        if columns is not None:
            you = "needs_you" if snapshot["state"] == "needs_you" else "waiting"
            for is_brief in (False, True):
                lines = _graph(agents, columns, you, chosen, is_brief)
                widest = 0
                for line in lines:
                    widest = max(widest, line.cell_len)
                if widest <= width:
                    places = []
                    for column in columns:
                        places.extend(column)
                    return lines, places
    branches = _branches(len(agents), links)
    places = []
    for place, _ in branches:
        places.append(place)
    return _tree(agents, branches, width, chosen), places


def plain(value: object) -> str:
    """Return a value as render.clean does, without what would make its width uncertain."""
    return clean(value).translate(UNMEASURED)


def cut(text: str, width: int) -> str:
    """Return a text in at most so many cells, and mark it where something is missing."""
    if cell_len(text) <= width:
        return text
    if width < 1:
        return ""
    return set_cell_size(text, width - 1).rstrip() + "…"


def count(agent: dict) -> str:
    """Return the new tokens of an agent, or why there is no number."""
    if agent["new_tokens"] is not None:
        return tokens.short(agent["new_tokens"])
    if agent["state"] == "waiting":
        return "-"
    return "counting" if agent["state"] == "working" else "not counted"


def state_word(agent: dict) -> str:
    """Return what to call the state of an agent. An older daemon does not send the word."""
    return plain(agent.get("word") or state_name(agent["state"]))


def _name(agent: dict) -> str:
    return cut(plain(agent["name"]).strip(), MAX_NAME)


def _program(agent: dict) -> str:
    """Name every program that worked on it, because its tokens are of them all."""
    names = []
    for name in agent.get("programs") or [jobrender.agent_name(agent)]:
        names.append(cut(plain(name).strip(), MAX_NAME))
    return " + ".join(names)


def _fix(agent: dict) -> str:
    return f"fix {agent['fix']} of {FIXES}" if agent["fix"] else ""


def _links(agents: list[dict], links: list) -> tuple[list[tuple[int, int]], bool]:
    """Return who hands work to whom, by place in agents, and whether that is all of it.

    Without links, each role hands its work to the next one.
    """
    found = []
    whole = True
    if links:
        places = {}
        for place, agent in enumerate(agents):
            places[agent["id"]] = place
        whole = len(places) == len(agents)
        for start, end in links:
            if start not in places or end not in places:
                whole = False
            elif (places[start], places[end]) not in found:
                found.append((places[start], places[end]))
        return found, whole
    before = []
    for role in ROLES:
        now = []
        for place, agent in enumerate(agents):
            if agent["role"] == role:
                now.append(place)
        for start in before:
            for end in now:
                found.append((start, end))
        if now:
            before = now
    for agent in agents:
        if agent["role"] not in ROLES and len(agents) > 1:
            whole = False
    return found, whole


def _columns(agents: list[dict], links: list[tuple[int, int]]) -> list[list[int]] | None:
    """Return the places of the agents, column by column, or None if a graph would mislead."""
    columns = []
    left = list(range(len(agents)))
    while left:
        column = []
        for place in left:
            if not _waits(place, left, links):
                column.append(place)
        if not column or len(column) not in LINES:
            return None  # They wait for each other, or are too many.
        for place in column:
            left.remove(place)
        columns.append(column)
    # The picture joins all of a column with all of the next one, so just that must be true.
    shown = []
    for before, after in zip(columns, columns[1:]):
        if len(before) > 1 and len(after) > 1:
            return None
        for start in before:
            for end in after:
                shown.append((start, end))
    if sorted(shown) != sorted(links):
        return None
    for start, end in links:
        if agents[start]["role"] == "worker" and agents[end]["role"] == "worker":
            return None
    return columns


def _waits(place: int, left: list[int], links: list[tuple[int, int]]) -> bool:
    """Say whether an agent gets work from one of those that are left."""
    for start, end in links:
        if end == place and start in left:
            return True
    return False


class _Canvas:
    """Pieces of text at a line and a column. Lines may be negative."""

    def __init__(self):
        self.lines: dict[int, list[tuple[int, str, str]]] = {}

    def put(self, line: int, column: int, text: str, style: str = "dim") -> None:
        if text:
            self.lines.setdefault(line, []).append((column, text, style))

    def text(self) -> list[Text]:
        """Return the lines from top to bottom."""
        result = []
        for number in range(min(self.lines), max(self.lines) + 1):
            line = Text()
            for column, text, style in sorted(self.lines.get(number, [])):
                line.append(" " * (column - line.cell_len))
                line.append(text, style=style)
            result.append(line)
        return result


def _graph(
    agents: list[dict], columns: list[list[int]], you: str, chosen: str | None, is_brief: bool
) -> list[Text]:
    """Draw the columns from left to right, and the person after the last one.

    is_brief leaves out why there is no number of tokens, which is wider than any number.
    """
    canvas = _Canvas()
    left = 1
    for number, column in enumerate(columns):
        lines = LINES[len(column)]
        ends = []
        below = 0  # where the widest text under a name ends
        for place, line in zip(column, lines, strict=True):
            agent = agents[place]
            detail = _program(agent)
            if agent["new_tokens"] is not None or (count(agent) != "-" and not is_brief):
                detail += " · " + count(agent)
            marked = chosen is not None and agent["id"] == chosen
            end = _put_name(canvas, line, left, _name(agent), agent["state"], marked)
            ends.append(end)
            for row, text in enumerate((detail, _fix(agent)), 1):
                canvas.put(line + row, left + 2, text)
                below = max(below, left + 2 + cell_len(text))
        after = 1
        if number + 1 < len(columns):
            after = len(columns[number + 1])
        if len(column) > 1:
            bar = max(max(ends) + 3, below)
            for line, end in zip(lines, ends, strict=True):
                canvas.put(line, end + 1, "─" * (bar - end - 1))
            _put_bar(canvas, bar, lines, "╮┤╯├")
            canvas.put(0, bar + 1, "──▶")
            left = bar + 5
        elif after > 1:
            bar = max(ends[0] + 4, below + 1)
            canvas.put(0, ends[0] + 1, "─" * (bar - ends[0] - 1))
            _put_bar(canvas, bar, LINES[after], "╭├╰┤")
            for line in LINES[after]:
                canvas.put(line, bar + 1, "──▶")
            left = bar + 5
        else:
            left = ends[0] + 5
            if number + 1 < len(columns):  # Nothing stands below the person's name.
                left = max(left, below)
            canvas.put(0, ends[0] + 1, "─" * (left - ends[0] - 3) + "▶")
    _put_name(canvas, 0, left, "You", you, False)
    return canvas.text()


def _put_name(canvas: _Canvas, line: int, left: int, name: str, state: str, marked: bool) -> int:
    """Put an agent's shape and name, and return the column after them.

    The mark takes the place of the spaces around them, so nothing moves.
    """
    style = STYLES[state]
    end = left + 2 + cell_len(name)
    if marked:
        style += " bold"
        canvas.put(line, left - 1, "[", "bold")
        canvas.put(line, end, "]", "bold")
    canvas.put(line, left, f"{SHAPES[state]} {name}", style)
    return end


def _put_bar(canvas: _Canvas, column: int, lines: tuple[int, ...], corners: str) -> None:
    """Put the upright line that joins agents side by side.

    corners has its top, where an agent in between meets it, its bottom, and where the one
    line on its other side meets it.
    """
    top, between, bottom, other = corners
    for line in range(lines[0], lines[-1] + 1):
        if line == lines[0]:
            corner = top
        elif line == lines[-1]:
            corner = bottom
        elif line == 0:
            corner = "┼" if line in lines else other
        else:
            corner = between if line in lines else "│"
        canvas.put(line, column, corner)


def _tree(
    agents: list[dict], branches: list[tuple[int, str]], width: int, chosen: str | None
) -> list[Text]:
    """Draw one agent per line, each below the one that all its work comes from."""
    marked = False
    for agent in agents:
        if chosen is not None and agent["id"] == chosen:
            marked = True
    room = width - 2 if marked else width
    order = []
    rows = []
    fixes = []
    for place, branch in branches:
        agent = agents[place]
        name = f"{branch}{SHAPES[agent['state']]} {_name(agent)}"
        fix = " · " + _fix(agent) if agent["fix"] else ""
        label = plain(agent["label"]).strip() or state_word(agent)
        order.append((agent, len(branch)))
        fixes.append(fix)
        rows.append([name + fix, _program(agent), cut(label, MAX_LABEL), count(agent)])
    lines = []
    for (agent, start), cells in zip(order, _fitted(rows, fixes, room), strict=True):
        line = Text()
        if marked:
            line.append("▸ " if agent["id"] == chosen else "  ")
        start += len(line)
        line.append("  ".join(cells))
        line.stylize("dim", 0, start)
        if agent["state"] == "waiting":
            line.stylize("dim", start)
        else:
            line.stylize(STYLES[agent["state"]], start, len(line) - len("  ".join(cells[1:])))
        if marked and agent["id"] == chosen:
            line.stylize("bold")
        line.truncate(max(width, 1), overflow="ellipsis")
        line.rstrip()
        lines.append(line)
    return lines


def _fitted(rows: list[list[str]], fixes: list[str], room: int) -> list[list[str]]:
    """Return rows of name, program, label and tokens as even columns that fit in room.

    fixes has what each name ends in, which is kept longest. What does not fit is given up in
    this order: the end of the labels, the labels, the programs, the end of the names.
    """
    widths = _widths(rows)
    labels = room - (sum(widths) - widths[2]) - 2 * 3
    if labels < widths[2]:
        for row in rows:
            if labels >= MIN_LABEL:
                row[2] = cut(row[2], labels)
            else:
                del row[2]
        widths = _widths(rows)
    if sum(widths) + 2 * (len(widths) - 1) > room and len(widths) == 3:
        names = max(room - widths[2] - 2, 1)
        for row, fix in zip(rows, fixes, strict=True):
            del row[1]
            if cell_len(row[0]) > names:
                name = cut(row[0].removesuffix(fix), max(names - cell_len(fix), 1))
                row[0] = cut(name + fix, names)
        widths = _widths(rows)
    for row in rows:
        for number, cell in enumerate(row[:-1]):
            row[number] = cell + " " * (widths[number] - cell_len(cell))
    return rows


def _widths(rows: list[list[str]]) -> list[int]:
    """Return how many cells the widest text of each column takes."""
    widths = [0] * len(rows[0])
    for row in rows:
        for number, cell in enumerate(row):
            widths[number] = max(widths[number], cell_len(cell))
    return widths


def _branches(number: int, links: list[tuple[int, int]]) -> list[tuple[int, str]]:
    """Return every place once, from top to bottom, with the lines that lead to it.

    An agent that gets work from several stands below the last one that they all come from.
    """
    paths = {}  # from the top down to each place, whose turns are what they are made of
    order = []  # the places by turn: whoever gives work comes before whoever gets it
    left = list(range(number))
    while left:
        ready = left[0]  # Where they wait for each other, the first one goes first.
        for place in left:
            if not _waits(place, left, links):
                ready = place
                break
        left.remove(ready)
        above = None
        for start, end in links:
            if end == ready and start in paths:
                above = paths[start] if above is None else _shared(above, paths[start])
        paths[ready] = [*(above or []), len(order)]
        order.append(ready)
    last = {}  # the last turn below each path
    deepest = 0
    for path in paths.values():
        deepest = max(deepest, len(path) - 1)
        last[tuple(path[:-1])] = max(path[-1], last.get(tuple(path[:-1]), 0))
    result = []
    for path in sorted(paths.values()):
        branch = ""
        for depth in range(1, len(path)):
            ends = path[depth] == last[tuple(path[:depth])]
            if depth == len(path) - 1:
                branch += "└─" if ends else "├─"
            else:
                branch += "  " if ends else "│ "
        result.append((order[path[-1]], branch if deepest <= MAX_DEPTH else ""))
    return result


def _shared(one: list[int], other: list[int]) -> list[int]:
    """Return the start that two paths have in common."""
    shared = []
    for mine, theirs in zip(one, other):
        if mine != theirs:
            break
        shared.append(mine)
    return shared
