"""The person's own picture, with pictures made here."""

import io
import shutil
import struct
import zlib

import pytest
from rich.console import Console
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


def lines(width):
    output = io.StringIO()
    Console(file=output, width=width, color_system=None).print(banner.render(width))
    return output.getvalue().splitlines()


@needs_sips
def test_a_picture_meets_its_reflection(retep_home, tmp_path):
    source = picture(tmp_path / "my picture.png")
    result = CliRunner().invoke(cli.app, ["banner", str(source)])
    assert result.exit_code == 0, result.output
    source.unlink()
    pixels = banner.read(banner.file())
    assert (len(pixels[0]), len(pixels)) == (36, 18)
    assert pixels[0][-1] is None and pixels[0][0].startswith("#f")
    wide = lines(100)
    assert len(wide) == 9
    assert wide[0].startswith("\u2580" * 17) and wide[0].endswith("\u2580" * 17)
    assert len(lines(50)[0].rstrip()) < 20
    assert banner.render(20) is None
    assert CliRunner().invoke(cli.app, ["banner", "off"]).exit_code == 0
    assert banner.render(100).plain == portrait.render_portrait().plain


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
    assert banner.read(file) == [["#060504"], ["#030201"]]
    file.write_bytes(bitmap(32, -2, b"\1\2\3\xff\4\5\6\0"))
    assert banner.read(file) == [["#030201"], [None]]


@pytest.mark.parametrize("data", [b"", b"BM", bitmap(24, 2, b""), bitmap(8, 1, bytes(9)), bitmap(24, 999, bytes(9))])
def test_a_broken_copy_shows_the_turtle(retep_home, data):
    banner.file().parent.mkdir(exist_ok=True)
    banner.file().write_bytes(data)
    assert banner.render(100).plain == portrait.render_portrait().plain
