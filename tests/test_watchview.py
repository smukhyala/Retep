"""Tests for the view of one job: recap, picture, chosen agent, tokens and next command."""

import io

import pytest
from rich.cells import cell_len
from rich.console import Console
from watch_snapshots import agent, snapshot, team

from retep import watchview

PLANS = [
    {
        "agent": "claude", "plan": "max", "notes": [], "error": None, "account": "",
        "windows": [
            {"name": "Session", "used": 1.0, "resets_at": None, "seconds": 18000, "resets": "", "general": True},
            {"name": "Week (all models)", "used": 3.0, "resets_at": None, "seconds": 604800, "resets": "", "general": True},
            {"name": "Week (Opus)", "used": 90.0, "resets_at": None, "seconds": 604800, "resets": "", "general": False},
        ],
    },
    {
        "agent": "codex", "plan": "pro", "notes": [], "error": None, "account": "",
        "windows": [
            {"name": "Week", "used": 2.4, "resets_at": None, "seconds": 604800, "resets": "", "general": True},
        ],
    },
]
DECISIONS = [{"what": "Wait for the last picture", "why": "It got lost before."}]


def show(shown, plans=None, width=80, chosen=None, opened=False):
    view = watchview.render(shown, plans, width, chosen, opened)
    # A console would cut what is too wide, and hide that.
    for part in view.renderables:
        for line in part.plain.split("\n"):
            assert cell_len(line) <= width
    output = io.StringIO()
    console = Console(file=output, width=width, force_terminal=False, color_system=None)
    console.print(view, crop=False)
    text = output.getvalue().removesuffix("\n")
    for line in text.split("\n"):
        assert line == line.rstrip()
    return text


def finished(**fields):
    """A finished job of one agent, whose explanation is in the recap as well."""
    values = {
        "label": "Fixed the export", "about": "It saves every picture now.",
        "decisions": DECISIONS, "summary": "Awaited flush().", "new_tokens": 64_000, "cached_tokens": 210_000,
    }
    values.update(fields)
    return snapshot(
        [agent(1, "done", **values)],
        state="done",
        headline="gardens · finished in 12 minutes",
        recap_parts=[{"text": "It saves every picture now.", "by": "codex"}],
        next={"words": "Look at the changes", "command": "review 7f3a01"},
    )


def test_the_view_has_its_parts_in_order():
    shown = team(next={"words": "Look at the changes", "command": "review 7f3a01"})
    assert show(shown, PLANS) == """\
gardens · running for 12 minutes

One worker is still fixing the export. The other has finished your notes. Next,
the tester checks both.

                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
 ● Orchestrator ───┤                 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    │                 │      codex        claude
                   ╰──▶ ● Worker 2 ──╯
                          codex · 27k

Worker 1 is fixing the export
  The export button forgets to save the last picture, like leaving before the
  printer finishes. It's teaching the button to wait.

Used so far: 113k tokens    Claude 22k    Codex 91k
Left for your whole account: Claude 97%   Codex 98%

Look at the changes: retep review 7f3a01"""


def test_a_finished_job_is_its_own_recap():
    assert show(finished()) == """\
gardens · finished in 12 minutes

  Codex: It saves every picture now.

 ● Agent ──▶ ○ You
   codex · 64k

Used: 64k tokens

Look at the changes: retep review 7f3a01"""


def test_an_agents_words_stand_apart_from_reteps():
    parts = [
        {"text": "The work could not be saved.", "by": None},
        {"text": "Only you can do this:", "by": None},
        {"text": "Log in to npm " + "again " * 20, "by": "codex"},
        {"text": "First line.\nSecond line.", "by": "codex"},
    ]
    shown = snapshot([agent(1, "needs_you")], state="needs_you", recap_parts=parts)
    lines = show(shown, width=60).split("\n")
    assert lines[2:9] == [
        "The work could not be saved. Only you can do this:",
        "  Codex: Log in to npm again again again again again again",
        "         again again again again again again again again",
        "         again again again again again again",
        "         First line.",
        "         Second line.",
        "",
    ]


def test_two_agents_in_the_recap_are_both_named():
    parts = [{"text": "One.", "by": "codex"}, {"text": "Two.", "by": "claude"}, {"text": "Three.", "by": None}]
    text = show(team(recap_parts=parts))
    assert "\n  Codex: One.\n  Claude: Two.\nThree.\n" in text


def test_an_agent_is_named_where_its_first_line_shows_nothing():
    parts = [{"text": "\x07\n\nDone.", "by": "codex"}, {"text": "\x07", "by": "claude"}]
    lines = show(team(recap_parts=parts)).split("\n")
    assert lines[2:4] == ["  Codex: Done.", ""]
    assert "Claude:" not in "".join(lines)


def test_an_agent_is_named_where_all_of_its_first_part_shows_nothing():
    parts = [{"text": "\x07", "by": "codex"}, {"text": "Done.", "by": "codex"}]
    lines = show(team(recap_parts=parts)).split("\n")
    assert lines[2:4] == ["  Codex: Done.", ""]


def test_the_chosen_agent_is_shown_instead():
    text = show(team(), chosen="a2")
    assert "[● Worker 2]" in text
    assert "\nWorker 2 · done · rewrote the notes\n" in text
    assert "Worker 1 is" not in text
    assert "\nTester · waiting\n" in show(team(), chosen="a8")


def test_who_is_shown_when_nobody_is_chosen():
    shown = team()
    shown["agents"][2].update(state="needs_you", word="needs you", label="publishing the notes")
    assert "\nWorker 2 · needs you · publishing the notes\n" in show(shown)
    assert "\nWorker 1 is fixing" in show(team(), chosen="gone")
    ended = finished()
    assert "Fixed the export" not in show(ended)
    assert "\nAgent · done · Fixed the export\n" in show(ended, chosen="a1")


@pytest.mark.parametrize("role", [None, "worker"])
def test_only_a_label_that_says_what_is_being_done_follows_is(role):
    shown = snapshot([agent(1, role=role, label="bring back the export")])
    assert "\nAgent · working · bring back the export\n" in show(shown)
    shown = snapshot([agent(1, role=role, label="fixing the export", doing=True)])
    assert "\nAgent is fixing the export\n" in show(shown)


def test_opened_shows_details():
    shown = team()
    shown["agents"][1].update(decisions=DECISIONS, summary="Awaited flush().\n\n- a.py", cached_tokens=210_000)
    closed = show(shown, chosen="a1")
    for words in ("Decisions", "flush", "re-read"):
        assert words not in closed
    assert """\
  printer finishes. It's teaching the button to wait.

  Decisions
    Wait for the last picture. It got lost before.

  In detail
    Awaited flush().

    - a.py

  Tokens: 64k new, 210k re-read

Used so far""" in show(shown, chosen="a1", opened=True)


def test_opened_says_when_tokens_are_not_known():
    shown = team()
    shown["agents"][1].update(new_tokens=None)
    assert "\n  Tokens: counting\n" in show(shown, chosen="a1", opened=True)
    assert "\n  Tokens: 27k new\n" in show(shown, chosen="a2", opened=True)
    assert "Tokens:" not in show(shown, chosen="a8", opened=True)


@pytest.mark.parametrize("opened", [False, True])
def test_nothing_is_explained_twice(opened):
    shown = finished(summary="It saves every picture now.\n")
    text = show(shown, chosen="a1", opened=opened)
    assert text.count("It saves every picture now.") == 1
    assert "In detail" not in text
    shown = team()
    shown["agents"][2].update(about="Rewrote them.", summary="Rewrote them.")
    assert show(shown, chosen="a2", opened=opened).count("Rewrote them.") == 1


@pytest.mark.parametrize(
    ("state", "tokens", "line"),
    [
        ("working", {"new": 113_000}, "Used so far: 113k tokens    Claude 22k    Codex 91k"),
        ("done", {"new": 113_000}, "Used: 113k tokens    Claude 22k    Codex 91k"),
        ("failed", {"new": 113_000}, "Used: 113k tokens    Claude 22k    Codex 91k"),
        ("needs_you", {"new": 113_000}, "Used so far: 113k tokens    Claude 22k    Codex 91k"),
        ("working", {"limit": 500_000}, "Used so far: 113k of 500k tokens    Claude 22k    Codex 91k"),
        (
            "working", {"limit": 500_000, "counted": 20_000, "by_agent": {}},
            "Used so far: 113k tokens, 20k of 500k since you said how to go on",
        ),
        ("working", {"by_agent": {"codex": 113_000}}, "Used so far: 113k tokens"),
        ("working", {"complete": False}, "Used so far: 113k tokens, still counting    Claude 22k    Codex 91k"),
        ("working", {"complete": False, "new": 0, "by_agent": {}}, "Used so far: counting"),
        ("done", {"complete": False, "new": 0, "by_agent": {}}, "Used: not counted"),
        ("done", {"complete": False}, "Used: 113k tokens, not all counted    Claude 22k    Codex 91k"),
        ("waiting", {"new": 0, "by_agent": {}}, "Used so far: 0 tokens"),
    ],
)
def test_tokens_line(state, tokens, line):
    shown = team(state=state)
    shown["tokens"].update(tokens)
    assert line in show(shown).split("\n")


def test_after_paragraphs_the_same_speaker_begins_another():
    shown = team()
    shown["recap_parts"] = [{"text": "One.\n\nTwo:\n  retep x", "by": "team"}, {"text": "Three.", "by": "team"}]
    assert "  Team: One.\n\n        Two:\n          retep x\n\n        Three.\n" in show(shown)


def test_lines_of_numbers_break_between_them():
    text = show(team(), PLANS, width=40)
    assert "\nUsed so far: 113k tokens    Claude 22k\n  Codex 91k\n" in text
    assert "\nLeft for your whole account: Claude 97%\n  Codex 98%" in text


def test_a_long_line_of_numbers_is_wrapped_and_not_cut():
    shown = team()
    shown["tokens"].update(limit=1_000_000, complete=False)
    text = show(shown, width=40)
    assert "\nUsed so far: 113k of 1M tokens, still\n  counting\n  Claude 22k    Codex 91k" in text
    assert "…" not in text.split("Used so far")[1]


def test_plans_are_for_the_account():
    line = "Left for your whole account: Claude 97%   Codex 98%"
    assert line in show(team(), PLANS).split("\n")
    failed = [PLANS[0], {"agent": "codex", "windows": [], "error": "Codex is not installed."}]
    assert "Left for your whole account: Claude 97%" in show(team(), failed).split("\n")
    for plans in (None, [], failed[1:]):
        assert "whole account" not in show(team(), plans)


def test_the_next_command():
    assert "retep" not in show(team())
    shown = team(next={"words": "Look at the changes", "command": "review 7f3a01"})
    assert show(shown).endswith("\n\nLook at the changes: retep review 7f3a01")
    shown["next"] = {
        "words": "Only you can do this. Do it yourself, then", "command": 'resume 7f3a01 "<what you did>"',
    }
    assert show(shown, width=60).endswith(
        '\n\nOnly you can do this. Do it yourself, then:\n  retep resume 7f3a01 "<what you did>"'
    )


def test_control_characters_and_long_words():
    bad = "\x1b[31mred\x07\u202e " + "x" * 300 + "\r" + "日本" * 60 + "\n\x1b]0;title\x07"
    joined = "a\u200d" * 300
    shown = team(
        headline=bad,
        recap_parts=[{"text": bad, "by": None}, {"text": joined, "by": "codex"}, {"text": bad, "by": bad}],
        next={"words": bad, "command": "review 7f3a01\x1b[2J"},
    )
    shown["agents"][1].update(
        name=bad, label=bad, about=bad, summary=joined, decisions=[{"what": bad, "why": bad}],
    )
    for width in (40, 60, 80, 120):
        text = show(shown, PLANS, width, "a1", True)
        for character in ("\x1b", "\x07", "\u202e", "\r", "\u200d"):
            assert character not in text


@pytest.mark.parametrize("width", [40, 60, 80, 120])
def test_an_agents_words_never_start_a_line(width):
    shown = team(recap_parts=[{"text": "AGENT " * 60 + "\nAGENT", "by": "codex"}])
    shown["agents"][1].update(
        label="AGENT " * 60, about="AGENT " * 61, summary="AGENT " * 62 + "\nAGENT",
        decisions=[{"what": "AGENT " * 63, "why": "AGENT"}],
    )
    text = show(shown, None, width, "a1", True)
    assert "AGENT" in text
    for line in text.split("\n"):
        assert not line.startswith("AGENT")


def test_a_low_window_loses_the_end_of_the_explanations_first():
    shown = team(recap_parts=[{"text": "Recap. " * 100, "by": None}])
    shown["agents"][1].update(about="About. " * 100, summary="Detail. " * 100)

    def lines(height):
        view = watchview.render(shown, PLANS, 80, "a1", True, height)
        return "\n".join(part.plain for part in view.renderables).split("\n")

    whole = lines(None)
    assert lines(len(whole)) == whole
    cut = lines(len(whole) - 1)
    assert len(cut) == len(whole) - 1 and cut.count(watchview.MORE) == 1
    assert cut[: whole.index("  In detail")] == whole[: whole.index("  In detail")]
    for height in (18, 24, 30):
        found = lines(height)
        assert len(found) <= height
        for kept in (shown["headline"], "[◐ Worker 1]", "Used so far: 113k tokens    Claude 22k    Codex 91k"):
            assert kept in "\n".join(found)
        assert watchview.MORE in found
    assert len(lines(3)) == 3


def test_a_job_without_agents_or_a_tiny_window_is_no_error():
    assert show(snapshot([])).startswith("gardens · running")
    output = Console(file=io.StringIO(), width=5)
    output.print(watchview.render(team(), PLANS, 5, "a1", True))


def test_an_agent_has_the_word_of_its_job():
    shown = snapshot([agent(1, "failed", word="interrupted", label="Fix the tests")], state="failed")
    assert "\nAgent · interrupted · Fix the tests\n" in show(shown, chosen="a1")
    del shown["agents"][0]["word"]
    assert "\nAgent · failed · Fix the tests\n" in show(shown, chosen="a1")


def test_details_have_the_text_that_does_not_come_first():
    technical = finished(about="Awaited flush().", eli5="It saves every picture now.")
    technical["recap_parts"] = [{"text": "Awaited flush().", "by": "codex"}]
    text = show(technical, chosen="a1", opened=True)
    assert text.index("  In short\n    It saves every picture now.") < text.index("  Decisions")
    assert text.count("Awaited flush().") == 1 and "In detail" not in text
    text = show(finished(eli5="It saves every picture now."), chosen="a1", opened=True)
    assert "In short" not in text and "  In detail\n    Awaited flush()." in text
    assert "In short" not in show(finished(eli5="\x07"), chosen="a1", opened=True)


def test_a_low_window_loses_the_picture_before_the_tokens():
    shown = team(workers=4, next={"words": "Look at the changes", "command": "review 7f3a01"})
    used = "Used so far: 167k tokens    Claude 22k    Codex 145k"

    def lines(height):
        view = watchview.render(shown, PLANS, 80, None, False, height)
        return [part.plain for part in view.renderables]

    assert "▶" in "\n".join(lines(24))
    tree = "\n".join(lines(18))
    assert "▶" not in tree and "└─○ Reviewer" in tree
    for height in range(6, 40):
        found = lines(height)
        assert len(found) <= height
        assert found[0] == shown["headline"]
        assert used in found
        assert found[-1] == "Look at the changes: retep review 7f3a01"
    for height in range(9, 18):
        assert 1 <= lines(height).count(watchview.MORE) <= 2


def test_a_recap_of_one_line_gives_way_to_no_mark():
    shown = team(workers=4)
    shown["recap_parts"] = [{"text": "The work could not be saved.", "by": None}]
    found = []
    for part in watchview.render(shown, None, 80, None, False, 12).renderables:
        found.append(part.plain)
    assert "The work could not be saved." in found


def test_what_the_recap_holds_within_longer_text_is_not_told_again():
    shown = team()
    shown["agents"][1]["about"] = "It fixes the export."
    shown["recap_parts"] = [{"text": "This is stuck. Worker 1: It fixes the export. It is not tested.", "by": "team"}]
    assert show(shown, chosen="a1", opened=True).count("It fixes the export.") == 1


def test_what_an_agent_did_last_stands_below_what_it_is_for():
    shown = team()
    shown["agents"][1]["activity"] = "ran npm test\x1b[2J " + "x" * 200
    text = show(shown)
    assert text.index("teaching the button to wait") < text.index("  Last: ran npm test")
    assert "\x1b" not in text
    shown["recap_parts"].append({"text": "ran it", "by": "codex"})
    shown["agents"][1]["activity"] = "ran it"
    assert show(shown).count("ran it") == 1, "a job of one agent has it in its recap"


def test_the_details_of_an_agent_in_a_team_name_its_log():
    shown = team()
    shown["agents"][1]["has_log"] = True
    assert "  Its log: retep logs a1" in show(shown, opened=True)
    assert "Its log" not in show(shown)
    assert "Its log" not in show(shown, chosen="a8", opened=True)
