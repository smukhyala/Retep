# Retep

A local layer that discovers the state of my projects, helps me decide what to work on, and runs existing coding agents (Codex and Claude Code) from my terminal or phone.

Retep connects agents rather than being one. Projects, job history and remote access stay with Retep when an agent or model is swapped out.

**Status:** `retep status` works on real projects: 29 repositories, one with about 295 worktrees, refresh in under 10 seconds. Background jobs with Codex or Claude Code work from the terminal. They are tested with the real agents on throwaway projects. Phone access is built and tested with a temporary folder in place of iCloud Drive, but nobody has used it from a real phone yet.

## Setup

Needs macOS, Python 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run retep init         # shows the folders Retep may look in, and saves them if you agree
uv run retep daemon run   # leave this running in its own terminal
uv run retep status
```

To start the daemon at login instead, run `uv run retep daemon install`. It shows the service definition and asks first. Run it from the checkout you intend to keep, because the service uses that copy.

## Commands

Every command takes `--json`. `retep` alone opens a prompt where the same commands start with a slash, as in `/status`.

| Command | What it does |
|---|---|
| `init` | Approve the folders to look in |
| `status` | Show jobs that need you, running jobs and agents, active projects, quiet projects and problems |
| `status --refresh` | Look again first, then show |
| `status --explain` | Add a summary written by Codex, with the facts it rests on |
| `projects` | List projects |
| `projects add <path>` | Add a folder as a project |
| `projects relink <name> <path>` | Reconnect a project that moved |
| `projects allow <name>` | Let agents run in a project, after showing its folder and setup command. `--setup CMD` or `--no-setup` replaces the proposed command |
| `projects disallow <name>` | Refuse new jobs there |
| `run <project> <task>` | Start a job. Options: `--profile read`, `edit` (the default) or `edit+network`, `--from REF`, `--agent codex` (the default) or `claude`, `--follow`. With `--follow` it exits with 1 unless the job succeeds |
| `jobs`, `jobs <id>` | List jobs, newest first, or show one with its report, branch, changed files and next step |
| `logs <id>` | Show a job's events. `--follow` keeps watching, and Ctrl-C ends only the watching. `--raw` shows all output of the setup command and the agent |
| `stop <id>` | Stop a job, or drop an interrupted one. Its work is kept |
| `resume <id> [message]` | Give a job another attempt. `--agent A` hands it to another agent |
| `approve <id>` | Show what a job asks for, then approve or refuse it. Needs a terminal |
| `inbox` | Say whether jobs are taken from iCloud Drive, from which folder, and any problem |
| `inbox on [folder]`, `inbox off` | Turn that on, after asking, or off. Files stay |
| `awake`, `awake on`, `awake off` | Show or change whether the Mac is kept awake |
| `doctor` | Check the installation, changing nothing |
| `daemon run`, `install`, `uninstall` | Run the background service, or manage it at login |

Commands exit with 0 on success, 1 when something failed, 2 for wrong arguments and 3 when the daemon is not running. `status --explain` needs the Codex CLI, signed in; everything else works without it.

Everything Retep stores is in `~/.retep`; set `RETEP_HOME` to move it. Settings are in `config.toml` there. Restart the daemon after editing them by hand. What the commands change applies at once.

## Jobs

```sh
uv run retep projects allow engine                   # once per project
uv run retep run engine "Fix the failing parser test"
uv run retep jobs                                    # find the job's ID
uv run retep logs <id> --follow
```

- In a repository, each job works in its own worktree on the branch `retep/<id>`. It starts from the last commit, so uncommitted changes are not included. Retep commits the result there, and never pushes, merges or touches your main folder.
- A folder without a repository allows only `--profile read`, and only Codex.
- Claude Code needs version 2.1.355 or newer, signed in. Set `default_agent = "claude"` in `config.toml` to use it for every job. It takes no jobs from the phone yet. Its log does not show how a command ended.
- Two jobs run at once and the rest wait. Change `max_jobs` in `config.toml` for more.
- A job keeps running when you close the terminal or restart the daemon. Retep never starts the same attempt twice.
- When an attempt ends or is stopped, Retep ends everything the agent started in its sandbox. A setup command has no sandbox: a program it leaves behind can go unnoticed if it detaches itself and hides or clears its environment, as macOS's own programs do. Do not start services in a setup command.
- An agent cannot ask while it works. A job that needs more stops and appears under NEEDS YOU; `approve` grants the request for one attempt.
- The setup command runs before a job's agent first starts, with network access and outside the agent's sandbox. If it fails or is interrupted, `resume` runs it again; once an agent has worked in the folder, it never runs.
- Setup runs the code of the commit a job starts from. If that is the work of an earlier job which is on no branch of your own, `run` warns you, and a job from the phone is refused. Review such work first.
- Files committed to the project are in the worktree, including a committed `.env`, and the agent can read them. `run` warns about those too.

## From your phone

Both ways are off until you turn them on.

- **iCloud Drive:** A Shortcut saves a job file, and the Mac runs it once when it is awake. The result appears in the folder `results` beside it. `retep inbox on` turns this on. Phone jobs can use only allowed projects, and only `read` or `edit`.
- **SSH over Tailscale:** Use `retep` itself from an SSH app. `retep awake on` keeps the Mac from falling asleep while it is plugged in. Closing the lid still puts it to sleep.

The [setup guide](docs/phone.md) has each step, how to check it and how to undo it. Nobody has followed it on a real phone yet, and nobody has built the Shortcut.

## Tests

```sh
uv run pytest -q
```

The tests use temporary folders and a fake Codex, so they cost nothing and leave real projects and iCloud Drive alone.

## Design

- [Design](docs/superpowers/specs/2026-12-21-retep-design.md)
- [Decisions made while building](docs/decisions.md)
