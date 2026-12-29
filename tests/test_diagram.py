"""Tests for the picture of who works on what."""

import pytest
from rich.cells import cell_len
from watch_snapshots import agent, snapshot, team

from retep import diagram, home

TEAM = """\
                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
 ● Orchestrator ───┤                 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    │                 │      codex        claude
                   ╰──▶ ● Worker 2 ──╯
                          codex · 27k"""
TREE = """\
● Orchestrator  claude  split the job in two  22k
├─◐ Worker 1    codex   fixing the export     64k
├─● Worker 2    codex   rewrote the notes     27k
└─○ Tester      codex   waiting               -
  └─○ Reviewer  claude  waiting               -"""
FIVE = """\
● Orchestrator  claude  split the job in two  22k
├─◐ Worker 1    codex   fixing the export     64k
├─● Worker 2    codex   rewrote the notes     27k
├─● Worker 3    codex   rewrote the notes     27k
├─● Worker 4    codex   rewrote the notes     27k
├─● Worker 5    codex   rewrote the notes     27k
└─○ Tester      codex   waiting               -
  └─○ Reviewer  claude  waiting               -"""


def plain(shown, width=80, chosen=None):
    text = diagram.draw(shown, width, chosen).plain
    for line in text.split("\n"):
        assert cell_len(line) <= width
        assert line == line.rstrip()
    return text


def styles(text):
    found = ""
    for span in text.spans:
        found += f"{span.style} "
    return found


def is_tree(text):
    return "▶" not in text


def test_a_team_as_a_graph():
    assert plain(team()) == TEAM


def test_a_team_as_a_tree():
    assert plain(team(), 60) == TREE
    assert plain(team(), 79) == TREE


def test_five_workers_are_a_tree():
    assert plain(team(5), 120) == FIVE


def test_one_agent():
    shown = snapshot([agent(1, new_tokens=24_000, label="Fix the tests")])
    assert plain(shown) == " ◐ Agent ──▶ ○ You\n   codex · 24k"
    assert plain(shown, 60) == "◐ Agent  codex  Fix the tests  24k"
    shown["agents"][0]["state"] = "done"
    assert plain(shown) == " ● Agent ──▶ ○ You\n   codex · 24k"


def test_one_worker_is_a_line():
    assert plain(team(1)) == (
        " ● Orchestrator ──▶ ◐ Worker 1 ──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You\n"
        "   claude · 22k       codex · 64k    codex        claude"
    )


def test_three_and_four_workers():
    assert plain(team(3)) == """\
                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
                   │                 │
 ● Orchestrator ───┼──▶ ● Worker 2 ──┼──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    │      codex · 27k│      codex        claude
                   │                 │
                   ╰──▶ ● Worker 3 ──╯
                          codex · 27k"""
    assert plain(team(4)) == """\
                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
                   │                 │
                   ├──▶ ● Worker 2 ──┤
                   │      codex · 27k│
 ● Orchestrator ───┤                 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    ├──▶ ● Worker 3 ──┤      codex        claude
                   │      codex · 27k│
                   │                 │
                   ╰──▶ ● Worker 4 ──╯
                          codex · 27k"""


def test_without_links_the_roles_decide():
    shown = team()
    shown["links"] = []
    shown["agents"].reverse()
    text = plain(shown)
    assert text.index("Orchestrator") < text.index("Tester") < text.index("Reviewer") < text.index("You")
    assert "┤                 ├──▶ ○ Tester" in text
    assert plain(shown, 60).split("\n")[-2:] == TREE.split("\n")[-2:]


def test_links_come_before_roles():
    shown = team(1)
    shown["links"] = [["a0", "a8"], ["a8", "a1"], ["a1", "a9"]]
    text = plain(shown)
    assert text.index("Orchestrator") < text.index("Tester") < text.index("Worker 1") < text.index("Reviewer")


def test_a_team_that_is_not_complete_yet():
    shown = team()
    shown["agents"] = shown["agents"][:3]
    shown["links"] = [["a0", "a1"], ["a0", "a2"]]
    assert " ● Orchestrator ───┤                 ├──▶ ○ You" in plain(shown).split("\n")


@pytest.mark.parametrize(
    "links",
    [
        [["a0", "a1"], ["a1", "a0"]],
        [["a1", "a1"]],
        [["a0", "a1"], ["a1", "a8"], ["a8", "a9"], ["a9", "a1"]],
        [["a0", "gone"], ["gone", "a1"]],
        [["a0", "a1"], ["a1", "a2"], ["a2", "a8"], ["a8", "a9"]],
        [["a0", "a1"], ["a0", "a2"], ["a1", "a8"], ["a8", "a9"]],
        [["a0", "a1"]],
    ],
    ids=["cycle", "self", "later cycle", "missing", "between workers", "loose end", "loose agents"],
)
@pytest.mark.parametrize("width", [40, 80, 120])
def test_what_cannot_be_drawn_plainly_is_a_tree(links, width):
    shown = team()
    shown["links"] = links
    text = plain(shown, width)
    assert is_tree(text)
    assert len(text.split("\n")) == 5
    for name in ("Orchestrator", "Worker 1", "Worker 2", "Tester", "Reviewer"):
        assert text.count(name) == 1


def test_a_worker_that_waits_for_another_stands_below_it():
    shown = team()
    shown["links"] = [["a0", "a1"], ["a1", "a2"], ["a2", "a8"], ["a8", "a9"]]
    assert plain(shown, 60).split("\n")[1].startswith("└─◐ Worker 1")
    assert plain(shown, 60).split("\n")[2].startswith("  └─● Worker 2")


def test_agents_without_roles_or_links_are_a_list():
    shown = snapshot([agent(1, name="One"), agent(2, name="Two")])
    assert plain(shown) == "◐ One  codex  working  counting\n◐ Two  codex  working  counting"


def test_agents_with_the_same_id_both_show():
    text = plain(snapshot([agent(1, name="One"), agent(1, name="Two")], [["a1", "a1"]]))
    assert text.count("One") == 1
    assert text.count("Two") == 1


def test_a_long_chain_stays_readable():
    agents = []
    links = []
    for number in range(30):
        agents.append(agent(number, name=f"N{number}."))
        if number:
            links.append([f"a{number - 1}", f"a{number}"])
    lines = plain(snapshot(agents, links), 40).split("\n")
    assert len(lines) == 30
    assert lines[29].startswith("◐ N29.")


def test_no_agents():
    assert plain(snapshot([])) == ""


@pytest.mark.parametrize("width", [40, 60, 80, 120])
@pytest.mark.parametrize("workers", [1, 2, 3, 4, 5, 9])
@pytest.mark.parametrize("tokens", [None, 999, 999_999, 1_200_000])
@pytest.mark.parametrize("chosen", [None, "a1"])
def test_no_line_is_wider_than_the_window(width, workers, tokens, chosen):
    shown = team(workers)
    for member in shown["agents"]:
        member["new_tokens"] = tokens
        if member["role"] == "worker":
            member["fix"] = 1
    text = plain(shown, width, chosen)
    for member in shown["agents"]:
        assert text.count(member["name"]) == 1
    assert text.count("fix 1 of 2") == workers


def test_a_narrow_tree_shortens_labels_first_and_then_hides_them():
    assert plain(team(), 44) == """\
● Orchestrator  claude  split the job…   22k
├─◐ Worker 1    codex   fixing the exp…  64k
├─● Worker 2    codex   rewrote the no…  27k
└─○ Tester      codex   waiting          -
  └─○ Reviewer  claude  waiting          -"""
    shown = team()
    shown["agents"][1]["new_tokens"] = None
    assert plain(shown, 40) == """\
● Orchestrator  claude  22k
├─◐ Worker 1    codex   counting
├─● Worker 2    codex   27k
└─○ Tester      codex   -
  └─○ Reviewer  claude  -"""


def test_shapes_say_the_state():
    shapes = {"waiting": "○", "working": "◐", "done": "●", "failed": "✕", "needs_you": "!"}
    for state, shape in shapes.items():
        shown = snapshot([agent(1, state)])
        assert plain(shown).startswith(f" {shape} Agent ")
        assert plain(shown, 60).startswith(f"{shape} Agent ")


def test_you_are_marked_when_you_are_needed():
    assert "▶ ! You" in plain(snapshot([agent(1, "needs_you")], state="needs_you"))
    assert "▶ ○ You" in plain(snapshot([agent(1, "done")], state="done"))


def test_trouble_has_its_own_colors():
    colors = {"done": home.ACCENT, "working": home.ACCENT, "failed": home.TROUBLE, "needs_you": home.NEEDS}
    for state, color in colors.items():
        for width in (60, 80):
            text = diagram.draw(snapshot([agent(1, state)]), width, None)
            assert color in styles(text)
    text = diagram.draw(snapshot([agent(1, "waiting")]), 80, None)
    assert "#" not in styles(text)


def test_a_fix_is_named():
    shown = team()
    shown["agents"][1]["fix"] = 1
    lines = plain(shown).split("\n")
    assert lines[2] == " ● Orchestrator ───┤      fix 1 of 2 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You"
    assert "fix" not in "".join(lines[:2] + lines[3:])
    lines = plain(shown, 60).split("\n")
    assert lines[1].startswith("├─◐ Worker 1 · fix 1 of 2  codex ")
    assert "fix 1 of 2" in plain(shown, 40).split("\n")[1]


@pytest.mark.parametrize(
    ("state", "tokens", "word"),
    [
        ("waiting", None, "-"),
        ("working", None, "counting"),
        ("done", None, "not counted"),
        ("failed", None, "not counted"),
        ("needs_you", None, "not counted"),
        ("waiting", 999, "999"),
        ("done", 0, "0"),
        ("done", 1000, "1k"),
        ("done", 1_200_000, "1.2M"),
    ],
)
def test_the_tokens_of_an_agent(state, tokens, word):
    shown = snapshot([agent(1, state, new_tokens=tokens)])
    assert plain(shown, 60).endswith("  " + word)
    detail = plain(shown).split("\n")[1]
    assert detail == ("   codex" if word == "-" else f"   codex · {word}")


def test_the_chosen_agent_is_marked_and_moves_nothing():
    assert plain(team(), 80, "a1") == TEAM.replace(" ◐ Worker 1 ", "[◐ Worker 1]")
    assert plain(team(), 80, "a0") == TEAM.replace(" ● Orchestrator ", "[● Orchestrator]")
    lines = plain(team(), 60, "a2").split("\n")
    expected = []
    for line in TREE.split("\n"):
        expected.append(("▸ " if "Worker 2" in line else "  ") + line)
    assert lines == expected
    assert plain(team(), 60, "gone") == TREE


def test_control_characters_and_long_words():
    shown = team()
    shown["agents"][1].update(
        name="Wor\x1b[31mker\n1", agent="co\u202edex", label="fix\x07ing\n" + "x" * 500, fix=1
    )
    for width in (40, 60, 80, 120):
        text = plain(shown, width)
        assert "\x1b" not in text
        assert "\x07" not in text
        assert "\u202e" not in text
        assert len(text.split("\n")) in (5, 6)
        assert "Tester" in text
    shown["agents"][1].update(name="n" * 500, agent="v" * 500)
    for width in (40, 60, 80, 120):
        assert "Tester" in plain(shown, width)


@pytest.mark.parametrize("width", [30, 40])
def test_a_narrow_tree_cuts_the_name_before_the_fix(width):
    shown = team()
    shown["agents"][1].update(name="Worker of the exports", fix=1)
    line = plain(shown, width, "a1").split("\n")[1]
    assert "Work" in line and "… · fix 1 of 2" in line
    assert line.endswith("64k")


def test_wide_and_invisible_characters_shift_no_column():
    shown = team()
    # A joiner between letters shows nothing, but is measured as if it took the next one away.
    for name in ("Worke\u0301r 1", "W\u200do\u200drker 1", "W\u200corker 1", "作業者 1"):
        shown["agents"][1]["name"] = name
        lines = plain(shown).split("\n")
        bar = lines[0].index("╮")
        assert cell_len(lines[0][:bar].replace("\u200d", "")) == 37, ascii(name)
        assert "\u200d" not in lines[0]
        tree = plain(shown, 60).split("\n")
        assert cell_len(tree[1][: tree[1].index("codex")]) == 16
    shown["agents"][1].update(name="Worker 1", label="日本語" * 30)
    line = plain(shown, 60).split("\n")[1]
    assert line.endswith("…   64k") or line.endswith("…  64k")
    assert " " not in line[line.index("日") : line.index("…")]


@pytest.mark.parametrize("width", [1, 2, 10, 39])
def test_a_tiny_window_is_no_error(width):
    assert len(plain(team(), width, "a1").split("\n")) == 5


def test_the_order_is_that_of_the_picture():
    shown = team()
    shown["agents"].reverse()
    for width in (60, 80):
        assert diagram.order(shown, width) == ["a0", "a2", "a1", "a8", "a9"]
    # Where the first worker has a tester of its own, the tree goes down before it goes on.
    shown["agents"] = [agent(0), agent(1), agent(2), agent(3)]
    shown["links"] = [["a0", "a1"], ["a0", "a2"], ["a1", "a3"]]
    assert diagram.order(shown, 60) == ["a0", "a1", "a3", "a2"]
    assert diagram.order(snapshot([]), 80) == []


def test_drawing_changes_nothing():
    shown = team()
    diagram.draw(shown, 80, "a1")
    diagram.draw(shown, 60, None)
    assert shown == team()


def test_every_program_that_worked_on_an_agent_stands_beside_its_tokens():
    one = agent(1, "done", agent="codex", programs=["codex", "claude"], new_tokens=90_000)
    assert plain(snapshot([one])) == " ● Agent ──▶ ○ You\n   codex + claude · 90k"
    assert plain(snapshot([one]), 60) == "● Agent  codex + claude  done  90k"
    shown = team()
    for member in shown["agents"]:
        member["programs"] = ["codex", "claude"]
    text = plain(shown, 120)
    assert "codex + claude · 64k" in text and not is_tree(text)
    # plain checks that it fits.
    assert "codex + claude" in plain(shown, 80)


def test_a_snapshot_of_an_older_daemon_is_drawn():
    one = agent(1, "failed", new_tokens=5)
    del one["programs"], one["word"]
    assert plain(snapshot([one]), 60) == "✕ Agent  codex  failed  5"


@pytest.mark.parametrize("state", ["working", "failed"])
def test_a_number_that_is_missing_does_not_cost_the_graph(state):
    """The words for it are wider than any number, and stand in the total and in the tree too."""
    shown = team()
    for member in shown["agents"]:
        if member["state"] != "waiting":
            member.update(new_tokens=None, state=state)
    text = plain(shown)
    assert not is_tree(text) and "count" not in text
    assert "count" in plain(shown, 60)
    # Where there is room, the graph has them.
    assert "count" in plain(shown, 120) and not is_tree(plain(shown, 120))
