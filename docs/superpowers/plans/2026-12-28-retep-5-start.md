# Runs That Start: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/run` on an allowed project starts, or settles what is in the way and then starts.

**Architecture:** A small module picks an Apple Silicon Python for `uv`, and every place that runs project code uses it. The supervisor may go on to the agent after a failed setup and tells it so. The `run` command asks about permission and folders without a repository instead of being refused.

**Tech Stack:** Python 3.13, FastAPI, SQLite, Rich, prompt_toolkit, pytest.

**Spec:** `docs/superpowers/specs/2026-12-28-agent-team-design.md`, Part 1 and "The feature evaluation".

**This is plan 5 of 7.** Plan 6 (`/watch` and ELI5) and plan 7 (the team) follow, in that order.

## Global Constraints

These hold for plans 5, 6 and 7.

- Explicit loops and plain statements; no `isinstance()`; abstract base classes with a registry for what can be swapped.
- No network port, no new service, no new dependency.
- Retep never pushes, merges into the person's branches, or deletes a copy. No attempt starts twice.
- Never change a released entry of `schema.MIGRATIONS`; append.
- Text from agents, projects and logs reaches the terminal only through `render.clean`, and is stored only after `redact`.
- Tests use the `fake_agent` fixture and temporary folders. No test touches a real project, account or plan.
- User-facing text is plain, short, and names the next command.
- Every new command goes into `commands.COMMANDS`, `guide.py`, `completion.py` and the README table. `tests/test_guide.py` checks the guide.
- While working, run the named tests. The full suite takes 18 minutes and runs once at the end of each plan: `uv run pytest -q`.
- End every commit message with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

- `.python-version` holds something other than a version, such as `pypy@3.10` or two lines: leave `UV_PYTHON` alone. (Task 1)
- `uv` is a universal program with both processor types: it is not Intel. (Task 1)
- The person stops the job during setup: the agent must not start. (Task 2)
- The setup log holds a password in the line that names the cause: it is redacted in the error, the note and the prompt. (Task 2)
- The person answers no, or presses Ctrl-C, when asked to allow a project: nothing is queued. (Task 3)

---

### Task 1: The right Python

**Files:**
- Create: `src/retep/pythonchoice.py`
- Modify: `src/retep/agents/base.py` (`base_environment`), `src/retep/agents/codex.py:78`, `src/retep/agents/claude.py:90`, `src/retep/jobinput.py` (`setup_launch`), `src/retep/runner.py` (its call), `src/retep/review.py:307`, `src/retep/commands.py` (`run_doctor`)
- Test: `tests/test_pythonchoice.py`, `tests/test_agents_base.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `pythonchoice.is_intel_only(program: Path) -> bool`
  - `pythonchoice.uv_python(folder: Path) -> str | None`, the value for `UV_PYTHON`
  - `base.base_environment(folder: Path | None = None) -> dict[str, str]`
  - `jobinput.setup_launch(command: str | None, folder: Path) -> dict | None`

- [ ] **Step 1: Write the failing tests**

```python
INTEL = bytes.fromhex("cffaedfe07000001") + bytes(24)
ARM = bytes.fromhex("cffaedfe0c000001") + bytes(24)
UNIVERSAL = bytes.fromhex("cafebabe00000002") + bytes(48)

@pytest.fixture
def intel_uv(tmp_path, monkeypatch):
    program = tmp_path / "uv"
    program.write_bytes(INTEL)
    monkeypatch.setattr(pythonchoice.shutil, "which", lambda name: str(program))
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: True)
    monkeypatch.delenv("UV_PYTHON", raising=False)
    return program

@pytest.mark.parametrize("content, expected", [(INTEL, True), (ARM, False), (UNIVERSAL, False), (b"#!/bin/sh\n", False), (b"", False)])
def test_only_an_intel_program_is_intel(tmp_path, content, expected): ...

def test_an_intel_uv_is_told_to_use_apple_silicon_python(intel_uv, tmp_path):
    assert pythonchoice.uv_python(tmp_path) == "cpython-macos-aarch64"

@pytest.mark.parametrize("pinned, expected", [
    ("3.12\n", "cpython-3.12-macos-aarch64"),
    ("3.12.4", "cpython-3.12.4-macos-aarch64"),
    ("pypy@3.10", None),
    ("3.12\n3.11\n", None),
])
def test_a_pinned_version_is_kept(intel_uv, tmp_path, pinned, expected): ...

def test_a_native_uv_and_an_intel_mac_are_left_alone(intel_uv, tmp_path, monkeypatch):
    intel_uv.write_bytes(ARM)
    assert pythonchoice.uv_python(tmp_path) is None
    intel_uv.write_bytes(INTEL)
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: False)
    assert pythonchoice.uv_python(tmp_path) is None

def test_what_the_person_set_stays(intel_uv, tmp_path, monkeypatch):
    monkeypatch.setenv("UV_PYTHON", "3.11")
    assert base.base_environment(tmp_path)["UV_PYTHON"] == "3.11"

def test_the_environment_names_the_python_only_for_a_folder(intel_uv, tmp_path):
    assert base.base_environment(tmp_path)["UV_PYTHON"] == "cpython-macos-aarch64"
    assert "UV_PYTHON" not in base.base_environment()
```

In `test_cli.py`: `doctor` with an Intel `uv` lists `uv` as not ok, and its detail contains `Intel` and `curl -LsSf https://astral.sh/uv/install.sh | sh`. Without `uv` it lists nothing about it.

- [ ] **Step 2: Run** `uv run pytest tests/test_pythonchoice.py -q`. Expected: import error.
- [ ] **Step 3: Implement.** Read the first 8 bytes of the resolved program: a little-endian 64-bit Mach-O with processor type `0x01000007` is Intel. `_is_apple_silicon()` asks `sysctl -n hw.optional.arm64`, because an Intel Python reports the wrong machine; cache the answer. Every caller that runs project code passes the folder it runs in. `reasoner/codex.py` runs none and stays as it is.
- [ ] **Step 4: Run** `uv run pytest tests/test_pythonchoice.py tests/test_agents_base.py tests/test_codex_agent.py tests/test_claude_agent.py tests/test_job_pieces.py tests/test_cli.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `fix: use Apple Silicon Python when uv is an Intel program`

### Task 2: Going on after a failed setup

**Files:**
- Modify: `src/retep/supervisor.py`, `src/retep/attemptfiles.py`, `src/retep/runner.py` (`_launch`, `_note_setup`, `_finish`), `src/retep/jobrender.py`
- Test: `tests/test_supervisor.py`, `tests/test_runner_trouble.py`, `tests/test_job_pieces.py`

**Interfaces:**
- Produces:
  - `attemptfiles.cause(output: Path) -> str | None`: the line of a log that names the error, redacted, at most `MAX_LINE` long
  - The supervisor writes `setup.json`, `{"exit_code": int | null, "error": str | null}`, when setup ends
  - `attemptfiles.setup_failure(folder: Path) -> str | None`: `None` if there was no setup or it succeeded, or else one line

- [ ] **Step 1: Write the failing tests**

```python
BUILD_LOG = """      File "<string>", line 168, in _find_simlib
      RuntimeError: SIMLIB_PATH environment variable is not set

      hint: This usually indicates a problem with the package or the build
      environment.
  help: `simlib` (v3.13.0) was included because `sim-eval-engine` (v0.1.0)
        depends on `simlib`
"""

def test_the_cause_is_the_last_line_that_states_an_error(tmp_path):
    log = tmp_path / "setup.log"
    log.write_text(BUILD_LOG)
    assert attemptfiles.cause(log) == "RuntimeError: SIMLIB_PATH environment variable is not set"

def test_without_such_a_line_the_cause_is_the_last_one(tmp_path): ...   # "one\ntwo\n" -> "two"
def test_an_empty_or_missing_log_has_no_cause(tmp_path): ...            # None for both
def test_a_password_in_the_cause_is_redacted(tmp_path): ...

def test_the_agent_goes_on_after_a_failed_setup(running):
    running.jobs.allow(running.ids["app"], "echo 'error: no such package'; exit 4")
    job = running.wait(running.submit("fake:edit").id)
    assert job.state == "succeeded"
    assert "Setup failed: error: no such package" in job.note
    launch = running.agent.launches()[0]
    assert "The setup command failed" in launch["prompt"]
    assert "error: no such package" in launch["prompt"]
    assert "Do not say that something was tested if it could not be." in launch["prompt"]
    setup = [event for event in running.runner.events(job.id) if event.kind == "setup"]
    assert setup[0].data == {"exit_code": 4}

def test_a_stop_during_setup_starts_no_agent(running):
    running.jobs.allow(running.ids["app"], "sleep 60")
    # wait for the event setup_started, stop the job
    assert running.agent.launches() == []
    # state is "cancelled"
```

Existing tests that expect a failed setup to fail the job change to the behavior above. A setup that is stopped from outside still interrupts the job, and `resume` then runs it again.

- [ ] **Step 2: Run** `uv run pytest tests/test_job_pieces.py tests/test_runner_trouble.py tests/test_supervisor.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** A line states an error if it matches `(?i)\b(error|fatal|failed|not found|no such|denied)\b` or `^\w+(Error|Exception):`, and does not start with `hint:` or `help:`. After a failed setup that nobody stopped, the supervisor writes `setup.json`, appends this to `prompt.txt`, and goes on:

```
The setup command failed, so installed packages may be missing: <cause>
You have no way to repair that from here. Do what can be done without it.
Do not say that something was tested if it could not be. Name in your report what could not be checked.
```

`_note_setup` takes the exit code from `setup.json` instead of assuming 0.

- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat: go on without setup when it fails, and name the real cause`

### Task 3: Ask instead of refusing

**Files:**
- Create: `src/retep/runhelp.py`
- Modify: `src/retep/jobcommands.py` (`run_allow`, `run_run`)
- Test: `tests/test_runhelp.py`, `tests/test_jobcommands.py`

**Interfaces:**
- Produces:
  - `runhelp.repositories_in(folder: str, projects: list[dict]) -> list[dict]`: git projects inside it that are not missing, by name
  - `runhelp.settle(daemon: client.Client, name: str, profile: str) -> tuple[str, str] | None`: the project and profile to use, or `None` if the person said no
  - `jobcommands.ask_allow(daemon, setup: dict, command: str | None, out) -> bool`: the questions of `run_allow`, moved out of it
- Consumes: `GET /projects/setup?name=` and `GET /projects`

- [ ] **Step 1: Write the failing tests**, in the style of `tests/test_jobcommands.py`:

```python
def test_run_allows_a_project_and_goes_on(...):
    # answers: "yes"
    # POST /projects/allow came before POST /jobs, whose prompt is the task as typed

def test_run_in_a_folder_offers_the_repositories_inside(...):
    # Backyard is a folder holding gardens and orchard
    # shown: "Backyard has no repository, so agents can only read it."
    #        "1  gardens", "2  orchard", "3  Backyard, only reading"
    # answer "1" -> the job is for gardens with profile edit
    # answer "3" -> the job is for Backyard with profile read
    # Enter -> no job, exit code 1, "Nothing was started."

def test_a_no_starts_nothing(...):            # and Ctrl-C the same: no POST /jobs
def test_without_a_terminal_it_refuses_as_before(...):   # also with --json; the text names projects allow
def test_a_read_job_in_a_folder_is_not_asked_about(...):
```

- [ ] **Step 2: Run** `uv run pytest tests/test_runhelp.py tests/test_jobcommands.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** `run_run` calls `runhelp.settle` before it submits, only with a terminal and without `--json`. A chosen repository that is not allowed yet is asked about next.
- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat: settle permission and missing repositories within run`

### Task 4: `projects check`

**Files:**
- Create: `src/retep/setupcheck.py`
- Modify: `src/retep/jobroutes.py`, `src/retep/jobcommands.py`, `src/retep/commands.py` (`run_projects`), `src/retep/guide.py`, `src/retep/completion.py`, `README.md`
- Test: `tests/test_setupcheck.py`, `tests/test_jobroutes.py`, `tests/test_jobcommands.py`

**Interfaces:**
- Produces:
  - `setupcheck.check(project: Project, command: str) -> SetupCheck`, with `@dataclass SetupCheck: ok: bool; exit_code: int | None; cause: str | None; log: Path; seconds: float`
  - `POST /projects/check`, body `{"name"}`, answer `{"name", "setup_command", "ok", "exit_code", "cause", "log", "seconds"}`

- [ ] **Step 1: Write the failing tests**

```python
def test_a_working_setup_passes_and_leaves_no_branch(tmp_path, retep_home):
    project = make_project(make_repo(tmp_path / "app"))
    result = setupcheck.check(project, "touch installed")
    assert result.ok and result.exit_code == 0
    assert not (project.path / "installed").exists()
    assert "retep/" not in git(project.path, "branch", "--list", "retep/*").replace("retep/set-aside/", "")

def test_a_failing_setup_names_its_cause(...):   # "echo 'error: broken'; exit 2" -> ok False, 2, "error: broken"
def test_one_that_takes_too_long_is_ended(...):  # setupcheck.SECONDS = 1, "sleep 30" -> cause "It took longer than 1 s."; no sleep process left
```

`projects check app` prints `Setup works in app (12 s).` or `Setup fails in app: <cause>` with the log's path, and exits 0 or 1. Without a setup command it prints `app has no setup command.` `projects allow` ends with `Try its setup now: retep projects check <name>` when there is one.

- [ ] **Step 2: Run** `uv run pytest tests/test_setupcheck.py -q`. Expected: import error.
- [ ] **Step 3: Implement.** The copy comes from `isolation.create` under a fresh `secrets.token_hex(3)`, and goes through `isolation.discard_unused`. `SECONDS = 900`. The command runs in its own session with `setup_launch`'s environment, and its whole group is ended at the limit.
- [ ] **Step 4: Run** `uv run pytest tests/test_setupcheck.py tests/test_jobroutes.py tests/test_jobcommands.py tests/test_guide.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `feat: try a project's setup without an agent`
- [ ] **Step 6: Try it for real:** `uv run retep projects check gardens`, against a daemon of this checkout with a temporary `RETEP_HOME`. Expected: `Setup works in gardens`.
- [ ] **Step 7: Run the full suite.** Expected: all pass. Add decisions S1 to S3 to `docs/decisions.md`: Python choice, going on without setup, asking in `run`.

### Task 5: The feature evaluation

Runs alongside plans 5 to 7 and changes no code. It is finished last, against the finished branch.

**Files:**
- Create: `docs/evaluation/2026-12-feature-evaluation.md`

- [ ] **Step 1: Four read-only subagents** each take one area and return findings in the table's columns:
  1. Projects, status, today, week, triage, to-dos, harvest
  2. Accounts: Google, Canvas, Granola, school, GitHub, mail, calendar
  3. Jobs, review, copies, handoff, memory, agents, usage
  4. Installing, daemon, launchd, phone, notifications, upgrade, docs, security
- [ ] **Step 2: Write the document.** For each feature: what it does; works, partly or not; the evidence (command, test or `file:line`); what daily use needs; what sharing needs. "Built but never used for real" is its own answer, and applies to the phone.
- [ ] **Step 3: Check the evidence.** The orchestrator opens every cited line and reruns at least one command per area. Only reading commands run on real accounts, and no private content goes into the document.
- [ ] **Step 4: End it** with a ranked list of what to do next, and one section each for a virtual machine, a cloud machine and Grok: what it would add, what it needs, and a recommendation.
- [ ] **Step 5: Commit** `docs: evaluate every feature for daily use and for sharing`

### Task 6: Setup on somebody else's code

Added on 2026-12-28 with Sanjay's yes, after the evaluation found it. **Built right after task 2, before task 3.**

A setup command runs without a sandbox. `do` on a pull request, and `run --from`, can start from a branch that somebody else wrote, and then setup runs their code. From now on, setup runs only on a commit that is the person's own, or that the person said yes to.

A commit is the person's own if it is in a local branch that is not `retep/*`, or in `refs/remotes/origin/HEAD`. Nothing else counts: no tag, no other remote branch, no author name, and not Retep's own unmerged work.

**Files:**
- Modify: `src/retep/isolation.py`, `src/retep/jobwork.py` (`check_reviewed`, `warnings`), `src/retep/runner.py` (`_setup_command`, `_launch`), `src/retep/models.py`, `src/retep/jobstore.py`, `src/retep/schema.py` (append a migration), `src/retep/jobroutes.py`, `src/retep/jobcommands.py` (`run_run`), `src/retep/guide.py`, `README.md`, `docs/decisions.md`
- Test: `tests/test_isolation.py`, `tests/test_runner_trouble.py`, `tests/test_jobroutes.py`, `tests/test_jobcommands.py`, `tests/test_upgrade.py`

**Interfaces:**
- Produces:
  - `isolation.is_own(main: Path, commit: str) -> bool`; raises `IsolationError` if it cannot be checked
  - `isolation.start_commit(project: Project, from_ref: str | None) -> str`
  - `JobRequest.setup_commit: str | None = None` and `Job.setup_commit: str | None = None`: the commit the person agreed to run setup on. It joins the content hash only when set
  - `GET /projects/start?name=&from=` → `{"commit": str | null, "is_own": bool, "setup_command": str | null}`; for a folder without a repository, `commit` is null and `is_own` true

| Start | From | Setup |
|---|---|---|
| own commit | anywhere | runs |
| not own, `setup_commit` is the job's `base_commit` | `cli` | runs |
| not own, otherwise, or it cannot be checked | `cli` | does not run; the job goes on |
| not own, or it cannot be checked | `icloud`, `todo` | the job is refused, as today |

- [ ] **Step 1: Write the failing tests**

```python
def test_what_counts_as_own(...):
    # main: True. origin/HEAD ahead of main: True.
    # origin/feature, a tag on it, retep/abc123, a detached checkout of origin/feature: False.
    # origin/feature after a merge into main: True. No origin/HEAD: only local branches count.

def test_setup_does_not_run_on_a_branch_of_somebody_else(running):
    # from_ref origin/feature, setup touches a marker -> no marker, succeeded,
    # the note has "Setup was not run", the prompt has "The setup command was not run"
def test_it_runs_after_a_yes_to_that_commit(running): ...
def test_a_yes_does_not_cover_a_branch_that_moved(running): ...   # setup_commit is the old tip -> no marker
def test_a_resume_is_no_way_around_it(running): ...
def test_a_check_that_fails_runs_no_setup(running, monkeypatch): ...
def test_jobs_nobody_watches_are_refused(running): ...            # icloud and todo, from origin/feature

def test_run_names_the_command_and_the_commit(...):
    # "origin/feature is not on a branch of your own (commit 1a2b3c4)."
    # "Setup would run its code on this Mac, outside the sandbox: npm ci"
    # "Run setup on it? Without it, the agent works with what is there. [y/N]"
    # y -> the body has setup_commit; Enter -> it has none, and the job starts; Ctrl-C -> no job
def test_run_does_not_ask_about_own_commits_or_without_setup(...): ...
def test_without_a_terminal_or_with_json_setup_is_left_out(...): ...   # and stderr says so
```

`do` starts through `run_run`, so one test there drives `do` on a pull request up to the question.
`test_setup_of_an_earlier_jobs_code_is_warned_about` changes: that setup no longer runs without a yes.

- [ ] **Step 2: Run** `uv run pytest tests/test_isolation.py tests/test_runner_trouble.py tests/test_jobroutes.py tests/test_jobcommands.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** The daemon decides from the job's own `base_commit`, at every launch that would run setup. The question in `run` is only how a yes gets there. Asking git about a commit runs no program of the repository.
- [ ] **Step 4: Run** the same command with `tests/test_upgrade.py tests/test_finish_work.py tests/test_today.py tests/test_jobstore.py tests/test_guide.py`. Expected: pass.
- [ ] **Step 5: Commit** `fix: run setup on somebody else's code only after a yes`
