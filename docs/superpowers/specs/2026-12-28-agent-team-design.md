# Agent team: design

Date: 2026-12-28. Status: waiting for Sanjay's approval.

Items marked **(call)** were decided by Claude, not by Sanjay, and are open to correction.

## Intent

Sanjay's main use of Retep is handing a coding task to agents and getting finished, checked work back. Today that mostly fails, shows little while it happens, and uses one agent per task.

After this change, Sanjay types `/run <project> <task>` and leaves. A team does the work: an orchestrator splits it, workers build, a tester tests, a reviewer reviews. At any moment, one view in the terminal shows a plain recap, who is doing what, what each agent did, and what each one used.

### Goals

1. A job on an allowed project starts, or says at once, in plain words, what is in the way and offers the way around it.
2. `/watch` shows the recap, the diagram, each agent's work and its tokens, live and afterwards.
3. Every job's result and coding decisions are explained like the reader is five.
4. An editing `/run` uses a team by default, sized to the task.
5. Problems the tester or reviewer finds are sent back for fixing at most two times. Then the job stops and explains what is stuck.

### Non-goals

- A browser page. Sanjay wants this in the terminal.
- Running agents on a virtual machine or in the cloud, a Grok adapter, and sharing Retep with other people. They get their own design after the feature evaluation.
- Choosing models automatically.
- Showing what share of a plan one agent used. Vendors report that only per account.

### Anti-goals

The change has failed, even if everything runs, if:

- A job says it is tested or approved when it was not.
- A small task costs as much as a large one.
- One stubborn bug uses up a plan.
- Anything is merged or pushed without Sanjay, or one agent run is started twice.
- The ELI5 text hides something Sanjay needed to know.

## What was found

Observed on 2026-12-28:

- `/run` often did not reach an agent. A folder without a repository allows only `read`, and a setup command that failed ended the job.
- One cause of failed setups: `uv` as an Intel program on an Apple Silicon Mac chooses an Intel Python, and builds packages that exist only for Apple Silicon. With `UV_PYTHON=cpython-macos-aarch64`, the same `uv` chooses the right one.
- The error shown was the last line of the output, which explained nothing.
- Usage events hold input and output tokens, but arrive only when a run ends. Codex's session file (`~/.codex/sessions/.../rollout-*.jsonl`, `token_count` entries) has them after every step. Claude's `assistant` lines carry `message.usage`, repeated for each line of one message ID.
- For a resumed Codex session the reported count is a running total: a job's two attempts reported 99,070 and 199,438 input tokens, and the second includes the first.
- Most input tokens are re-read from cache: 75,877 of the first 99,070.
- All 2,115 tests pass. The suite takes 18 minutes.

## Constraints

- Python, SQLite, FastAPI on the Unix socket, Rich and prompt_toolkit, as now. No network port and no new service.
- Code style as in the first design: explicit loops, no `isinstance()`, abstract base classes with a registry for what can be swapped.
- Everything that protects the person today stays: sandboxes, separate copies, no push or merge, Retep deletes no copy, no attempt starts twice.
- Tests are written with each part and use the fake agent, so they cost nothing.

## Approaches considered

1. **Retep runs the team (chosen by Sanjay).** Each agent is its own run, linked to one job, and Retep passes the work along. Claude and Codex can share a job, tokens are exact per agent, and the limits are enforced in code. It is the most to build, needs a setup per copy, and has to combine work.
2. **One agent runs its own team.** Retep starts one Claude or Codex and tells it to use its built-in helpers. Far less to build, but one vendor per job, a view limited to what that vendor reports, and limits that are only requests.

For the view, Sanjay liked the mockup of a browser page but chose the terminal. For failures, Sanjay chose "send it back up to two times, then stop and explain" over stopping at once and over going on until it passes.

## Part 1: runs that start

**Ask instead of refusing. (call)** In a terminal, `/run` settles what is in the way and then goes on with the same task:

- Project not allowed yet: show the folder and the setup command, as `projects allow` does, and ask.
- Folder without a repository: list the projects with a repository inside it, and offer to run there or read-only here. For Backyard that includes gardens.

Without a terminal, or with `--json`, it refuses as now, naming the command that helps.

**The right Python.** On an Apple Silicon Mac, when the `uv` that would run is an Intel program, Retep sets `UV_PYTHON` to an Apple Silicon Python for the setup command, the agent, and the tests in `review`. A version pinned in `.python-version` is kept, and only the processor type is added. If the person set `UV_PYTHON` themselves, it stays. `doctor` reports the Intel `uv` and how to replace it.

**Setup that fails.**

- The error names the real cause: the last line that states an error, not simply the last line. The full log stays one command away.
- The job goes on without setup. **(call)** Its agents are told that setup failed and why, and the recap opens with it. The first design ended the job here. That spends no tokens, but means coming back to nothing.
- `projects check <name>` tries the setup command in a fresh copy without starting an agent. `projects allow` suggests it. **(call)**

## Part 2: `/watch` and ELI5

### Reports

Every agent's report gains:

- `did`: at most five words for the diagram, such as "Fixed the export".
- `eli5`: what was done and why it matters, in one to four short sentences.
- `decisions`: at most five choices, each with `what` and `why`, in the same plain language.

The technical `summary` stays, so nothing is lost. Reports from before the change lack these fields and show their summary.

**The ELI5 rules** are one text that every agent gets: everyday words, short sentences, an everyday comparison where it helps, no file or function names unless the person needs them. Say what is broken, risky or untested as plainly as what works. Never leave out a problem to keep it simple.

ELI5 is on by default. `/eli5 off` shows the technical summary first instead, and `/eli5 on` returns. **(call)** Both texts are always stored, so switching also changes how old jobs read. It covers `/watch`, `/jobs <id>`, `/review` and the line shown when a job ends. `ask` and `status --explain` stay as they are. **(call)**

### The view

```
gardens · running for 12 minutes

One worker is still fixing the export. The other has finished your notes.
Next, the tester checks both.

                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
 ● Orchestrator ───┤                 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    │                 │      codex        claude
                   ╰──▶ ● Worker 2 ──╯
                          codex · 27k

Worker 1 is fixing the export
  The export button forgets to save the last picture, like leaving before
  the printer finishes. It's teaching the button to wait.

Used so far: 113k tokens    Claude 22k    Codex 91k
```

- `/watch <id>` opens it, and `/watch` alone the newest running job, or else the newest job. It works for old and single-agent jobs too, with one agent in the diagram.
- It redraws in place about once a second. Arrow keys move between agents, Enter shows the chosen agent's decisions and technical summary, and `q` or Ctrl-C leaves. Leaving never stops the job. The last view stays in the terminal's history. **(call)**
- When the job has ended, the same view is the recap, and names the next command, usually `/review <id>`.
- Under 80 columns, or with more than four workers, the diagram becomes a tree with one agent per line.
- States are told apart by shape as well as color: `○` waiting, `◐` working, `●` done, `✕` failed, `!` needs you. Fix rounds show on the agent, as "fix 1 of 2".
- `--json` prints one snapshot. All agent text passes through `render.clean`.
- While the job runs, no model writes the recap. Retep builds it from the states and from what the orchestrator wrote about each piece. This costs nothing and cannot be wrong about who is working.
- The bar at the bottom of the interface adds the tokens of running jobs.

### Tokens

- The number shown is new tokens: input that was not read from cache, plus output. Tokens re-read from cache count far less towards a plan and would hide the difference between agents. Enter shows both. **(call)**
- A resumed Codex session counts only what it added. Claude's repeated lines count once per message ID.
- Live numbers come from the sources named above. Codex's file format is not documented, so if it cannot be read, the number appears when the agent ends and shows "counting" until then.
- Under the total, `/watch` shows what is left of each plan, labelled as covering the whole account.

## Part 3: the team

### How a job runs

```
/run ─▶ orchestrator ─▶ workers, each in its own copy ─▶ Retep combines their work
                          ▲                                    │
                          ╰──── fixes, up to 2 rounds ◀─ tester ─▶ reviewer ─▶ you
```

The job the person started is the parent. Each agent is a child job with a role and a piece, so copies, attempts, stopping and recovery work as they do now. Children do not appear in `/jobs`; their IDs work in `logs`. The parent has its own branch, `retep/<id>`, which holds the combined work, and `review` works on it unchanged.

Retep's code, not a model, decides what comes next, from what is stored. Each child has a fixed submission ID made of the parent, the plan, the role and the piece, and each of its attempts records its round, once. So a restart can never start one twice.

A fix round goes on with the same children: the same session and the same copy, with another attempt. Before that, Retep saves what is in the copy and brings it to the combined state. Setup does not run again.

| Role | Default agent | May | Returns |
|---|---|---|---|
| Orchestrator | Claude | read | the plan |
| Worker | Codex | the job's profile | changes and a report |
| Tester | Codex | edit in its own copy, whose changes are dropped | pass, fail or could not test, with each problem and its piece |
| Reviewer | Claude | read | approve, fix or only you can decide, with each problem and its piece, and the final recap |

The agents per role are a setting, `[team]` in `config.toml`. **(call)** Claude reviews Codex's work, so that no vendor checks only itself. If an agent is not installed, or its plan is nearly used up when a role starts, the other takes that role, and the recap says so. `--agent` puts one agent in every role, and then Retep never switches.

Roles are classes in a registry, each with its instructions, profile and result format, so a later role is an addition.

### The plan

The orchestrator returns `size` ("small" or "team"), one to four pieces, and what must be true for the job to be done. Each piece has a title, the task, what is being done in a few words, an ELI5 text, the files it expects to touch, and which pieces must come first.

- **Small:** one worker, then one checker, which tests and reviews in a single run. The instructions say to prefer this unless pieces are truly independent.
- Pieces that name the same files run one after another, whatever the plan says.
- An unusable plan is asked for once more. After that, the whole task goes to one worker and one checker.

These jobs use a single agent, as today **(call)**: `--profile read`, jobs from the phone, jobs that the to-do list starts by itself, and any with `--solo`. An editing job that the person starts from a to-do is a team like any other.

### Combining

When a worker is done, Retep commits its work on its own branch, then merges it into the parent's branch with hooks and filters off. If two pieces clash, the later worker is run again from the combined state, with both changes explained. That is no fix round, because nothing was tested yet, but it happens once per piece each time work is combined. A second clash ends the job as stuck. **(call)**

### Setup stays safe

A setup command runs outside the sandbox. In a copy that starts from an agent's work, it would run code that nobody has reviewed. So in every child's copy, setup runs on the commit the person started from, and only then is the team's work put on top. A dependency that a worker adds is therefore not installed for the tester, who has to report that as "could not test". The recap says so.

### What counts as tested

The tester names the commands it ran. Retep accepts "pass" only if it saw one of those commands end without an error in the agent's own output. Otherwise the result becomes "could not test", and the recap says that the tester claims a pass that Retep could not confirm. A project without tests that cover the change gives "could not test" too, with that reason.

Codex reports exit codes. Claude's output links each command to its result, which says whether it failed, but Retep does not read that yet, so its adapter has to learn it.

### When an agent does not finish

Agents that are already running always finish, and their work is combined, so nothing good is lost. Pieces that do not depend on the trouble still start, except where the job is bound to fail. **(call)**

| What happened | What Retep does |
|---|---|
| Crashed, or gave no valid report | One more attempt, which is no fix round. Then as below |
| A worker is blocked, or failed twice | No new piece starts. The job ends as stuck |
| The tester failed twice | "Could not test", and the reviewer goes on |
| The reviewer failed twice | The job fails, saying that nobody reviewed the work |
| It needs approval or an answer | Independent pieces go on. Then the job waits for the person |
| Its plan is used up | The other agent goes on in the same copy, from the task and the changes so far. No fix round is used |
| Both plans are used up, or `--agent` was given | The job fails and names the reset. `resume --after-reset` goes on with the unfinished agents |
| The Mac or the daemon stopped it | The job is interrupted once the other agents have ended |

### Fixes and endings

One round is: the workers whose pieces have problems fix them, the work is combined, and the tester and reviewer look again. Tester and reviewer share the limit of two rounds per job.

| How it ends | State | What the recap opens with |
|---|---|---|
| Tests pass, reviewer approves | succeeded | what changed |
| Could not test, reviewer approves | succeeded | that it is not tested, and why |
| Still failing after two rounds | failed, shown as "stuck" | what is stuck, what was tried, what to do |
| Token limit reached | failed, shown as "stopped at your limit" | what is finished and what is not |
| Something only the person can do | needs approval | what is asked for |

In every case the work so far is on the parent's branch. The recap names the test commands that ran and how each ended. When the reviewer did not get to write a recap, Retep builds it from the last reports.

### Limits

- **Tokens:** at most 1,000,000 new tokens per job, over all its agents. It holds for every job, also those with a single agent. **(call)** This number is a guess: the only finished job here used about 24,000 for its first, read-only run. `--limit 300k` changes it for one job, and `job_tokens` in `config.toml` for all. At the limit, running agents are stopped and no new one starts. Where live numbers are missing, the check happens when an agent ends, so a job can go over.
- **Agents at once:** `max_jobs`, now 2, counts agents, not teams.
- **Pieces:** four.

### Stop, resume, approve

- `stop` on the parent ends every agent of the job. On a child it is refused, naming the parent.
- `approve` grants a permission to the child that asked, for one attempt.
- When the job waits for an answer or for something only the person can do, `resume <id> "<answer>"` gives the answer to the child that asked, and the team goes on. Rounds and tokens keep counting.
- In any other ended job, `resume <id> "<message>"` starts a new plan from the combined work, with two fresh rounds and a fresh token limit.
- If the Mac or the daemon stopped an agent, the job is interrupted as now. `resume` without a message goes on with the unfinished agents.

### Known cost

A team of two workers makes five extra copies of the project: one per agent. The workers and the tester each need setup; the orchestrator and reviewer only read. Retep deletes no copy, so they add up. When a job ends, its children's copies are moved to the set-aside folder, and `jobs copies` shows them grouped by job with their size.

## The feature evaluation

Subagents examine every existing feature while the parts above are built, and change no code. The result is `docs/evaluation/2026-12-feature-evaluation.md`, with for each feature:

- what it does, and whether it works, with the evidence: a command that was run, a test, or the code
- what it needs for reliable daily use
- what it needs before somebody else could use it

It ends with a ranked list, and says what a virtual machine, a cloud machine and Grok would each add. Only reading commands are run on real accounts, and no private content goes into the document.

## Order and checks

1. **Part 1.** Done when gardens's setup succeeds in a job, and `/run Backyard` leads to a job.
2. **Part 2**, on single-agent jobs.
3. **Part 3.**
4. The evaluation runs alongside, and is finished last.

Each part is built by subagents in their own worktrees and reviewed before it is merged into the feature branch. Nothing goes to `main` without Sanjay.

Automated tests cover at least: each row of the two tables above, a "pass" without proof, a clash between two workers, an unusable plan, a restart at every step without a second start, stopping a team, a used-up plan in the middle, a resumed Codex session's tokens, setup never running on an agent's code, and the view at 60, 80 and 120 columns.

**Acceptance, with real agents:**

- Sanjay's gardens task runs from `/run` to a finished recap without help.
- A typo fix uses one worker and one checker.
- A task with a planted bug that cannot be fixed stops after two rounds and says what is stuck.
- The tokens in `/watch` match the vendors' own session files.
- Sanjay reads a recap and can say what was done without opening the diff.

## Left to the builder

Module layout, table and column names, the exact wording of role instructions, refresh timing, colors, and how the merge is done with git.
