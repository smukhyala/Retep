# What Retep touches on your Mac

For somebody who wants to know before running `retep init`. Paths are the usual ones. With `RETEP_HOME` set, read that folder for `~/.retep`.

## What it reads

- **Before you agree to anything,** `retep init` looks which usual project folders exist, and asks the installed agents whether they are signed in, and Claude Code for its version. Retep signs in to nothing by itself: the vendor's own sign-in command runs only after your yes.
- **In the folders you agree to:** names of folders, git history and state, names, dates and sizes of files, and the headings and open tasks in `README.md`, `AGENTS.md`, `STATUS.md`, `TASKS.md` and `DECISIONS.md`, at the top of a project and in its `docs`.
- **Agent sessions:** the first lines of the files that Codex and Claude Code keep in `~/.codex/sessions` and `~/.claude/projects`, for the folder each ran in. The conversations are read only when you use `retep sessions`, `retep handoff` or `retep projects <name>`.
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

## What runs as you

These run with all your rights and the network, outside the limits above:

- **The setup command** of a project, such as `npm ci`. It is shown when you allow the project, and runs in a repository's copy before the agent starts, also with `--profile read`. In a team it runs once in each copy that works or tests. It runs by itself only on commits in your own branches or the default branch of `origin`. For others, `retep run` asks first. `retep projects check` runs it too.
- **The tests in `retep review`.** They run what the agent wrote, so read the changes first. Retep asks before it runs them.
- **Git filters** from your own git settings, such as Git LFS, when a copy is made.
- **Sessions you open** with `retep handoff` or by going on with an old one. They are ordinary sessions in your real folder, with your own settings.

## What leaves this Mac, and to whom

Retep has no server of its own and sends nothing to its author.

- **OpenAI or Anthropic, with every job:** your task, your notes from `retep remember`, and whatever the agent reads in the project. With both agents ready, a team uses both companies. `--agent codex` or `--agent claude` keeps a job to one. `retep usage` and `retep watch` ask both what is left of your plans.
- **OpenAI, through Codex:** with `retep ask` and `retep status --explain`, facts about your projects and jobs. With `retep ask --personal`, also to-dos, events, mail subjects and senders, assignments, and the names of course files and notes. With `retep work`, `retep todo add` and `retep harvest`, the text itself. With `retep todo auto mail on` or `retep todo auto granola on`, both off at first, the text of mail or meeting notes.
- **The other agent's company, with `retep handoff`:** parts of the session and your uncommitted changes, after asking. `--show` prints them first.
- **Your own sessions' company, after `retep context setup`:** your notes, recent jobs and the to-dos you typed.
- **GitHub, Google, Canvas and Granola:** requests to read. GitHub also gets the branch and pull request you agree to.
- **Apple, after `retep inbox on`:** results of phone jobs and the names of allowed projects, through iCloud Drive.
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

1. End the jobs, and undo what you turned on. Skip what you never used, and leave every open `retep`. `retep connect google off` wants the address if there are several accounts.

   ```sh
   retep jobs                    # then, for each that runs or waits: retep stop <id>
   retep connect google off
   retep connect canvas off      # the token itself is deleted in Canvas
   retep connect granola off     # the key itself is revoked in Granola
   retep inbox off
   retep context setup off
   ```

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
