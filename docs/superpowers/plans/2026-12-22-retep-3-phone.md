# Retep Plan 3: Phone Access Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A job file dropped into an iCloud Drive folder runs exactly once when the Mac is awake, and its result appears next to it. While Retep is told to, the Mac stays awake so a phone can also reach it through SSH over Tailscale.

**Architecture:** One background thread in the daemon reads job files through a `Channel`, submits them to the existing `Runner`, and publishes a result file per phone job. The database decides whether a submission is new. A second small thread holds a macOS "stay awake" assertion. Both are off until the person turns them on.

**Tech Stack:** as Plans 1 and 2. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-21-retep-design.md`, sections "iCloud channel", "Tailscale channel" and "Staying awake".

## Global Constraints

- Everything in Plans 1 and 2 still holds.
- One submission ID never makes a second job. IDs are kept permanently.
- Phone jobs are limited to allowed projects, the profiles `read` and `edit`, and agents with `confined = True`. The inbox never approves, resumes, allows projects or changes settings.
- Nothing from a job file is run, used as a path or used as an option. It is data.
- Full logs and diffs stay on the Mac. Result files go through `redact`.
- Both features are off by default. Nothing here installs software, turns on SSH or changes a macOS setting.
- Tests never touch the real iCloud folder, and never start the real `caffeinate`.

## Review Focus

1. A crash at any moment between reading a job file and removing it: after a restart there is exactly one job, and the file goes away. (Tasks 1 and 2)
2. The same file comes back weeks later, or as "name 2.json": nothing runs. (Tasks 1 and 2)
3. A cancel arrives before its job: the job never runs. (Tasks 1 and 2)
4. A link, a huge file, a folder, invalid text or deeply nested JSON in the inbox: it is set aside, and the next file still works. (Task 2)
5. iCloud Drive is unreachable or hangs: jobs, `status` and shutdown go on as normal. (Tasks 2 and 4)

## File Structure

```
src/retep/
  schema.py          + version 3: inbox, published
  jobstore.py        + cancelled and refused submissions, published results, jobs by origin
  agents/base.py     + Agent.confined
  channel/__init__.py
  channel/base.py    Message, Channel (abstract), ChannelError
  channel/folder.py  FolderChannel: a Retep folder with inbox/, results/, projects.txt
  inboxfile.py       parses one job file
  inbox.py           Inbox: the thread that reads, submits, cancels and publishes
  resultfile.py      renders a result as Markdown
  awake.py           KeepAwake
  phoneroutes.py     the daemon's routes for both
  phonecommands.py   retep inbox, retep awake
  config.py, daemon.py, commands.py   modified
docs/phone.md        setup steps for the person
```

---

### Task 1: Contracts and records

**Files:** `schema.py`, `jobstore.py`, `agents/base.py`, `agents/codex.py`, `config.py`, `channel/base.py`, `inboxfile.py` (types only); tests `test_schema.py`, `test_jobstore.py`, `test_config.py`.

**Produces:**

```python
# channel/base.py
@dataclass
class Message:
    name: str          # the file's name, only for showing
    text: str | None   # None: it cannot be read yet, or never will be
    problem: str | None  # why text is None, one line

class ChannelError(RuntimeError): ...   # one line to show; the channel is unreachable

class Channel(ABC):
    def prepare(self) -> None: ...                     # creates what is missing, proves it can write
    def messages(self) -> list[Message]: ...           # sorted by name
    def remove(self, message: Message) -> None: ...    # only if unchanged since it was read
    def set_aside(self, message: Message) -> None: ...
    def publish(self, name: str, text: str) -> None: ...      # whole or not at all
    def publish_projects(self, names: list[str]) -> None: ...

# inboxfile.py
@dataclass
class Submit:
    id: str
    request: JobRequest      # origin "icloud", submission_id "icloud:<id>"
@dataclass
class Cancel:
    id: str
    target: str              # a submission's ID or a job's ID
class InboxFileError(ValueError): ...    # one line to show; has attribute id: str | None

# jobstore.py
class SubmissionCancelled(ValueError): ...
JobStore.cancel_submission(submission_id: str, now: float) -> Job | None
JobStore.refuse_submission(submission_id: str, reason: str, now: float) -> None
JobStore.refusal(submission_id: str) -> str | None
JobStore.jobs_from(origin: str) -> list[Job]
JobStore.published(name: str) -> str | None        # the digest of what was last published
JobStore.note_published(name: str, digest: str) -> None

# config.py
Config.inbox: Path | None = None
Config.keep_awake: bool = False

# agents/base.py
Agent.confined: bool = False    # True: it cannot read outside its project. Codex sets True
```

Version 3 of the database:

```sql
CREATE TABLE inbox (submission_id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT, at REAL NOT NULL)
-- state is 'cancelled' or 'refused'
CREATE TABLE published (name TEXT PRIMARY KEY, digest TEXT NOT NULL)
```

- [ ] `cancel_submission` works in one transaction: it returns the job that submission made, or records the cancel and returns None.
- [ ] `submit` reads `inbox` inside the transaction that would create the job. A cancelled ID raises `SubmissionCancelled`; a refused one raises `ValueError` with its first reason.
- [ ] A job that exists always wins over a row in `inbox`.
- [ ] Tests: `test_cancel_before_submit_blocks_the_job`, `test_cancel_after_submit_returns_the_job`, `test_refused_submission_stays_refused`, `test_submit_and_cancel_racing_leave_one_outcome` (threads with two JobStores), `test_version_two_database_is_upgraded_with_its_jobs`, `test_config_keeps_inbox_and_keep_awake`.

### Task 2: The inbox

**Files:** `channel/folder.py`, `inboxfile.py`, `inbox.py`, `resultfile.py`; tests of the same names.

**The job file.** JSON object. `version` is 1 or "1". `id` matches `[A-Za-z0-9_-]{8,64}`. `action` is `submit` or `cancel`.
- `submit`: `project` and `prompt`, both non-empty text; the prompt at most 20,000 characters. Optional `profile` (`edit` by default, or `read`), `agent`, `from`. An empty optional field counts as absent, because a Shortcut sends one.
- `cancel`: `job`, the target.
- Other fields, such as `created_at`, are ignored. A leading byte-order mark is accepted.
- A `from` or `agent` starting with `-` is refused.

**FolderChannel(folder: Path).**
- `inbox/`, `results/`, `inbox/unreadable/`. A `Retep`, `inbox` or `results` that is a link is refused.
- Reads regular files only, without following links, at most 64 KB, names not starting with a dot. Anything else but a folder is a Message with a problem.
- `remove` compares the file's identity, size and modification time with what was read, and leaves a changed file for the next look.
- `publish` writes a hidden temporary file in `results/` and renames it. Names are made only by Retep.
- `set_aside` moves the file into `inbox/unreadable/`, never over another file.

**Inbox(runner, jobs, store, config, open_channel).** `start()`, `close()`, `wake()`, `state() -> dict`, `use(folder: Path | None)`. One look, every 5 seconds:
1. For each message: parse. An unreadable or invalid one is tried again for ten minutes from first sight, then set aside and reported as `results/unreadable-<first 8 of the digest of its name>.md`. A file with a valid ID but wrong content is refused at once instead.
2. Submit: refuse a profile, agent or project that phone jobs may not use; else `runner.submit`. On `ValueError`, if the submission has a job the job tells the story; if not, `refuse_submission` and publish `results/refused-<id>.md`. Any other error leaves the file for the next look.
3. Cancel: by submission ID, or by a job ID whose job came from iCloud. `runner.stop` it. A target that is unknown is recorded as a cancelled submission if it looks like a submission's ID, and otherwise refused.
4. Remove the file only after the outcome is in the database.
5. Publish each iCloud job whose rendered text has another digest than `published`. A result the person deleted is not written again unless the job changes.
6. Publish `projects.txt` when the allowed projects change.

An unreachable channel is logged once, shown in `state()`, and tried again after 5, 10, 20 and then every 60 seconds. `close()` returns within 5 seconds even if a file operation hangs, so the thread is a daemon thread.

**Result file** `results/<job-id>.md`: project, state, the task, submitted and finished times as local dates, start commit, report summary and reason, changed files (at most 100), error, note, and the next step. For `needs approval` that is: open Retep on the Mac or over SSH, `retep approve <id>`. The text depends only on the job, never on the current time.

- [ ] Tests, with a real JobStore and Runner stand-in: `test_job_file_runs_once_and_is_removed`, `test_same_file_back_does_nothing`, `test_renamed_copy_does_nothing`, `test_same_id_other_content_is_reported_and_first_job_kept`, `test_cancel_before_job`, `test_cancel_running_job`, `test_cancel_cannot_reach_a_cli_job`, `test_half_synced_file_is_tried_again`, `test_unreadable_file_is_set_aside_after_ten_minutes`, `test_link_and_huge_file_are_not_read`, `test_network_profile_is_refused`, `test_project_not_allowed_is_refused_with_result`, `test_crash_before_remove_makes_no_second_job`, `test_deleted_result_is_not_written_again`, `test_result_changes_with_state`, `test_result_hides_secrets`, `test_projects_list_follows_permissions`, `test_unreachable_folder_does_not_stop_jobs`, `test_close_returns_while_reading_hangs`.

### Task 3: Staying awake

**Files:** `awake.py`, `test_awake.py`.

`KeepAwake(jobs, config, on_power: Callable[[], bool], start: Callable[[], Popen])` with `start()`, `close()`, `wake()`, `state() -> dict`. Every 15 seconds it holds one `/usr/bin/caffeinate -i -w <daemon pid>` when `config.keep_awake` and either the Mac is on power or a job is running, and ends it otherwise. `-w` makes it end with the daemon, even after SIGKILL. A Mac without a battery counts as on power. It restarts a helper that ended.

- [ ] Tests with stand-ins: `test_off_holds_nothing`, `test_on_power_holds`, `test_on_battery_holds_only_while_a_job_runs`, `test_turning_off_ends_it`, `test_helper_that_died_is_replaced`, `test_close_ends_it`, `test_failure_to_start_is_reported_and_tried_again`.

### Task 4: Routes, commands and daemon

**Files:** `phoneroutes.py`, `phonecommands.py`, `daemon.py`, `commands.py`, `jobrender.py` if needed; tests `test_phoneroutes.py`, `test_phonecommands.py`.

```
GET  /inbox   {"on": bool, "folder": str | null, "error": str | null}
POST /inbox   body {"folder": str | null}; null turns it off. Same answer
GET  /awake   {"on": bool, "holding": bool, "error": str | null}
POST /awake   body {"on": bool}. Same answer
```

`POST /inbox` runs `prepare()` in the daemon first, because the daemon is what macOS must allow into iCloud Drive. It saves nothing if that fails or takes longer than 60 seconds. Both save to `config.toml` the way `_add_extra` does, keeping hand edits, and apply at once.

| Command | What it does |
|---|---|
| `inbox` | Says whether it is on, its folder and any error |
| `inbox on [folder]` | Names the folder, says that anyone with access to that iCloud account can submit jobs to allowed projects, asks, then turns it on. The default is `~/Library/Mobile Documents/com~apple~CloudDocs/Retep` |
| `inbox off` | Turns it off. Files stay |
| `awake`, `awake on`, `awake off` | Shows or changes staying awake. `on` says that closing the lid still sleeps the Mac |

`doctor` adds a line for each that is on. `status` lists an inbox error under PROBLEMS. A phone job shows "from phone" in `jobs <id>`.

- [ ] Tests: `test_inbox_on_asks_and_applies_without_restart`, `test_inbox_on_saves_nothing_when_the_folder_fails`, `test_no_answer_means_no`, `test_off_keeps_files`, `test_awake_on_off`, `test_settings_survive_restart`, `test_doctor_names_an_unreachable_inbox`.

### Task 5: Setup guide

**Files:** `docs/phone.md`, README section "From your phone".

Steps for the person, each with a check and how to undo it. Facts come from official documentation, linked. Mark what nobody has tried.
1. The daemon at login, `retep inbox on`, `retep awake on`.
2. The Shortcut "Retep job": pick from `projects.txt`, ask for the task, build the JSON with an ID from the time plus a random number made once, save it in `Retep/inbox`. A second Shortcut cancels.
3. Tailscale on the Mac and the phone.
4. A key made on the phone. Remote Login for this account only, with password sign-in off and `AllowUsers` limited to Tailscale addresses, in a file in `/etc/ssh/sshd_config.d/`. Test the file with `sshd -t` before turning Remote Login on.
5. Running `retep` in the SSH session. Revoking the phone.

### Task 6: End to end

- [ ] `tests/test_phone_end_to_end.py`: real daemon and CLI, a stand-in Codex, a temporary folder as iCloud. Cover: a job file dropped while the daemon is off runs when it starts, and its result appears; SIGKILL right after the job is recorded, then a restart with the file still there; a cancel; a refused project; `status` and shutdown while the folder is unreachable.
- [ ] README updated. Commit.

**What waits for Sanjay:** turning on the inbox in real iCloud Drive, building the Shortcut, Tailscale, Remote Login, staying awake, and the test from the phone.
