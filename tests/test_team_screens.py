"""How a team is named on every screen that lists jobs."""

import io
import json
import subprocess
import time
import types
from dataclasses import asdict

import pytest
from conftest import git, make_job, make_project
from fastapi.testclient import TestClient
from job_world import TeamWorld, checked, plan
from prompt_toolkit.document import Document
from rich.console import Console, Group
from typer.testing import CliRunner

from retep import (
    agentsview,
    cli,
    client,
    completion,
    copies,
    daemon,
    jobcommands,
    landing,
    notifier,
    paths,
    render,
    resultfile,
    review,
    runner,
    status,
    todocommands,
    waiting,
)
from retep.config import Config
from retep.gitio import GitError
from retep.jobrender import DISCARDED, TAKEN_OVER, next_steps, not_combined_lines, render_job, render_jobs
from retep.jobstore import paths_to_text
from retep.livestate import news
from retep.models import JobRequest, Report
from retep.planlimit import UsedUp

NOW = 100_000.0
WORDS = [
    ("succeeded", "done", "done"),
    ("succeeded", "not_tested", "done, not tested"),
    ("failed", "stuck", "stuck"),
    ("failed", "limit", "stopped at your limit"),
    ("failed", "not_reviewed", "not reviewed"),
    ("failed", "plan_used_up", "plan used up"),
    ("needs_approval", "question", "needs your answer"),
    ("needs_approval", "approval", "needs you"),
    ("interrupted", "interrupted", "interrupted"),
]


def sent(**changes) -> dict:
    """Return a team's job as the daemon sends it."""
    values = {"id": "5c1e07", "is_team": True, "agent": "claude", "created_at": NOW - 720, "prompt": "Fix the export"}
    values.update(changes)
    if values.get("state") not in (None, "queued", "running"):
        values.setdefault("finished_at", NOW - 60)
    known = {"waits_until": None, "used_up": None, "simple": True, "new_tokens": 200_000, "report_is_earlier": False}
    return {**paths_to_text(asdict(make_job(**values))), **known}


def show(view, width=100) -> str:
    output = io.StringIO()
    Console(file=output, width=width).print(view)
    return output.getvalue()


class State:
    """What the interface knows, for its completion."""

    def __init__(self, jobs):
        self._jobs = jobs

    def jobs(self):
        return self._jobs

    def projects(self):
        return []


def completed(job) -> str:
    """Return what the completion of /jobs says beside a job."""
    offered = completion.RetepCompleter(State([job])).get_completions(Document("/jobs 5c"), None)
    return "".join(found.display_meta_text for found in offered)


@pytest.mark.parametrize("state, ending, word", WORDS)
def test_stuck_and_limit_are_named_so(state, ending, word):
    job = sent(state=state, ending=ending)
    assert render.job_state(job, NOW) == word
    assert f"  {word}  " in show(render_jobs([job], NOW))
    assert f"· {word} ·" in show(render_jobs([job], NOW), 60)
    assert show(render_job(job, NOW)).startswith(f"job 5c1e07 · app · {word}\n")
    assert f"Review 5c1e07 · app · {word} ·" in show(review.render_review(job, "", NOW))
    assert completed(job) == f"app · {word} · Fix the export"
    [line] = news([{**job, "state": "running", "finished_at": None}], [job])
    assert line.startswith(("Job 5c1e07 was interrupted ·" if state == "interrupted" else f"Job 5c1e07 {word} ·"))
    assert f"{word} · Fix the export" in show(agentsview.render_agents({"jobs": [job], "sessions": []}, NOW))
    assert f"# Job 5c1e07: {word}\n" in resultfile.render(make_job(id="5c1e07", state=state, ending=ending))


@pytest.mark.parametrize("state", ["queued", "running", "cancelled", "failed"])
def test_an_ending_that_no_longer_fits_the_state_is_not_named(state):
    """The person has resumed, dropped or refused it since. Its last ending is still stored."""
    job = sent(state=state, ending="question")
    assert render.job_state(job, NOW) == state


def test_a_used_up_plan_is_named_everywhere():
    job = sent(state="failed", is_team=False, agent="codex")
    job["used_up"] = {"agent": "codex", "resets_at": None}
    assert "plan used up" in show(review.render_review(job, "", NOW))
    assert "plan used up" in completed(job)
    [line] = news([{**job, "state": "running", "finished_at": None}], [job])
    assert line.startswith("Job 5c1e07 plan used up · app")
    found = make_job(state="failed", agent="codex", finished_at=1.0)
    assert "# Job 7f3a01: failed" in resultfile.render(found)
    waiting.settle(found.id, "codex", UsedUp(None))
    assert "# Job 7f3a01: plan used up" in resultfile.render(found)


def test_a_question_is_answered_and_not_approved():
    asked = Report("needs_approval", "Nearly done.", None, "Which format do you want?")
    job = sent(state="needs_approval", ending="question", report=asked)
    [line] = news([{**job, "state": "running", "finished_at": None}], [job])
    assert line.endswith("/jobs 5c1e07")
    asking = make_job(id="5c1e07", state="needs_approval", ending="question", is_team=True, report=asked)
    assert 'then answer: `retep resume 5c1e07 "<your answer>"`' in resultfile.render(asking)
    assert ("Answer it:", 'retep resume 5c1e07 "<your answer>"') in next_steps(job, NOW)


def test_the_notification_of_a_dropped_team_forgets_its_ending(jobs, store, tmp_path):
    told = []
    project = make_project(tmp_path)
    teller = notifier.Notifier(
        jobs, Config(roots=[], exclude=[], notify=True), lambda *said: told.append(said[1]), lambda: None, list
    )
    parent, _ = jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", 1.0)
    jobs.move(parent.id, ["queued"], "failed", ending="question", error="Refused.", finished_at=1.0)
    teller.look(time.time())
    assert told == [f"Fix it: failed. See why: retep jobs {parent.id}"]


SAID = Report(
    "done", "Worker 1: Awaited flush(). Test commands: make test (ended well).", None, None,
    eli5="It saves every picture now.", result={"ending": "done", "commands": [{"command": "make test", "ended": "well"}]},
)


def test_a_team_is_never_called_by_one_agents_name(tmp_path):
    done = sent(state="succeeded", ending="done", report=SAID, changed_files=["a.py"], base_commit="abc", branch="b")
    shown = [
        show(render_jobs([done], NOW)), show(render_job(done, NOW)), show(review.render_review(done, "", NOW)),
        show(review.render_review({**done, "simple": False}, "", NOW)), resultfile.render(make_job(is_team=True, agent="claude")),
    ]
    for text in shown:
        assert "claude" not in text.lower() and "team" in text.lower()
    assert "IN SHORT, FROM THE TEAM" in shown[2]
    assert "WHAT THE TEAM SAYS" in shown[3]
    assert "team (claude)" in show(render_job({**done, "chosen_agent": "claude"}, NOW))
    assert "team (claude, opus)" in show(render_job({**done, "chosen_agent": "claude", "model": "opus"}, NOW))
    assert "team (opus for claude)" in show(render_job({**done, "model": "opus"}, NOW))


def test_status_names_a_running_team_and_how_long_it_runs(jobs, store, tmp_path):
    project = make_project(tmp_path)
    parent, _ = jobs.submit(JobRequest("app", "Fix it", team=True), project, "fake", 40.0)
    jobs.move(parent.id, ["queued"], "running")
    assert status._job_attempts(jobs, [jobs.job(parent.id)]) == {parent.id: {"agent": "team", "started_at": 40.0}}
    row = render._job_progress({**sent(state="running"), "id": parent.id}, {"agent": "team", "started_at": NOW - 720}, NOW)
    assert row == "team · 12 min · Fix the export"
    assert render._job_progress(sent(state="queued"), None, NOW) == "team · queued · Fix the export"


def commands_of(job) -> list[str]:
    return [command for _, command in next_steps(job, NOW)]


def test_what_to_do_with_a_team_that_did_not_finish():
    stuck = sent(state="failed", ending="stuck")
    assert commands_of(stuck) == ["retep watch 5c1e07", 'retep resume 5c1e07 "<message>"']
    used_up = sent(state="failed", ending="plan_used_up")
    assert commands_of(used_up) == ["retep watch 5c1e07", "retep resume 5c1e07"]
    # With a message only: a team keeps its agents until it is planned again.
    used_up["used_up"] = {"agent": "codex", "resets_at": None}
    again = 'retep resume 5c1e07 "<message>" --agent claude'
    assert commands_of({**used_up, "base_commit": "abc"}) == ["retep resume 5c1e07 --after-reset", again]
    stopped = sent(state="interrupted", ending="interrupted")
    assert commands_of(stopped) == ["retep resume 5c1e07", "retep stop 5c1e07"]


@pytest.mark.parametrize("is_team", [True, False])
def test_after_the_limit_the_step_says_that_there_is_a_fresh_one(is_team):
    at_limit = sent(state="failed", ending="limit", is_team=is_team)
    assert render.job_state(at_limit, NOW) == "stopped at your limit"
    label, command = next_steps(at_limit, NOW)[-1]
    assert label.startswith("Go on with a fresh limit") and command.startswith("retep resume 5c1e07")
    assert ("<message>" in command) is is_team


def test_an_agent_of_a_team_points_to_its_job():
    child = sent(id="aa0001", is_team=False, parent_id="5c1e07", role="worker", piece=1, state="failed")
    assert commands_of(child) == ["retep watch 5c1e07", "retep logs aa0001 --raw"]


@pytest.fixture
def team(tmp_path, store, jobs, fake_agent, monkeypatch):
    """A world with teams, whose daemon the commands ask without a socket."""
    made = TeamWorld(tmp_path, store, jobs, fake_agent)
    made.runner.start()
    web = TestClient(daemon.create_app(store, made.config, made.runner, jobs))

    class Asked:
        def get(self, path, timeout=0):
            return self._read(web.get(path))

        def post(self, path, body=None, timeout=0):
            return self._read(web.post(path, json=body or {}))

        def _read(self, answer):
            if answer.status_code != 200:
                raise client.RequestFailed(answer.json()["detail"])
            return answer.json()

    monkeypatch.setattr(client, "Client", Asked)
    yield made
    made.runner.close()


def shell(*words, typed=None):
    return CliRunner().invoke(cli.app, list(words), input=typed)


def test_review_opens_the_combined_work(team):
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}})
    team.agent.script("worker 2", {"files": {"two.txt": "two\n"}})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    shown = shell("review", parent.id, "--diff")
    assert shown.exit_code == 0, shown.output
    assert "CHANGED FILES (2)" in shown.output and "FROM THE TEAM" in shown.output
    assert "+one" in shown.output and "+two" in shown.output
    assert shell("review").output.count(parent.id) == 1
    worker = team.child(parent.id, "worker", 1)
    refused = shell("review", worker.id)
    assert refused.exit_code == 1 and f"retep review {parent.id}" in refused.output
    assert "+one" not in refused.output


def test_approve_on_a_question_says_how_to_answer(monkeypatch, capsys):
    asked = Report("needs_approval", "Nearly done.", None, "Which format do you want?")
    job = sent(state="needs_approval", ending="question", report=asked)

    class Asked:
        def get(self, path, timeout=0):
            return {"job": job, "attempts": []}

    monkeypatch.setattr(client, "Client", Asked)
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    shown = shell("approve", "5c1e07", typed="\n").output
    assert "Which format do you want?" in shown
    assert 'Answer it with: retep resume 5c1e07 "<your answer>"' in shown
    assert "only you can do it" not in shown


def test_a_job_from_the_to_do_list_is_a_team_when_the_person_starts_it(team, monkeypatch):
    monkeypatch.setattr(jobcommands, "_has_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_: "start")
    item = {"id": 1, "title": "Fix it", "project": "app", "category": "Other", "source": "you", "job_id": None}
    monkeypatch.setattr(todocommands, "client", types.SimpleNamespace(Client=lambda: types.SimpleNamespace(post=lambda *_: None)))
    assert todocommands._run(item) == 0
    [job] = team.jobs.jobs()
    assert job.is_team
    team.wait(job.id, seconds=60)


HANG = "sleep 60"


def stopped_team(team):
    """Return a team that was stopped while both workers had written files."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"one.txt": "one\n"}, "shell": HANG})
    team.agent.script("worker 2", {"files": {"two.txt": "two\n"}, "shell": HANG})
    parent = team.team("Fix it")
    workers = []
    for piece, name in [(1, "one.txt"), (2, "two.txt")]:
        worker = team.wait_for_child(parent.id, "worker", piece, "running")
        end = time.monotonic() + 20
        while worker.worktree is None or not (worker.worktree / name).exists():
            assert time.monotonic() < end
            time.sleep(0.02)
            worker = team.jobs.job(worker.id)
        workers.append(worker)
    team.runner.stop(parent.id)
    return parent, workers


def one_line(text):
    return " ".join(text.split())


def test_what_agents_left_when_they_were_stopped_is_never_denied(team):
    parent, workers = stopped_team(team)

    def check():
        shown = {}
        for name, words in [("watch", ["watch"]), ("jobs", ["jobs"]), ("review", ["review"])]:
            shown[name] = shell(*words, parent.id).output
        shown["copies"] = shell("jobs", "copies").output
        for name, text in shown.items():
            for worker in workers:
                assert worker.branch in text, name
            for denial in ("No files were changed", "no changes", "no work is only there"):
                assert denial not in text, name
        assert "The job was stopped." in shown["watch"]

    check()  # The copies are still there, with files that nobody committed.
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    check()
    for worker, name in zip(workers, ("one.txt", "two.txt")):
        assert name in team.files(worker)
    # What is set aside as a whole is told of as such.
    assert shell("jobs", "copies", "--json").exit_code == 0
    with pytest.raises(client.RequestFailed, match="is not in it"):
        client.Client().post(f"/jobs/{parent.id}/clear")


def test_what_an_earlier_plan_left_is_not_forgotten(team):
    crash = {"word": "crash", "files": {"half.txt": "half\n"}}
    team.agent.script("worker", crash, crash)
    parent = team.wait(team.team("Fix it").id, seconds=60)
    worker = team.child(parent.id, "worker", 1)
    assert "half.txt" in team.files(worker)
    # As when the person asked for something else.
    team.jobs.move(parent.id, ["failed"], "failed", plan_number=2, ending="stuck", report=None)
    [listed] = client.Client().get("/copies")["copies"]
    assert worker.branch in listed["kept"] and not listed["merged"]
    for words in (["watch"], ["jobs"], ["review"]):
        text = one_line(shell(*words, parent.id).output)
        assert worker.branch in text and "Worker of an earlier plan" in text
    # Once the person took it over, or deleted the branch, there is nothing to name.
    git(team.repo, "merge", "--quiet", "--no-edit", worker.branch)
    assert client.Client().get(f"/jobs/{parent.id}")["job"]["not_combined"] == []


def test_a_branch_that_the_person_deleted_is_not_named(team):
    parent, workers = stopped_team(team)
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    git(team.repo, "update-ref", "-d", f"refs/heads/{workers[0].branch}")
    left = client.Client().get(f"/jobs/{parent.id}")["job"]["not_combined"]
    assert [entry["branch"] for entry in left] == [workers[1].branch]


def test_an_error_that_the_teams_report_covers_is_told_once():
    told = Report("blocked", "This is stuck: it crashed.", None, None, eli5="This is stuck: It fell over.")
    for error, is_shown in [("The team is stuck.", False), ("it crashed.", False), ("The disk is full.", True)]:
        job = sent(state="failed", ending="stuck", error=error, report=told)
        pages = [review.render_review(job, "", NOW), render_job(job, NOW)]
        for page in pages:
            shown = show(page)
            assert shown.count(error) == (1 if is_shown or error in told.summary else 0)
        job["report_is_earlier"] = True
        assert error in show(review.render_review(job, "", NOW))


def test_a_question_of_the_reviewer_asks_the_person():
    asked = Report("needs_approval", "Nearly done.", None, "Which format do you want?")
    shown = show(review.render_review(sent(state="needs_approval", ending="question", report=asked), "", NOW))
    assert "Asks you:" in shown and "Which format do you want?" in shown
    assert "something only you can do" not in shown


def test_status_says_that_nobody_tested_a_job():
    parts = []
    jobs = [sent(state="succeeded", ending="not_tested", finished_at=NOW), sent(state="succeeded", ending="done", finished_at=NOW)]
    render.add_waiting_jobs(parts, jobs, {}, NOW)
    shown = show(Group(*parts))
    assert shown.count("not tested") == 1


def test_what_setup_made_is_not_called_work_of_an_agent(team):
    team.jobs.allow(team.ids["app"], "echo x > made.txt")
    team.agent.script("worker", {"word": "block"})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    worker = team.child(parent.id, "worker", 1)
    assert parent.state == "failed" and (worker.worktree / "made.txt").exists()
    assert client.Client().get(f"/jobs/{parent.id}")["job"]["not_combined"] == []
    # What could not be saved is.
    (worker.worktree / "mine.txt").write_text("only here\n")
    [left] = client.Client().get(f"/jobs/{parent.id}")["job"]["not_combined"]
    assert left["place"] == f"in its copy, not committed: {worker.worktree}"
    assert "git merge" not in shell("jobs", parent.id).output, "that would take nothing"


def clashed_team(team):
    """Return a finished team without the work of its second worker, which clashed and was not redone."""
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"files": {"same.txt": "one\n"}})
    team.agent.script("worker 2", {"shell": "sleep 1; echo two > same.txt"}, {"shell": "true"})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    assert parent.state == "succeeded"
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    [(_, commit)] = copies.taken_out(team.child(parent.id, "worker", 2))
    return parent, team.child(parent.id, "worker", 2), commit


def left_of(parent):
    return client.Client().get(f"/jobs/{parent.id}")["job"]["not_combined"]


def test_work_that_clashed_is_named_once_and_no_longer_once_it_was_taken_over(team):
    parent, worker, commit = clashed_team(team)
    assert "Merge what you want to keep first." in one_line(shell("jobs", parent.id).output)
    git(team.repo, "merge", "--quiet", "--no-edit", parent.branch)
    landing.Landing(team.jobs, team.store).look(time.time())
    git(team.repo, "update-ref", "-d", f"refs/heads/{worker.branch}")
    [entry] = left_of(parent)
    assert (entry["branch"], entry["commit"], entry["place"]) == (None, commit, f"in the commit {commit}")
    [listed] = client.Client().get("/copies")["copies"]
    assert listed["kept"] == f"{copies.NOT_COMBINED}{commit[:12]}"
    assert client.Client().get(f"/jobs/{parent.id}/watch")["recap"].count("worker 2 is not in the result") == 1
    assert "The work of Worker 2" not in client.Client().get(f"/jobs/{parent.id}/watch")["recap"]
    for words in (["jobs", parent.id], ["review", parent.id]):
        text = one_line(shell(*words).output)
        assert "The work of Worker 2" not in text, "its report has that"
        assert f"To take the work of Worker 2, in the project folder: git merge {commit}" in text
        assert f"To drop all work of this team: retep review {parent.id}, then discard" in text
        assert "Merge what you want to keep first." not in text, "its own work is merged"
        assert TAKEN_OVER not in text

    # The step that is told works, also where the person has to settle the clash.
    merging = subprocess.run(["git", "-C", str(team.repo), "merge", commit], capture_output=True, text=True)
    assert merging.returncode == 1 and "CONFLICT" in merging.stdout
    (team.repo / "same.txt").write_text("both\n")
    git(team.repo, "commit", "--quiet", "-am", "Take both")
    assert left_of(parent) == []
    for command in ("jobs", "review"):
        text = one_line(shell(command, parent.id).output)
        assert TAKEN_OVER in text and "To take the work" not in text
    [listed] = client.Client().get("/copies")["copies"]
    assert (listed["kept"], listed["merged"]) == (None, True)
    assert client.Client().post(f"/jobs/{parent.id}/clear")["job"]["worktree"] is None


def test_in_simple_words_no_commit_is_named_where_the_recap_stands(team):
    parent, _, commit = clashed_team(team)
    seen = client.Client().get(f"/jobs/{parent.id}/watch")["recap"]
    assert commit not in seen and "git diff" not in seen
    assert f"Details: retep jobs {parent.id}" in seen
    assert f"git diff {parent.base_commit} {commit}" in one_line(shell("jobs", parent.id).output)
    team.config.eli5 = False
    assert commit in client.Client().get(f"/jobs/{parent.id}/watch")["recap"]


def test_a_file_that_git_ignores_is_named_when_the_copy_is_put_away(team):
    (team.repo / ".git" / "info" / "exclude").write_text("results/\n.venv/\n")
    made = "mkdir results .venv; echo x > new.txt; echo a > results/run.csv; echo 'home = x' > .venv/pyvenv.cfg"
    team.agent.script("worker", {"shell": made})
    team.agent.script("checker", {**checked("pass", "approve"), "shell": "mkdir results; echo a > results/again.csv"})
    parent = team.wait(team.team("Fix it").id, seconds=60)
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    worker = team.child(parent.id, "worker", 1)
    folder = paths.set_aside_root().resolve() / worker.id / "app"
    assert (folder / "results" / "run.csv").exists()
    assert "Not looked into: .venv." in worker.note
    for words in ("watch", "jobs", "review"):
        text = shell(words, parent.id).output
        assert text.count("results/run.csv") == 1 and str(folder) in text.replace("\n", "").replace(" ", ""), words
        assert "again.csv" not in text, "what a checker changes is dropped"
    # That is so in nearly every project, and says nothing about this job.
    assert "Not looked into" not in shell("watch", parent.id).output


def test_a_copy_that_cannot_be_looked_through_is_still_put_away_and_says_so(team, monkeypatch):
    def fail(job, project):
        raise GitError("no such luck")

    monkeypatch.setattr(copies, "only_here", fail)
    parent = team.wait(team.team("Fix it").id, seconds=60)
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    assert copies.UNREAD in team.child(parent.id, "worker", 1).note
    assert copies.UNREAD in client.Client().get(f"/jobs/{parent.id}/watch")["recap"]


def test_review_lists_a_stopped_team_whose_agents_left_work(team):
    parent, workers = stopped_team(team)
    assert parent.changed_files == []
    output = shell("review").output
    assert parent.id in output and "No job has changes" not in output
    assert "has work of its agents that is not in the result" in one_line(output)
    assert [job["id"] for job in json.loads(shell("review", "--json").output)["jobs"]] == [parent.id]
    client.Client().post(f"/jobs/{parent.id}/discard")
    assert "No job has changes that wait for a review." in shell("review").output


def test_clashed_work_whose_changes_the_person_made_too_is_not_named(team):
    parent, _, _ = clashed_team(team)
    (team.repo / "same.txt").write_text("two\n")
    git(team.repo, "add", "same.txt")
    git(team.repo, "commit", "--quiet", "-m", "By hand")
    assert left_of(parent) == []


@pytest.mark.parametrize("changed, landed_at, is_warned", [(["a.py"], None, True), (["a.py"], NOW, False), ([], None, False)])
def test_dropping_what_an_agent_left_is_said_to_drop_the_good_work_too(changed, landed_at, is_warned):
    entry = {"id": "aa0001", "name": "Worker 2", "branch": "retep/aa0001", "commit": None, "place": "there", "can_merge": True}
    job = sent(state="succeeded", worktree="/made/up", changed_files=changed, landed_at=landed_at)
    job["not_combined"] = [entry]
    drop = "To drop all work of this team: retep review 5c1e07, then discard."
    assert not_combined_lines(job)[-1] == (f"{drop} Merge what you want to keep first." if is_warned else drop, "")


def test_a_copy_that_stays_says_how_to_end_that(team):
    parent, workers = stopped_team(team)
    end = time.monotonic() + 20
    while team.jobs.copies_of_ended_teams():
        assert time.monotonic() < end
        time.sleep(0.05)
    text = one_line(shell("jobs", parent.id).output)
    for number, worker in enumerate(workers, start=1):
        assert f"To take the work of Worker {number}, in the project folder: git merge {worker.branch}" in text
    assert text.count("To drop all work of this team") == 1
    git(team.repo, "merge", "--quiet", "--no-edit", workers[0].branch)
    assert [entry["branch"] for entry in left_of(parent)] == [workers[1].branch]


def test_a_discarded_team_keeps_its_plan_and_is_told_of_once(team):
    parent, _ = stopped_team(team)
    before = client.Client().get(f"/jobs/{parent.id}/watch")["agents"]
    client.Client().post(f"/jobs/{parent.id}/discard")
    seen = client.Client().get(f"/jobs/{parent.id}/watch")
    names = [agent["name"] for agent in seen["agents"]]
    assert names == [agent["name"] for agent in before] == ["Orchestrator", "Worker 1", "Worker 2", "Tester", "Reviewer"]
    assert "no usable plan" not in str(seen)
    assert seen["recap"].count("Its work was discarded.") == 1
    assert "The copies and branches of its agents went with it." in seen["recap"]
    assert "Worker 1:" not in seen["recap"] and "Orchestrator:" not in seen["recap"]


def test_a_merge_is_a_line_of_its_own_that_names_whose_work_it_takes():
    entries = []
    for piece in (1, 2):
        commit = str(piece) * 40
        entries.append({"id": f"aa000{piece}", "name": f"Worker {piece}", "branch": None, "commit": commit, "place": f"in the commit {commit}", "can_merge": True})
    job = sent(state="failed", ending="stuck", worktree="/made/up", report=SAID)
    job["not_combined"] = entries
    for view in (render_job(job, NOW), review.render_review(job, "", NOW)):
        output = io.StringIO()
        Console(file=output, width=40).print(view, crop=False)
        text = output.getvalue()
        for piece in (1, 2):
            assert f"\n    git merge {str(piece) * 40}\n" in text
            assert f"To take the work of Worker {piece}, in the project folder:" in one_line(text)


def test_why_a_team_asks_is_in_its_first_sentence_only():
    asked = Report("needs_approval", "Worker 1 asks for the profile edit+network: To install it.\n\nWorker 2: Did it.", "edit+network", "To install it.")
    job = sent(state="needs_approval", ending="approval", report=asked)
    text = show(render_job(job, NOW))
    assert text.count("To install it.") == 1 and "reason:" not in text and "asks for:" not in text
    assert "reason: To install it." in show(render_job({**job, "is_team": False}, NOW))


def test_a_team_is_named_by_the_agent_that_was_chosen():
    """The job's own agent stays the one it was submitted with."""
    text = show(render_job(sent(state="failed", ending="stuck", agent="claude", chosen_agent="codex"), NOW))
    assert "team (codex)" in text and "claude" not in text


def test_a_job_that_waits_is_not_said_to_be_that(monkeypatch):
    job = {**sent(state="queued"), "waits_until": time.time() + 60}

    class Asked:
        def get(self, path, timeout=0):
            return {"job": job}

        def post(self, path, body=None, timeout=0):
            return {"job": job}

    monkeypatch.setattr(client, "Client", Asked)
    for words in (["review", "5c1e07"], ["approve", "5c1e07"]):
        text = one_line(shell(*words).output)
        assert "waits until" in text and "is waits" not in text


def test_a_plan_that_has_reset_is_not_waited_for():
    job = sent(state="failed", ending="plan_used_up")
    assert ("Go on with what is left:", "retep resume 5c1e07") in next_steps(job, NOW)
    assert "--after-reset" not in "".join(commands_of(job))


def test_what_a_discarded_report_names_is_said_to_be_discarded():
    report = Report("blocked", "This stopped at your limit.\n\nThe work of worker 2 is not in the result.", None, None, result={"ending": "limit"})
    job = sent(state="cancelled", ending="limit", report=report)
    job["not_combined"] = []
    for text in (show(render_job(job, NOW)), show(review.render_review(job, "", NOW))):
        assert DISCARDED in one_line(text) and TAKEN_OVER not in one_line(text)
    kept = {**job, "worktree": "/made/up", "branch": "retep/5c1e07"}
    assert TAKEN_OVER in one_line(show(render_job(kept, NOW)))


@pytest.mark.parametrize("is_first", [False, True])
def test_ignored_files_of_an_agent_are_named_before_they_are_moved_and_after(team, monkeypatch, is_first):
    if is_first:
        discard_agents = runner.Runner._discard_agents

        def after_the_copies(self, parent):
            # The runner puts copies away too, as soon as the team is over.
            for child in self._jobs.all_children(parent.id):
                if child.worktree is not None:
                    self._put_copy_away(child.id)
            return discard_agents(self, parent)

        monkeypatch.setattr(runner.Runner, "_discard_agents", after_the_copies)
    (team.repo / ".git" / "info" / "exclude").write_text("secret.env\n")
    blocked = {"shell": "echo KEY=made-up > secret.env", "report": {"outcome": "blocked", "reason": "It needs a key."}}
    team.agent.script("orchestrator", plan([], []))
    team.agent.script("worker 1", {"shell": "true"})
    team.agent.script("worker 2", blocked)
    parent = team.wait(team.team("Fix it").id, seconds=60)
    worker = team.child(parent.id, "worker", 2)
    assert (worker.worktree / "secret.env").exists()
    told = one_line(shell("jobs", "copies", typed="n\n").output)
    assert "because no work is only there" not in told
    assert f"{parent.id}: Worker 2: {copies.ONLY_HERE}secret.env." in told
    assert told.index("secret.env") < told.index("[y/N]")
    note = client.Client().post(f"/jobs/{parent.id}/discard")["job"]["note"]
    assert f"Worker 2: {copies.ONLY_HERE}secret.env." in note
    folder = paths.set_aside_root().resolve() / worker.id / "app"
    assert (folder / "secret.env").exists()
    seen = client.Client().get(f"/jobs/{parent.id}/watch")["recap"]
    assert seen.count("secret.env") == 1 and str(folder) in seen
    assert str(folder) in shell("jobs", parent.id).output.replace("\n", "").replace(" ", "")
