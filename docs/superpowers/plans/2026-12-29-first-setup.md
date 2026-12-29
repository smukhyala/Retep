# First Setup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A stranger clones Retep on a Mac, runs `retep init`, and ends with their agents and projects registered and a first job that works.

**Architecture:** `agentcheck.py` says how each agent stands. `firstsetup.py` holds the guided conversation and uses the daemon's existing routes for folders, projects and permission. What is the owner's (lists, Canvas address, service name) becomes a setting or a neutral name. A test installs a fresh clone into an empty home.

**Tech Stack:** Python 3.13, uv, FastAPI over a Unix socket, Rich, pytest, launchd, GitHub Actions.

**Spec:** docs/superpowers/specs/2026-12-29-first-setup-design.md

## Global Constraints

- macOS only. No new dependencies.
- No `isinstance()`; explicit loops, no chained comprehensions; docstrings and comments in the plain style of the files around them.
- All text of a project, vendor or person that is printed passes `render.clean`.
- Nothing is looked into, and no agent is allowed anywhere, before the person's yes. Without a terminal, or with `--json`, nothing is asked.
- No account name or address of a person is shown, stored or logged by setup.
- Who uses Retep today sees no change in lists, connections, roles or jobs.
- The repository is public: no names of private projects, companies, courses or people in code, tests, docs or commit messages. Use made-up ones.
- Tests never touch the real home, Keychain, `launchctl`, Codex or Claude.
- Each task runs only the test files it touches; the whole suite runs once at the end with `uv run --with pytest-xdist pytest -q -n 8`.

## Review Focus

1. `claude auth status` or `codex login status` hangs, prints something new or exits oddly: shown as `?`, never as ready or as signed out, within 15 seconds (Task 2).
2. Ctrl-C or Ctrl-D at any question: what was agreed so far is kept, the rest is not asked, no traceback, and running `init` again goes on from there (Task 5).
3. A typed folder has spaces, a `~`, quotation marks or does not exist: read as meant, or refused in one line and asked again (Task 5).
4. No project is found, or only folders without a repository: the permission question is left out and the end says how to add one (Task 5).
5. A person's `config.toml` has a comment or setting that this version does not know, or a list named like a built-in one in other letters: the home still opens (Task 3).

---

### Task 1: A short temporary folder for Claude

**Files:** Modify `src/retep/paths.py` (near `temporary_folder`), `src/retep/runner.py:1249` and where an attempt ends, `src/retep/agents/claude.py:33-82`, `src/retep/agents/base.py`. Test `tests/test_paths.py`, `tests/test_claude_agent.py`, `tests/test_runner.py`.

**Interfaces:**
- Produces: `paths.short_temporary_folder(job_id: str) -> Path`, below `/private/tmp/r<uid>`; `paths.SHORT_TEMPORARY: Path` (`/private/tmp`), which tests replace; `Agent.longest_temporary: int | None = None` in `base.py`, 33 for Claude.

- [ ] **Step 1: Failing tests.** `test_a_long_home_gives_claude_a_short_folder`: with `RETEP_HOME` such that `<home>/tmp/1aff2a` has 34 characters, the launch request of a Claude job has `temporary == SHORT_TEMPORARY/f"r{os.getuid()}"/"1aff2a"`; with 33 it is `<home>/tmp/1aff2a`; for Codex it never changes. `test_the_longest_user_id_fits`: `len(f"/private/tmp/r{2**32 - 1}/1aff2a") <= 33`. `test_a_short_folder_that_is_not_ours_is_refused`, each raising `RuntimeError` with one line naming the path and creating nothing: `r<uid>` is a link, is a file, belongs to another user (replace `os.lstat`), or is open to others (mode 0755) — the last is refused, not repaired. `test_a_short_folder_goes_with_its_attempt`: gone after the attempt ended, was stopped, or the daemon was killed and started again; what a link inside it points to stays.
- [ ] **Step 2:** Run them; expected FAIL, `short_temporary_folder` missing.
- [ ] **Step 3: Implement.** Create with `os.mkdir(path, 0o700)` and check with `os.lstat`; use directory descriptors (`dir_fd`) so that nothing is swapped between check and use. The runner chooses by `agent.longest_temporary`. The refusal in `claude.py` stays for what still does not fit.
- [ ] **Step 4:** Run the three files; expected PASS.
- [ ] **Step 5: Commit** `fix: give Claude a short temporary folder where the user name is long`.

### Task 2: How each agent stands

**Files:** Create `src/retep/agentcheck.py`, `tests/test_agentcheck.py`. Modify `src/retep/commands.py:514-540` (`run_doctor`). Test `tests/test_cli.py`.

**Interfaces:**
- Produces:
  `@dataclass(frozen=True) class Standing: name: str; state: str; detail: str` with state one of `"ready"`, `"unknown"`, `"signed_out"`, `"too_old"`, `"missing"`;
  `check(name: str) -> Standing`, `check_all() -> list[Standing]` (Codex, then Claude);
  `is_usable(standing: Standing) -> bool` (ready or unknown);
  `SIGN_IN = {"codex": ["codex", "login"], "claude": ["claude", "auth", "login"]}`;
  `INSTALL = {"codex": "https://developers.openai.com/codex/cli", "claude": "https://code.claude.com/docs/en/setup"}` (open both pages and correct them if they have moved).

- [ ] **Step 1: Failing tests** with small scripts as programs. Codex: exit 0 → ready; exit 1 with "Not logged in" → signed_out; any other exit, or 15 s without an end → unknown, and the process is gone. Claude: `{"loggedIn": true, "email": "a@example.com"}` → ready, and `example.com` is in neither `detail` nor the log; `{"loggedIn": false}` → signed_out, whatever the exit code; no JSON, or no `loggedIn` → unknown; older than `claude_cli.OLDEST` → too_old. An agent signed in by an API key counts as ready.
- [ ] **Step 2:** Run; expected FAIL, no module.
- [ ] **Step 3: Implement** with `find_codex`, `find_claude`, `version_problem`; both agents are asked at the same time.
- [ ] **Step 4: `doctor`:** its lines for the agents come from `check_all`. It fails (exit 1) if no agent is usable, not for one that is missing, and not for `unknown`. With only Claude usable it says: `ask, work and harvest need Codex`. Test each.
- [ ] **Step 5:** Run both files; PASS. **Commit** `feat: say whether each agent is there and signed in`.

### Task 3: Lists and the Canvas address are the person's

**Files:** Modify `src/retep/todo.py`, `todoroutes.py`, `todocommands.py`, `triage.py`, `skydive.py`, `harvester.py`, `config.py`, `daemon.py`, `canvascommands.py`, `canvas.py`, `guide.py`, `README.md`. Test `tests/test_todo.py`, `test_triage.py`, `test_config.py`, `test_canvas.py`, `test_guide.py`.

**Interfaces:**
- Produces: `Config.lists: list[str] | None = None` (None: a home from before, not settled yet); `todo.NEW_LISTS = ["Work", "Projects"]`; `todo.categories(lists: list[str]) -> list[str]`: `["School", *lists, "Personal", "Waiting on", "For Skydive"]`; `todo.SKYDIVE = "For Skydive"`, used instead of `CATEGORIES[-1]`; `todo.settle_lists(config: Config, used: list[str]) -> None`. `CATEGORIES` is gone. `config.suggested()` sets `lists=NEW_LISTS`.

- [ ] **Step 1: Failing tests.** `categories(["Work", "Projects"]) == ["School", "Work", "Projects", "Personal", "Waiting on", "For Skydive"]`. A home without `lists` whose to-dos, one of them deleted, use "Garden": after the daemon starts, `lists == ["Research", "Garden", "Projects"]`, saved once, and every to-do keeps its list. `lists` in the file that repeats a built-in one in any letters, or itself: left out, and the home opens. An empty or 41-character name, or not a list: `ConfigError` naming `lists`. The model's prompt and schema have the person's lists and no description of them. An answer with an unknown list goes to Personal. `connect canvas` asks `Your school's Canvas address, such as canvas.example.edu:` before the token; with an address given, or a connection there, it does not. A search of `src/` finds neither the first owner's company nor their university.
- [ ] **Step 2:** Run; FAIL. **Step 3: Implement.** The daemon settles the lists at its start, through `liveconfig.change`. The terminal gets the lists from the daemon's answer to `GET /todos` (new key `"lists"`), so that a command never reads its own copy.
- [ ] **Step 4:** Run the five files; PASS. **Commit** `feat: name your own to-do lists, and your own Canvas`.

### Task 4: A login service with a neutral name that finds the agents

**Files:** Modify `src/retep/launchd.py`, `src/retep/commands.py` (`run_daemon`, `run_doctor`), `src/retep/daemon.py` (`/health`). Test `tests/test_launchd.py`, `tests/test_launcher.py`, `tests/test_cli.py`.

**Interfaces:**
- Produces: `LABEL = "io.github.smukhyala.retep"`, `OLD_LABEL = "com.sanjay.retep"`; `launchd.installed_label(folder: Path | None = None) -> str | None`; `launchd.search_path() -> list[str]`; `/health` gains `"agents": {"codex": bool, "claude": bool}`, whether the daemon finds each.

- [ ] **Step 1: Failing tests** with the stand-in runner. With only the old service: `is_loaded`, `kick` and `daemon stop` act on the old label, and nothing is changed. `install` after a yes: old one stopped, new one started, old file gone; if the new one does not start, the old file is back, and the error says that it is stopped. After a no, nothing changed. `uninstall` removes either, and both. `search_path()` begins with the folders of `codex`, `claude`, `node`, `npm`, `uv` found by `shutil.which`, each once, as found and not resolved, then today's five. `doctor` with an agent that the shell finds and the daemon does not: `Retep's background service does not find claude. Run: retep daemon install` when the service is installed, else `... retep daemon restart`.
- [ ] **Step 2:** Run; FAIL. **Step 3: Implement.** **Step 4:** Run the three files; PASS. **Commit** `feat: a login service that finds the person's programs`.

### Task 5: The guided setup

**Files:** Create `src/retep/firstsetup.py`, `tests/test_firstsetup.py`. Modify `src/retep/commands.py:267-308` (`run_init`), `src/retep/config.py` (`suggested`), `src/retep/interface.py` (`NotSetUp`), `src/retep/jobcommands.py` (`ask_allow`: its warning becomes a constant that both use), `src/retep/guide.py`. Test `tests/test_cli.py`, `tests/test_jobs_interface.py`.

**Interfaces:**
- Consumes: `agentcheck.*` (Task 2), `todo.NEW_LISTS` (Task 3), `POST /folders`, `GET /projects`, `GET /projects/setup`, `POST /projects/allow`.
- Produces: `firstsetup.run(as_json: bool) -> int`; `firstsetup.FOLDERS`, in the spec's order; `firstsetup.usual_folders() -> list[Path]`; `firstsetup.roles(standings: list[Standing]) -> tuple[str, dict[str, str]]`, the default agent and the team.

- [ ] **Step 1: Failing tests** of a conversation with typed answers, in an empty home with pretend agents:
  - Both ready, one folder with 2 repositories; answers `""`, `"1 2"`: exactly those two questions, `config.toml` as `suggested()` with the folder, both projects allowed with the shown command, last lines `Ready: 2 agents, 2 projects, agents may work in 2.` and `Try it:  retep run <first allowed> "Fix a typo in the README"`.
  - Before the yes, nothing in the folder is opened (replace `os.scandir` and `os.listdir`, and fail when called on it).
  - Signed out: `Sign in now? This runs: claude auth login  [Y/n]`; yes runs it in this terminal and checks once more; no goes on. Missing: the page of `INSTALL`.
  - `roles`: both usable → `config.TEAM` and `codex`; only one → that one everywhere.
  - None usable: projects are registered; ends `No agent is ready yet.` and exit code 1. An `unknown` one: `Ready, if Codex is signed in: ...`.
  - Folders: `n` gives none; typed folders replace the offered ones; several are separated by commas; each rule of Review Focus 3; a disk that ignores case offers `code` once.
  - The first look is longer than 8 s: `Retep goes on looking. See them soon: retep projects`, no permission question.
  - Permission: at most 10, the last changed first, repositories only; `1 2`, `1,2` and `1-2`; a number that is not there is asked again; Enter allows none; the text says `runs as you, with the network and outside that protection`; a long command is whole below its row.
  - Again in a home that is set up: no question that is answered already; `Give its work to Codex? [Y/n]` when a role's agent is not usable; `Share the work between both? [Y/n]` when one has all roles and the other is ready now; a no changes nothing; nothing is ever removed.
  - Review Focus 2 and 4.
  - No terminal: as today. `--json`: today's keys and `"agents": [{"name", "state"}]`.
  - `retep` alone without settings, in a terminal: `Set up Retep now? [Y/n]`, then the setup, then the overview.
- [ ] **Step 2:** Run; FAIL. **Step 3: Implement.** Settings are saved as soon as the folder question is answered, as the daemon needs them; then the daemon is started, and all further changes go through its routes.
- [ ] **Step 4:** Run the four files and `tests/test_config.py`; PASS. **Commit** `feat: a guided first setup`.

### Task 6: What Retep touches, and a README for newcomers

**Files:** Create `docs/what-retep-touches.md`. Modify `README.md`. Test `tests/test_guide.py`.

- [ ] **Step 1: Write the page** under these headings, every sentence checked against the code, at most 120 lines: What it reads · What agents can and cannot do · What runs as you · What leaves this Mac, and to whom · What is not safe · Where everything is · How to remove all of it. "What runs as you" names setup commands and the tests in `review`. "How to remove" has commands in an order that works: login service, worktrees and `retep/` branches in the person's repositories, Keychain entries, `~/.retep`, `uv tool uninstall retep`.
- [ ] **Step 2: README:** what it is; "You need": a Mac with git, uv, and Codex or Claude Code with a plan; then `git clone https://github.com/smukhyala/Retep.git`, `cd Retep`, `uv tool install --editable .`, `retep init`, `retep run`; if `retep` is not found: `uv tool update-shell` and a new terminal; the limits (macOS, setup runs as you); a link to the page. What is there now stays below.
- [ ] **Step 3: Test** `test_every_command_in_the_docs_exists`: each `retep <word>` in both files is in `commands.COMMANDS`. Run; PASS. **Commit** `docs: a start for newcomers, and what Retep touches`.

### Task 7: A stranger's Mac

**Files:** Create `tests/test_stranger.py`, `.github/workflows/stranger.yml`. Modify `tests/machine.py` only if it has to be shared.

- [ ] **Step 1: The test,** marked `stranger`, left out of a usual run and chosen with `-m stranger`: `git clone` of this checkout's HEAD into a temporary folder; an empty HOME whose last part has 20 letters, and no `RETEP_HOME`; `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` inside it; `uv tool install --editable .`; pretend `codex` and `claude`. In a real pseudo-terminal: `retep init` to `Ready: 2 agents, 1 project, agents may work in 1.`; `retep run <project> "Fix a typo" --solo --agent claude` to its end as done, with its temporary folder below `/private/tmp/r<uid>`. Then the same with only Codex, with none, and with Claude signed out. Its daemon is stopped by process number, also after a failure.
- [ ] **Step 2:** Run `uv run pytest -q -m stranger`; expected PASS.
- [ ] **Step 3: The workflow:** on pull requests and pushes to `main`; `macos-latest`; `permissions: contents: read`; actions pinned by commit; uv installed; `uv run pytest -q -m stranger`; 20 minutes at most. No secrets.
- [ ] **Step 4: Commit** `test: set Retep up as a stranger would`.

### After the tasks (orchestrator)

- [ ] The whole suite once. One small real Claude job from a home with a long path. A copy of an existing home opened: lists, connections and roles the same. Final review, then a pull request.
