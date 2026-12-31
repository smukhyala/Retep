# Agent jobs, in detail

What happens when you give agents a task, and what they may do.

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
