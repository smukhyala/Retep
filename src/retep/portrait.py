"""The picture at the top of the interface: a turtle that meets itself in the mirror.

Retep is a name read backwards, so its mascot comes with its own reflection.
"""

from rich.style import Style
from rich.text import Text

# One letter is one pixel, a dot is empty. Two rows of pixels make one line of text.
TURTLE = [
    "......GGGGGG........",
    "....GGLGGGLGGG......",
    "...GLGGGLGGGLGG.KKK.",
    "..GGGGLGGGLGGGGKKKKK",
    "..GLGGGGLGGGGLGKKWBK",
    ".GGGGLGGGGLGGGGKKKKK",
    ".DDDDDDDDDDDDDDDKKKK",
    "KKYYYYYYYYYYYYYKKK..",
    "..KKKK....KKKK......",
    "..KKK.....KKK.......",
]
COLORS = {
    "G": "#6b9e5b",
    "L": "#a3cf8f",
    "D": "#3f6b3a",
    "K": "#c9b873",
    "Y": "#e6d9a2",
    "W": "#ffffff",
    "B": "#20202a",
}
# The reflection, as in dusk.
MIRROR_COLORS = {
    "G": "#4f7f8c",
    "L": "#8fc1cc",
    "D": "#2f5561",
    "K": "#a9a3c9",
    "Y": "#cfcbe6",
    "W": "#ffffff",
    "B": "#20202a",
}
GAP = 4
WIDTH = 2 * len(TURTLE[0]) + GAP


def render_pixels(rows: list[list[str | None]], with_reflection: bool) -> Text:
    """Return a picture of colors, with its reflection beside it if wanted. None is empty."""
    if len(rows) % 2:
        rows = [*rows, [None] * len(rows[0])]
    text = Text(no_wrap=True)
    for number in range(0, len(rows), 2):
        upper = rows[number]
        lower = rows[number + 1]
        _add_colors(text, upper, lower)
        if with_reflection:
            text.append(" " * GAP)
            _add_colors(text, upper[::-1], lower[::-1])
        if number + 2 < len(rows):
            text.append("\n")
    return text


def render_portrait() -> Text:
    """Return the turtle and its reflection, face to face."""
    text = Text(no_wrap=True)
    for row in range(0, len(TURTLE), 2):
        _add_line(text, TURTLE[row], TURTLE[row + 1], COLORS)
        text.append(" " * GAP)
        _add_line(text, TURTLE[row][::-1], TURTLE[row + 1][::-1], MIRROR_COLORS)
        if row + 2 < len(TURTLE):
            text.append("\n")
    return text


def _add_line(text: Text, upper: str, lower: str, colors: dict[str, str]) -> None:
    top = []
    for letter in upper:
        top.append(colors.get(letter))
    bottom = []
    for letter in lower:
        bottom.append(colors.get(letter))
    _add_colors(text, top, bottom)


def _add_colors(text: Text, upper: list[str | None], lower: list[str | None]) -> None:
    for top, bottom in zip(upper, lower, strict=True):
        if top is None and bottom is None:
            text.append(" ")
        elif top is None:
            text.append("▄", Style(color=bottom))
        elif bottom is None:
            text.append("▀", Style(color=top))
        else:
            text.append("▀", Style(color=top, bgcolor=bottom))
