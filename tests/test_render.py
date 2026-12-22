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
        "moved": {},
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
            {"name": "codex", "pid": 41, "started_at": NOW - 480, "folder": "/x/Baleen", "agent": "codex"},
            project_id="p2",
        )
    ]
    view = status_view(active=[project("meshcam", facts)], quiet=["cortex", "mirn"], running=running)

    text = show(render_status(view, NOW), width=150)

    assert "Retep · 21 Dec 20:41 · facts from 2 min ago" in text
    assert text.index("RUNNING") < text.index("ACTIVE PROJECTS") < text.index("QUIET (2)")
    assert "Baleen" in text and "codex · 6 min" in text
    assert "main · clean · last commit 2 days ago · 290 worktrees, 3 active, 1 with changes, 1 could not be checked" in text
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
        head(dirty=2, unpushed=1, branch="(detached)"),
        fact("git.commit", {"subject": "Start", "at": NOW - 20 * DAY}),
    ]
    folder_facts = [
        fact("session.recent", {"agent": "claude", "folder": "/x/notes", "at": NOW - 3600}),
        fact("files.recent", {"path": "a.py", "at": NOW - 30}),
        fact("files.output", {"path": "logs/run.log", "at": NOW - 7200, "size": 10}),
        fact("files.truncated", {"limit": 20000}),
    ]
    view = status_view(active=[project("meshcam", git_facts), project("notes", folder_facts, kind="folder"), project("bare", [], kind="folder")])

    text = show(render_status(view, NOW))

    assert "(detached) · 2 uncommitted · 1 unpushed · last commit 1 Dec" in text
    assert "last activity 2 days ago" in text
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


def test_inferred_section_is_separate_and_labelled():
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


def test_empty_explanation():
    empty = show(render_explanation({"statements": [], "error": None}, status_view()))

    assert "Nothing to add." in empty


def test_missing_projects_come_with_an_offer_to_relink():
    plain = show(render_status(status_view(missing=["legara"]), NOW), width=200)
    view = status_view(missing=["old app"], moved={"old app": "/x/new app"})
    matched = show(render_status(view, NOW), width=200)

    assert "retep projects relink <name> <new path>" in plain
    assert "old app may now be /x/new app" in matched
    assert "retep projects relink 'old app' '/x/new app'" in matched


def test_facts_that_were_not_renewed_show_their_age():
    old = head(worktrees=0)
    old["observed_at"] = NOW - 3 * DAY
    task = fact("docs.task", {"text": "Write", "file": "TASKS.md", "line": 1})
    error = {"collector": "git", "project_id": "p1", "message": "timed out", "at": NOW}

    by_time = show(render_status(status_view(active=[project("meshcam", [old, task])]), NOW))
    recent = head(worktrees=0)
    recent["observed_at"] = NOW - 600
    view = status_view(active=[project("meshcam", [recent, task])], errors=[error])
    by_error = show(render_status(view, NOW))
    fresh = show(render_status(status_view(active=[project("meshcam", [head(), task])]), NOW))

    assert "main · clean (as of 3 days ago)" in by_time
    assert "main · clean (as of 10 min ago)" in by_error
    assert by_time.count("as of") == 1 and by_error.count("as of") == 1
    assert "as of" not in fresh


def test_running_time_ends_when_the_process_was_last_seen():
    value = {"name": "codex", "started_at": NOW - 3 * DAY - 360, "agent": "codex"}
    seen = fact("process.running", value)
    seen["observed_at"] = NOW - 3 * DAY

    text = show(render_status(status_view(running=[seen], refreshed_at=NOW - 3 * DAY), NOW))

    assert "codex · 6 min (as of 3 days ago)" in text


def test_future_times_are_shown_as_dates():
    facts = [fact("git.commit", {"subject": "Later", "at": NOW + 400 * DAY})]
    text = show(render_status(status_view(active=[project("meshcam", facts)]), NOW))
    assert "last commit 25 Jan 2028" in text


def test_same_named_processes_of_a_project_share_a_row():
    running = []
    for number, (name, agent, minutes, owner) in enumerate(
        [
            ("node", None, 10, "p1"),
            ("codex", "codex", 5, "p1"),
            ("node", None, 182, "p1"),
            ("node", None, 20, "p2"),
            ("2.1.354", "claude", 7, "p1"),
            ("2.1.355", "claude", 9, "p1"),
        ]
    ):
        value = {"name": name, "started_at": NOW - minutes * 60, "agent": agent}
        running.append(fact("process.running", value, project_id=owner, number=number))

    text = show(render_status(status_view(running=running), NOW))

    rows = []
    for line in text.split("RUNNING")[1].splitlines():
        if line.strip():
            rows.append(line.split())
    assert rows == [
        ["meshcam", "node", "×2", "·", "3", "hours"],
        ["meshcam", "codex", "·", "3", "min"],
        ["Baleen", "node", "·", "18", "min"],
        ["meshcam", "claude", "×2", "·", "7", "min"],
    ]


def waiting_job(job_id, state, **changes):
    result = {
        "id": job_id,
        "project_id": "p2",
        "project_name": "Baleen",
        "prompt": "Fix the seams\nand more",
        "agent": "codex",
        "state": state,
        "created_at": NOW - 3 * DAY,
        "report": None,
    }
    result.update(changes)
    return result


def test_status_shows_needs_you_and_running_jobs():
    asks = {"outcome": "needs_approval", "summary": "s", "requested_profile": "edit+network", "reason": "to install a package"}
    yours = {"outcome": "needs_approval", "summary": "s", "requested_profile": None, "reason": "push the branch"}
    jobs = [
        waiting_job("7f3a01", "needs_approval", report=asks, project_id="p1", project_name="old name"),
        waiting_job("22bb02", "needs_approval", report=yours),
        waiting_job("33cc03", "interrupted"),
        waiting_job("81c004", "running"),
        waiting_job("99dd05", "queued"),
    ]
    value = {"name": "node", "started_at": NOW - 600, "agent": None}
    view = status_view(
        jobs=jobs,
        job_attempts={"81c004": {"agent": "claude", "started_at": NOW - 360}},
        running=[fact("process.running", value)],
        active=[project("meshcam", [head()])],
    )

    text = show(render_status(view, NOW), width=150)

    assert text.index("NEEDS YOU") < text.index("RUNNING") < text.index("ACTIVE PROJECTS")
    needs, running = text.split("RUNNING")
    running = running.split("ACTIVE PROJECTS")[0]
    assert needs.index("7f3a01") < needs.index("22bb02") < needs.index("33cc03")
    assert "job 7f3a01  meshcam" in needs and "old name" not in text
    assert "wants network access: to install a package" in needs
    assert "needs you: push the branch" in needs
    assert "retep jobs <id>" in needs
    assert "interrupted · Fix the seams" in needs and "and more" not in text
    assert running.index("81c004") < running.index("99dd05") < running.index("node")
    assert "claude · 6 min · Fix the seams" in running
    assert "codex · queued · Fix the seams" in running


def test_job_text_in_status_is_escaped():
    nasty = "[red]x\x1b[2J\x07[/]"
    asks = {"outcome": "needs_approval", "summary": nasty, "requested_profile": nasty, "reason": nasty}
    jobs = [
        waiting_job("7f3a01", "needs_approval", report=asks, project_id="gone", project_name=nasty),
        waiting_job("81c004", "running", agent=nasty, prompt=nasty),
    ]

    text = show(render_status(status_view(jobs=jobs), NOW), width=300)

    assert text.count("[red]x[2J[/]") == 5
    assert "\x1b" not in text and "\x07" not in text


def test_newer_commit_on_another_branch_is_shown_with_its_branch():
    facts = [
        head(worktrees=4, active=4),
        fact("git.commit", {"subject": "Plan", "at": NOW - 12 * 3600}),
        fact("git.latest", {"subject": "Merge phone", "at": NOW - 5 * 3600, "branch": "feat/claude"}),
    ]
    text = show(render_status(status_view(active=[project("Retep", facts)]), NOW), width=150)
    assert "main · clean · last commit 5 hours ago on feat/claude · 4 worktrees, 4 active" in text
    assert 'latest commit: "Merge phone"' in text
    assert "Plan" not in text


def test_newer_commit_on_no_branch_says_so():
    facts = [head(), fact("git.latest", {"subject": "Loose", "at": NOW - 3600, "branch": None})]
    text = show(render_status(status_view(active=[project("Retep", facts)]), NOW), width=150)
    assert "last commit 1 hour ago on no branch" in text


def test_latest_commit_of_the_main_folder_names_no_other_branch():
    facts = [
        head(),
        fact("git.commit", {"subject": "Plan", "at": NOW - 3600}),
        fact("git.latest", {"subject": "Plan", "at": NOW - 3600, "branch": "copy"}),
    ]
    text = show(render_status(status_view(active=[project("Retep", facts)]), NOW), width=150)
    assert "last commit 1 hour ago" in text and "copy" not in text
