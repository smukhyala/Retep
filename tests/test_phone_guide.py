"""docs/phone.md must match the commands and the file format as built."""

import re
from pathlib import Path

from retep.commands import COMMANDS
from retep.inboxfile import Cancel, Submit, parse

DOCS = Path(__file__).parent.parent
GUIDE = (DOCS / "docs" / "phone.md").read_text(encoding="utf-8")


def test_example_job_files_are_what_retep_reads():
    submit, cancel = re.findall(r"```json\n(.*?)\n```", GUIDE, re.DOTALL)
    order = parse(submit)
    assert type(order) is Submit
    assert order.request.project == "engine"
    assert order.request.prompt == 'List the "slow" tests'
    assert order.request.profile == "read"
    # The second one cancels the first.
    assert parse(cancel) == Cancel("20270105-092210-730458", order.id)


def test_the_dictionary_to_build_makes_the_example():
    keys = re.findall(r"^ +\| `(\w+)` \|", GUIDE, re.MULTILINE)
    assert keys == ["version", "id", "action", "project", "prompt", "profile"]


def test_every_command_named_exists():
    text = GUIDE + (DOCS / "README.md").read_text(encoding="utf-8")
    names = re.findall(r"uv run retep ([a-z]+)", text)
    assert len(names) > 20
    for name in names:
        assert name in COMMANDS
