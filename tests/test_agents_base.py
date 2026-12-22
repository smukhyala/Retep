from dataclasses import asdict, fields

import pytest

from retep import agents  # noqa: F401  (registers the built-in agents)
from retep.agents import base
from retep.agents.base import REPORT_SCHEMA, Agent
from retep.models import PROFILES, Report


def test_codex_is_registered():
    assert base.get_agent("codex").name == "codex"


def test_registered_agent_is_returned_and_its_name_is_unique(fake_agent):
    assert base.get_agent("fake") is fake_agent
    with pytest.raises(ValueError):
        base.register(fake_agent)


def test_only_an_agent_that_says_so_is_confined(fake_agent):
    assert base.get_agent("codex").confined is True
    assert fake_agent.confined is False


def test_unknown_agent_is_an_error():
    with pytest.raises(ValueError, match="nope"):
        base.get_agent("nope")


def test_agent_must_implement_every_method():
    with pytest.raises(TypeError):
        Agent()


def test_report_schema_requires_exactly_the_fields_of_a_report():
    names = []
    for item in fields(Report):
        names.append(item.name)
    assert REPORT_SCHEMA["required"] == names
    assert list(REPORT_SCHEMA["properties"]) == names
    assert REPORT_SCHEMA["additionalProperties"] is False
    properties = REPORT_SCHEMA["properties"]
    assert properties["requested_profile"]["enum"] == [*PROFILES, None]
    for name in ["requested_profile", "reason"]:
        assert "null" in properties[name]["type"]
    assert list(asdict(Report("done", "Did it.", None, None))) == names
