import json

import pytest

from retep.inboxfile import Cancel, InboxFileError, Submit, parse
from retep.models import JobRequest


def submit_text(**changes) -> str:
    data = {
        "version": 1,
        "id": "abcd1234",
        "action": "submit",
        "project": "app",
        "prompt": "Fix the tests",
    }
    data.update(changes)
    return json.dumps(data)


def error_of(text: str) -> InboxFileError:
    with pytest.raises(InboxFileError) as caught:
        parse(text)
    assert "\n" not in str(caught.value)
    return caught.value


def test_submit_with_only_the_required_fields():
    request = JobRequest(
        project="app", prompt="Fix the tests", origin="icloud", submission_id="icloud:abcd1234"
    )
    assert parse(submit_text()) == Submit("abcd1234", request)
    assert request.profile == "edit"


def test_submit_with_every_field():
    text = submit_text(
        version="1", profile="read", agent="codex", created_at="today", **{"from": "main"}
    )
    request = parse(text).request
    assert request.profile == "read"
    assert request.agent == "codex"
    assert request.from_ref == "main"


@pytest.mark.parametrize("empty", ["", None, "  "])
def test_empty_optional_fields_count_as_absent(empty):
    request = parse(submit_text(profile=empty, agent=empty, **{"from": empty})).request
    assert request.profile == "edit"
    assert request.agent is None
    assert request.from_ref is None


def test_space_around_a_project_is_dropped():
    assert parse(submit_text(project=" app\n")).request.project == "app"


def test_byte_order_mark_is_accepted():
    assert parse("\ufeff" + submit_text()).id == "abcd1234"


def test_cancel():
    text = json.dumps({"version": 1, "id": "cancel-01", "action": "cancel", "job": "7f3a01"})
    assert parse(text) == Cancel("cancel-01", "7f3a01")


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"version": True},
        {"version": None},
        {"action": "approve"},
        {"action": None},
        {"project": ""},
        {"project": 7},
        {"prompt": "   "},
        {"prompt": "x" * 20001},
        {"prompt": "a\u0000b"},
        {"prompt": "\ud800"},
        {"profile": "edit+network"},
        {"profile": ["read"]},
        {"agent": "--yolo"},
        {"agent": 5},
        {"from": "-x"},
        {"from": " -x"},
        {"action": "cancel"},
        {"action": "cancel", "job": ""},
    ],
)
def test_wrong_content_is_refused_under_the_id(changes):
    assert error_of(submit_text(**changes)).id == "abcd1234"


def test_longest_prompt_is_accepted():
    assert len(parse(submit_text(prompt="x" * 20000)).request.prompt) == 20000


@pytest.mark.parametrize(
    "bad", ["short", "x" * 65, "has space 1", "../../etc/passwd", "abcd1234\n", 12345678, None]
)
def test_bad_id_gives_no_id(bad):
    assert error_of(submit_text(id=bad)).id is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"version": 1, "id": "abcd',
        "[1, 2]",
        '"text"',
        "[" * 30000 + "]" * 30000,
        '{"a":' * 10000 + "1" + "}" * 10000,
        '{"version": ' + "9" * 5000 + "}",
    ],
)
def test_what_is_not_a_json_object_gives_no_id(text):
    assert error_of(text).id is None
