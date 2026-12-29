"""Whatever a screen tells the person to type works at that moment, however a team ended."""

import re
import subprocess
import threading
import time

import pytest
from conftest import git
from job_world import checked, kill_supervisor, plan
from test_team_screens import one_line, shell, team  # noqa: F401 (a fixture)

from retep import client, landing, notifier, paths, resultfile
from retep.config import Config

RETEP = re.compile(r'retep (\w+) ([0-9a-f]{6})((?: "<[^>]+>"| --[a-z-]+)*)')
GIT = re.compile(r"git (?:merge \S+|diff \S+ \S+)")

ONE = {"files": {"one.txt": "one\n"}}
BLOCKED = {"files": {"two.txt": "half\n"}, "report": {"outcome": "blocked", "reason": "It needs a secret."}}
# What the second of two workers does, or else a judge, and with which limit.
ENDINGS = {
    "done": {},
    "not_tested": {"tester": checked("could_not_test", "approve", why="There are no tests.")},
    "stuck": {"worker 2": BLOCKED},
    "limit": {"worker 2": {"word": "edit-hang", "files": {"two.txt": "half\n"}}, "token_limit": 40},
    "not_reviewed": {"reviewer": {"word": "crash"}},
    "question": {"reviewer": checked("pass", "ask", question="Red or blue?")},
    "approval": {"worker 2": {"word": "network"}},
    "person": {"worker 2": {"word": "person"}},
    "refused": {"worker 2": {"word": "network"}},
    "plan_used_up": {"worker 2": {"word": "used-up", "files": {"two.txt": "half\n"}}},
    "interrupted": {"worker 2": {"word": "hang"}},
    "stopped": {"worker 2": {"word": "hang"}},
}


def ended(team, how):  # noqa: F811
    """Return a team that ended so, once Retep has put away what it does not need."""
    script = dict(ENDINGS[how])
    limit = script.pop("token_limit", None)
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", ONE)
    team.agent.script("worker 2", {"files": {"two.txt": "two\n"}})
    for role, does in script.items():
        if does.get("word") == "used-up":
            does = {**does, "resets_at": time.time() + 3600}
        team.agent.script(role, does, does)
    parent = team.team("Fix it", token_limit=limit)
    if how in ("interrupted", "stopped"):
        team.wait_for_child(parent.id, "worker", 1, "succeeded")
        worker = team.wait_for_child(parent.id, "worker", 2, "running")
        if how == "stopped":
            team.runner.stop(parent.id)
        else:
            kill_supervisor(team, worker.id)
    parent = team.wait(parent.id, seconds=60)
    if how == "refused":
        parent = team.runner.refuse(parent.id)
    names = {"person": "approval", "refused": None, "stopped": None}
    assert parent.ending == names.get(how, how)
    settled(team)
    return parent


def settled(team):  # noqa: F811
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)


def screens(team, job_id):  # noqa: F811
    """Return what each place says of a job, by its name."""
    shown = {}
    for name in ("watch", "jobs", "review"):
        shown[name] = shell(name, job_id).output
    told = []
    job = team.jobs.job(job_id)
    teller = notifier.Notifier(
        team.jobs, Config(roots=[], exclude=[]), lambda *said: told.append(said[1]), lambda: None, list
    )
    teller._tell_job(job)
    shown["notification"] = "".join(told)
    shown["phone"] = resultfile.render(job)
    shown["copies"] = shell("jobs", "copies").output
    return shown


def held(team, monkeypatch):  # noqa: F811
    """Keep the runner from acting on what a command queues."""
    looked = threading.Event()
    monkeypatch.setattr(team.runner, "_look", lambda: looked.set())
    team.runner._wake.set()
    assert looked.wait(20)


def tried_out(team, monkeypatch, job_id):  # noqa: F811
    """Run each command that is told anywhere, each from the state it was told in. Return them."""
    commands = {}
    for place, text in screens(team, job_id).items():
        for found in RETEP.finditer(text):
            commands.setdefault(found.group(), place)
        for found in GIT.finditer(text if place != "jobs" else text + one_line(text)):
            commands.setdefault(found.group().rstrip(".`"), place)
    with monkeypatch.context() as patch:
        held(team, patch)
        for command, place in commands.items():
            if command.startswith("git "):
                head = git(team.repo, "rev-parse", "HEAD").strip()
                done = subprocess.run(command.split(), cwd=team.repo, capture_output=True, text=True)
                assert done.returncode == 0 or "CONFLICT" in done.stdout, (place, command, done.stderr)
                git(team.repo, "reset", "--quiet", "--hard", head)
                continue
            words = []
            for word in re.findall(r'"[^"]*"|\S+', command.removeprefix("retep ")):
                words.append(word.strip('"'))
            kept = remembered(team, job_id)
            if words[0] == "approve":  # It asks in a terminal only.
                assert "Approval needs a terminal. Nothing was changed." in shell(*words).output, place
            else:
                done = shell(*words)
                assert done.exit_code == 0, (place, command, done.output)
                assert "has ended already" not in done.output, (place, command)
            put_back(team, kept)
    assert commands
    return set(commands)


def remembered(team, job_id):  # noqa: F811
    rows = team.jobs._connection.execute("SELECT * FROM jobs").fetchall()
    file = paths.job_folder(job_id) / "plan.json"
    return rows, file, file.read_bytes() if file.exists() else None


def put_back(team, kept):  # noqa: F811
    rows, file, content = kept
    with team.jobs._writing():
        for row in rows:
            names = row.keys()
            values = ", ".join(f"{name} = ?" for name in names)
            team.jobs._connection.execute(f"UPDATE jobs SET {values} WHERE id = ?", [*tuple(row), row["id"]])
    if content is not None:
        file.write_bytes(content)


@pytest.mark.parametrize("how", ENDINGS)
def test_every_command_works_as_it_ended_and_once_it_is_discarded(team, monkeypatch, how):  # noqa: F811
    parent = ended(team, how)
    commands = tried_out(team, monkeypatch, parent.id)
    is_open = how not in ("done", "not_tested", "stopped", "not_reviewed")
    going_on = [command for command in commands if command.startswith(("retep resume", "retep approve"))]
    assert going_on or not is_open
    if team.jobs.job(parent.id).worktree is None:
        return
    client.Client().post(f"/jobs/{parent.id}/discard")
    commands = tried_out(team, monkeypatch, parent.id)
    for command in commands:
        assert command.split()[1] in ("jobs", "watch", "review", "logs", "diff"), command
    for place, text in screens(team, parent.id).items():
        assert "you took it over" not in one_line(text), place
        for child in team.jobs.all_children(parent.id):
            assert f"It is on the branch retep/{child.id}" not in one_line(text), place


@pytest.mark.parametrize("how", ENDINGS)
def test_every_command_works_once_it_is_merged_and_cleared(team, monkeypatch, how):  # noqa: F811
    parent = ended(team, how)
    for branch in [parent.branch, *(child.branch for child in team.jobs.all_children(parent.id) if child.role == "worker")]:
        if branch is not None:
            git(team.repo, "merge", "--quiet", "--no-edit", branch)
    landing.Landing(team.jobs, team.store).look(time.time())
    tried_out(team, monkeypatch, parent.id)
    [listed] = client.Client().get("/copies")["copies"] or [None]
    if listed is not None and listed["kept"] is None:
        client.Client().post(f"/jobs/{parent.id}/clear")
        settled(team)
        assert team.jobs.job(parent.id).worktree is None
        for command in tried_out(team, monkeypatch, parent.id):
            assert command.split()[1] not in ("resume", "approve", "stop"), command
    else:
        assert how in ("question", "approval", "person", "interrupted", "plan_used_up"), listed
