# Decisions made while building

Claude made these without asking Sanjay, on 21 and 22 December 2026. Each line says what was decided, why, and what it costs if it is wrong. All of them are open to change. Names in code style are explained in the code.

## Status (plan 1)

- **R1** Config gains `extra: list[Path]`. `projects add` stores the path there, and an extra path is always a project.
  - Why: Task 5 stored it as a root, but Task 2 says a root is never a project.
  - If wrong: one config field to rename.
- **R2** A session folder counts only if it is under a root and not excluded.
  - Why: The spec limits Retep to approved folders.
  - If wrong: a project outside the roots needs `projects add`.
- **R3** Workers run in parallel in separate worktrees, each owning its own files; shared contracts are committed first. This replaces the skill's one-implementer-at-a-time rule.
  - Why: Sanjay asked for it explicitly.
  - If wrong: more integration work for orchestrators.
- **R4** StatusView gains `project_names: dict[str, str]`.
  - Why: RUNNING lines need a name.
  - If wrong: trivial.
- **R5** The process collector skips Retep's own process and its descendants.
  - Why: Otherwise --explain reports itself.
  - If wrong: Plan 2 must show its jobs from the job table, as already intended.
- **R6** One test file per module, named tests/test_<module>.py, replacing the plan's grouped test files.
  - Why: Avoids parallel edits to one file.
  - If wrong: file names only.
- **R7** A second fix wave is run after the recheck, although the skill allows one.
  - Why: A case-only rename loses a project's identity, and the real run exposed clutter.
  - If wrong: one extra agent and review.
- **R8** A repository inside another repository, and git-ignored by it, is a download and not a project; `projects add` still includes it.
  - Why: Real run listed 7 vendored repositories.
  - If wrong: a hidden project must be added by hand.
- **R9** RUNNING groups same-named processes per project with a count, and leaves out caffeinate and sleep.
  - Why: Real run showed 17 rows for 6 things.
  - If wrong: display only; caffeinate and sleep facts are lost.
- **R10** An approved root overrides R8: a repository under a root is not hidden by an ignore rule of a repository above that root.
  - Why: The user named that folder.
  - If wrong: a download under a nested root is listed.
- **R11** Findings 5, 6, 7 and 8 are parked.
  - Why: 5 and 6 fail in the safe direction (extra project shown). 7: a global ignore rule counts as ignored, which matches what git itself says. 8: a .git file naming an outside repository is how submodules and --separate-git-dir work; the home-repository route is closed on this Mac.
  - If wrong: 5 and 6 clutter, 7 a hidden project that needs `projects add`, 8 commit subjects of an outside repository shown under a wrong name.
- **R12** The depth limit of 7 stays.
  - Why: One orchard worktree at depth 8 is not counted.
  - If wrong: raise one constant.

## Jobs (plan 2)

- **J1** Job gains `common_dir: Path | None` and `git_dir: Path | None`, saved when the worktree is created.
  - Why: Reading them from the worktree would trust a file the agent may replace.
  - If wrong: two unused columns.
- **J2** resume and approve move the job to `queued` and store the pending message, agent and profile on the job (`next_message`, `next_agent`, `next_profile`), so that a crash before launch loses nothing and the slot limit still holds.
  - If wrong: small schema change.
- **J3** Events live in files, not in the database. The spec lists events under retep.db.
  - Why: Files are already the record the agent output lands in, and one copy cannot disagree with itself.
  - If wrong: an import step later.
- **J4** Read jobs in a repository also use a worktree, although the spec requires one only for editing jobs.
  - Why: The main folder holds .env files that a read job could otherwise open.
  - If wrong: a little disk and time per read job.
- **J5** The project's git common directory is readable to its jobs.
  - Why: git status and git log fail without it.
  - If wrong: a remote address containing a password in .git/config would be visible to the agent.
- **J6** Git filters are off when Retep commits.
  - Why: The agent could choose which configured command runs.
  - If wrong: in a Git LFS project, a changed large file is committed whole on the job's local branch.
- **J7** Task 1 also closes three identity gaps in store.py and discovery.py, because agent permission follows the project ID.
- **J8** What an agent started is recognised by its sandbox. Each attempt has an empty folder, sandbox-mark, which its sandbox can read while the folder around it is closed; sandbox_check asks the system about any process.
  - Why: A process cannot leave its sandbox, but it can clear its environment. macOS's responsible process was tried first: it is reset for macOS's own programs, so it does not close the gap.
  - If wrong: such a process is missed, as before.
- **J9** Committed files, including a committed .env, are readable to a job, and `run` warns.
  - Why: They are in the commit the job starts from and in git history.
  - If wrong: a secret committed to a project reaches the model.
- **J10** `stop` on an interrupted job cancels it for good, and `run --follow` exits 1 unless the job succeeds.
  - Why: Needed a way to dismiss one.
  - If wrong: small command change.

## Phone (plan 3)

- **P1** Results are published only for jobs that came through iCloud, and a phone cancel reaches only those.
  - Why: Least exposure.
  - If wrong: a job started over SSH has no result file to read with the Mac closed.
- **P2** The person turns the inbox and staying awake on with a command, and the daemon applies it at once.
  - Why: The daemon is what macOS must allow into iCloud Drive, so the command also tests that.
  - If wrong: one extra command.
- **P3** Unreadable job files are moved to inbox/unreadable, not deleted.
  - Why: Never delete what was not understood.
  - If wrong: a folder to empty by hand.
- **P4** An agent may take phone jobs only if its adapter says it is confined to its project.
  - Why: From the spec.
  - If wrong: Claude Code needs one line when it arrives.
- **P5** At most 20 phone jobs may be queued or running; further files stay in the inbox and `retep inbox` says so.
  - Why: A looping Shortcut would otherwise fill the disk with worktrees and use up the agent allowance.
  - If wrong: change MOST_WAITING in inbox.py. A waiting file has no receipt in results until there is room.
- **P6** A phone job may not start from Retep work the person has not merged, if the project has a setup command (critical finding of the overall review, reproduced and fixed in 7e46f36).
  - Why: Setup runs outside the sandbox.
  - If wrong: such follow-up jobs must be started on the Mac or over SSH.

## Interface

- **I1** A command that needs the daemon starts it, as an ordinary background process and not as a login service.
  - Why: Sanjay asked not to set it up every time. A login service changes the Mac, and still needs their yes.
  - If wrong: after a restart of the Mac nothing runs, and no phone job is taken, until the first command or `retep daemon install`.
- **I2** The interface prints line by line in the normal screen, instead of taking over the whole window.
  - Why: Output can be scrolled, copied and read on a phone, and every command works in it unchanged.
  - If wrong: a full-screen view would be a second front end on the same daemon.
- **I3** A daemon with older code is pointed out, not restarted.
  - Why: Two copies of Retep on one Mac would otherwise keep restarting each other's.
  - If wrong: one line to change in launcher.py.
- **I4** Typed lines are kept in `~/.retep/history`, readable only by the user.
  - Why: To bring back earlier tasks. Tasks are stored with their jobs anyway.
  - If wrong: delete the file, and use a history in memory.
- **I5** Plain words that are no command are refused, with a hint.
  - Why: Guessing a project and starting an agent there could cost allowance by accident.
  - If wrong: `/ask` is the place for this later.
- **I6** `folders add` refuses the home folder, anything above it, `~/Library` and Retep's own folder.
  - Why: Retep must not look through the whole device. Folders inside the home folder are fine.
  - If wrong: they can still be written into `config.toml` by hand.
- **I7** The mascot is a turtle with its mirror image, and not a character from a show.
  - Why: Those characters are not ours to copy. A narrow window or one without color shows none.
  - If wrong: replace the pixels in `portrait.py`.
- **I8** The Canvas token is kept in the login Keychain, and Retep sends Canvas only GET requests.
  - Why: A Canvas token cannot be limited to reading, so Retep has to limit itself. Codex's sandbox could not read a test item. A project's setup command has no sandbox and could.
  - If wrong: `retep connect canvas off`, and delete the token in Canvas.
- **I9** Assignments are not part of what `status --explain` sends to Codex.
  - Why: Coursework is personal, and nobody has asked for it to leave the Mac.
  - If wrong: add the facts in `explain.py`.
- **I10** Each person makes their own Google client, in Google's Personal mode, and Retep asks for `gmail.readonly` and two read-only calendar scopes.
  - Why: Personal mode needs no review by Google, and its sign-in does not end after 7 days. `gmail.readonly` is the narrowest scope that can open a message. It cannot send, change or delete.
  - Google lets only the account that made a Personal client sign in with it, so each account needs its own.
  - If wrong: `gmail.metadata`, used at first, only lists messages. Such sign-ins still work for that.
- **I11** Gradescope and Pensieve are not connected. Retep only shows what they mail.
  - Why: Neither has an official way in for students. Pensieve's terms forbid bots, and Gradescope's forbid scraping and any access it has not authorized. Unofficial clients need the person's password or session.
  - If wrong: with written permission, or once there is an API, add a collector.
- **I12** A Gradescope confirmation is a hint beside an assignment, and never takes it off the list.
  - Why: Two courses can both have a "Homework 5", and the mail's wording is not documented.
  - If wrong: match the course as well, once real subjects are known.
- **I13** What a message or an event says is fetched when the person opens it. It is not stored or logged, and goes to no agent.
  - Why: It is private, and written by others, so an agent could take it as instructions.
  - If wrong: summaries of mail would need a separate, explicit choice to send it to a model.
- **I14** Instinct is not connected.
  - Why: It documents no API, and its terms bar automated access. Mail and events it makes in Google are seen there.
  - If wrong: once it has an API, add a collector.
- **I15** The person can put their own picture at the top. Retep comes only with the turtle.
  - Why: The picture is theirs to choose. macOS's `sips` shrinks it, so no image library is needed. The copy is up to 192 pixels, and is drawn in quarter cells at the size that fits the window.
  - If wrong: remove `banner.py`.
- **I16** `mail` shows only Primary, without newsletters, and says how many messages it left out. No model reads it.
  - Why: Gmail has already sorted the mail. School accounts often have no tabs, so bulk mail that Gmail does not call important is left out too.
  - If wrong: something that matters can be in Updates. `mail --all` shows it.
- **I17** `usage` asks Codex's app server and Claude Code's `/usage`. Retep reads no credentials, and only suggests a plan.
  - Why: Both are the vendors' own programs, and neither runs a model. The suggestion prefers what would be lost soonest at a reset.
  - If wrong: Codex calls its app server experimental, and Claude's answer is text. If either changes, `usage` says it cannot read it.
- **I18** `github` asks GitHub through `gh` when the person asks. Nothing is stored, and no model sees it.
  - Why: `gh` already has the sign-in. Titles are written by others, so an agent could take them as instructions.
  - If wrong: showing it in `status` would need a collector.
- **I19** `skydive` only opens Skydive and copies the task. It is no agent that `run` can use.
  - Why: OpenAI documents no way to give Skydive a task or read its result. Its private connections are left alone.
  - If wrong: the app may move from `~/.codex/skydive`, and is then opened by its identifier. With an official way in, add an agent.
- **I20** `status project <name> on` or `off` is stored by project, apart from what Retep finds.
  - Why: Activity still decides for every other project, so there is nothing to keep up to date.
  - If wrong: `auto` removes the mark.
- **I21** `agents stop` ends only a session that `agents` lists, after asking. Retep never does it by itself.
  - Why: A background Claude session is stopped by Claude Code, which keeps its conversation. Others are asked to end, and killed only with `--force`.
  - If wrong: what a session started may go on without it.
- **I22** Commands about accounts ask them each time. `status` looks again when its facts are over a minute old, and Canvas after two.
  - Why: Something added a moment ago must show. Canvas takes about 15 seconds.
  - If wrong: these commands take a few seconds. If a source does not answer, what is known shows with its age.
- **I23** `today` chooses what to do first by fixed rules: what starts within the hour, is due within a day, waits for the person, then what is due later.
  - Why: It is quick, costs nothing and can be checked, and mail and calendar go to no model.
  - If wrong: change `first_things` in `today.py`.
- **I24** `ask` sends the reasoner facts about projects and jobs. What comes from accounts and courses goes along only with `--personal`, for one question.
  - Why: The person was told such data goes to no model, so it is their choice each time. No message text, event description or file content is ever sent.
  - If wrong: `PERSONAL` in `explain.py` lists what may go.
- **I25** `school` looks only in folders named after a term, and reads names and dates.
  - Why: A school folder also holds applications, records and health forms.
  - If wrong: a course kept elsewhere in it does not show.
- **I26** Granola is read through its official API, with a personal key, and without transcripts.
  - Why: It needs no sign-in of Retep's own, and the summary is what a person looks for.
  - If wrong: a key needs a Business plan. Its MCP server also works on others, but needs a browser sign-in.

## Claude Code (plan 4)

C1 to C6 are in the [plan](superpowers/plans/2026-12-22-retep-4-claude.md#decisions).
