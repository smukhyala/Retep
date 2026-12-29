"""Counting tokens: the sums, and reading only what was added to a file."""

import os

import pytest

from retep import tokens
from retep.tokens import NewLines, Tokens


def test_sums_and_differences():
    assert tokens.add([]) == Tokens(0, 0)
    assert tokens.add([Tokens(3, 10), Tokens(4, 20)]) == Tokens(7, 30)
    assert tokens.minus(Tokens(7, 30), Tokens(3, 10)) == Tokens(4, 20)
    assert tokens.minus(Tokens(1, 5), Tokens(3, 2)) == Tokens(0, 3)


@pytest.mark.parametrize(
    "number, text",
    [
        (0, "0"),
        (950, "950"),
        (1000, "1k"),
        (63_800, "64k"),
        (999_499, "999k"),
        (999_600, "1M"),
        (1_240_000, "1.2M"),
        (12_000_000, "12M"),
    ],
)
def test_short(number, text):
    assert tokens.short(number) == text


def test_only_what_was_added_is_read(tmp_path):
    file = tmp_path / "lines"
    file.write_bytes(b"one\ntwo\nthr")
    lines = NewLines(file)
    assert list(lines.read()) == [b"one\n", b"two\n"]
    assert list(lines.read()) == []
    with open(file, "ab") as handle:
        handle.write(b"ee\nfour")
    assert list(lines.read()) == [b"three\n"]
    # At the end, the last line needs no newline.
    assert list(lines.read(ended=True)) == [b"four"]


def test_a_file_that_was_replaced_by_a_shorter_one_is_read_again(tmp_path):
    file = tmp_path / "lines"
    file.write_bytes(b"one\ntwo\n")
    lines = NewLines(file)
    list(lines.read())
    file.write_bytes(b"new\n")
    assert list(lines.read()) == [b"new\n"]


def test_a_file_that_was_replaced_by_a_longer_one_is_read_again(tmp_path):
    file = tmp_path / "lines"
    file.write_bytes(b"one\n")
    lines = NewLines(file)
    list(lines.read())
    other = tmp_path / "other"
    other.write_bytes(b"new\nlonger\n")
    os.replace(other, file)
    assert list(lines.read()) == [b"new\n", b"longer\n"]
    assert list(lines.read()) == []


def test_numbers_that_no_agent_can_reach_are_an_unknown_form():
    assert tokens.numbers({"a": tokens.LIMIT}, ["a"]) == [tokens.LIMIT]
    for odd in (tokens.LIMIT + 1, 10**30, -1, True, 1.5, "1", None):
        with pytest.raises(ValueError, match="form"):
            tokens.numbers({"a": odd}, ["a"])
    for much in (Tokens(tokens.LIMIT, 0), Tokens(0, tokens.LIMIT)):
        assert tokens.add([much]) == much
        with pytest.raises(ValueError, match="form"):
            tokens.add([much, Tokens(1, 1)])


def test_a_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        list(NewLines(tmp_path / "gone").read())
