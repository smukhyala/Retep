"""Plans, agents and GitHub, with stand-ins for the programs that are asked."""

import io
import json
import os
import subprocess
import time

import psutil
import pytest
from rich.console import Console

from retep import agentsview, claude_cli, client, codex_cli, commands, github, launcher, skydive, usage
from retep.usage import Plan, Window

NOW = 1_800_000_000.0
DAY = 86400


def show(renderable):
    output = io.StringIO()
    Console(file=output, width=160, color_system=None).print(renderable)
    return output.getvalue()


def program(path, text):
    path.write_text("#!/usr/bin/env python3\n" + text)
    path.chmod(0o755)
    return path


def limits(used=50, **more):
    window = {"usedPercent": used, "windowDurationMins": 10080, "resetsAt": int(NOW + DAY)}
    return {"rateLimits": {"planType": "plus", "primary": window, "secondary": None, "credits": None}, **more}


def test_codex_is_asked_through_its_app_server(tmp_path, monkeypatch):
    answer = json.dumps(limits())
    codex = program(
        tmp_path / "codex",
        f"""import json, sys
for line in sys.stdin:
    asked = json.loads(line)
    print(json.dumps({{"method": "notice"}}), flush=True)
    if asked["method"] == "initialize":
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
    if asked["method"] == "account/rateLimits/read":
        print(json.dumps({{"id": 2, "result": json.loads({answer!r})}}), flush=True)
    if asked["method"] == "account/read":
        print(json.dumps({{"id": 3, "result": {{"account": {{"type": "chatgpt", "email": "me@example.com"}}}}}}), flush=True)
""",
    )
    monkeypatch.setattr(codex_cli, "find_codex", lambda: codex)
    plan = usage.CodexReader().read()
    assert plan.plan == "plus" and plan.windows == [Window("Week", 50.0, NOW + DAY, 7 * DAY)]
    assert plan.account == "me@example.com"


def test_a_program_that_fails_does_not_hide_the_other(tmp_path, monkeypatch):
    answer = json.dumps({"result": "Current week (all models): 7% used"})
    monkeypatch.setattr(codex_cli, "find_codex", lambda: program(tmp_path / "codex", "raise SystemExit(1)"))
    monkeypatch.setattr(claude_cli, "find_claude", lambda: program(tmp_path / "claude", f"print({answer!r})"))
    codex, claude = usage.read_plans()
    assert codex.error == "Codex ended without an answer." and claude.windows[0].used == 7
    monkeypatch.setattr(claude_cli, "find_claude", lambda: program(tmp_path / "claude", "print('?')"))
    assert "did not say" in usage.read_plans()[1].error
    assert commands.dispatch("usage", []) == 1


def test_claude_says_whose_plan_it_is(tmp_path, monkeypatch):
    answer = json.dumps({"result": "Current week (all models): 7% used"})
    status = json.dumps({"email": "you@example.com\x1b[2J", "subscriptionType": "max", "orgId": "ORG-ID"})
    text = f"import sys\nprint({status!r} if sys.argv[1] == 'auth' else {answer!r})"
    monkeypatch.setattr(claude_cli, "find_claude", lambda: program(tmp_path / "claude", text))
    plan = usage.ClaudeReader().read()
    assert plan.plan == "max" and "ORG-ID" not in str(plan)
    printed = show(usage.render_usage([plan], NOW))
    assert "max plan  you@example.com" in printed and "\x1b" not in printed


def test_claude_windows_are_read_from_its_text():
    plan = usage.claude_plan(
        "You are using your subscription\n\n"
        "Current session: 12% used \u00b7 resets 3pm (America/Los_Angeles)\n"
        "Current week (all models): 40% used \u00b7 day 1 of 7 \u00b7 resets Jan 1, 2027 at 7am (America/Los_Angeles)\n"
        "Current week (Fable): 90% used \u00b7 resets Jan 1, 2027 at 7:30am (America/Los_Angeles)\n"
        "  69%  Start fresh\n",
        NOW,
    )
    session, week, model = plan.windows
    assert session.general and session.name == "Session"
    assert week.resets_at == 1798815600 and model.resets_at == week.resets_at + 1800
    assert week.general and not model.general


@pytest.mark.parametrize(
    "written, hours",
    [
        # NOW is 15 January 2027, 00:00 in Los Angeles.
        ("3pm (America/Los_Angeles)", 15),
        ("12:30am (America/Los_Angeles)", 0.5),
        ("11:58pm (America/Los_Angeles)", 24 - 2 / 60),
        ("12am (America/Los_Angeles)", 0),
        ("Jan 17 at 7:30am (America/Los_Angeles)", 55.5),
        ("Jan 17, 2027 at 7am (America/Los_Angeles)", 55),
        ("soon", None),
        ("3pm (Nowhere/Land)", None),
    ],
)
def test_a_reset_is_read_as_claude_shortens_it(written, hours):
    window = usage.claude_plan(f"Current session: 12% used \u00b7 resets {written}", NOW).windows[0]
    assert window.resets == written
    assert window.resets_at == (None if hours is None else pytest.approx(NOW + hours * 3600))


def test_free_resets_are_told_without_their_ids():
    reset = {"id": "SECRET-ID", "status": "available", "expiresAt": int(NOW)}
    plan = usage.codex_plan(limits(rateLimitResetCredits={"credits": [reset, {"status": "used"}]}))
    assert len(plan.notes) == 1 and "expires" in plan.notes[0] and "SECRET-ID" not in str(plan)


def plan(agent, used, days):
    return Plan(agent, windows=[Window("Week", used, NOW + days * DAY, 7 * DAY)])


@pytest.mark.parametrize(
    "codex, claude, start",
    [
        ((50, 1), (0, 6), "Use Codex first: 50% is left and it resets in 24 h"),
        ((50, 6), (0, 6), "Use Claude first"),
        ((95, 1), (60, 6), "Use Claude: the other plan is nearly used up"),
        ((95, 1), (99, 6), "Both plans"),
    ],
)
def test_the_suggestion_prefers_what_would_be_lost(codex, claude, start):
    assert usage.suggest([plan("codex", *codex), plan("claude", *claude)], NOW).startswith(start)


def test_a_window_of_hours_does_not_decide_which_plan_is_lost_first():
    claude = plan("claude", 45, 6)
    claude.windows.insert(0, Window("Session", 50, NOW + 3600, 5 * 3600))
    assert usage.suggest([plan("codex", 50, 1), claude], NOW).startswith("Use Codex first: 50%")
    # Unless it is used up now.
    claude.windows[0].used = 95
    assert usage.suggest([plan("codex", 50, 6), claude], NOW).startswith("Use Codex: the other")


def test_one_plan_alone_gets_no_suggestion():
    assert usage.suggest([plan("codex", 5, 1), Plan("claude", error="no")], NOW) is None


def test_what_is_left_is_drawn():
    text = show(usage.render_usage([plan("codex", 75, 6), Plan("claude", error="It broke\x1b[2J.")], NOW))
    assert " 25% left  resets " in text and "━" * 5 + "┄" * 15 in text and "runs out in 8 h, before the reset" in text
    assert "It broke" in text and "\x1b" not in text
    # Half the week and half the allowance: it lasts.
    assert "runs out" not in show(usage.render_usage([plan("codex", 50, 3.5)], NOW))


class Daemon:
    answers = {}

    def get(self, path):
        return self.answers[path]


@pytest.fixture
def daemon(monkeypatch):
    monkeypatch.setattr(client, "Client", Daemon)
    projects = []
    for name, remote in (("one", "https://github.com/me/one"), ("two", "https://gitlab.com/me/two")):
        projects.append({"name": name, "path": f"/p/{name}", "missing": False, "remote": remote})
    running = []
    for pid, agent in enumerate(("codex", "claude", None), 90001):
        value = {"agent": agent, "name": "node", "started_at": NOW, "pid": pid}
        running.append({"project_id": "p1", "value": value})
    jobs = [
        {"id": "aaa111", "project_name": "one", "state": "running", "prompt": "Do it"},
        {"id": "bbb222", "project_name": "one", "state": "succeeded", "prompt": "Done"},
    ]
    Daemon.answers = {
        "/projects": {"projects": projects},
        "/jobs": {"jobs": jobs},
        "/status": {"running": running, "project_names": {"p1": "one"}},
    }


def test_all_agents_are_shown_once(daemon, tmp_path, monkeypatch):
    sessions = [
        {"cwd": "/p/one/.worktrees/x", "kind": "interactive", "status": "busy", "startedAt": NOW * 1000, "name": "[red]a\x1b[2J"},
        {"cwd": "/elsewhere/notes", "kind": "background", "state": "blocked"},
    ]
    claude = program(tmp_path / "claude", f"print({json.dumps(sessions)!r})")
    monkeypatch.setattr(claude_cli, "find_claude", lambda: claude)
    answer = agentsview.collect()
    text = show(agentsview.render_agents(answer, NOW))
    assert "RETEP JOBS (1)" in text and "bbb222" not in text
    assert "CLAUDE SESSIONS (2)" in text and "CODEX SESSIONS (1)" in text
    assert "working" in text and "[red]a" in text and "notes" in text and "needs you" in text
    assert "\x1b" not in text
    monkeypatch.setattr(claude_cli, "find_claude", lambda: program(claude, "raise SystemExit(1)"))
    assert "CLAUDE SESSIONS (1)" in show(agentsview.render_agents(agentsview.collect(), NOW))


def test_old_facts_are_renewed_before_agents_are_shown(daemon, monkeypatch):
    fresh = Daemon.answers["/status"]
    Daemon.answers["/status"] = {**fresh, "running": [], "refreshed_at": time.time() - 200}
    monkeypatch.setattr(Daemon, "post", lambda self, path, timeout: fresh, raising=False)
    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)
    assert "CODEX SESSIONS (1)" in show(agentsview.render_agents(agentsview.collect(), NOW))


@pytest.fixture
def session(daemon, tmp_path, monkeypatch):
    """A process that looks like Claude Code, listed as a session with its number."""
    # The system names a process after its file, and Claude Code's is named by its version.
    source = tmp_path / "2.1.999.c"
    source.write_text("#include <unistd.h>\nint main(void) { for (;;) pause(); }")
    subprocess.run(["cc", "-o", str(tmp_path / "2.1.999"), str(source)], check=True)
    process = subprocess.Popen([str(tmp_path / "2.1.999")])
    listed = [{"cwd": "/p/one", "kind": "interactive", "status": "idle", "pid": process.pid}]
    listed.append({"cwd": "/p/two", "kind": "background", "state": "blocked", "id": "bfbb1a92"})
    log = tmp_path / "asked"
    text = f"""import sys
if sys.argv[1] == "stop":
    open({str(log)!r}, "w").write(" ".join(sys.argv[1:]))
else:
    print({json.dumps(listed)!r})"""
    monkeypatch.setattr(claude_cli, "find_claude", lambda: program(tmp_path / "claude", text))
    process.log = log
    yield process
    process.kill()
    process.wait()


def test_a_session_ends_only_after_a_yes(session, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda: "n")
    assert commands.dispatch("agents", ["stop", str(session.pid)]) == 1
    assert session.poll() is None and "Nothing was stopped" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert commands.dispatch("agents", ["stop", str(session.pid)]) == 0
    session.wait(5)
    assert not psutil.pid_exists(session.pid) and "Claude in one, waiting for you" in capsys.readouterr().out


def test_a_background_session_is_stopped_by_claude(session, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert commands.dispatch("agents", ["stop", "bfbb1a92"]) == 0
    assert session.log.read_text() == "stop bfbb1a92" and session.poll() is None
    assert "claude attach bfbb1a92" in capsys.readouterr().out


def test_only_listed_sessions_are_ended(session, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert commands.dispatch("agents", ["stop", str(os.getpid())]) == 1
    assert "No session has the ID" in capsys.readouterr().err
    assert commands.dispatch("agents", ["stop", "aaa111"]) == 1
    assert "retep stop aaa111" in capsys.readouterr().err
    assert commands.dispatch("agents", ["stop"]) == 2
    # The number now belongs to another program.
    other = {"id": "1", "pid": os.getpid(), "kind": "interactive", "agent": "claude"}
    assert "ended already" in agentsview.stop_session(other, True)
    # The session that Retep runs in.
    monkeypatch.setattr(agentsview, "agent_for", lambda name: "claude")
    assert "inside that session" in agentsview.stop_session(other, True)
    assert session.poll() is None


@pytest.mark.parametrize(
    "remote, found",
    [
        ("https://github.com/me/one", ("me", "one")),
        ("https://github.com/me/one.js.git", ("me", "one.js")),
        ("git@github.com:me/one.git", ("me", "one")),
        ("ssh://git@github.com/me/one", ("me", "one")),
        ("https://github.com.evil.example/me/one", None),
        ("https://gitlab.com/me/one", None),
        (None, None),
    ],
)
def test_github_remotes_are_recognized(remote, found):
    assert github.repository_of(remote) == found


def on_github(pulls):
    commit = {"messageHeadline": "Old commit", "committedDate": "2026-12-01T00:00:00Z", "author": None}
    merged = {"number": 3, "title": "Merged one", "mergedAt": "2026-12-20T00:00:00Z", "author": None}
    return {
        "nameWithOwner": "me/one", "url": "https://github.com/me/one", "issues": {"totalCount": 2},
        "open": {"totalCount": len(pulls), "nodes": pulls}, "merged": {"nodes": [merged]},
        "defaultBranchRef": {"name": "main", "target": {"history": {"nodes": [commit]}}},
    }


def pull(title, checks):
    return {
        "number": 7, "title": title, "isDraft": True, "updatedAt": "2026-12-24T00:00:00Z",
        "reviewDecision": "", "headRefName": "x", "author": {"login": "me"},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": checks}}}]},
    }


def for_me(reviews=(), issues=()):
    """What GitHub answers to the searches for the person's own work."""
    found = {}
    for name, nodes in (("pulls", ()), ("reviews", reviews), ("issues", issues)):
        found[name] = {"nodes": [{"repository": {"nameWithOwner": "team/tool"}, **node} for node in nodes]}
    return found


def fake_gh(folder, monkeypatch, data):
    """Answer every question with this data. Return the file that keeps what was asked."""
    log = folder / "asked"
    answer = json.dumps({"data": data})
    program(
        folder / "gh",
        f"import sys\nopen({str(log)!r}, 'a').write(chr(10).join(sys.argv) + chr(10))\nprint({answer!r})",
    )
    monkeypatch.setenv("PATH", str(folder), prepend=":")
    return log


def test_pull_requests_are_listed(daemon, tmp_path, monkeypatch, capsys):
    log = fake_gh(tmp_path, monkeypatch, {"r0": on_github([pull("[red]Fix\x1b[2J it", "FAILURE")]), **for_me()})
    assert commands.dispatch("github", []) == 0
    printed = capsys.readouterr().out
    assert "1 open, 1 failing" in printed and "open #7 [red]Fix" in printed and "two" not in printed
    asked = log.read_text()
    assert "o0=me" in asked and "n0=one" in asked and "mutation" not in asked
    assert commands.dispatch("github", ["ONE"]) == 0
    printed += capsys.readouterr().out
    assert "draft, checks failing" in printed and "Merged one" in printed and "2 open issues" in printed
    assert "\x1b" not in printed and "TO REVIEW" not in printed and "ASSIGNED" not in printed
    assert commands.dispatch("github", ["two"]) == 1 and "not on GitHub" in capsys.readouterr().err
    assert commands.dispatch("github", ["three"]) == 1 and "no project" in capsys.readouterr().err


ISSUE = {"number": 12, "title": "[red]Crash\x1b[2J", "updatedAt": "2026-12-24T00:00:00Z", "author": None}


def test_reviews_and_issues_that_wait_for_the_person_are_listed(daemon, tmp_path, monkeypatch, capsys):
    data = {"r0": on_github([]), **for_me([{**pull("Add login", "PENDING"), "author": {"login": "ann"}}], [ISSUE])}
    log = fake_gh(tmp_path, monkeypatch, data)
    assert commands.dispatch("github", []) == 0
    printed = capsys.readouterr().out
    assert printed.index("PULL REQUESTS TO REVIEW") < printed.index("ISSUES ASSIGNED TO YOU") < printed.index("NO OPEN")
    assert "team/tool #7" in printed and "by ann, draft, checks running" in printed
    assert "team/tool #12" in printed and "[red]Crash" in printed and "\x1b" not in printed
    asked = log.read_text()
    assert "review-requested:@me" in asked and "assignee:@me" in asked and "mutation" not in asked
    assert "repo:" not in asked
    assert commands.dispatch("github", ["one"]) == 0
    assert "PULL REQUESTS TO REVIEW" in capsys.readouterr().out
    assert "assignee:@me repo:me/one" in log.read_text(), "one project shows only its own"
    assert commands.dispatch("github", ["--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["reviews"][0]["author"] == "ann" and answer["issues"][0]["number"] == 12


def test_reviews_show_without_a_project_on_github(daemon, tmp_path, monkeypatch, capsys):
    Daemon.answers["/projects"] = {"projects": []}
    fake_gh(tmp_path, monkeypatch, for_me([pull("Add login", None)]))
    assert commands.dispatch("github", []) == 0
    assert "team/tool #7" in capsys.readouterr().out
    fake_gh(tmp_path, monkeypatch, for_me())
    assert commands.dispatch("github", []) == 1 and "No project is on GitHub" in capsys.readouterr().err


def test_a_full_list_says_so_and_a_hidden_entry_is_passed_over(tmp_path, monkeypatch):
    data = for_me([], [ISSUE] * github.MOST)
    data["reviews"]["nodes"] = [None]
    fake_gh(tmp_path, monkeypatch, data)
    work = github.my_work()
    assert work["reviews"] == [] and len(work["issues"]) == github.MOST
    assert f"latest {github.MOST}" in show(github.render_overview([], NOW, work))
    program(tmp_path / "gh", "print('{}')")
    with pytest.raises(github.GitHubError, match="understands"):
        github.my_work()


def test_a_repository_that_is_gone_does_not_hide_the_others(tmp_path, monkeypatch):
    answer = json.dumps({"data": {"r0": None, "r1": on_github([])}, "errors": [{"type": "NOT_FOUND"}]})
    program(tmp_path / "gh", f"print({answer!r})\nraise SystemExit(1)")
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    gone, there = github.read([("me", "gone"), ("me", "one")])
    projects = [{"name": "gone", "github": gone}, {"name": "one", "github": there}]
    text = show(github.render_overview(projects, time.time(), {"reviews": [], "issues": []}))
    assert "does not show: gone" in text and "merged #3 Merged one" in text
    program(tmp_path / "gh", "import sys\nsys.exit('To get started, run: gh auth login')")
    with pytest.raises(github.GitHubError, match="not signed in"):
        github.read([("me", "one")])
    program(tmp_path / "gh", "import sys\nsys.exit('error connecting to api.github.com')")
    with pytest.raises(github.GitHubError, match="online"):
        github.read([("me", "one")])


def test_skydive_is_opened_with_the_task_copied(monkeypatch, capsys, tmp_path):
    calls = []
    code = 0

    def run(command, **options):
        calls.append((command, options.get("input")))
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(skydive.subprocess, "run", run)
    assert commands.dispatch("skydive", ["Sort", "my; $(files)"]) == 0
    opened = ["/usr/bin/open", "-b", "com.openai.sky.dive"]
    assert calls == [(opened, None), (["/usr/bin/pbcopy"], b"Sort my; $(files)")]
    calls.clear()
    app = tmp_path / "skydive" / "Skydive.app"
    app.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert commands.dispatch("skydive", []) == 0 and calls == [(["/usr/bin/open", str(app)], None)]
    calls.clear()
    code = 1
    # The clipboard is left alone if there is nothing to paste into.
    assert commands.dispatch("skydive", ["Sort"]) == 1 and len(calls) == 1
    assert "could not be opened" in capsys.readouterr().err


def test_nothing_waiting_for_skydive_is_json_too(monkeypatch, capsys):
    monkeypatch.setattr(launcher, "ensure_running", lambda: None)
    monkeypatch.setattr(client, "Client", Daemon)
    Daemon.answers = {"/todos": {"items": []}}
    assert commands.dispatch("skydive", ["next", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"opened": False, "copied": False}
