"""The person's own picture at the top of the interface, in place of the turtle.

macOS's sips shrinks the picture to a small copy in Retep's folder. The copy is what is
shown, so the picture itself may move afterwards.
"""

import os
import struct
import subprocess
from pathlib import Path

from rich.text import Text

from retep import paths, portrait

SIPS = "/usr/bin/sips"
SIPS_SECONDS = 30
MAX_SIZE = 36  # pixels, across and down
MAX_COPY_BYTES = 100_000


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
        read(small)
        os.replace(small, file())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise BannerError(f"{picture} is not a picture that this Mac can read.") from None
    finally:
        small.unlink(missing_ok=True)


def remove() -> None:
    """Show the turtle again."""
    file().unlink(missing_ok=True)


def render(width: int) -> Text | None:
    """Return what fits: the picture and its reflection, the picture, the turtle, or nothing."""
    try:
        pixels = read(file())
    except (OSError, ValueError):
        return portrait.render_portrait() if width >= portrait.WIDTH else None
    if width >= 2 * len(pixels[0]) + portrait.GAP:
        return portrait.render_pixels(pixels, with_reflection=True)
    if width >= len(pixels[0]):
        return portrait.render_pixels(pixels, with_reflection=False)
    return None


def read(source: Path) -> list[list[str | None]]:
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
                row.append(f"#{red:02x}{green:02x}{blue:02x}")
        rows.append(row)
    if not from_top:
        rows.reverse()
    return rows
