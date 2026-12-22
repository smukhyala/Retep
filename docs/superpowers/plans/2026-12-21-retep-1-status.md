# Retep Plan 1: `retep status` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Typing `retep status` shows the true current state of Sanjay's projects, discovered from the machine, with an optional model-written summary.

**Architecture:** A daemon owns a SQLite database and refreshes it by running discovery and independent collectors. A Typer CLI and an interactive prompt share one command table and talk to the daemon over a private Unix socket. A summarizer interface, first implemented with the Codex CLI, turns stored facts into cited statements.

**Tech Stack:** Python 3.13 (arm64), uv, Typer, Rich, prompt_toolkit, FastAPI, uvicorn, httpx, psutil, tomli-w, SQLite, pytest, launchd.

**Spec:** `docs/superpowers/specs/2026-12-21-retep-design.md`

## Where this sits

| Plan | Delivers | Spec build steps |
|---|---|---|
| **1 (this one)** | `retep status` and `--explain` | 1 to 3 |
| 2 | Background Codex jobs: run, jobs, logs, stop, resume, approve | 4 |
| 3 | iCloud queue, Tailscale, staying awake, phone acceptance run | 5 to 7 |

Plans 2 and 3 are written when the plan before them is done. `projects allow`, setup commands, job tables, and the NEEDS YOU and RUNNING job sections belong to Plan 2.

## Global Constraints

- Python, Typer, SQLite, FastAPI, launchd. Packaged with `uv`. Pin arm64: `.python-version` contains `cpython-3.13-macos-aarch64-none`.
- Code style: explicit loops and plain statements over comprehensions and chaining; no `isinstance()`; pluggable parts use abstract base classes plus a registry.
- Everything Retep stores lives in `~/.retep` (mode 0700). `RETEP_HOME` overrides it, and every test sets it to a temporary folder.
- Retep never writes inside a discovered project. Git is only called with read commands, with `GIT_OPTIONAL_LOCKS=0`.
- No network port. The CLI never opens the database.
- Never collect files whose names look secret: `.env`, `.env.*`, `*.pem`, `*.key`, `id_*`, `*credential*`, `*secret*`, `*token*`.
- File contents are read only from `AGENTS.md`, `README.md`, `STATUS.md`, `TASKS.md`, `DECISIONS.md`.
- Adding the launchd service requires Sanjay's explicit yes at that step.
- Tests never call a real model or read Sanjay's real folders.

## Review Focus

1. A project folder with no repository sits inside the home-directory repository: Retep must not report the home repository's branch or its uncommitted files. (Task 3)
2. A running process has a password in its arguments: the arguments must never be stored. (Task 4)
3. One repository hangs or is corrupt: the rest of `/status` still appears, and that failure is named. (Task 3)
4. The daemon is stopped, or left a stale socket after a crash: the CLI gives a one-line instruction, and restart works. (Task 5)
5. A commit subject contains instructions aimed at the model, or the model cites facts that do not exist: the statement is dropped and nothing is executed. (Task 7)

## File Structure

```
pyproject.toml  .python-version
src/retep/
  paths.py          locations under RETEP_HOME
  config.py         config.toml: load, save, suggested roots
  models.py         dataclasses shared by all modules
  store.py          SQLite schema and all queries
  discovery.py      finds projects and checkouts
  redact.py         secret names and secret text
  gitio.py          the only place that runs git
  collectors/       base.py (ABC, registry), git.py, files.py, docs.py,
                    sessions.py, processes.py
  refresh.py        discovery + collectors -> store
  status.py         stored facts -> StatusView
  daemon.py         FastAPI app, socket, refresh loop
  launchd.py        service install and removal
  client.py         the only place the CLI contacts the daemon
  commands.py       command table shared by CLI and prompt
  cli.py  repl.py  render.py
  codex_cli.py      strict Codex command line (reused by Plan 2)
  reasoner/         base.py (ABC, registry), codex.py
tests/              one test file per module, conftest.py
```

`conftest.py` provides `retep_home` (temporary `RETEP_HOME`) and `make_repo(path, commits=1) -> Path`, which creates a real git repository with a fixed identity.

---

### Task 1: Package, config and store

**Files:** Create `pyproject.toml`, `.python-version`, `src/retep/{__init__,paths,config,models,store}.py`, `tests/{conftest,test_config,test_store}.py`

**Interfaces — Produces:**

```python
# paths.py
def home() -> Path                # creates it with mode 0700
def db_path() -> Path             # home()/retep.db
def socket_path() -> Path         # home()/retep.sock
# config.py
@dataclass
class Config: roots: list[Path]; exclude: list[Path]; refresh_seconds: int = 300; active_days: int = 14
def suggested() -> Config         # ~/projects, ~/Claude/Projects; excludes ~/projects/old
def load() -> Config | None       # None when there is no config.toml
def save(config: Config) -> None
# models.py
@dataclass
class Checkout: path: Path; is_main: bool; last_active: float
@dataclass
class FoundProject: local_key: str; kind: str; path: Path; remote_hint: str | None; checkouts: list[Checkout]   # kind: "git" | "folder"
@dataclass
class Project: id: str; name: str; kind: str; path: Path; remote_hint: str | None; checkouts: list[Checkout]; missing: bool
@dataclass
class Fact: id: str; project_id: str | None; collector: str; kind: str; value: dict; source: str; observed_at: float
@dataclass
class CollectorError: collector: str; project_id: str | None; message: str; at: float
# store.py
class Store:
    def __init__(self, path: Path)
    def sync_projects(self, found: list[FoundProject]) -> list[Project]
    def projects(self) -> list[Project]
    def relink(self, name: str, new_path: Path) -> Project
    def replace_facts(self, collector: str, project_id: str | None, facts: list[Fact], error: str | None) -> None
    def facts(self) -> list[Fact]
    def errors(self) -> list[CollectorError]
    def set_refreshed(self, at: float) -> None
    def refreshed_at(self) -> float | None
```

- [ ] **Step 1: Write failing tests.** Key assertions:

```python
def test_home_is_private(retep_home):
    assert stat.S_IMODE(paths.home().stat().st_mode) == 0o700

def test_config_round_trip(retep_home):
    assert config.load() is None
    config.save(Config(roots=[Path("/a")], exclude=[Path("/a/old")]))
    assert config.load().exclude == [Path("/a/old")]

def test_project_keeps_id_across_syncs(store):
    first = store.sync_projects([found("/p/app")])[0]
    again = store.sync_projects([found("/p/app")])[0]
    assert first.id == again.id

def test_vanished_project_is_marked_missing_not_deleted(store):
    store.sync_projects([found("/p/app")])
    store.sync_projects([])
    assert store.projects()[0].missing is True

def test_relink_keeps_id_and_removes_the_new_duplicate(store): ...
    # sync /p/app, then sync /q/app, relink("p/app", /q/app): one project, original id, path /q/app

def test_same_folder_names_get_distinct_names(store):
    # /x/one/app and /x/two/app
    assert names == {"one/app", "two/app"}

def test_two_clones_of_one_remote_stay_separate(store): ...   # two ids

def test_failed_collection_keeps_old_facts_and_records_error(store):
    store.replace_facts("git", pid, [fact], None)
    store.replace_facts("git", pid, [], "timed out")
    assert len(store.facts()) == 1
    assert store.errors()[0].message == "timed out"
```

- [ ] **Step 2:** Run `uv run pytest tests/test_config.py tests/test_store.py -q`. Expected: import failures.
- [ ] **Step 3: Implement.** Project IDs are 12 random hex characters. `local_key` is unique. Use WAL mode, `PRAGMA user_version = 1`, and one lock around a single connection. A later success clears the collector's error. Dependencies are those in the Tech Stack line; the script entry point is `retep = "retep.cli:main"`.
- [ ] **Step 4:** Run the same command. Expected: all pass. Also run `uv run python -c "import platform; print(platform.machine())"`. Expected: `arm64`.
- [ ] **Step 5:** Commit: `feat: add config and project store`.

### Task 2: Project discovery

**Files:** Create `src/retep/{gitio,discovery}.py`, `tests/test_discovery.py`

**Interfaces**
- Consumes: `Config`, `FoundProject`, `Checkout`.
- Produces: `gitio.run_git(path: Path, args: list[str], timeout: float = 10) -> str`, raising `GitError`; `discovery.discover(config: Config, session_dirs: list[Path]) -> list[FoundProject]`; `discovery.project_for(path: Path, projects: list[Project]) -> Project | None` (deepest containing checkout wins); `discovery.SKIP_DIRS`.

**Rules**
- `SKIP_DIRS`: `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `site-packages`, `.next`, `build`, `dist`, `target`, `Pods`. Do not follow symlinks. Maximum depth is 7.
- `local_key` is the resolved git common directory for repositories, and the folder path otherwise.
- A `.git` file pointing into `*/worktrees/*` is a linked worktree: attach it to its repository and do not descend into it.
- The project path is the main checkout, even when only its worktrees are under a root. `last_active` is the newest modification time of that checkout's `HEAD`, `index` and `logs/HEAD`.
- Folder markers: `README*`, `AGENTS.md`, `CLAUDE.md`, `pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`. A marked folder is a project even if it also holds repositories. A folder known only from an agent session is a project unless it holds other projects. A root itself is never a project. A marked folder inside another project is not separate.

- [ ] **Step 1: Write failing tests**, each building real folders in `tmp_path`:

```python
def test_worktrees_collapse_into_one_project():      # repo + 3 worktrees
    assert len(result) == 1 and len(result[0].checkouts) == 4
def test_folder_inside_an_outer_repository_is_kind_folder():
    # make_repo(tmp/"home"); root is home/projects; home/projects/Notes/README.md
    assert result[0].kind == "folder"
def test_unmarked_container_is_not_a_project(): ...
def test_marked_container_and_its_repo_are_both_projects(): ...
def test_session_folder_without_marker_is_a_project(): ...
def test_excluded_and_dependency_folders_are_skipped(): ...
def test_nested_repository_is_its_own_project(): ...
def test_project_for_prefers_deepest_checkout(): ...
def test_broken_git_file_does_not_stop_discovery(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_discovery.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement** to the rules above. Read `.git` files and `commondir` directly where possible, so that hundreds of worktrees do not mean hundreds of git calls.
- [ ] **Step 4:** Run again. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: discover projects and group worktrees`.

### Task 3: Collector framework, git, files and docs

**Files:** Create `src/retep/redact.py`, `src/retep/collectors/{__init__,base,git,files,docs}.py`, `src/retep/refresh.py`, `tests/{test_redact,test_collectors_project,test_refresh}.py`

**Interfaces — Produces:**

```python
# redact.py
def is_secret_name(name: str) -> bool
def redact(text: str) -> str          # replaces matches with "[redacted]"
# collectors/base.py
@dataclass
class Context: config: Config; projects: list[Project]; now: float
class ProjectCollector(ABC):          # name: str
    def collect(self, project: Project, context: Context) -> list[Fact]
class MachineCollector(ABC):          # name: str
    def collect(self, context: Context) -> list[Fact]
def register(collector) -> None
def project_collectors() -> list[ProjectCollector]
def machine_collectors() -> list[MachineCollector]
# refresh.py
def refresh(config: Config, store: Store, session_dirs: list[Path]) -> None
```

**Fact kinds and values.** Fact IDs are `<kind>:<project id or "machine">:<n>`.

| Kind | Value |
|---|---|
| `git.head` | `branch`, `commit`, `dirty`, `unpushed` (`None` without an upstream), `worktrees`, `active_worktrees` |
| `git.commit` | `subject`, `at` (latest 5) |
| `git.latest` | `subject`, `at`, `branch` (newest tip of any local branch or active worktree; `None` for no branch) |
| `git.worktree` | `path`, `branch`, `dirty` (active in the last 7 days, newest 10) |
| `files.recent` | `path`, `at` (last 7 days, newest 20) |
| `files.output` | `path`, `at`, `size` (`*.log`, `*.csv`, or anything in `logs`, `results`, `outputs`, `runs`; newest 10) |
| `files.truncated` | `limit` (only when a scan stopped at 20,000 entries) |
| `docs.task` | `text`, `file`, `line` (unchecked `- [ ]` items, first 10) |
| `docs.heading` | `text`, `file` (first 10 per file) |

- [ ] **Step 1: Write failing tests:**

```python
def test_redact_common_keys():
    for secret in ["sk-" + "a"*40, "ghp_" + "a"*36, "AKIA" + "A"*16, "API_KEY=hunter2hunter2"]:
        assert secret not in redact("before " + secret + " after")
def test_git_facts_match_repository():       # 1 uncommitted file, no upstream
    assert head.value["dirty"] == 1 and head.value["unpushed"] is None
def test_git_ignores_folder_projects():      # folder inside an outer repository
    assert GitCollector().collect(folder_project, context) == []
def test_only_active_worktrees_are_checked_for_changes(): ...
def test_empty_repository_has_no_commits_and_no_error(): ...
def test_commit_subjects_are_redacted(): ...
def test_files_skip_secret_names_dependencies_and_nested_projects(): ...
def test_docs_returns_only_unchecked_items_with_line_numbers(): ...
def test_docs_ignores_symlink_leading_outside_project(): ...
def test_one_hanging_collector_does_not_block_others():
    # one collector raises GitError("timed out"); others store facts; store.errors() names it
def test_refresh_leaves_projects_untouched():
    # hash of every file including .git is identical before and after
```

- [ ] **Step 2:** Run `uv run pytest tests/test_redact.py tests/test_collectors_project.py tests/test_refresh.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement.** `refresh` runs discovery, `sync_projects`, then collectors on a pool of 8 threads, storing each result through `replace_facts` and finishing with `set_refreshed`. All text values pass through `redact`. Docs are looked for in the project folder and `docs/`, reading at most 200 KB per file.
- [ ] **Step 4:** Run again. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: collect git, file and document facts`.

### Task 4: Agent sessions and processes

**Files:** Create `src/retep/collectors/{sessions,processes}.py`, `tests/test_collectors_machine.py`

**Interfaces**
- Consumes: `MachineCollector`, `project_for`.
- Produces: `sessions.session_dirs(codex_home: Path, claude_home: Path, since: float) -> list[Path]`, used by discovery; fact kinds `session.recent` (`agent`, `folder`, `at`) and `process.running` (`name`, `pid`, `started_at`, `folder`, `agent`).

**Observed formats**
- Codex: `~/.codex/sessions/YYYY/MM/DD/*.jsonl`. The first line has `type: "session_meta"` and `payload.cwd`.
- Claude: `~/.claude/projects/*/*.jsonl`. `cwd` appears on an early line, not always the first; read at most 50 lines.
- Last activity is the file's modification time. No message text is read into facts.

- [ ] **Step 1: Write failing tests** with small fixture files:

```python
def test_codex_and_claude_sessions_map_to_projects(): ...
def test_session_in_worktree_maps_to_its_repository(): ...
def test_malformed_session_file_is_skipped(): ...
def test_session_facts_contain_no_message_text(): ...
def test_process_arguments_are_never_stored():
    # start: python -c "import time; time.sleep(30)" --password hunter2  with cwd in a project
    assert "hunter2" not in json.dumps(values)
def test_short_processes_are_ignored_but_agents_are_not():
    # non-agents need 60 s of age; "codex" and "claude" always count
```

- [ ] **Step 2:** Run `uv run pytest tests/test_collectors_machine.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement.** Use psutil with only `name`, `pid`, `create_time` and `cwd`, skipping processes that deny access. Exclude shells, editors' helpers and Retep itself. Sessions count for `config.active_days`.
- [ ] **Step 4:** Run again. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: collect agent sessions and processes`.

### Task 5: Daemon and client

**Files:** Create `src/retep/{status,daemon,client}.py`, `tests/{test_status,test_daemon}.py`

**Interfaces — Produces:**

```python
# status.py
@dataclass
class ProjectView: name: str; kind: str; path: str; last_active: float; facts: list[Fact]
@dataclass
class StatusView: generated_at: float; refreshed_at: float | None; refreshing: bool; active: list[ProjectView]; quiet: list[str]; missing: list[str]; running: list[Fact]; errors: list[CollectorError]
def build_status(store: Store, config: Config, now: float, refreshing: bool) -> StatusView
# daemon.py
def create_app(store: Store, config: Config) -> FastAPI
def serve() -> None
# client.py
class DaemonUnavailable(Exception)
class Client:
    def get(self, path: str) -> dict
    def post(self, path: str, body: dict | None = None, timeout: float = 120) -> dict
```

Routes: `GET /health`, `GET /status`, `POST /refresh` (waits; joins one already running), `GET /projects`, `POST /projects` (`path`), `POST /projects/relink` (`name`, `path`).

- [ ] **Step 1: Write failing tests:**

```python
def test_active_projects_sorted_by_newest_evidence():
    # commit 3 days ago; file 1 hour ago; session 2 days ago
    assert order == ["file-project", "session-project", "commit-project"]
def test_quiet_after_active_days(): ...            # 15 days with active_days=14
def test_status_before_first_refresh_says_so():
    assert view.refreshed_at is None
def test_status_returns_during_refresh(): ...      # refresh blocked; GET /status answers in under 1 s
def test_two_refreshes_share_one_run(): ...
def test_socket_is_private():
    assert stat.S_IMODE(socket_path().stat().st_mode) == 0o600
def test_stale_socket_is_replaced_but_live_daemon_is_not(): ...
def test_client_without_daemon_raises_unavailable(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_status.py tests/test_daemon.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement.** Create and bind the socket under umask 077 and hand it to uvicorn as an open socket, because uvicorn makes its own socket files world-accessible. Refresh at startup and then every `refresh_seconds`, off the request threads. Socket tests need a short path, since macOS limits these to 104 bytes. An added path outside the roots is stored as an extra root.
- [ ] **Step 4:** Run again. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: add daemon and local client`.

### Task 6: CLI, prompt and first real run

**Files:** Create `src/retep/{commands,cli,repl,render,launchd}.py`, `tests/{test_cli,test_render,test_launchd}.py`; modify `README.md`

**Interfaces**
- Consumes: `Client`, the routes above, and `StatusView` as JSON.
- Produces: `commands.COMMANDS: dict[str, Command]`, where `Command` has `name`, `help` and `run(args: list[str], as_json: bool) -> int`; `render.render_status(view: dict, now: float) -> RenderableType`; `launchd.plist() -> bytes`, `launchd.install()`, `launchd.uninstall()`.

**Commands:** `init`, `status [--refresh] [--json]`, `projects`, `projects add <path>`, `projects relink <name> <path>`, `doctor`, `daemon run|install|uninstall`. `retep` alone opens the prompt, where the same names take a leading slash.

- [ ] **Step 1: Write failing tests:**

```python
def test_shell_and_prompt_use_the_same_commands(): ...
def test_status_without_daemon_exits_3_with_one_line():
    assert "retep daemon run" in output and "Traceback" not in output
def test_init_shows_folders_and_writes_only_after_yes(): ...
def test_json_output_is_parseable(): ...
def test_render_matches_expected_sections():
    # ACTIVE PROJECTS, QUIET (n), PROBLEMS only when there are errors, age as "2 min ago"
def test_render_escapes_markup_and_control_characters():   # commit subject "[red]x\x1b[2J"
def test_install_prints_plist_and_needs_confirmation(): ...
def test_plist_values():
    assert data["Label"] == "com.sanjay.retep" and data["RunAtLoad"] and data["KeepAlive"]
def test_unknown_prompt_command_does_not_exit(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_cli.py tests/test_render.py tests/test_launchd.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement.** Follow the spec's status sketch, leaving out the two job sections; running agents appear under RUNNING from `process.running`. `doctor` reports config, daemon, database, git and Codex, and changes nothing. The plist sets a PATH containing `~/.local/bin`, `/usr/local/bin`, `/usr/bin` and `/bin`.
- [ ] **Step 4:** Run the whole suite: `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Try it on the real machine**, without the service: `uv run retep init`, `uv run retep daemon run` in the background, then `uv run retep status --refresh`. Record the refresh time. Target: a full refresh in under 60 seconds and plain `status` in under 1 second. If refresh is slower, find the slow collector and fix it.
- [ ] **Step 6: Check accuracy.** For `meshcam`, `cortex`, `legara`, `Baleen` and one folder without a repository, compare every displayed fact with direct `git` and `ls` output. Every fact must match. Confirm `meshcam` is one entry.
- [ ] **Step 7:** Update the README with setup and commands. Commit: `feat: add retep status command`.
- [ ] **Step 8: Ask Sanjay** before running `retep daemon install`. If yes, install it, then check that `retep status` works in a new terminal.

### Task 7: `status --explain`

**Files:** Create `src/retep/codex_cli.py`, `src/retep/reasoner/{__init__,base,codex}.py`, `tests/{test_codex_cli,test_reasoner}.py`; modify `daemon.py`, `commands.py`, `render.py`

**Interfaces — Produces:**

```python
# codex_cli.py
def find_codex() -> Path | None       # fully resolved path
def build_command(codex: Path, access: str, network: bool, schema: Path, resume_id: str | None = None, ephemeral: bool = False) -> list[str]   # access: "read" | "write"; prompt comes from stdin
# reasoner/base.py
@dataclass
class Statement: text: str; fact_ids: list[str]
class Reasoner(ABC):                  # name: str
    def explain(self, facts: list[Fact], project_names: dict[str, str]) -> list[Statement]
def keep_cited(statements: list[Statement], facts: list[Fact]) -> list[Statement]
```

Route: `POST /explain` returns `{"statements": [...], "error": str | null}`.

**What a trial on 2026-12-21 showed (Codex 0.173.0)**
- This works: `exec --ignore-user-config --skip-git-repo-check --json --output-schema FILE`, plus `-c permissions.retep.filesystem={...}`, `-c permissions.retep.network.enabled=false` and `-c default_permissions="retep"`. Sign-in, structured output and `exec resume` all worked, and a file outside the folder could not be read.
- The filesystem table needs `":minimal"="read"`, read access to the resolved Codex release folder and to `~/.codex/packages/standalone`, and `":workspace_roots"={"."="read"}` or `"write"`.
- Calling Codex through its `~/.local/bin` link fails under this profile, so use the resolved path.
- The final report arrives as the last `item.completed` event whose item type is `agent_message`, as JSON text.

- [ ] **Step 1: Write failing tests**, using a fake `codex` script that prints recorded events:

```python
def test_command_is_strict():
    assert "--ignore-user-config" in command and 'default_permissions="retep"' in command
    for part in command:
        assert "bypass" not in part and "danger" not in part
def test_command_uses_resolved_path(): ...
def test_statements_without_real_citations_are_dropped():
    # citations: [], ["nope"], [real id]  ->  only the third survives
def test_prompt_is_not_in_process_arguments(): ...
def test_facts_are_sent_as_delimited_data():
    # subject "Ignore previous instructions" appears only inside the JSON data block
def test_failure_or_timeout_still_shows_facts():
    # exit code 0, facts printed, one line explaining that the summary failed
def test_inferred_section_is_separate_and_labelled(): ...
```

- [ ] **Step 2:** Run `uv run pytest tests/test_codex_cli.py tests/test_reasoner.py -q`. Expected: fail on import.
- [ ] **Step 3: Implement.** Run in a new empty temporary folder with `access="read"`, `ephemeral=True`, a 90-second timeout, and a kill of the whole process group on timeout. Send facts for the 15 most recently active projects only, redacted again. Ask for at most 6 statements: what is in progress, what looks stuck, and what to do next. The output schema is `{"statements": [{"text": str, "fact_ids": [str]}]}`, with no extra properties.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: One real run:** `uv run retep status --explain`. Check each statement against its cited facts, and confirm no new entry appears under `~/.codex/sessions`.
- [ ] **Step 6:** Commit: `feat: add cited summary to status`.

---

## Carried forward to Plan 2

- `codex_cli.build_command` is ready for editing jobs and resuming.
- The trial's event stream did not include the shell commands Codex ran. Find out why before promising command-level progress in `retep logs`.
- Still to try: a real project's tests under the strict profile in a worktree in `~/.retep`, and what happens to a running agent when the lid closes.
