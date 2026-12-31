import hashlib
import io
import json
import re
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from retep import cli, commands, guide, portrait, repl
from retep.completion import OPTIONS, SUBCOMMANDS


def shell(*words):
    return CliRunner().invoke(cli.app, list(words))


def test_the_guide_works_before_setup_and_shows_every_topic():
    result = shell("guide", "all")
    assert result.exit_code == 0
    for topic in guide.TOPICS.values():
        assert topic.title in result.output
    short = shell("guide").output
    assert "/today" in short and "/folders add" not in short and len(short.split("\n")) < 50
    for name in guide.TOPICS:
        assert name == guide.START or "/guide " + name in short
    assert [guide.START, *guide.MORE] == list(guide.TOPICS)
    one = shell("guide", "folders").output
    assert "/folders add" in one and "/run" not in one
    assert list(json.loads(shell("guide", "jobs", "--json").output)) == ["jobs"]
    assert shell("guide", "nope").exit_code == 2


def test_every_example_is_a_command_that_exists():
    seen = set()
    for topic in guide.TOPICS.values():
        for example, _ in topic.examples:
            if example == "/" or repl._is_request(example):
                continue
            assert example.startswith("/")
            words = repl.split_line(example)
            command = words[0][1:]
            if command in ("home", "quit"):
                continue
            seen.add(command)
            assert command in commands.COMMANDS
            for word in words[1:]:
                if word.startswith("--"):
                    assert word in OPTIONS[command]
            if words[1:] == ["PuzzleEngine"]:
                continue  # Commands also take a project's name.
            if command in ("folders", "projects", "inbox", "awake", "guide", "connect") and len(words) > 1:
                assert words[1] in SUBCOMMANDS[command]
    grouped = []
    for names in guide.GROUPS.values():
        grouped.extend(names)
    assert sorted(grouped) == sorted(commands.COMMANDS)
    # Those left out are explained by /help.
    assert set(commands.COMMANDS) - seen == {"init", "daemon"}


@pytest.mark.parametrize("width", [44, 120])
def test_the_picture_fits_its_width(width):
    output = io.StringIO()
    Console(file=output, width=width, color_system=None).print(portrait.render_portrait())
    lines = output.getvalue().splitlines()
    assert len(lines) == len(portrait.TURTLE) // 2
    for row in portrait.TURTLE:
        assert len(row) == len(portrait.TURTLE[0])
    for line in lines:
        assert len(line) <= portrait.WIDTH
        assert line.rstrip() == line.ljust(portrait.WIDTH)[::-1].rstrip()


def test_help_for_one_command_explains_only_that():
    for name, command in commands.COMMANDS.items():
        output = " ".join(shell("help", name).output.split())
        assert output.startswith(f"/{name} {command.help}"), name
        for line in shell("help", name).output.splitlines():
            if line.startswith("  /"):
                assert line.split()[0] == "/" + name


def test_every_command_in_the_docs_exists():
    root = Path(__file__).parent.parent
    for name in ["README.md", "docs/commands.md", "docs/jobs.md", "docs/what-retep-touches.md"]:
        words = re.findall(r"(?<![\w/])retep +([a-z]\w*)", (root / name).read_text(encoding="utf-8"))
        assert words, name
        for word in words:
            assert word in commands.COMMANDS, f"{name}: retep {word}"


# The first owner's company and university, and the name of its Canvas. This repository is public,
# so they are not spelled out here either.
OWNERS = {"8e424db8e5664ade", "b07ec327d75c9759", "29688e5d553a1aba"}


def test_nothing_in_the_code_names_the_first_owners_places():
    found = []
    for file in sorted(Path(cli.__file__).parent.rglob("*.py")):
        for word in sorted(set(re.findall("[a-z]+", file.read_text(encoding="utf-8").lower()))):
            if hashlib.sha256(word.encode()).hexdigest()[:16] in OWNERS:
                found.append((file.name, word))
    assert found == []
