# Retep

<img width="1720" height="854" alt="image" src="https://github.com/user-attachments/assets/0896f849-98cf-46e3-93aa-3d4be4e3d83c" />

**One terminal for your projects, your day and your coding agents.**

I had an AI agent sitting forgotten in a project for four months. Retep shows everything that is going on across my laptop, says what to do first, and runs Codex or Claude Code on a project in the background.

- **`retep today`**: calendar, assignments, important mail and pull requests on one screen, with what to do first.
- **`retep status`**: every project and what was last done in it, found by looking at the disk. There is nothing to keep up to date.
- **`retep run <project> <task>`**: a team of agents works in its own copies of the repository: one plans, others do the work, and others test and review it. Nothing is merged or pushed.
- **`retep agents`** and **`retep usage`**: which agents are open, and what is left of each plan.
- **`retep ask <question>`**: an answer from those facts, with its sources.

Retep connects agents rather than being one: projects, job history and settings stay when an agent or model is swapped out. It runs on your Mac and has no server. Its background service cannot be reached over the network. Retep keeps the sign-ins for mail, calendar and Canvas in the Keychain, and only reads those accounts.

**Status:** a personal project, for macOS, used daily from the terminal. The connections to mail, calendar and Canvas are read-only. Phone access is built, but nobody has used it from a real phone yet.

## Setup

You need:

- a Mac with git. Retep is for macOS only. Git must know your name and email, because each agent's work becomes a commit: `git config --global user.name "Your Name"` and `git config --global user.email "Your Email"`.
- [uv](https://docs.astral.sh/uv/), which also gets Python 3.13 if it is missing.
- [Codex](https://learn.chatgpt.com/docs/codex/cli) or [Claude Code](https://code.claude.com/docs/en/setup) (2.1.355 or newer), with a plan. Both is better: then one checks the other's work.

```sh
git clone https://github.com/smukhyala/Retep.git
cd Retep
uv tool install --editable .   # makes `retep` work in every folder
retep init                     # asks about agents, folders and where agents may work
```

If `retep` is not found, run `uv tool update-shell` and open a new terminal.

**Before you agree to anything,** read [what Retep touches on your Mac](docs/what-retep-touches.md): what it reads, what agents can do, what leaves the Mac, and how to remove all of it. The two things to know first:

- A project's setup command, such as `npm ci`, runs as you, with the network and outside the agents' limits. It also runs for jobs that only read, and in a team once in each copy. Allow only projects whose code you trust.
- Jobs use up your plan. `retep run` starts a team of agents, which may use up to one million new tokens. `--limit 300k` lowers that, and `--solo` uses one agent.

A small first job is one agent that only reads:

```sh
retep projects                 # the names of your projects
retep run <project> "Explain how the tests are organised" --profile read --limit 300k
retep watch <id>               # wait for it; `run` prints the ID
retep jobs <id>                # its answer
```

The next one changes a copy. When it has ended, `retep review` shows what it did:

```sh
retep run <project> "Fix a typo in the README" --solo --limit 300k
retep watch <id>
retep review <id>
```

`retep` alone opens the interface, and `retep guide` shows what else there is.

Keep the folder you cloned where it is: `retep` runs its code, and stops working if the folder is moved or deleted. `git pull` there updates it; then run `retep daemon restart`. Run the install command again with `--force` if the dependencies have changed. While working on Retep itself, `uv run retep` runs the code of the current checkout.

There is no service to start. The first command that needs the daemon starts it in the background, where it stays until the Mac restarts. `retep daemon stop` ends it, and jobs go on without it. To have it from login on, which phone jobs need, run `retep daemon install`. It shows the service definition and asks first. The service looks for the agents where your shell finds them at that moment, but not in a folder that other users of the Mac can write to. If it does not find one, `retep doctor` says what to do.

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
| `init` | Set Retep up: check and sign in the agents, agree to the folders to look in, and choose the projects where agents may work. Run again, it goes on with what is missing |
| `connect canvas`, `connect canvas off` | Connect Canvas for reading, after asking for your school's Canvas address and a token, or disconnect it. `connect canvas <site>` gives the address at once |
| `assignments` | List what is not handed in on Canvas. Canvas is slow, so an answer under two minutes old is shown again. `--refresh` asks in any case |
| `connect google` | Connect Gmail and Google Calendar for reading, with a Google client of your own. It explains the steps. `connect google add` adds another account, such as a school one, which needs a client of its own. `connect google <address>` signs in again. With `--mail-only`, Retep asks for no access to that account's calendar |
| `connect google off [<address>]` | Take the access back and remove the sign-in |
| `today` | The day on one screen, with to-dos and Canvas work as one list, and up to three things to do first, chosen by rules without a model. Below what is due, up to three goals: habits that need today, then what is behind, then goals whose day has passed |
| `week` | The next seven days, day by day: events, what is due, and free time between 09:00 and 21:00. It says so when a calendar is missing or was not read lately |
| `ask <question>` | Codex answers from facts about projects and jobs, and says which. Only with `--personal` do to-dos, calendar, assignments, mail subjects, course file names and note titles go along, for that one question |
| `connect school <folder>`, `connect school off` | Choose a folder with a folder per term in it, such as `Fall2026`. Nothing else in it is looked at |
| `work <what you need to do>` | Sort what you say into your to-do list, with dates and categories |
| `todo`, `todo all` | What is due and new, or everything by category. `todo <number>` shows one, and `todo week` looks back on the week, with projects and jobs. Also `add`, `complete`, `assign date`, `move`, `delete`, `run` and `auto` |
| `triage` | Go through to-dos that are late, that Retep found and you have not decided about, or that were forgotten, and Canvas work without a due date, one by one: done, a new day, keep, drop or skip. Uses no model. `--json` only lists |
| `goals`, `goals all`, `goals <goal>` | How your habits, yearly goals and resolutions stand, also finished and dropped ones, or one of them with its history. A goal is named by its number or by words of its title. No model reads any of it |
| `goals add <words>` | Add a goal in your own words, such as `Swim 3x a week`, `Read 20 books by end of year`, `Get to 70 kg by March 1` or `Learn piano (scales, one sonata)`. It shows how it was understood before it saves. Several lines are several goals, and without words it asks for them |
| `goals done <goal> [day]`, `goals log <goal> <number> [day]` | Log a day of a habit, or a number, for today or one of the last 31 days, such as `yesterday`, `mon`, `4 Jan`, `1/4` (month first) or `2 days ago`. What is not understood is refused and logs nothing. A run, in a distance or as a habit, also counts as a day of a habit with "cardio" in its name, and `undo` takes back both. `goals done <goal> <step>` finishes a step, and `goals done <goal> all` the goal itself |
| `goals step <goal> <words>`, `edit <goal> <words>`, `drop <goal>`, `open <goal>`, `undo` | Add a step, say a goal anew, take one off the list, take up a finished or dropped one again, or take back what was logged, finished, dropped or opened last. If the last change was a new goal, a new step or an edit, `undo` changes nothing and says how to change that. What was logged stays |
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
| `projects check <name>` | Try the setup command in a fresh copy, without an agent, for at most 15 minutes. The copy is deleted, unless a volume is mounted in it or something else is in the way, which it then says, and the output of the newest check is kept. On a commit that is not on a branch of your own, it asks first |
| `run <project> <task>` | Start a job, which a team of agents does. In a terminal, it first asks what it needs to, such as whether agents may run there. Options: `--profile read`, `edit` (the default) or `edit+network`, `--from REF`, `--solo` for a single agent, as with `--profile read`, `--limit 300k` for the most new tokens it may use (1M without it), and `--agent codex` or `claude` for one of them in every role, `--model NAME` in that agent's own words, `--follow`. With `--follow` it exits with 1 unless the job succeeds |
| `jobs`, `jobs <project>`, `jobs <id>` | List jobs, newest first, also those of one project alone, or show one with its report, branch, changed files and next step |
| `watch`, `watch <id>` | Watch the newest running job, or one job: how it stands, who works on it, what each agent does, the tokens used, and what is left of your plans. Arrow keys choose an agent, Enter shows its details, and `q`, Esc or Ctrl-C leaves without stopping anything. An ended job is printed once, with its details and the next command. Without a terminal or with `--json`, any job is printed once |
| `jobs copies` | Show the copies that finished jobs left, with their sizes, and set aside those with no work that is only there, after asking. A team's copies are one row, and files that git ignores and only an agent's copy has are named before it asks. A copy stays if it has uncommitted or unmerged work, ignored files or metadata that your own folder lacks, or a program using it. Folders that a tool marked as its own, such as `.venv` and `node_modules`, do not count, unless a `.env` is in them. Retep names them as not looked into. Retep only moves copies to `~/.retep/worktrees/set-aside`. It never deletes them, so freeing the space is up to you. `--json` only lists |
| `review`, `review <id>` | List the jobs whose changes wait for you, or show what one changed, then run the tests, open a pull request, ask for a fix or discard the work, which sets its branch and copy aside. Each asks first. `--diff` prints the changes at once |
| `handoff <project or id>` | Go on with a Claude session in Codex, or the other way, in the same folder. `--show` prints what the other agent would be told, `--to` chooses it |
| `remember <project> <note>`, `remember` | Keep a note that every new agent job there gets, or list the notes. `--everywhere` is for all projects |
| `forget <number>` | Remove a note |
| `context`, `context <project>` | Print what an agent should know: your notes, recent jobs and to-dos you typed. Nothing from mail, calendar, courses or meetings |
| `context setup`, `context setup off` | Tell the Claude and Codex sessions you open yourself to ask for it, by a few lines in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, or remove those. Shows them and asks first |
| `sessions`, `sessions <project>`, `sessions <id>` | List your earlier Claude and Codex conversations, or show one with the command to go on with it |
| `sessions find <words>` | Search them, on this Mac only. `--days N` looks further back |
| `last`, `last <number>` | Go back to what you did last: a job you started or looked at, or a question with its answer. Opening Retep shows the last three. The last five are kept, only on this Mac, and no question asked with `--personal` |
| `logs <id>` | Show a job's events. `--follow` keeps watching, and Ctrl-C ends only the watching. `--raw` shows all output of the setup command and the agent |
| `stop <id>` | Stop a job, or drop an interrupted one. Its work is kept |
| `resume <id> [message]` | Give a job another attempt. `--agent A` hands it to another agent. `--after-reset` is for a job whose plan was used up: it goes on by itself once the plan has reset |
| `approve <id>` | Show what a job asks for, then approve or refuse it. Needs a terminal |
| `inbox` | Say whether jobs are taken from iCloud Drive, from which folder, and any problem |
| `inbox on [folder]`, `inbox off` | Turn that on, after asking, or off. Files stay |
| `eli5`, `eli5 on`, `eli5 off` | Say or change whether a job's result is shown in simple words first (the default) or starts with the technical version. It changes how earlier jobs read too |
| `notify`, `notify on`, `notify off` | Notifications on this Mac when a job ends, an agent needs you or a plan runs low. `notify test` shows one |
| `notify evening <hour>`, `notify evening off` | With notifications on, one an evening tells what is due by the next night and still open, and names habits that need today and are not logged. From 19:00, unless you choose another hour |
| `awake`, `awake on`, `awake off` | Show or change whether the Mac is kept awake |
| `doctor` | Check the installation, changing nothing |
| `daemon` | Say whether the background service runs |
| `daemon start`, `stop`, `restart` | Control it by hand. Restart it after updating Retep |
| `daemon install`, `uninstall` | Start it at login, or no longer |
| `daemon run` | Run it in this terminal, to see what it logs |

Commands exit with 0 on success, 1 when something failed, 2 for wrong arguments and 3 when the daemon does not start or answer. Jobs need Codex or Claude Code. These need Codex, signed in: `ask`, `status --explain`, `work`, `harvest`, `todo auto mail` and `granola`, phone jobs, and projects without a repository. Without it, `work` keeps what you typed as it is.

Retep keeps its data in `~/.retep`; set `RETEP_HOME` to move it. Settings are in `config.toml` there. Restart the daemon after editing them by hand. What the commands change applies at once. Some things are elsewhere, such as branches in your repositories and sign-ins in the Keychain: [the list](docs/what-retep-touches.md#where-everything-is).

The to-do lists School, Personal, Waiting on and For Skydive are always there, because rules depend on them. The others are yours to name: `lists = ["Work", "Projects"]` in `config.toml`, with at most 40 characters for each. What is in a list that you take out stays on your to-do list, under its old name, until you move it.

## Jobs

```sh
retep projects allow engine                   # once per project
retep run engine "Fix the failing parser test"
retep jobs                                    # find the job's ID
retep watch <id>
```

- In a terminal, `run` does not refuse a project that is not allowed yet: it asks what `projects allow` asks, and after a yes starts your task. In a folder without a repository, a job that is to edit lists the repositories inside, and the folder itself for reading only. Without a terminal, or with `--json`, `run` refuses both.
- An editing job is done by a team: an agent plans it, one to four do the parts, and others test and review the result. Problems go back to the workers at most twice; after that the job is shown as "stuck", with what was tried. Codex works and tests, and Claude plans and reviews, unless `[team]` in `config.toml` says otherwise. `--solo` uses one agent, which is faster, but nobody else checks its work. Jobs from the phone, those the to-do list starts by itself, and `do` on a project or pull request use one agent too.
- `--limit 300k` stops a job at that many new tokens, over all its agents, and keeps the work so far. Without it, the limit is `job_tokens` in `config.toml`, which is 1,000,000.
- In a repository, each job works in its own worktree on the branch `retep/<id>`. It starts from the last commit, so uncommitted changes are not included. Retep commits the result there. It never merges or touches your main folder, and never pushes unless you agree to a pull request in `retep review`.
- A folder without a repository allows only `--profile read`, and only Codex.
- Claude Code needs version 2.1.355 or newer, signed in. Set `default_agent = "claude"` in `config.toml` to use it for every job with one agent. It takes no jobs from the phone yet. Its log does not show how a command ended.
- Two agents work at once and the rest wait. Change `max_jobs` in `config.toml` for more.
- A job keeps running when you close the terminal or restart the daemon. Retep never starts the same attempt twice.
- When an attempt ends or is stopped, Retep ends everything the agent started in its sandbox. A setup command has no sandbox: a program it leaves behind can go unnoticed if it detaches itself and hides or clears its environment, as macOS's own programs do. Do not start services in a setup command.
- If the plan of its agent is used up, a job stops and says so, with the time of the reset if it is known. It goes on by itself only if you ask for that: `retep resume <id> --after-reset`. Until then it waits in the queue, also over a restart, and `resume` alone starts it at once. `stop` ends the job for good.
- An agent cannot ask while it works. A job that needs more stops and appears under NEEDS YOU; `approve` grants the request for one attempt.
- The setup command runs before a job's agent first starts, with network access and outside the agent's sandbox. If it fails, the agent goes on without it and is told, and the job's note says why; once setup is repaired, start a new job. A stop or an interruption during setup starts no agent, and `resume` of an interrupted job runs setup again. Once an agent has worked in the folder, setup never runs.
- Setup runs the code of the commit a job starts from, so it runs by itself only on your own: a commit in a local branch, other than `retep/*`, or in the default branch of `origin`. Before it starts from anything else, such as a pull request's branch or the unmerged work of an earlier job, `run` names the command and the commit and asks. Your yes is for that commit only. Without it, also with `--json` or without a terminal, the agent works without setup and is told, and the job's note says why. A job from the phone or the to-do list is refused there if the project has a setup command. If you check out somebody's branch as a local one, it counts as yours.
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

One more sets Retep up from nothing, as the Setup part above says, with stand-ins for both agents. It installs the last commit into a temporary home, needs the network, and runs on GitHub for every pull request:

```sh
uv run pytest -q -m stranger
```

## Design

- [Design](docs/superpowers/specs/2026-12-21-retep-design.md)
- [Decisions made while building](docs/decisions.md)
