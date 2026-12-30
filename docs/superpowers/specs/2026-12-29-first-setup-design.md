# A first setup for anybody

Date: 2026-12-29. Status: approved on 2026-12-29. Items marked **(call)** were decided by Claude and are open to correction.

## Intent

A person who has never seen Retep clones it on their Mac. After ten minutes, **their agents and their projects are registered**, and they can hand over a first task. Nobody helps them, and nothing in it is the owner's.

Today `retep init` only offers `~/projects` and `~/Claude/Projects`. Nothing says whether Codex or Claude is there and signed in, so the first job is where that shows. Teams fail for every user name longer than 8 letters.

## Goals

1. `retep init` leads from nothing to "Ready: 2 agents, 17 projects".
2. Each problem on the way is named where it appears, with the one command that solves it.
3. The person knows what agents and setup commands may touch before they allow any.
4. Jobs and teams work with only Codex, only Claude, or both. What needs Codex today (`ask`, `status --explain`, `work`, `harvest`) still does, and setup and `doctor` say so to a person who only has Claude.
5. Whoever uses Retep today notices no change in their lists, connections or jobs.

## Non-goals

- Linux and Windows. What keeps agents contained is built on macOS.
- A fence around setup commands. That is a project of its own. Here they are explained plainly.
- Claude for `ask` and the to-do features. **(call)** It would send other data to another company, so it deserves its own design.
- PyPI, Homebrew, an updater, easier Google sign-in, Grok, phones.

## Failure even if it works

- It looks into folders, or lets an agent work somewhere, before the person agreed.
- It says "ready" and the first job then fails for a reason that setup could have seen.
- It asks so much that people stop. A person with both agents signed in and one project folder answers three questions.

## Approaches

1. **A guided `retep init` (chosen).** Built from checks that Retep mostly has, can be run again, and repairs a setup. The person needs `uv` first.
2. A script that installs everything. Fewer steps, but it runs other companies' installers, and people rightly distrust it.
3. The person's own agent follows written steps. Least work, less predictable, and no help without a working agent.

## The setup

```
$ uv tool install --editable .
$ retep init

Retep keeps track of your projects and lets coding agents work on copies of them.
Its data is in ~/.retep. What an agent reads goes to OpenAI or Anthropic.
All it reads, sends and starts: https://github.com/smukhyala/Retep/blob/main/docs/what-retep-touches.md

AGENTS
  ✓ Codex    signed in
  ! Claude   installed, not signed in
    Sign in now? This runs: claude auth login  [Y/n]

PROJECTS
  These usual folders are on this Mac:  ~/code  ~/Developer
  May Retep look for projects in them? It reads names, git history and dates. [Y/n, or type other folders]
  Looking through them...
  Retep now runs in the background. To end it: retep daemon stop
  Found 17 projects.

WHERE AGENTS MAY WORK
  An agent works on a copy and cannot push or merge. First, a project's setup command
  runs as you, with the network and outside that protection. Choose only projects
  whose code you trust. Setup also runs for jobs that only read, and in a team once
  in each copy.
   1  website   ~/code/website    changed today        setup: npm ci
   2  api       ~/code/api        changed 3 days ago   setup: uv sync
   3  notes     ~/Developer/notes changed last week    no setup
  Which ones? Numbers, or Enter for none: 1 2

Ready: 2 agents, 17 projects, agents may work in 2.
Try it:  retep run website "Fix a typo in the README" --solo --limit 300k
Setup:   retep projects check website  (tries its setup command, without an agent)
Later:   retep connect (calendar, mail, Canvas) · retep guide
```

- **Agents.** For each of Codex and Claude: not installed, too old, not signed in, or ready. `codex login status` (exit code) and `claude auth status` (its `loggedIn`) say whether somebody is signed in. No account name is shown or kept. An answer that cannot be read counts as "could not check", never as ready. For a missing one it shows the vendor's install page and goes on. After "Sign in now?", the vendor's own program runs in this terminal, and Retep checks again.
- **Could not check** is not "not signed in". Such an agent is shown with `?`, keeps or gets its roles, and the end says "if Codex is signed in". `doctor` names it and does not fail for it.
- **Which agent does what.** In a new home, setup writes `default_agent` and `team` so that only usable agents have a role: today's division with both, every role with one. In a home that has settings it changes roles only after a question: when a role belongs to an agent that is not ready ("Claude is not ready. Let Codex do all the work?"), or when one agent has every role and the other is ready now ("Share the work between both?"). So nobody has to know who wrote the settings. **(call)**
- **What the background process finds.** It starts the jobs, with the PATH it began with. Setup compares, as `doctor` does. If it does not find a usable agent, setup starts it again; a login service it leaves alone and names what helps. An agent that is still not found is not ready and gets no role.
- **A repository without a commit** is shown with "no commit yet" and cannot be chosen, because an agent starts from the last commit.
- **Neither agent is ready.** Projects are still registered. It ends with "No agent is ready yet" and what to do, not with "Ready".
- **Folders.** It offers those that exist of: `projects`, `Projects`, `code`, `Code`, `dev`, `Developer`, `src`, `repos`, `git`, `workspace`, `GitHub`, and `Claude/Projects`, all in the home folder. Only their existence is looked at before the yes. `Documents` and `Desktop` are not offered, because macOS then asks for permission, but can be typed. **(call)** The rules of `folders add` apply to what is typed. On a disk that ignores case, one folder is offered once.
- **The count** comes from the first look, which starts after the yes. If that takes long, it says that Retep goes on looking, and leaves out the next question.
- **Where agents may work.** At most 10 projects with a repository, the last changed first; others by `retep projects allow <name>`. Enter allows none. The screen shows for each project what `projects allow` shows: its folder, its exact command, and the warning about the network and the missing protection. Then the numbers are the yes for all of them, without a question for each, and what is stored is the same. A command too long for its line is shown whole below. **(call)**
- **Again.** `retep init` may be run at any time. It shows what is there, asks only about what is missing, and never removes anything.
- **Without a terminal, or with `--json`,** `init` behaves as today and gains an `agents` list in its JSON.
- **`retep` without a setup** offers to begin it, instead of naming the command.
- **`doctor`** uses the same agent checks, and fails if no agent is ready.

## What else changes

- **Long user names.** Claude Code needs a temporary folder with a path of at most 33 characters. Where `~/.retep/tmp/<id>` is longer, Claude's jobs get a folder at a short path that belongs to the person alone: made with mode 0700, never through a link, refused if somebody else owns it or anything on the way to it is not as expected. It is removed when the attempt ends. Short names keep today's place. What the sandbox opens stays that one folder. The builder chooses the path.
- **To-do lists.** Four are built in, because rules depend on them: School (no agent does coursework), Personal (where the rest goes), Waiting on, and For Skydive. `lists` in `config.toml` names the others, and cannot take a built-in one away. New homes get Work and Projects. A home from before gets, once, Research, Projects and every other list that any of its to-dos has, finished and deleted ones too. So the owner's lists stay, and no company is named in the code. The model is told the names only. **(call)**
- **Canvas.** `connect canvas` without an address asks for it. A connection that is there stays. The guide no longer names one university.
- **The login service** is called `io.github.smukhyala.retep`, after the repository and not a person's first name. One with the old name goes on working: starting, stopping and looking accept both names, and never are two running. Only `daemon install`, which shows its definition and asks, replaces it, and `uninstall` removes either. **(call)**
- **Programs at login.** The service has a short PATH, so an agent or `npm` from nvm would be ready in setup and missing after a restart. `daemon install` adds the folders where it finds `codex`, `claude`, `node`, `npm` and `uv` at that moment, and shows them with the definition. `doctor` says if the running service cannot find an agent that the shell finds.
- **`docs/what-retep-touches.md`:** one page: what Retep reads; what agents can and cannot do; what runs as you (setup, and the tests in `review`); what leaves the Mac and to whom; where everything is, and how to remove it all.
- **README:** begins with what it is, what you need (a Mac, `uv`, Codex or Claude with a plan), and the commands above from `git clone` on. The rest moves below.

## Proof

- **A stranger's Mac, in a test:** a fresh clone, installed with `uv tool install` into an empty home with a 20-letter user name, with pretend Codex and Claude programs. A terminal session goes through setup to a finished first job. Also with one agent, with none, and with one that is not signed in.
- **On GitHub:** that test runs on GitHub's clean macOS machines for each change. **(call)**
- **An existing home** with to-dos, a Canvas connection and an old login service is opened: nothing is lost or renamed.
- **For real, once:** a small Claude job with a long temporary path, since only the real program shows whether that works.

## Left to the builder

The modules, the exact words, the short path, how the first look reports progress, and how tests stand in for the vendors' programs.
