"""The person's own picture at the top of the interface, in place of the turtle.

macOS's sips shrinks the picture to a small copy in Retep's folder. The copy is what is
shown, so the picture itself may move afterwards.
"""

import os
import struct
import subprocess
from pathlib import Path

from rich.style import Style
from rich.text import Text

from retep import paths, portrait

SIPS = "/usr/bin/sips"
SIPS_SECONDS = 30
MAX_SIZE = 192  # pixels of the copy, across and down
MAX_COPY_BYTES = 200_000
MIN_LINES = 18
MAX_LINES = 36
LINES_BELOW = 8  # of the window, left for what follows the picture
MIN_COLUMNS = 16
# Bit 0 is the upper left quarter, 1 the upper right, 2 the lower left, 3 the lower right.
QUARTERS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"

Color = tuple[int, int, int]
Pixels = list[list[Color | None]]  # rows; None is see-through


class BannerError(Exception):
    """The picture cannot be used. The message is one line."""


def file() -> Path:
    """Return where the small copy is or would be."""
    return paths.location() / "banner.bmp"


def choose(picture: Path) -> None:
    """Show this picture from now on."""
    if not picture.is_file():
        raise BannerError(f"{picture} is not a file.")
    small = paths.home() / "banner.new.bmp"
    command = [SIPS, "-s", "format", "bmp", "-Z", str(MAX_SIZE), str(picture), "--out", str(small)]
    try:
        subprocess.run(command, capture_output=True, timeout=SIPS_SECONDS, check=False)
        _without_margins(read(small))
        os.replace(small, file())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise BannerError(f"{picture} is not a picture that this Mac can read.") from None
    finally:
        small.unlink(missing_ok=True)


def remove() -> None:
    """Show the turtle again."""
    file().unlink(missing_ok=True)


def render(width: int, height: int) -> Text | None:
    """Return what fits a window: the picture and its reflection, the picture, the turtle, or nothing.

    The picture grows with the window, up to MAX_LINES and never beyond its own size.
    """
    try:
        pixels = _without_margins(read(file()))
    except (OSError, ValueError):
        return portrait.render_portrait() if width >= portrait.WIDTH else None
    lines = max(MIN_LINES, min(MAX_LINES, height - LINES_BELOW))
    beside = (width - portrait.GAP) // 2
    if beside >= _columns(pixels, MIN_LINES):
        return _draw(pixels, beside, lines, with_reflection=True)
    if width >= MIN_COLUMNS:
        return _draw(pixels, width, min(lines, MIN_LINES), with_reflection=False)
    return None


def _columns(pixels: Pixels, lines: int) -> int:
    """Return how wide the picture is at this many lines. A cell is twice as high as wide."""
    return max(1, round(len(pixels[0]) * 2 * lines / len(pixels)))


def _draw(pixels: Pixels, columns: int, lines: int, with_reflection: bool) -> Text:
    lines = min(lines, max(1, len(pixels) // 2))
    if _columns(pixels, lines) > columns:
        lines = max(1, int(columns * len(pixels) / len(pixels[0]) / 2))
    columns = min(columns, _columns(pixels, lines))
    small = _shrink(pixels, 2 * columns, 2 * lines)
    text = Text(no_wrap=True)
    for number in range(0, len(small), 2):
        if number:
            text.append("\n")
        upper = small[number]
        lower = small[number + 1]
        _add_cells(text, upper, lower)
        if with_reflection:
            text.append(" " * portrait.GAP)
            _add_cells(text, upper[::-1], lower[::-1])
    return text


def _add_cells(text: Text, upper: list[Color | None], lower: list[Color | None]) -> None:
    """Draw two rows of quarters, four quarters to a cell."""
    for column in range(0, len(upper), 2):
        cell = [upper[column], upper[column + 1], lower[column], lower[column + 1]]
        shape, front, back = _best_cell(cell)
        if shape == 15:
            # Terminal does not draw a full block to the edges of its cell, which leaves stripes.
            # A background does fill the cell.
            shape, front, back = 0, None, front
        style = Style(color=_name(front), bgcolor=_name(back))
        text.append(QUARTERS[shape], style)


def _best_cell(cell: list[Color | None]) -> tuple[int, Color | None, Color | None]:
    """Return which quarters are in front, one bit each, and the colors of front and back.

    A cell can only have two colors, so the split that changes the four quarters least wins.
    """
    seen = 0
    for place, color in enumerate(cell):
        if color is not None:
            seen |= 1 << place
    if seen != 15:
        # The see-through quarters are the back.
        return seen, _mean(cell, seen), None
    best = (15, _mean(cell, 15), None)
    least = _difference(cell, 15, best[1])
    for shape in range(1, 8):
        front = _mean(cell, shape)
        back = _mean(cell, 15 - shape)
        difference = _difference(cell, shape, front) + _difference(cell, 15 - shape, back)
        if difference < least:
            least = difference
            best = (shape, front, back)
    return best


def _mean(cell: list[Color | None], shape: int) -> Color | None:
    chosen = []
    for place, color in enumerate(cell):
        if shape >> place & 1:
            chosen.append(color)
    if not chosen:
        return None
    totals = [0, 0, 0]
    for color in chosen:
        for channel in range(3):
            totals[channel] += color[channel]
    return tuple(round(total / len(chosen)) for total in totals)


def _difference(cell: list[Color | None], shape: int, mean: Color) -> int:
    total = 0
    for place, color in enumerate(cell):
        if shape >> place & 1:
            for channel in range(3):
                total += (color[channel] - mean[channel]) ** 2
    return total


def _shrink(pixels: Pixels, width: int, height: int) -> Pixels:
    """Average the pixels below each new one. It is see-through if most of them are."""
    rows = []
    for row in range(height):
        top = row * len(pixels) // height
        bottom = max(top + 1, (row + 1) * len(pixels) // height)
        made = []
        for column in range(width):
            left = column * len(pixels[0]) // width
            right = max(left + 1, (column + 1) * len(pixels[0]) // width)
            red = green = blue = seen = 0
            for source in pixels[top:bottom]:
                for color in source[left:right]:
                    if color is not None:
                        red += color[0]
                        green += color[1]
                        blue += color[2]
                        seen += 1
            if 2 * seen < (bottom - top) * (right - left) or not seen:
                made.append(None)
            else:
                made.append((red // seen, green // seen, blue // seen))
        rows.append(made)
    return rows


def _without_margins(pixels: Pixels) -> Pixels:
    """Cut off the see-through edges, which would only take room."""
    rows = []
    columns = []
    for number, row in enumerate(pixels):
        for column, color in enumerate(row):
            if color is not None:
                rows.append(number)
                columns.append(column)
    if not rows:
        raise ValueError("nothing to see")
    kept = []
    for row in pixels[min(rows) : max(rows) + 1]:
        kept.append(row[min(columns) : max(columns) + 1])
    return kept


def _name(color: Color | None) -> str | None:
    if color is None:
        return None
    return f"#{color[0]:02x}{color[1]:02x}{color[2]:02x}"


def read(source: Path) -> Pixels:
    """Return the rows of colors in a bitmap as sips writes it. None is see-through."""
    with source.open("rb") as opened:
        data = opened.read(MAX_COPY_BYTES)
    try:
        start = struct.unpack_from("<I", data, 10)[0]
        width, height, _, bits = struct.unpack_from("<iiHH", data, 18)
    except struct.error:
        raise ValueError("not a bitmap") from None
    # A negative height means that the top row comes first.
    from_top = height < 0
    height = abs(height)
    if data[:2] != b"BM" or bits not in (24, 32):
        raise ValueError("not a bitmap of the expected kind")
    if not 0 < width <= MAX_SIZE or not 0 < height <= MAX_SIZE:
        raise ValueError("not of the expected size")
    size = bits // 8
    row_length = (width * size + 3) // 4 * 4
    if len(data) < start + row_length * height:
        raise ValueError("cut off")
    rows = []
    for number in range(height):
        row = []
        for column in range(width):
            at = start + number * row_length + column * size
            blue, green, red = data[at : at + 3]
            if size == 4 and data[at + 3] < 128:
                row.append(None)
            else:
                row.append((red, green, blue))
        rows.append(row)
    if not from_top:
        rows.reverse()
    return rows
