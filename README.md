# Retep

<img width="1720" height="854" alt="image" src="https://github.com/user-attachments/assets/0896f849-98cf-46e3-93aa-3d4be4e3d83c" />

**Your own dashboard, in your terminal.** Your projects, your calendar, your mail, your to-dos, your habits and your coding agents, on one screen that is about nobody but you.

You do not build it or fill it in. Connect your agents and your accounts, and it is yours: Retep finds your projects on your disk, reads your day from your accounts, and says what to do first.

```text
retep> what should I do first?
retep> I went to the gym yesterday
retep> /goals "what day of the week am I least consistent?"
retep> /run my-app Fix the slow search
```

It runs on your Mac. There is no Retep account and no Retep server.

## Setup

Three things to have, four commands, and your agents are connected. You need:

- a Mac with git. Retep is for macOS only. Git must know your name and email, because each agent's work becomes a commit: `git config --global user.name "Your Name"` and `git config --global user.email "Your Email"`.
- [uv](https://docs.astral.sh/uv/), which also gets Python 3.13 if it is missing.
- [Codex](https://learn.chatgpt.com/docs/codex/cli) or [Claude Code](https://code.claude.com/docs/en/setup) (2.1.355 or newer), with a plan. Both is better: then one checks the other's work.

```sh
git clone https://github.com/smukhyala/Retep.git
cd Retep
uv tool install --editable .   # makes `retep` work in every folder
retep init                     # connects your agents and finds your projects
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

`retep` alone opens your dashboard, and `retep guide` shows what else there is.

## Connect your accounts

Each one is optional, and your dashboard grows with every one you add. Retep only reads them.

| Connect | With | And your dashboard shows |
|---|---|---|
| Gmail and Google Calendar | `retep connect google` | your day, your free time and the mail that matters |
| Canvas | `retep connect canvas` | what is due, as to-dos that leave when you hand them in |
| Granola | `retep connect granola` | your meeting notes. Granola gives keys on its Business plan |
| Your school folder | `retep connect school <folder>` | your courses and latest documents |
| GitHub | `gh auth login`, with [GitHub's own program](https://cli.github.com) | reviews and issues that wait for you |

Google needs a client of your own, which takes some minutes the first time. `retep connect google` explains each step. Sign-ins are kept in your Mac's Keychain.

## Your day

| Type | To see |
|---|---|
| `retep` | your dashboard, with a prompt that stays open |
| `/morning` | what agents did overnight and what today holds. Your first look of the day opens with it |
| `/plan` | your day, split: your part in your free hours, and your agents' part, which starts with Enter |
| `/today`, `/week` | your day or week on one screen, and what to do first |
| `/todo`, `/work <what is on your mind>` | your to-do list, which sorts itself |
| `/later call the bank tomorrow 9am` | a reminder that pops up then, or without a time a note to yourself |
| `/goals` | your habits, yearly goals and resolutions, and how you stand |
| `/status` | every project of yours, and what you last did in it |
| `/back <project>` | where you were in a project you left: what you were doing, where you stopped and what is next |
| `/quiet` | projects you left without a word: go on, park or drop |
| `/prepare` | your next meeting: last time, what you promised and what to raise |
| `/agents`, `/usage` | which agents are at work, and what is left of your plans |

## Just say it

You need not know the commands. Type what you want, and Codex works it out from your own dashboard:

- **Ask:** `which project have I neglected?`, or `/goals "how was my month?"` for a question about one part of it. Retep counts, and the answer says what it rests on.
- **Tell:** `I swam on Tuesday and finished a book` becomes two commands. You see them first, and Enter does them.

Text in quotation marks after a command that shows something always goes to Codex, unless it names a goal or project of yours. For these requests, facts from your dashboard, such as goals, to-dos, events and mail subjects, go to OpenAI: [exactly what](docs/what-retep-touches.md#what-leaves-this-mac-and-to-whom). The commands themselves work without that.

## Your agents

`/run <project> <task>` puts a team on it: one agent plans, others do the work, and others test and review it. They work in their own copies of your repository. Nothing is merged, and nothing is pushed unless you agree to a pull request in `/review`.

`/night` is for when you go to bed. Choose from your to-dos, and teams work through them one after the other until the morning, with plan allowance you would not have used. You wake up to branches to review. It keeps 30% of a plan for your day, unless the plan resets before you are up. Leave the Mac on power with its lid open.

`/scoreboard` learns from what you merge and discard whether Codex or Claude suits each project, and says so when it is too early to tell.

`/watch` shows them live, `/handoff` goes on with a Claude session in Codex or the other way, and `/remember` tells every agent what you decided. `/learn` finds what you keep repeating to them, and offers it as such a note. Your projects, history and notes stay when you change agents. [More on jobs](docs/jobs.md).

## Make it yours

- `retep banner <picture>` puts your own picture at the top.
- `lists = ["Work", "Music"]` in `~/.retep/config.toml` names your own to-do lists.
- `retep folders add <path>` adds a place to look for projects, and `retep status project <name> off` hides one.
- `retep notify on` tells you when an agent needs you, ten minutes before a meeting, and in the evening what is still open.
- `retep daemon install` has it ready from login on.

[Every command](docs/commands.md) · [Agent jobs](docs/jobs.md) · [From your phone](docs/phone.md) · [What Retep touches](docs/what-retep-touches.md)

## Good to know

**Status:** a personal project, for macOS, used daily from the terminal. Phone access is built, but nobody has used it from a real phone yet.

Keep the folder you cloned where it is: `retep` runs its code, and stops working if the folder is moved or deleted. `git pull` there updates it; then run `retep daemon restart`. Run the install command again with `--force` if the dependencies have changed. While working on Retep itself, `uv run retep` runs the code of the current checkout.

There is no service to start. The first command that needs the daemon starts it in the background, where it stays until the Mac restarts. `retep daemon stop` ends it, and jobs go on without it. To have it from login on, which phone jobs need, run `retep daemon install`. It shows the service definition and asks first. The service looks for the agents where your shell finds them at that moment, but not in a folder that other users of the Mac can write to. If it does not find one, `retep doctor` says what to do.

**Why it exists:** I had an AI agent sitting forgotten in a project for four months.

## Working on Retep

```sh
uv run pytest -q
```

The tests use temporary folders and a fake Codex, so they cost nothing and leave real projects and iCloud Drive alone.

One more sets Retep up from nothing, as the Setup part above says, with stand-ins for both agents. It installs the last commit into a temporary home, needs the network, and runs on GitHub for every pull request:

```sh
uv run pytest -q -m stranger
```

[Design](docs/superpowers/specs/2026-12-21-retep-design.md) · [Decisions made while building](docs/decisions.md)
