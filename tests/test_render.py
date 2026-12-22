"""Tests for the terminal layout of `retep status`."""

import io
import time

from rich.console import Console

from retep.render import render_explanation, render_status

NOW = time.mktime((2026, 12, 21, 20, 41, 0, 0, 0, -1))
DAY = 86400


def fact(kind, value, project_id="p1", number=1):
    owner = project_id
    if owner is None:
        owner = "machine"
    return {
        "id": f"{kind}:{owner}:{number}",
        "project_id": project_id,
        "collector": kind.split(".")[0],
        "kind": kind,
        "value": value,
        "source": "test",
        "observed_at": NOW - 120,
    }


def project(name, facts, last_active=NOW - 2 * DAY, kind="git"):
    return {"name": name, "kind": kind, "path": "/x/" + name, "last_active": last_active, "facts": facts}


def status_view(**changes):
    view = {
        "generated_at": NOW,
        "refreshed_at": NOW - 120,
        "refreshing": False,
        "active": [],
        "quiet": [],
        "missing": [],
        "running": [],
        "errors": [],
        "project_names": {"p1": "meshcam", "p2": "Baleen"},
    }
    view.update(changes)
    return view


def show(renderable, width=100):
    output = io.StringIO()
    console = Console(file=output, width=width, force_terminal=False, color_system=None)
    console.print(renderable)
    return output.getvalue()


def head(dirty=0, unpushed=None, worktrees=1, active=1, branch="main"):
    value = {
        "branch": branch,
        "commit": "abc1234",
        "dirty": dirty,
        "unpushed": unpushed,
        "worktrees": worktrees,
        "active_worktrees": active,
    }
    return fact("git.head", value)


def test_render_matches_expected_sections():
    facts = [
        head(worktrees=290, active=3),
        fact("git.worktree", {"path": "/x/w1", "branch": "a", "dirty": 2}, number=1),
        fact("git.worktree", {"path": "/x/w2", "branch": "b", "dirty": 0}, number=2),
        fact("git.worktree", {"path": "/x/w3", "branch": None, "dirty": None}, number=3),
        fact("git.commit", {"subject": "Older", "at": NOW - 9 * DAY}, number=1),
        fact("git.commit", {"subject": "Fix seams", "at": NOW - 2 * DAY}, number=2),
        fact("docs.task", {"text": "Write the report", "file": "TASKS.md", "line": 3}),
    ]
    running = [
        fact(
            "process.running",
            {"name": "codex", "pid": 41, "started_at": NOW - 360, "folder": "/x/Baleen", "agent": "codex"},
            project_id="p2",
        )
    ]
    view = status_view(active=[project("meshcam", facts)], quiet=["cortex", "mirn"], running=running)

    text = show(render_status(view, NOW))

    assert "Retep · 21 Dec 20:41 · facts from 2 min ago" in text
    assert text.index("RUNNING") < text.index("ACTIVE PROJECTS") < text.index("QUIET (2)")
    assert "Baleen" in text and "codex · 6 min" in text
    assert "main · clean · last commit 2 days ago · 290 worktrees, 3 active, 1 with changes" in text
    assert '"Fix seams"' in text and "Older" not in text
    assert 'next in TASKS.md: "Write the report"' in text
    assert "cortex, mirn" in text
    assert "PROBLEMS" not in text
    assert "NEEDS YOU" not in text
    assert "MISSING" not in text


def test_problems_and_missing_appear_when_present():
    errors = [
        {"collector": "git", "project_id": "p1", "message": "timed out", "at": NOW - 120},
        {"collector": "processes", "project_id": None, "message": "denied", "at": NOW - 120},
    ]
    text = show(render_status(status_view(errors=errors, missing=["legara"]), NOW))

    assert "MISSING (1)" in text and "legara" in text
    assert "PROBLEMS" in text
    assert "meshcam: git: timed out" in text
    assert "machine: processes: denied" in text


def test_state_of_the_facts_is_stated():
    before = show(render_status(status_view(refreshed_at=None), NOW))
    during = show(render_status(status_view(refreshing=True), NOW))

    assert "no facts yet" in before
    assert "refreshing" in during


def test_changes_folder_projects_and_old_dates():
    git_facts = [
        head(dirty=2, unpushed=1, branch=None),
        fact("git.commit", {"subject": "Start", "at": NOW - 20 * DAY}),
    ]
    folder_facts = [
        fact("session.recent", {"agent": "claude", "folder": "/x/notes", "at": NOW - 3600}),
        fact("files.recent", {"path": "a.py", "at": NOW - 30}),
        fact("files.output", {"path": "logs/run.log", "at": NOW - 7200, "size": 10}),
        fact("files.truncated", {"limit": 20000}),
    ]
    view = status_view(active=[project("meshcam", git_facts), project("notes", folder_facts, kind="folder")])

    text = show(render_status(view, NOW))

    assert "detached · 2 uncommitted · 1 unpushed · last commit 1 Dec" in text
    assert "claude session 1 hour ago" in text
    assert "latest change: a.py, just now" in text
    assert "latest output: logs/run.log, 2 hours ago" in text
    assert "file scan stopped at 20000 entries" in text


def test_render_escapes_markup_and_control_characters():
    nasty = "[red]x\x1b[2J\x07\x9b‮\udcff\ny[/]"
    facts = [
        head(branch=nasty),
        fact("git.commit", {"subject": nasty, "at": NOW}),
        fact("docs.task", {"text": nasty, "file": nasty, "line": 1}),
        fact("files.recent", {"path": nasty, "at": NOW}),
        fact("files.output", {"path": nasty, "at": NOW, "size": 1}),
        fact("session.recent", {"agent": nasty, "folder": "/x", "at": NOW}),
    ]
    running = [fact("process.running", {"name": nasty, "started_at": NOW, "agent": None})]
    view = status_view(
        active=[project(nasty, facts)],
        quiet=[nasty],
        missing=[nasty],
        running=running,
        errors=[{"collector": nasty, "project_id": "p1", "message": nasty, "at": NOW}],
        project_names={"p1": nasty},
    )
    result = {"statements": [{"text": nasty, "fact_ids": [nasty, "git.commit:p1:1"]}], "error": None}

    # Every field is rendered once: project, branch, commit, task and its file, session,
    # change, output, quiet, missing, running project and label, and the problem's three.
    # The explanation shows its text, the unknown citation, and the project of the known one.
    expected = [(render_status(view, NOW), 15), (render_explanation(result, view), 3)]
    for renderable, count in expected:
        text = show(renderable, width=300)
        assert text.count("[red]x[2J y[/]") == count
        for bad in ["\x1b", "\x07", "\x9b", "‮", "\udcff"]:
            assert bad not in text

    failed = show(render_explanation({"statements": [], "error": nasty}, view), width=300)
    assert "[red]x[2J y[/]" in failed and "\x1b" not in failed


def test_joined_characters_survive():
    family = "\U0001f468\u200d\U0001f469"
    view = status_view(active=[project("meshcam", [fact("git.commit", {"subject": family, "at": NOW})])])
    assert family in show(render_status(view, NOW))


def test_citations_are_short_and_named():
    view = status_view(active=[project("meshcam", [head()])])
    ids = ["git.commit:p1:1", "git.commit:p1:2", "git.head:p1:1", "docs.task:p2:4"]
    result = {"statements": [{"text": "Busy.", "fact_ids": ids}], "error": None}
    text = show(render_explanation(result, view))
    assert "based on: meshcam git.commit, meshcam git.head, Baleen docs.task\n" in text


def test_explanation_is_a_separate_inferred_section_with_citations():
    view = status_view(active=[project("meshcam", [head()])])
    result = {
        "statements": [{"text": "The tree is clean.", "fact_ids": ["git.head:p1:1", "gone:p9:1"]}],
        "error": None,
    }

    text = show(render_explanation(result, view))

    assert text.splitlines()[0].strip() == ""
    assert text.splitlines()[1].strip() == "Inferred"
    assert "The tree is clean." in text
    assert "meshcam git.head" in text and "gone:p9:1" in text
    assert "ACTIVE PROJECTS" not in text


def test_explanation_failure_and_empty_answer():
    failed = show(render_explanation({"statements": [], "error": "codex timed out"}, status_view()))
    empty = show(render_explanation({"statements": [], "error": None}, status_view()))

    assert "No summary: codex timed out" in failed
    assert "Nothing to add." in empty
