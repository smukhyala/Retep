# Retep

<img width="1720" height="854" alt="image" src="https://github.com/user-attachments/assets/0896f849-98cf-46e3-93aa-3d4be4e3d83c" />

**One terminal for your projects, your day and your coding agents.**

I had an AI agent sitting forgotten in a project for four months. Retep shows everything that is going on across my laptop, says what to do first, and runs Codex or Claude Code on a project in the background.

- **`retep today`**: calendar, assignments, important mail and pull requests on one screen, with what to do first.
- **`retep status`**: every project and what was last done in it, found by looking at the disk. There is nothing to keep up to date.
- **`retep run <project> <task>`**: an agent works in its own copy of the repository. Nothing is merged or pushed.
- **`retep agents`** and **`retep usage`**: which agents are open, and what is left of each plan.
- **`retep ask <question>`**: an answer from those facts, with its sources.

Retep connects agents rather than being one: projects, job history and settings stay when an agent or model is swapped out. It runs on your Mac, has no server and opens no network port. Sign-ins stay in the Keychain, and accounts are only read.

**Status:** a personal project, for macOS, used daily from the terminal. The connections to mail, calendar and Canvas are read-only. Phone access is built, but nobody has used it from a real phone yet.

## Setup

Needs macOS, Python 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
uv tool install --editable .   # makes `retep` work in every folder
retep init                     # shows the folders Retep may look in, and saves them if you agree
retep
```

Install from the checkout you intend to keep: `retep` runs its code, so `git pull` there updates it. Run the install command again with `--force` if the dependencies have changed. While working on Retep itself, `uv run retep` runs the code of the current checkout.

There is no service to start. The first command that needs the daemon starts it in the background, where it stays until the Mac restarts. `retep daemon stop` ends it, and jobs go on without it. To have it from login on, which phone jobs need, run `retep daemon install`. It shows the service definition and asks first.

## The interface

`retep` alone opens the interface: up to three things to do first and the rest of your to-do list, then a prompt that stays open. It shows what Retep has stored, so it opens at once, also when the background service is busy or not running. The top line says how old that is.

- Type `/` to see the commands. Tab completes projects, jobs and options. The slash may be left out.
- A task needs no quotation marks: `/run engine Fix the parser, it's slow --profile read`. Options count only before and after it. If the task itself ends in one, put it in quotation marks.
- The bar at the bottom counts running jobs and those that need you. When a job ends, a line above the prompt says so, with the command that shows it.
- Up brings back earlier lines, also from other days. They are kept in `~/.retep/history`.
- `/guide` shows how to begin and what else there is. `/guide folders` explains one part with examples, and `/guide all` everything.
- `/home` shows the overview again. `/quit` or Ctrl-D leaves; Retep and its jobs keep running.

## Commands

Every command works in the shell, as `retep status`, and in the interface, as `/status`. Every command takes `--json`.

| Command | What it does |
|---|---|
| `guide`, `guide <topic>`, `guide all` | Show how to begin, or explain one part or everything with examples |
| `help`, `help <command>` | List all commands, or explain one with its examples |
| `init` | Approve the folders to look in. It suggests only usual ones that are there |
| `connect canvas`, `connect canvas off` | Connect Canvas for reading, after asking for a token, or disconnect it. `connect canvas <site>` is for a Canvas other than bCourses |
| `assignments` | List what is not handed in on Canvas. Canvas is slow, so an answer under two minutes old is shown again. `--refresh` asks in any case |
| `connect google` | Connect Gmail and Google Calendar for reading, with a Google client of your own. It explains the steps. `connect google add` adds another account, such as a school one, which needs a client of its own. `connect google <address>` signs in again. With `--mail-only`, Retep asks for no access to that account's calendar |
| `connect google off [<address>]` | Take the access back and remove the sign-in |
| `today` | The day on one screen, with to-dos and Canvas work as one list, and up to three things to do first, chosen by rules without a model |
| `week` | The next seven days, day by day: events, what is due, and free time between 09:00 and 21:00. It says so when a calendar is missing or was not read lately |
| `ask <question>` | Codex answers from facts about projects and jobs, and says which. Only with `--personal` do to-dos, calendar, assignments, mail subjects, course file names and note titles go along, for that one question |
| `connect school <folder>`, `connect school off` | Choose a folder with a folder per term in it, such as `Fall2026`. Nothing else in it is looked at |
| `work <what you need to do>` | Sort what you say into your to-do list, with dates and categories |
| `todo`, `todo all` | What is due and new, or everything by category. `todo <number>` shows one, and `todo week` looks back on the week, with projects and jobs. Also `add`, `complete`, `assign date`, `move`, `delete`, `run` and `auto` |
| `triage` | Go through to-dos that are late, that Retep found and you have not decided about, or that were forgotten, and Canvas work without a due date, one by one: done, a new day, keep, drop or skip. Uses no model. `--json` only lists |
| `harvest`, `harvest mail <id>` | Find to-dos in notes you copied, or in one mail |
| `do <number>` | Act on one of the things that `today` or the opening screen put first, whichever you saw last. It opens it, or suggests a job and asks before starting it |
| `school` | List courses by term, and the documents changed last. Only names and dates are read |
| `connect granola`, `connect granola off` | Connect Granola for reading, with a personal API key, which needs its Business plan |
| `notes`, `notes <id>` | List the meeting notes of the last 30 days, or open one. Its text is not stored |
| `github`, `github <project>` | Pull requests that wait for your review and issues assigned to you, in any repository. Then each project's open pull requests, checks and what was last worked on. Read through `gh` |
| `usage` | What is left of the Codex and Claude plans, on which accounts, when each resets, and which to use first |
| `skydive`, `skydive <task>` | Open the Skydive app, with the task on the clipboard to paste |
| `agents` | Every agent at work on this Mac: Retep's jobs, and Claude and Codex sessions |
| `agents stop <id>` | End a Claude or Codex session, after asking. A background Claude session keeps its conversation. `--force` ends one that does not react |
| `calendar`, `calendar <id>` | Recap the next day and week, or show one event with its description and guests. Google is asked each time |
| `mail`, `mail <id>` | Sum up unread mail in Primary across all inboxes, and what Gradescope and Pensieve mailed, or open one message. It stays unread, and its text is not stored |
| `banner <picture>`, `banner off` | Show your own picture and its reflection at the top of the interface, or the turtle again |
| `folders` | Show the folders Retep looks in for projects, those it skips, and those added by themselves |
| `folders add <path>`, `skip <path>`, `remove <path>` | Look in another folder, leave out part of one, or take a folder off the lists, also one from `projects add`. Files stay as they are |
| `status` | Show jobs that need you or wait for a review, running jobs and agents, what is due, active projects, quiet projects and problems |
| `status --refresh` | Look again now. Without it, that happens when the facts are over a minute old |
| `status --explain` | Add a summary written by Codex, with the facts it rests on |
| `status yesterday` | What happened since the start of yesterday, by project: commits, merged work, jobs that ended and to-dos you finished |
| `status projects` | List which projects are active and which are not |
| `status project <name> on`, `off`, `auto` | Keep a project active, keep it off the active list, or let its activity decide |
| `projects`, `projects <name>` | List projects, or show one on a page: unfinished work, last commits, pull requests made of its jobs, to-dos, notes, jobs, your last agent session and what to type next |
| `projects add <path>` | Add a folder as a project |
| `projects relink <name> <path>` | Reconnect a project that moved |
| `projects allow <name>` | Let agents run in a project, after showing its folder and setup command. `--setup CMD` or `--no-setup` replaces the proposed command |
| `projects disallow <name>` | Refuse new jobs there |
| `run <project> <task>` | Start a job. Options: `--profile read`, `edit` (the default) or `edit+network`, `--from REF`, `--agent codex` (the default) or `claude`, `--model NAME` in that agent's own words, `--follow`. With `--follow` it exits with 1 unless the job succeeds |
| `jobs`, `jobs <project>`, `jobs <id>` | List jobs, newest first, also those of one project alone, or show one with its report, branch, changed files and next step |
| `jobs copies` | Show the copies that finished jobs left, with their sizes, and set aside those whose work is merged, after asking. A copy stays if it has uncommitted or unmerged work, ignored files or metadata that your own folder lacks, or a program using it. Retep only moves copies to `~/.retep/worktrees/set-aside`. It never deletes them, so freeing the space is up to you. `--json` only lists |
| `review`, `review <id>` | List the jobs whose changes wait for you, or show what one changed, then run the tests, open a pull request, ask for a fix or discard the work, which sets its branch and copy aside. Each asks first. `--diff` prints the changes at once |
| `handoff <project or id>` | Go on with a Claude session in Codex, or the other way, in the same folder. `--show` prints what the other agent would be told, `--to` chooses it |
| `remember <project> <note>`, `remember` | Keep a note that every new agent job there gets, or list the notes. `--everywhere` is for all projects |
| `forget <number>` | Remove a note |
| `context`, `context <project>` | Print what an agent should know: your notes, recent jobs and to-dos you typed. Nothing from mail, calendar, courses or meetings |
| `context setup`, `context setup off` | Tell the Claude and Codex sessions you open yourself to ask for it, by a few lines in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, or remove those. Shows them and asks first |
| `sessions`, `sessions <project>`, `sessions <id>` | List your earlier Claude and Codex conversations, or show one with the command to go on with it |
| `sessions find <words>` | Search them, on this Mac only. `--days N` looks further back |
| `logs <id>` | Show a job's events. `--follow` keeps watching, and Ctrl-C ends only the watching. `--raw` shows all output of the setup command and the agent |
| `stop <id>` | Stop a job, or drop an interrupted one. Its work is kept |
| `resume <id> [message]` | Give a job another attempt. `--agent A` hands it to another agent. `--after-reset` is for a job whose plan was used up: it goes on by itself once the plan has reset |
| `approve <id>` | Show what a job asks for, then approve or refuse it. Needs a terminal |
| `inbox` | Say whether jobs are taken from iCloud Drive, from which folder, and any problem |
| `inbox on [folder]`, `inbox off` | Turn that on, after asking, or off. Files stay |
| `notify`, `notify on`, `notify off` | Notifications on this Mac when a job ends, an agent needs you or a plan runs low. `notify test` shows one |
| `notify evening <hour>`, `notify evening off` | With notifications on, one an evening tells what is due by the next night and still open. From 19:00, unless you choose another hour |
| `awake`, `awake on`, `awake off` | Show or change whether the Mac is kept awake |
| `doctor` | Check the installation, changing nothing |
| `daemon` | Say whether the background service runs |
| `daemon start`, `stop`, `restart` | Control it by hand. Restart it after updating Retep |
| `daemon install`, `uninstall` | Start it at login, or no longer |
| `daemon run` | Run it in this terminal, to see what it logs |

Commands exit with 0 on success, 1 when something failed, 2 for wrong arguments and 3 when the daemon does not start or answer. `status --explain` needs the Codex CLI, signed in; everything else works without it.

Everything Retep stores is in `~/.retep`; set `RETEP_HOME` to move it. Settings are in `config.toml` there. Restart the daemon after editing them by hand. What the commands change applies at once.

## Jobs

```sh
retep projects allow engine                   # once per project
retep run engine "Fix the failing parser test"
retep jobs                                    # find the job's ID
retep logs <id> --follow
```

- In a repository, each job works in its own worktree on the branch `retep/<id>`. It starts from the last commit, so uncommitted changes are not included. Retep commits the result there, and never pushes, merges or touches your main folder.
- A folder without a repository allows only `--profile read`, and only Codex.
- Claude Code needs version 2.1.355 or newer, signed in. Set `default_agent = "claude"` in `config.toml` to use it for every job. It takes no jobs from the phone yet. Its log does not show how a command ended.
- Two jobs run at once and the rest wait. Change `max_jobs` in `config.toml` for more.
- A job keeps running when you close the terminal or restart the daemon. Retep never starts the same attempt twice.
- When an attempt ends or is stopped, Retep ends everything the agent started in its sandbox. A setup command has no sandbox: a program it leaves behind can go unnoticed if it detaches itself and hides or clears its environment, as macOS's own programs do. Do not start services in a setup command.
- If the plan of its agent is used up, a job stops and says so, with the time of the reset if it is known. It goes on by itself only if you ask for that: `retep resume <id> --after-reset`. Until then it waits in the queue, also over a restart, and `resume` alone starts it at once. `stop` ends the job for good.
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
