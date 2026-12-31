# What Retep touches on your Mac

For somebody who wants to know before running `retep init`. Paths are the usual ones. With `RETEP_HOME` set, read that folder for `~/.retep`.

## What it reads

- **Before you agree to anything,** `retep init` looks which usual project folders exist, and asks the installed agents whether they are signed in, and Claude Code for its version. Retep signs in to nothing by itself: the vendor's own sign-in command runs only after your yes.
- **In the folders you agree to:** names of folders, git history and state, names, dates and sizes of files, and the headings and open tasks in `README.md`, `AGENTS.md`, `STATUS.md`, `TASKS.md` and `DECISIONS.md`, at the top of a project and in its `docs`.
- **Agent sessions:** the first lines of the files that Codex and Claude Code keep in `~/.codex/sessions` and `~/.claude/projects`, for the folder each ran in. The conversations are read only when you use `retep sessions`, `retep handoff`, `retep back <project>`, `retep projects <name>`, `retep learn`, or when you park a project in `retep quiet`.
- **Running programs:** which ones work in your projects.
- **Only if you connect them:** Canvas, Gmail, Google Calendar, Granola, and the names and dates in one school folder. GitHub is read through `gh`, if you have it, with its own sign-in.
- **The clipboard,** only with `retep harvest`, which asks before it sends the text to Codex.

## What agents can and cannot do

Agents work only in projects you allowed. In a repository, each agent has a copy: a git worktree in `~/.retep/worktrees`, on a branch `retep/<id>`, made from the last commit. Retep commits there. It never merges into your branches, and it pushes only when you choose the pull request in `retep review` and say yes.

`--profile` sets what the agent may do. Without it, a job has `edit`. If a job asks for more, `retep approve` shows what, and your yes counts for one attempt.

| Profile | Files in its copy | Network for its commands |
|---|---|---|
| `read` | Read | No |
| `edit` | Read and change | No |
| `edit+network` | Read and change | Yes, any address |

| | Codex | Claude Code |
|---|---|---|
| Can read | Its copy, the project's git data, system files, installed tools such as Homebrew's | The same |
| Can write | Its temporary folder, and its copy if the profile allows it | The same |
| Limits | Codex's sandbox. Your Codex settings and rules are ignored | Claude Code's sandbox for commands, and its permission rules for its file tools. Your settings, hooks and MCP servers are left out |
| Web | Retep does not turn off Codex's own web search, in any profile. OpenAI [says](https://learn.chatgpt.com/docs/config-file/config-reference) it answers from an index by default | It gets no web tools |
| Without a repository | Works in your real folder, but only with `read`. Files with names such as `.env` or `*.pem` are closed to it | Not possible |

- The git data is the whole history with all branches, and `.git/config`. A password in a remote's address can be read there. So can a committed `.env`.
- The rest of your home folder, other projects and `~/.retep` itself are closed to both.

Agents can also start without you at the Mac. Both ways are off at first, and use only projects you allowed. The project's setup command then runs with nobody there, and only on commits that count as your own.

- After `retep todo auto jobs on`, up to three jobs a day start by themselves, for to-dos you typed. They only read.
- After `retep inbox on`, anybody with access to that iCloud account can hand in jobs, also ones that edit.

## What runs as you

These run with all your rights and the network, outside the limits above:

- **The setup command** of a project, such as `npm ci`. It is shown when you allow the project, and runs in a repository's copy before the agent starts, also with `--profile read`. In a team it runs once in each copy that works or tests. It runs by itself only on commits in your own branches or the default branch of `origin`. For others, `retep run` asks first. `retep projects check` runs it too.
- **The tests in `retep review`.** They run what the agent wrote, so read the changes first. Retep asks before it runs them.
- **Your git's `pre-push` hook,** in your real folder, when you agree to a pull request in `retep review`. Retep turns hooks off for its own work in the copies.
- **Git filters** from your own git settings, such as Git LFS, when a copy is made.
- **Sessions you open** with `retep handoff` or by going on with an old one. They are ordinary sessions in your real folder, with your own settings.

A background process of Retep's also runs as you. The first command that needs it starts it, and it stays until the Mac restarts or you stop it. It looks at your projects every five minutes.

## What leaves this Mac, and to whom

Retep has no server of its own and sends nothing to its author.

- **OpenAI or Anthropic, with every job:** your task, your notes from `retep remember`, and whatever the agent reads in the project. With both agents ready, a team uses both companies. `--agent codex` or `--agent claude` keeps a job to one. Both are also asked what is left of your plans: by jobs of a team, `retep usage` and `retep watch`, before and during a night shift, and by itself after `retep notify on` or `retep todo auto jobs on`.
- **OpenAI, through Codex, when you ask something:**
  - `retep status --explain` sends facts about your active projects.
  - `retep ask` sends those, facts about a quiet project that the question names, your notes from `retep remember`, and the tasks and report summaries of up to 20 jobs.
  - `retep ask --personal`, and **everything you type in your own words instead of a command**, or in quotation marks after a command that shows something, adds your open goals with what you logged, open to-dos, events, mail subjects and senders, assignments, and the names of courses, course files and meeting notes. Your request goes along. About `/goals`, only your goals go. Mail from blocked senders and subjects with a sign-in code stay here.
  - `retep back <project>` sends what that project's page shows, the names of its uncommitted files, and the last messages of your last three Claude or Codex conversations there. To-dos that came from mail or notes stay here.
  - Parking a project in `retep quiet` sends the same, once. The answer and your note are kept in `~/.retep/parked`.
  - `retep learn` sends what you typed to Claude and Codex in the last 30 days, in **all** your projects: up to 500 characters of each message and 60,000 in all, with project names, your notes and the rules you declined. What the agents answered stays here.
  - `retep prepare` sends one event with its description and guests' names, up to five mails of the last 60 days from or to its first five guests, up to three meeting notes and the to-dos that fit. Mail from blocked senders and mail with a sign-in code stay here. None of it is stored. The notification before a meeting sends nothing.
  - The answer may suggest commands from a short list. One that changes something runs only after you have seen it and pressed Enter.
- **OpenAI, through Codex, to find to-dos.** Each of these also sends the names of your projects and of your lists.
  - `retep work` and `retep todo add` send what you type, and the open to-dos you typed before.
  - `retep harvest` sends the text you give it, and the open to-dos that you typed or that came from such a text.
  - `retep todo auto mail on` and `retep todo auto granola on`, both off at first, send the text of new Primary mail or meeting notes. With it go the titles of all open to-dos, Canvas work included, and of those finished or deleted in the last 30 days.
- **The other agent's company, with `retep handoff`:** parts of the session, your notes and your uncommitted changes, after asking. `--show` prints them first.
- **Your own sessions' company, after `retep context setup`:** your notes, recent jobs and the to-dos you typed.
- **GitHub, Google, Canvas and Granola:** requests to read. GitHub also gets the branch and pull request you agree to. The pull request holds the first line of your task and the agent's summary. The question before it does not show that summary.
- **Apple, after `retep inbox on`:** results of phone jobs and the names of allowed projects, through iCloud Drive.
- **Nobody:** what you write down with `retep later` or `remind me`. It stays in `~/.retep/later.json`. Reminders show in macOS notifications, which may appear on your lock screen.
- Retep masks passwords and keys that it recognises in what it sends itself. It cannot do that for what an agent reads.

## What is not safe

- A setup command or a test can do anything you can. Allow only projects whose code you trust.
- The limits on agents are those of Codex and Claude Code. Anthropic [says](https://code.claude.com/docs/en/sandboxing) that Claude Code's sandbox is not a security boundary.
- With `edit+network`, an agent can send out anything it can read. What Codex runs can then also reach programs on this Mac that listen on a Unix socket, such as Docker.
- Text in a project can mislead an agent. Read what it changed before you merge it.
- `~/.retep` is closed to other users of the Mac, but not encrypted by Retep. Programs you run can read it.

## Where everything is

| Place | What |
|---|---|
| `~/.retep` | Settings, database, job records and logs, and the agents' copies |
| `/private/tmp/r<your user number>` | Temporary files of Claude jobs, if the path of your home folder is long |
| Your repositories | Branches `retep/…`, other references below `refs/retep/`, and git's list of worktrees |
| Keychain, under the name `Retep` | Sign-ins for Google, Canvas and Granola |
| `~/Library/LaunchAgents` | The login service, after `retep daemon install` |
| `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` | A few marked lines, after `retep context setup` |
| `Retep` in iCloud Drive | Phone jobs and results, after `retep inbox on`, unless you chose another folder |
| `~/.codex/sessions`, `~/.claude/projects` | The agents' own records of their jobs. Retep does not remove them |
| The folder you cloned, and uv's folders | The program. It runs from the clone, so do not move or delete that while you use Retep |

## How to remove all of it

Keep this order: the first commands need Retep, and the later ones take it away. **Steps 3 and 4 delete work that you have not merged.**

1. End the jobs, and undo what you turned on. Skip what you never used, and close every open `retep` window with `/quit`. `retep status` shows every job that runs or waits, however old; `retep jobs` shows only the latest 50. Jobs under NEEDS YOU do nothing until you answer, so they can stay. `retep connect google off` wants the address if there are several accounts.

   ```sh
   retep inbox off               # first, so that no new jobs arrive
   retep todo auto jobs off
   retep status                  # then, for each job under RUNNING: retep stop <id>
   retep connect google off
   retep connect canvas off
   retep connect granola off
   retep context setup off
   ```

   This takes the Canvas token and the Granola key off this Mac, but both stay valid. Delete the token yourself in Canvas, under Account > Settings, and revoke the key in Granola.

2. End the background service. Use no other `retep` command after this, because it could start again.

   ```sh
   retep daemon uninstall
   retep daemon stop
   ```

3. In each repository where agents worked, look at what is there. `git merge retep/<id>` keeps a job's commits. Then remove the rest one by one, with the paths and names that the first two commands show. Leave out any that are your own.

   ```sh
   git worktree list             # Retep's are in ~/.retep/worktrees
   git for-each-ref --format='%(refname)' refs/heads/retep refs/retep
   git worktree remove --force ~/.retep/worktrees/<id>
   git branch -D retep/<id>
   git update-ref -d refs/retep/<the rest of the name>
   ```

4. Remove Retep's folder, with your to-dos, goals, notes and job records, and then the program.

   ```sh
   rm -rf ~/.retep
   rmdir /private/tmp/r$(id -u)  # only if it is there
   uv tool uninstall retep
   ```

5. Delete the folder you cloned and, if you used it, `Retep` in iCloud Drive. Branches you sent to GitHub stay there until you delete them.
