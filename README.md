# Retep

```text
----------------------------+++****************************************+::::::::::::::::::::::::::::
----------------------------+++****************************************+::::::::::::::::::::::::::::
----------------------------+++****************************************+::::::::::::::::::::::::::::
-------------------+*###=:..=++******###########*****#############*****+::::::::::::::::::-==-------
----------------*###########+++**********************#***********#*****+:::::::::---::::::----======
****=---------+=#*-=::--:=::-++**********************#***********#*****+:::::=########*-::-----::---
*+++*+=------=::---....-----=-=**********************#***********#*****+:::::..=---+#####=------==:.
****+++*----=::::::-=-=::::-=:::-********************#***********#*****+=----...==...--*%+=---==+*==
***++++++----::::::=--::=---=::::-*******************#***********#*****-----------...------=--==**==
##########**::::::::::::---::=:::-*******************#***********#****-------===--------------=+**++
###########+::::::::::::::::-::::-*******************#***********#****--------%#+-----------=-++++++
##########==:::::::::--:::::::-:::*******************#***********#***+--------@@@@@@@-------=-+=====
########+-==::::::::::=:::=-:--:::*******************#***********#***--------+@@@@@@@+------+-------
#######--+##-:::::::::::::::::::::*******************#***********#***-----------=+++=-------++++++++
#####=-=###%#*-::::::::::::::::::-##*****************#***********#**:----=-------------------:::::::
****-=*########*-:::::::::::::::+####****************#***********#=.:.-=-------------------:-:::::::
##++=#########%###*-::::::::::*##%####***************#***********...:..--==----=--------=.:..--:::::
##++##################*=-:-+#######%###**************#*********=.....-..:-------------..:.....:-::::
**+#####################################*************#********-..:....-.::------::...::.........-:::
+#%#####################################*************#******=.:::........:....:...::.............-::
+#########################%###########%###***********#****=....:..........-....-.................:-:
##########################%###############***********#**=----=...........:...............:::::....-:
*########%%%#%##############%###########++**********=--------...........:.............:--........---
+--########%%############################=*******-=---------...........:..............=--------...--
#=::::=+***#################%%###########+*****=--==-------...........:...........:=------------:..-
#+::::::::-##############################*******+--=-------..........-........-------------------.--
##::::::::-##############################+******##*----=***.........:.......--------------------:--:
*#-:::::::-#############################+=********-=*#*****=........:......--==---------------:...-:
:--:::::::=#################%######%#%@#-+***********#******#......::.......----=------::........-::
::-:::::::%@@@%-%@%#########%##%@@#.%*.-*************#******%@@%+....:........:---=:..........-%-:::
:=---:--:-..:+*.%@@@@@@@=----=%%*-:...=**************#******#####@@@#==.................:#@#%@%*::::
::-==+--:................---:........=***************#******#########+====%%%%%@@%#@@@@@%%#####-----
++++++=.............................*#**********#****#******##################################------
```

A local layer that discovers the state of my projects, helps me decide what to work on, and runs existing coding agents (Codex and Claude Code) from my terminal or phone.

Retep connects agents rather than being one. Projects, job history and remote access stay with Retep when an agent or model is swapped out.

**Status:** `retep status` works on real projects: 29 repositories, one with about 295 worktrees, refresh in under 10 seconds. Background jobs with Codex or Claude Code work from the terminal. They are tested with the real agents on throwaway projects. Phone access is built and tested with a temporary folder in place of iCloud Drive, but nobody has used it from a real phone yet.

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

`retep` alone opens the interface: an overview, then a prompt that stays open.

- Type `/` to see the commands. Tab completes projects, jobs and options. The slash may be left out.
- A task needs no quotation marks: `/run engine Fix the parser, it's slow --profile read`. Options count only before and after it. If the task itself ends in one, put it in quotation marks.
- The bar at the bottom counts running jobs and those that need you. When a job ends, a line above the prompt says so, with the command that shows it.
- Up brings back earlier lines, also from other days. They are kept in `~/.retep/history`.
- `/guide` explains what you can do, with examples, and `/guide folders` one part of it.
- `/home` shows the overview again. `/exit` or Ctrl-D leaves; Retep and its jobs keep running.

## Commands

Every command works in the shell, as `retep status`, and in the interface, as `/status`. Every command takes `--json`.

| Command | What it does |
|---|---|
| `guide`, `guide <topic>` | Explain what Retep can do, with examples |
| `init` | Approve the folders to look in |
| `connect canvas`, `connect canvas off` | Connect Canvas for reading, after asking for a token, or disconnect it. `connect canvas <site>` is for a Canvas other than bCourses |
| `assignments` | List what is not handed in on Canvas. `--refresh` asks Canvas now instead of every half hour |
| `folders` | Show the folders Retep looks in for projects, and those it skips |
| `folders add <path>`, `skip <path>`, `remove <path>` | Look in another folder, leave out part of one, or take a folder off either list. Files stay as they are |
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
