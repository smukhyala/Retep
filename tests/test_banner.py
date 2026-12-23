"""The person's own picture, with pictures made here."""

import shutil
import struct
import zlib

import pytest
from typer.testing import CliRunner

from retep import banner, cli, portrait

needs_sips = pytest.mark.skipif(shutil.which(banner.SIPS) is None, reason="needs macOS")


def picture(path, width=80, height=40):
    """Write a PNG whose left half is red, and whose right half is see-through."""
    row = b"\0" + b"\xff\0\0\xff" * (width // 2) + b"\0\0\0\0" * (width - width // 2)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    body = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b"")
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + body)
    return path


def lines(width, height=60):
    return banner.render(width, height).plain.split("\n")


@needs_sips
def test_a_picture_meets_its_reflection(retep_home, tmp_path):
    source = picture(tmp_path / "my picture.png", 300, 200)
    result = CliRunner().invoke(cli.app, ["banner", str(source)])
    assert result.exit_code == 0, result.output
    source.unlink()
    pixels = banner.read(banner.file())
    assert (len(pixels[0]), len(pixels)) == (192, 128)
    assert pixels[0][-1] is None and pixels[0][0][0] > 200
    # Without its see-through half, it is 96 by 128.
    wide = lines(120)
    assert len(wide) == 36 and len(wide[0]) == 2 * 54 + portrait.GAP
    assert CliRunner().invoke(cli.app, ["banner", "off"]).exit_code == 0
    assert banner.render(100, 50).plain == portrait.render_portrait().plain


@needs_sips
@pytest.mark.parametrize("width", range(10, 200, 7))
@pytest.mark.parametrize("height", [10, 40, 90])
def test_the_picture_fits_every_window(retep_home, tmp_path, width, height):
    if not banner.file().exists():
        banner.choose(picture(tmp_path / "a.png", 400, 200))
    drawn = banner.render(width, height)
    if width < banner.MIN_COLUMNS:
        assert drawn is None
        return
    found = drawn.plain.split("\n")
    assert 1 <= len(found) <= max(banner.MIN_LINES, min(banner.MAX_LINES, height - banner.LINES_BELOW))
    for line in found:
        assert len(line) == len(found[0]) <= width


def test_quarters_keep_edges_and_what_is_see_through():
    red = (255, 0, 0)
    blue = (0, 0, 255)
    assert banner._best_cell([None, None, None, None]) == (0, None, None)
    assert banner._best_cell([red, None, None, None]) == (1, red, None)
    assert banner._best_cell([red, red, red, red]) == (15, red, None)
    shape, front, back = banner._best_cell([red, blue, red, blue])
    assert (banner.QUARTERS[shape], front, back) == ("\u258c", red, blue)
    shape, front, back = banner._best_cell([blue, blue, blue, red])
    assert (banner.QUARTERS[shape], front, back) == ("\u259b", blue, red)


def test_the_reflection_is_the_picture_backwards():
    red = (255, 0, 0)
    drawn = banner._draw([[red, None], [red, None]], 1, 1, with_reflection=True)
    assert drawn.plain == "\u258c" + " " * portrait.GAP + "\u2590"


@needs_sips
def test_what_is_no_picture_changes_nothing(retep_home, tmp_path):
    banner.choose(picture(tmp_path / "a.png"))
    before = banner.file().read_bytes()
    wrong = tmp_path / "b.png"
    wrong.write_text("no picture")
    for path in (wrong, tmp_path / "none.png", tmp_path):
        assert CliRunner().invoke(cli.app, ["banner", str(path)]).exit_code == 1
    assert banner.file().read_bytes() == before
    assert not (retep_home / "banner.new.bmp").exists()


def bitmap(bits, height, body, width=1):
    return b"BM" + struct.pack("<IIIIiiHH", 0, 0, 54, 40, width, height, 1, bits) + bytes(24) + body


def test_both_kinds_of_bitmap_are_read(retep_home):
    file = retep_home / "x.bmp"
    file.write_bytes(bitmap(24, 2, b"\1\2\3\0\4\5\6\0"))
    assert banner.read(file) == [[(6, 5, 4)], [(3, 2, 1)]]
    file.write_bytes(bitmap(32, -2, b"\1\2\3\xff\4\5\6\0"))
    assert banner.read(file) == [[(3, 2, 1)], [None]]


@pytest.mark.parametrize("data", [b"", b"BM", bitmap(24, 2, b""), bitmap(8, 1, bytes(9)), bitmap(24, 999, bytes(9)), bitmap(32, 1, bytes(4))])
def test_a_broken_copy_shows_the_turtle(retep_home, data):
    banner.file().parent.mkdir(exist_ok=True)
    banner.file().write_bytes(data)
    assert banner.render(100, 50).plain == portrait.render_portrait().plain


def test_no_window_background_shows_through_the_picture():
    # Terminal's glyphs do not reach the edges of a cell, so every full cell needs a background.
    pixels = []
    for row in range(40):
        made = []
        for column in range(40):
            made.append((200, 150, 140) if row < 20 else (column * 6, 90, 30))
        pixels.append(made)
    drawn = banner._draw(pixels, 40, 18, with_reflection=True)
    assert "\u2588" not in drawn.plain
    painted = 0
    for span in drawn.spans:
        assert span.style.bgcolor is not None
        painted += span.end - span.start
    lines_drawn = drawn.plain.split("\n")
    assert painted == len(lines_drawn) * (len(lines_drawn[0]) - portrait.GAP)
    clear = banner._draw([[None, None], [None, (9, 9, 9)]], 2, 1, with_reflection=False)
    for span in clear.spans:
        assert span.style.bgcolor is None
