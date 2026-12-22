# Claude Code adapter

**Goal:** `retep run <project> <task> --agent claude` does what it does with Codex, so that either vendor can be dropped without losing projects, history or remote access.

**Spec:** `docs/superpowers/specs/2026-12-21-retep-design.md`, "Later", step 1. Sanjay has not read this plan. It was written overnight, after the limits had been tried.

**Shape:** `claude_cli.py` finds the program, checks its version and builds the command and its settings. `agents/claude.py` turns a job into that command and its output into Retep's words. `agents/output.py` holds what both adapters need. Nothing else in Retep knows the vendor, except `doctor`.

## What was tried, with Claude Code 2.1.355 on dummy files

- With these settings, commands and file tools could not read files outside the worktree, `~/.ssh`, `~/.claude`, the shared temporary folder, or a planted `.env`. That held through links, other letter case, spaces and brackets.
- The sign-in entry in the keychain is not visible to a command. Its presence was looked for, never its content.
- The project's own hooks, MCP servers and permission rules did not run or count.
- By default a command in a worktree can write to the main repository's `.git`. The adapter closes that.
- Hosts are refused unless the job has `edit+network`. An agent cannot add hosts itself.
- The output tells how much of the weekly allowance is used. The design had this as unconfirmed. It is for the next step, usage and recommendations.

## Decisions

- **C1:** `confined = False`, so no phone jobs. Claude Code's guide says its sandbox "isn't a security boundary". Changing it is one line.
- **C2:** Projects without a repository are refused, because Claude Code leaves a `.claude` folder where it works, and there that is the person's own folder.
- **C3:** Versions before 2.1.355 are refused. An older one could ignore a setting it does not know, and so a limit. Newer ones are accepted untried.
- **C4:** A temporary folder with a path longer than 33 characters is refused. Claude Code then gives commands the folder that all its sessions share.
- **C5:** The log shows commands without how they ended, because the output gives that in a line that does not name the command.

- **C6:** Background commands are off, because the end of one starts another turn with its own report. If there are several reports, a later "done" does not replace an earlier one.

## Known limits

- Unattended, Claude Code refuses some compound commands that it cannot check. The agent then uses simpler ones.
- The sign-in was tried from a daemon started in a terminal, not from the login service.
