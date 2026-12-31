# Every command

How the interface works, and each command. `retep guide` explains the same with examples.

## The interface

`retep` alone opens the interface: up to three things to do first and the rest of your to-do list, then a prompt that stays open. It shows what Retep has stored, so it opens at once, also when the background service is busy or not running. The top line says how old that is.

- Say what you want in your own words, as in `what should I do first?` or `I went to the gym yesterday`. What only shows something opens at once. What changes something is shown first, and Enter does it.
- Text in quotation marks after a command that shows something is a request about that: `/goals "what day of the week am I least consistent?"`. If it names one of your goals or projects, that is opened instead. A question of three words or more needs no quotation marks.
- Such requests go to Codex, with facts from your dashboard: [what is sent](what-retep-touches.md#what-leaves-this-mac-and-to-whom). Ordinary commands do not.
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
| `morning` | What agents did overnight, what to start with, today by the clock, what agents could do and one question about a quiet project. The interface opens with it the first time between 04:00 and 12:00 each day, from what is stored |
| `plan` | Split today: your own work goes into the free hours of your calendar, and what agents could do is listed beside it. Enter starts a team for each of those, or type numbers for some. A to-do takes an hour unless it says otherwise, as in `Read chapter 4 (30m)`. Chosen by rules, without a model |
| `week` | The next seven days, day by day: events, what is due, and free time between 09:00 and 21:00. It says so when a calendar is missing or was not read lately |
| `ask <question>` | Codex answers from facts about projects and jobs, and says which. Only with `--personal` do to-dos, goals, calendar, assignments, mail subjects, course file names and note titles go along, for that one question. A question typed without `ask` has them all |
| `connect school <folder>`, `connect school off` | Choose a folder with a folder per term in it, such as `Fall2026`. Nothing else in it is looked at |
| `work <what you need to do>` | Sort what you say into your to-do list, with dates and categories |
| `todo`, `todo all` | What is due and new, or everything by category. `todo <number>` shows one, and `todo week` looks back on the week, with projects and jobs. Also `add`, `complete`, `assign date`, `move`, `delete`, `run` and `auto` |
| `later <what> [<when>]`, `later`, `later done <number>` | Write something down for yourself. With a time at the start or end, such as `tomorrow 9am`, `friday`, `at 5` or `in 20 minutes`, it is a reminder, and a notification tells you then, also with `notify off`. Without one it is a note. `remind me to call Ann at noon` does the same. A day without a time means 09:00, and `later note <text>` keeps a time as plain words. Uses no model |
| `triage` | Go through to-dos that are late, that Retep found and you have not decided about, or that were forgotten, and Canvas work without a due date, one by one: done, a new day, keep, drop or skip. Uses no model. `--json` only lists |
| `goals`, `goals all`, `goals <goal>` | How your habits, yearly goals and resolutions stand, also finished and dropped ones, or one of them with its history. A goal is named by its number or by words of its title. A question about them goes to Codex: `goals "which habit is slipping?"` |
| `goals add <words>` | Add a goal in your own words, such as `Swim 3x a week`, `Read 20 books by end of year`, `Get to 70 kg by March 1` or `Learn piano (scales, one sonata)`. It shows how it was understood before it saves. Several lines are several goals, and without words it asks for them |
| `goals done <goal> [day]`, `goals log <goal> <number> [day]` | Log a day of a habit, or a number, for today or one of the last 31 days, such as `yesterday`, `mon`, `4 Jan`, `1/4` (month first) or `2 days ago`. A habit takes several days, as in `goals done gym tue and thu`, and `goals gym yesterday` is enough. What is not understood is refused and logs nothing. A run, in a distance or as a habit, also counts as a day of a habit with "cardio" in its name, and `undo` takes back both. `goals done <goal> <step>` finishes a step, and `goals done <goal> all` the goal itself |
| `goals step <goal> <words>`, `edit <goal> <words>`, `drop <goal>`, `open <goal>`, `undo` | Add a step, say a goal anew, take one off the list, take up a finished or dropped one again, or take back what was logged, finished, dropped or opened last. If the last change was a new goal, a new step or an edit, `undo` changes nothing and says how to change that. What was logged stays |
| `harvest`, `harvest mail <id>` | Find to-dos in notes you copied, or in one mail |
| `do <number>` | Act on one of the things that `today` or the opening screen put first, whichever you saw last. It opens it, or suggests a job and asks before starting it |
| `school` | List courses by term, and the documents changed last. Only names and dates are read |
| `connect granola`, `connect granola off` | Connect Granola for reading, with a personal API key, which needs its Business plan |
| `notes`, `notes <id>` | List the meeting notes of the last 30 days, or open one. Its text is not stored |
| `github`, `github <project>` | Pull requests that wait for your review and issues assigned to you, in any repository. Then each project's open pull requests, checks and what was last worked on. Read through `gh` |
| `usage` | What is left of the Codex and Claude plans, on which accounts, when each resets, and which to use first |
| `scoreboard`, `scoreboard <project>` | Whose work you kept in each project, Codex's or Claude's: merged against discarded or failed, the range that the true share likely lies in, and which agent to try next. It names a better one only once the ranges no longer meet, which takes about nine decisions for each at best |
| `learn` | Find what you keep telling Claude and Codex, from your own messages of the last 30 days. Each rule shows how often you said it. Yes makes it a note for every agent, as with `remember`. No is remembered |
| `skydive`, `skydive <task>` | Open the Skydive app, with the task on the clipboard to paste |
| `agents` | Every agent at work on this Mac: Retep's jobs, and Claude and Codex sessions |
| `agents stop <id>` | End a Claude or Codex session, after asking. A background Claude session keeps its conversation. `--force` ends one that does not react |
| `calendar`, `calendar <id>` | Recap the next day and week, or show one event with its description and guests. Google is asked each time |
| `prepare`, `prepare <words>` | Get ready for the next meeting with other people, or the next event with those words in its title: what was last discussed, what you said you would do, and what to raise, from your mail with the guests, meeting notes and to-dos. Codex writes it |
| `mail`, `mail <id>` | Sum up unread mail in Primary across all inboxes, and what Gradescope and Pensieve mailed, or open one message. It stays unread, and its text is not stored |
| `banner <picture>`, `banner off` | Show your own picture and its reflection at the top of the interface, or the turtle again |
| `folders` | Show the folders Retep looks in for projects, those it skips, and those added by themselves |
| `folders add <path>`, `skip <path>`, `remove <path>` | Look in another folder, leave out part of one, or take a folder off the lists, also one from `projects add`. Files stay as they are |
| `status` | Show jobs that need you or wait for a review, running jobs and agents, what is due, active projects, quiet projects and problems |
| `status --refresh` | Look again now. Without it, that happens when the facts are over a minute old |
| `status --explain` | Add a summary written by Codex, with the facts it rests on |
| `status yesterday` | What happened since the start of yesterday, by project: commits, merged work, jobs that ended and to-dos you finished |
| `quiet`, `quiet park <project> [note]` | Go through projects you left without a word: go on, park or drop. Parking keeps where you were, and `back` shows it until you work there again. Dropping only hides a project, and `status project <name> auto` takes it back |
| `status projects` | List which projects are active and which are not |
| `status project <name> on`, `off`, `auto` | Keep a project active, keep it off the active list, or let its activity decide |
| `projects`, `projects <name>` | List projects, or show one on a page: unfinished work, last commits, pull requests made of its jobs, to-dos, notes, jobs, your last agent session and what to type next |
| `back`, `back <project>` | What you left uncommitted or unpushed in each project, or where you were in one: what you were doing, where you stopped, what is next, and the command that reopens your last session. Codex writes it from your commits, notes, to-dos and last conversations there |
| `projects add <path>` | Add a folder as a project |
| `projects relink <name> <path>` | Reconnect a project that moved |
| `projects allow <name>` | Let agents run in a project, after showing its folder and setup command. `--setup CMD` or `--no-setup` replaces the proposed command |
| `projects disallow <name>` | Refuse new jobs there |
| `projects check <name>` | Try the setup command in a fresh copy, without an agent, for at most 15 minutes. The copy is deleted, unless a volume is mounted in it or something else is in the way, which it then says, and the output of the newest check is kept. On a commit that is not on a branch of your own, it asks first |
| `run <project> <task>` | Start a job, which a team of agents does. In a terminal, it first asks what it needs to, such as whether agents may run there. Options: `--profile read`, `edit` (the default) or `edit+network`, `--from REF`, `--solo` for a single agent, as with `--profile read`, `--limit 300k` for the most new tokens it may use (1M without it), and `--agent codex` or `claude` for one of them in every role, `--model NAME` in that agent's own words, `--follow`. With `--follow` it exits with 1 unless the job succeeds |
| `night`, `night start`, `night stop` | Choose to-dos for teams of agents to do one after the other while you sleep, see how the shift stands, and in the morning what to look at. Offers only open to-dos that you typed, about repositories where agents may work. `--until 6` ends it at another hour than 7:00, and `--limit 300k` is for each job |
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
| `notify`, `notify on`, `notify off` | Notifications on this Mac when a job ends, an agent needs you, a plan runs low, or a meeting with other people begins within ten minutes. `notify test` shows one |
| `notify evening <hour>`, `notify evening off` | With notifications on, one an evening tells what is due by the next night and still open, and names habits that need today and are not logged. From 19:00, unless you choose another hour |
| `awake`, `awake on`, `awake off` | Show or change whether the Mac is kept awake |
| `doctor` | Check the installation, changing nothing |
| `daemon` | Say whether the background service runs |
| `daemon start`, `stop`, `restart` | Control it by hand. Restart it after updating Retep |
| `daemon install`, `uninstall` | Start it at login, or no longer |
| `daemon run` | Run it in this terminal, to see what it logs |

Commands exit with 0 on success, 1 when something failed, 2 for wrong arguments and 3 when the daemon does not start or answer. Jobs need Codex or Claude Code. These need Codex, signed in: requests in your own words, `ask`, `status --explain`, `work`, `harvest`, `todo auto mail` and `granola`, phone jobs, and projects without a repository. Without it, `work` keeps what you typed as it is.

Retep keeps its data in `~/.retep`; set `RETEP_HOME` to move it. Settings are in `config.toml` there. Restart the daemon after editing them by hand. What the commands change applies at once. Some things are elsewhere, such as branches in your repositories and sign-ins in the Keychain: [the list](what-retep-touches.md#where-everything-is).

The to-do lists School, Personal, Waiting on and For Skydive are always there, because rules depend on them. The others are yours to name: `lists = ["Work", "Projects"]` in `config.toml`, with at most 40 characters for each. What is in a list that you take out stays on your to-do list, under its old name, until you move it.
