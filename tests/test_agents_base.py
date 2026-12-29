import json
from dataclasses import asdict, fields
from pathlib import Path

import pytest
from conftest import make_project

from retep import agents  # noqa: F401  (registers the built-in agents)
from retep import claude_cli, codex_cli, eli5, pythonchoice
from retep.agents import base
from retep.agents.base import REPORT_SCHEMA, Agent
from retep.agents.output import parse_report
from retep.models import PROFILES, Report

OLD = {"outcome": "done", "summary": "Awaited flush().", "requested_profile": None, "reason": None}
NEW = {
    **OLD,
    "did": "Fixed the export",
    "eli5": "It saves every picture now.",
    "decisions": [{"what": "Wait for the last picture", "why": "It got lost before."}],
}
RESULT = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["findings"],
    "additionalProperties": False,
}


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
    # result is only asked of an agent when a schema for it is given.
    assert names[-1] == "result"
    for schema, expected in [(REPORT_SCHEMA, names[:-1]), (base.report_schema(RESULT), names)]:
        assert schema["required"] == expected
        assert list(schema["properties"]) == expected
        assert schema["additionalProperties"] is False
    assert base.report_schema() == REPORT_SCHEMA
    assert base.report_schema(RESULT)["properties"]["result"] == RESULT
    properties = REPORT_SCHEMA["properties"]
    assert properties["requested_profile"]["enum"] == [*PROFILES, None]
    for name in ["requested_profile", "reason"]:
        assert "null" in properties[name]["type"]
    assert list(asdict(Report("done", "Did it.", None, None))) == names


def test_every_object_in_the_schema_is_strict():
    waiting = [base.report_schema(RESULT)]
    objects = 0
    while waiting:
        schema = waiting.pop()
        if schema["type"] == "object":
            objects += 1
            assert schema["additionalProperties"] is False
            assert schema["required"] == list(schema["properties"])
            waiting.extend(schema["properties"].values())
        if schema["type"] == "array":
            waiting.append(schema["items"])
    # The report, a decision, the result and a finding.
    assert objects == 4


def test_a_report_with_an_explanation_is_read():
    report = parse_report(dict(NEW))
    assert (report.did, report.eli5) == ("Fixed the export", "It saves every picture now.")
    assert report.decisions == NEW["decisions"]
    assert report.result is None


def test_a_report_of_the_old_form_is_still_read():
    report = parse_report(dict(OLD))
    assert report == Report("done", "Awaited flush().", None, None)
    assert (report.did, report.eli5, report.decisions, report.result) == ("", "", [], None)


@pytest.mark.parametrize(
    "data",
    [
        {**OLD, "did": "Fixed it"},
        {**NEW, "extra": "x"},
        {**NEW, "did": None},
        {**NEW, "eli5": 1},
        {**NEW, "decisions": None},
        {**NEW, "decisions": ["Waited"]},
        {**NEW, "decisions": [{"what": "Wait", "why": 1}]},
        {**NEW, "decisions": [{"what": "Wait", "why": "Lost.", "who": "me"}]},
        {**NEW, "result": ["x"]},
        {**OLD, "result": {}},
    ],
)
def test_a_report_of_neither_form_is_invalid(data):
    assert parse_report(data) is None


def test_a_long_label_is_cut_to_five_words():
    report = parse_report({**NEW, "did": "one two  three\nfour five six"})
    assert report.did == "one two three four five"


def test_only_five_decisions_are_kept():
    decisions = []
    for number in range(7):
        decisions.append({"what": f"choice {number}", "why": "because"})
    report = parse_report({**NEW, "decisions": decisions})
    assert report.decisions == decisions[:5]


def test_a_decision_without_a_reason_makes_the_report_invalid():
    assert parse_report({**NEW, "decisions": [{"what": "Wait for the last picture"}]}) is None


def test_a_result_is_kept_as_it_came():
    result = {"findings": [{"text": "One.", "line": 3, "sure": True, "file": None}]}
    assert parse_report({**NEW, "result": result}).result == result
    assert parse_report({**NEW, "result": None}).result is None


def test_secrets_are_redacted_in_every_new_field():
    secret = "ghp_" + "a" * 36
    data = {
        **NEW,
        "did": f"Removed {secret}",
        "eli5": f"The key {secret} is gone. \ud800",
        "decisions": [{"what": f"Drop {secret}", "why": f"{secret} leaked."}],
        "result": {"findings": [{"text": secret, secret: [[f"see {secret} \ud800"]]}]},
    }
    report = parse_report(data)
    kept = json.dumps(asdict(report), ensure_ascii=False)
    assert secret not in kept
    assert kept.count("[redacted]") == 7
    # Half a character, which the database would refuse, is gone too.
    kept.encode("utf-8")


def test_the_rules_reach_the_agent():
    assert eli5.RULES in base.build_prompt("x", make_project(Path("/app")), [])
    folder = make_project(Path("/notes"), kind="folder")
    assert eli5.RULES in base.build_prompt("x", folder, [])


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_an_agent_is_told_the_python_of_the_folder_it_works_in(monkeypatch, tmp_path, name):
    asked = []

    def choose(folder):
        asked.append(folder)
        return "cpython-macos-aarch64"

    monkeypatch.delenv("UV_PYTHON", raising=False)
    monkeypatch.setattr(pythonchoice, "uv_python", choose)
    monkeypatch.setattr(codex_cli, "find_codex", lambda: Path("/x/codex"))
    monkeypatch.setattr(claude_cli, "find_claude", lambda: Path("/x/claude"))
    monkeypatch.setattr(claude_cli, "version_problem", lambda path: None)
    schema = tmp_path / "schema.json"
    schema.write_text("{}")
    request = base.LaunchRequest(
        workspace=tmp_path,
        temporary=Path("/tmp/retep-test"),
        common_dir=tmp_path / ".git",
        profile="edit",
        schema=schema,
        session_id=None,
        denied=[],
        mark=tmp_path,
    )
    environment = base.get_agent(name).launch(request).environment
    assert environment["UV_PYTHON"] == "cpython-macos-aarch64"
    assert asked == [tmp_path.resolve()]


def test_only_claude_needs_a_repository():
    assert base.get_agent("claude").needs_repository is True
    assert base.get_agent("codex").needs_repository is False
