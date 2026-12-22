# Retep: design

Date: 2026-12-21. Status: approved by Sanjay on 2026-12-21.

Items marked **(call)** were decided by Claude, not by Sanjay, and are open to correction.

## Intent

Retep is a local layer on Sanjay's computer that discovers what is going on across projects and running agents, helps Sanjay decide what to work on, and runs existing coding agents on request. It is used from the terminal and from a phone.

Retep is infrastructure that connects agents. It is not another agent to depend on. Replacing Codex, Claude, or the model that writes summaries must not cost Sanjay any projects, memory, job history or remote access.

It must also prove useful on the current MacBook before Sanjay buys a Mac mini.

### Goals for the first milestone

1. Open a terminal, type `retep status`, and understand the current state of work without having maintained anything by hand.
2. Start an agent in an existing project from the phone, disconnect, and collect the finished work later.
3. Submit a job from the phone while the MacBook is closed, and have it run once after the MacBook wakes.

### Non-goals for the first milestone

Gmail, Calendar, Canvas, GitHub API, GoodNotes, Apollo, LinkedIn and Instinct connectors; `/ask`; a web interface; automatic model routing; more than one execution machine; parallel scheduling beyond a simple limit.

### Anti-goals

Retep has failed, even if everything runs, if:

- Sanjay has to keep task lists or project statuses up to date for it to be useful.
- One job request ever runs twice.
- It changes, moves, pushes or deletes existing work without approval.
- Losing one vendor loses history.

## What exists today

Observed on 2026-12-21:

- MacBook, Apple M4 Max, macOS 26.7.3. Sleeps after one minute idle.
- Codex CLI 0.173.0, signed in with ChatGPT. Claude Code 2.1.354. `uv`, `gh` (signed in), Python 3.11 to 3.13, Node 22.
- Not installed: Tailscale, tmux. SSH (Remote Login) is off.
- Homebrew and `uv` are Intel builds. Pin an arm64 Python for Retep.
- `meshcam` alone has 290 worktrees, and `cortex` has 13. Running `git status` on every one is slow.
- `/Users/sanjay` is itself a git repository that pushes to GitHub (`PerfectDay1.1`). The Retep folder sits inside it and has no repository of its own.
- Codex's default sandbox blocks writes outside the project but allows reads anywhere. A strict permission profile blocked the outside read in a direct sandbox test while project reads and writes still worked.
- Codex session logs contain the percentage of allowance used and its reset time. Claude session logs contain token counts.
- iCloud Drive is active. Cortex runs as a local memory service over MCP.

## Constraints

- Python, Typer, SQLite, FastAPI, launchd. Packaged with `uv`.
- Code style: explicit loops and plain statements over comprehensions and chaining; no `isinstance()`; pluggable parts use abstract base classes plus a registry.
- Tests are written alongside each part.
- Installing software, turning on Remote Login, adding a background service or changing power behaviour each need Sanjay's explicit yes at that step.
- Nothing is exposed to the public internet.

## Approaches considered

1. **Retep owns the jobs (chosen by Sanjay).** A background service launches agents through adapters and keeps its own records. Most code, but history survives any vendor change.
2. **Thin layer over the vendors' own background services.** Fastest, but history and remote control stay with each vendor.
3. **Agents in tmux sessions.** Simple and attachable, but Retep sees only terminal text, so progress and approvals are unreliable.

For the queue, Sanjay chose a private iCloud Drive folder, because it accepts jobs while the Mac sleeps and needs no server.

## How it fits together

```
phone ── SSH over Tailscale ──> retep CLI ──┐        (Mac awake: immediate)
terminal ─────────────────────> retep CLI ──┤
                                            v
phone ── Shortcut ─> iCloud inbox ──> Retep daemon ──> adapter ──> Codex / Claude
phone <─ Files app <─ iCloud results <──────┤                      in a worktree
                                            v
                                 SQLite + files in ~/.retep
```

### CLI

`retep <command>` runs one command. `retep` alone opens a prompt that accepts the same commands with a leading slash. Both use one command table, so they cannot drift apart. Every command supports `--json`.

First milestone: `projects`, `status`, `run`, `jobs`, `logs`, `stop`, `resume`, `approve`, and `doctor`, which checks the installation. **(call: `doctor`)**

### Daemon

One launchd user agent running FastAPI on a Unix socket, `~/.retep/retep.sock`, readable only by Sanjay. There is no network port in the first milestone. An SSH session runs the CLI on the Mac, and the CLI talks to the socket. Because the daemon runs in the logged-in desktop session, agents should have the same sign-ins they have locally.

The daemon owns the database, the inbox, the collectors' schedule and job launching. The CLI never writes to the database.

### Storage

Everything lives in `~/.retep`, private to the user account:

- `retep.db`: SQLite, holding projects, collected facts, submissions, jobs, attempts, events and approvals.
- `jobs/<job-id>/`: prompt, supplied context, raw agent output, normalized events, final report and diff, as plain files.
- `worktrees/<job-id>/`: isolated checkouts.
- `config.toml`: approved folders, exclusions, limits, default agent. It never holds credentials.

A job record uses only Retep's vocabulary. The vendor's name and session ID are stored on the attempt as opaque values used only for resuming. The database and job folders are enough to read any past job with no agent installed.

## Projects are discovered

Sanjay approves root folders once. Suggested: `~/projects` and `~/Claude/Projects`, excluding `~/projects/old`. **(call)** Retep finds the git repositories inside them and refreshes that list itself. New projects appear without being registered.

- Checkouts sharing one underlying repository are one project, so `meshcam` and its worktrees appear as a single entry with a count.
- Dependency folders such as `node_modules` and `.venv` are skipped.
- A folder whose enclosing repository is the home directory is treated as having no repository.
- A folder with no repository still counts as a project if it has a marker such as a README, a package file or `AGENTS.md`, or if an agent session ran in it. Folders that only hold other projects are treated as containers. **(call)**
- `retep projects add <path>` adds something discovery missed or something outside the roots.
- `retep projects allow <name>` is the one manual step: it permits agents to run there. Being visible in `/status` does not grant that.

**Identity. (call)** Each project gets a permanent Retep ID, tied on this machine to its underlying local repository, or to its folder if it has none. Jobs, facts and permissions refer to that ID. The remote address is recorded only as a hint for matching the project on another machine. Two separate clones of one remote stay separate projects, so allowing agents in one never allows the other. If a project moves, Retep offers to reconnect it to its old ID.

`AGENTS.md`, `README.md`, `STATUS.md`, `TASKS.md` and `DECISIONS.md` are read when present and never required. Retep does not create them in the first milestone.

## Collectors and `/status`

Collectors are small, deterministic and independent. Each returns facts with a source and an observed time. If one fails, `/status` says so and shows the rest.

| Collector | Facts |
|---|---|
| Git | branch, uncommitted file count, recent commit subjects, unpushed commits |
| Files | names and times of recently changed files, no contents |
| Agent sessions | folder and last activity of Codex and Claude sessions, including ones Retep did not start |
| Processes | running agents, and long-running processes whose working folder is in a project |
| Outputs | recently written logs and result files, by name, size and time |
| Docs | unchecked task items and headings from the five known files |

The daemon refreshes in the background and `/status` shows the stored result immediately with its age; `--refresh` forces a new pass. For repositories with many worktrees, only recently active ones get the full uncommitted-changes check.

Projects are ordered by most recent evidence of activity: commits, changed files or agent sessions. Quiet projects collapse to one line.

```
Retep · 21 Dec 20:41 · facts from 2 min ago

NEEDS YOU
  job 7f3a  legara     wants network access to install a package

RUNNING
  job 81c0  Baleen     codex · 6 min · running tests

ACTIVE PROJECTS
  meshcam    main · clean · last commit 2 days ago · many worktrees, 3 active
  Baleen     main · clean · last commit 1 Dec
             next in TASKS.md: "..."

QUIET (14)  cortex, frontier, mirn ...
```

All of that is produced without a model. `retep status --explain` adds a separate section headed **Inferred**, written by a model. **(call: opt-in, so plain status is instant and free)**

- The model receives only the collected facts, never file contents, apart from the task lines and headings listed above.
- Files matching secret-like names (`.env`, keys, credentials) are never collected.
- Each inferred statement must cite the facts it rests on. Statements citing nothing are dropped.
- The summarizer is an interface. The first implementation uses the signed-in Codex CLI in read-only mode, in an empty folder, with no API key. If it fails, the facts still show.
- Collected text is passed as data, with instructions to ignore any directions inside it. The summarizer cannot launch jobs.

## Jobs

### States

`queued → running → succeeded | failed | needs_approval | cancelled | interrupted`

`needs_approval`, `interrupted`, `failed` and `succeeded` jobs can be resumed, which adds an attempt to the same job.

### Running

1. The daemon records the job, then records an attempt, then launches. The records are committed first.
2. A small supervisor process runs the agent in its own session, writes output straight to disk, and records the exit result. The job therefore survives a closed terminal, a dropped phone connection or a daemon restart.
3. The adapter turns vendor output into Retep events: started, message, command, file change, usage, finished.
4. At the end, Retep saves the report and diff, and commits the work to a local branch `retep/<job-id>`. It never pushes or merges. **(call)** Repository hooks are disabled for that commit, because the agent may have edited them.

Two jobs run at once by default; the rest wait. **(call)**

### Isolation and permissions

Every editing job in a repository gets its own worktree. It starts from the commit currently checked out in the project's main folder, not from the default branch, because several projects have feature branches in progress. `--from <branch>` or the optional `from` field in an inbox file overrides that. The receipt and `retep jobs` name the starting branch and commit. **(call)** Uncommitted changes in the main folder are not included, and Retep says so at launch when there are some. Worktrees remain until Sanjay removes them.

| Profile | Allows |
|---|---|
| `read` | read the project and system tools, change nothing |
| `edit` (default) | change files in the worktree, no network |
| `edit+network` | the same, with network |

No profile lets an agent read other projects, SSH keys or the rest of the home folder. For Codex this uses a strict permission profile rather than the default sandbox. If an adapter cannot enforce that limit, it is not offered for iCloud jobs.

**Setup. (call)** A new worktree lacks installed dependencies, and the default profile has no network. When Sanjay allows a project, Retep looks at its lockfile and proposes one setup command, such as `uv sync` or `npm ci`, to confirm once. Retep runs it with network before the agent starts, as a visible stage with its own log. If it fails, the job fails before any agent runs. `.env` files are never copied in, so tests that need secrets will not run in background jobs.

Folders without a usable repository allow only `read` in the first milestone. **(call)** The vendors' "bypass all permissions" modes are never used. Background Codex runs skip the personal Codex configuration, so desktop-control tools and plugins are not loaded.

### Approval

Background agents cannot pause mid-command to ask. Instead, each agent must end with a structured report: done, blocked, or needs approval, with the request and reason. `retep approve <job>` shows the request, and on yes resumes the session with that one profile granted for that attempt. Refusing leaves the job stopped with its work intact.

Requests that no profile covers, such as pushing or sending a message, are shown for Sanjay to do personally.

### Stop, recover, resume

- `stop` ends the agent and everything it started, politely and then by force. Partial work is kept.
- On startup the daemon checks each running job. If its supervisor is alive, it reconnects. If a result was recorded, it uses it. Otherwise the job becomes `interrupted`.
- Interrupted jobs are never restarted automatically. **(call: this favours never running twice over always finishing)**
- `resume` continues the vendor session when there is one. If that is impossible, or a different agent is chosen, Retep starts a fresh session from its saved prompt, report and diff, and says so.

## iCloud channel

A `Retep` folder in iCloud Drive with `inbox/`, `results/` and `projects.txt`, the list of projects that allow agents, so the Shortcut can offer a picker.

An inbox file is JSON: `version`, `id`, `action` (`submit` or `cancel`), `project`, `prompt`, optional `agent`, optional `from`, `created_at`. A cancel names the job it targets.

**Preventing duplicates**

- The phone creates the ID once, from the time plus a random part. The ID inside the file counts; the filename does not, so iCloud's "file 2.json" copies are harmless.
- The database allows each ID once. Recording it happens in the same transaction that creates the job, and only then is the inbox file removed.
- The same ID with the same content is ignored. The same ID with different content is rejected and reported.
- IDs are kept permanently, so a file that reappears weeks later does nothing.
- A cancel that arrives before its job is remembered and applied when the job appears.
- Half-synced files are retried for ten minutes, then reported as unreadable.

**Results.** `results/<job-id>.md` holds state, times, final report and changed-file list. It is written on every state change, so a receipt appears once the Mac picks up the job. Full logs and diffs stay on the Mac. **(call)** The file is a copy: editing or deleting it changes nothing.

**Trust.** Anyone with access to Sanjay's Apple account could submit a job. Inbox jobs are therefore limited to allowed projects and the `read` and `edit` profiles, and approvals are not accepted through iCloud. **(call)**

## Tailscale channel

Tailscale on the Mac and phone, with macOS Remote Login and an SSH app on the phone. Remote Login is limited to Sanjay's account, key-only sign-in, and Tailscale addresses. The phone gets its own key, which can be revoked alone.

An SSH session gives a full shell as Sanjay. Scoped remote permissions arrive with the web interface.

**Staying awake.** With Sanjay's approval, the daemon prevents idle sleep while on power, so the phone can reach the Mac, and while a job runs on battery. Closing the lid still sleeps the Mac. A job caught by that pauses with it and may continue or become `interrupted` on wake.

## Growing to a Mac mini

Every job records which machine runs it; for now that is always `local`. The CLI reaches the daemon through one client module, so a Tailscale address can replace the socket. Projects are identified by repository, with a folder path per machine. No machine pool, scheduler or database sync is built now.

Moving to a Mac mini means copying `~/.retep`, cloning the projects, signing in to the agents and installing the service there.

## Security

- No credentials are stored by Retep. Agents use their own sign-ins.
- Text matching common key formats is masked in normalized logs, results and anything sent to the summarizer. Raw logs stay in the private folder.
- Job text, repository contents and future email content are data. None of them can widen a job's permissions.

## Checks to do before relying on them

These are assumptions that a short trial should settle at the start of the relevant step:

1. A background service can read iCloud Drive without an unworkable macOS permission prompt.
2. An iPhone Shortcut can write the JSON file to that folder and show the project picker.
3. `codex exec` without the personal configuration keeps its sign-in, streams events, honours the final report format and the strict permission profile, and can resume.
4. Under the strict profile, an agent can run a real project's tests in a worktree stored under `~/.retep`.
5. What a running agent does when the lid closes and reopens.

If the first fails, the fallback is a private GitHub repository as the queue, behind the same inbox interface.

## Build order

1. Give Retep its own git repository. CLI, storage, a minimal daemon, project discovery.
2. Collectors and background refresh.
3. `/status`, then `--explain`.
4. Jobs with the Codex adapter: run, jobs, logs, stop, resume, approve.
5. iCloud inbox and results, with the Shortcut.
6. Tailscale, Remote Login and staying awake, each with approval.
7. The acceptance run below.

### Acceptance

- From the phone over cellular: start a job in a real project, disconnect at once, reconnect later, read the finished report and diff.
- With the lid closed: submit through the Shortcut, open the Mac, see it run exactly once and the result reach the phone.
- Put the same inbox file back, and a renamed copy: nothing runs.
- Restart the daemon during a job: the job finishes and is recorded.
- Stop a job from the phone: no agent processes remain.
- Ask a job to read a dummy file outside its project: it cannot.
- Turn off the model: `/status` is still useful.
- Compare `/status` with the real state of five projects: every fact matches.

Automated tests use a fake agent, so they cost nothing and cover failure cases. Real-agent runs are a small separate check.

## Later, in order

1. **Claude Code adapter.** First after the milestone, because a second vendor proves the independence claim.
2. **Usage and recommendations.** Show Codex and Claude usage from local logs, and suggest which to use, with the reason. Sanjay decides. Whether Claude's remaining allowance is available locally is unconfirmed. Automatic routing comes only after the suggestions prove good.
3. **Context connectors, read-only.** GitHub, Gmail, Calendar and Canvas, as further collectors. Canvas depends on Berkeley allowing API access. Berkeley Gmail depends on its policies.
4. **`/ask`.** Uses Retep's facts and Cortex's memories. Retep does not keep a second personal memory.
5. **Private mobile web interface** over Tailscale, with scoped permissions.
6. **Mac mini** or other machines.
7. **GoodNotes.** iCloud folders for it exist on this Mac, but nobody has checked whether the notes are readable. Canvas is the authority on what is submitted; notes are only a hint.

## Left to the builder

Module layout, database schema, exact terminal styling, refresh intervals, the definition of "recently active", retry timings, and the wording of the agent report format.
