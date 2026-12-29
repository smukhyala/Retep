# Every feature of Retep, looked at

29 December 2026. The features were looked up at commit `eeb9ac3`, before it reaches `main`. The trials with real agents, and what they led to, were added later the same day.

## 1. In short

- **Ready for the owner's daily use?** The day part (to-dos, calendar, projects) yes, with care about mail. The agent part did nine real trials well, on a small test project. It has not yet taken work to a merged pull request.
- **Ready to share?** Not yet. A friend at the same desk could try it. A stranger could not.
- **Daily, first:** 1. take one real task all the way, from `run` to a merged pull request. 2. Make `mail` stop saying "0 unread" when it did not look at everything. 3. Keep the Mac awake while a job runs.
- **Sharing, first:** 1. say plainly what Retep may touch and what leaves the Mac, and put a fence around setup commands. 2. Make a real release, with fixed versions, that works on other Macs. 3. Take out what fits only the owner, and make the sign-ins easier.

### How to read this

| Word | Meaning |
|---|---|
| **works** | It was seen working on a real Mac, and no fault that matters is known |
| **partly** | It does its main job, but a known fault or gap can mislead or stop you |
| **not proven** | It is built and has tests, but there is no sign that it did real work yet |

Tests use a pretend agent and pretend accounts. They are like a driving simulator: very useful, but not the road.

Four evaluators tried the features on 28 December, on the code before this branch. "Seen" means seen then, unless it says otherwise. What this branch added was tried apart from that: see part 3. The faults below were then looked up again in the code of this commit. Places are under `src/retep/`.

## 2. The features

### Your day

| Feature | What it does | Works? | For daily use it needs | For somebody else it needs |
|---|---|---|---|---|
| Opening screen | First things, to-dos and a prompt | partly | The same fix as `today` | Nothing more |
| Tab key and typing | Completes commands and names | partly | Quotation marks in `todo add` that stay. To-dos to choose from | Nothing more |
| `today` | The day on one screen, with what to do first | partly | "Waiting on" items out of DO FIRST. More speed: it took 9 to 15 seconds | Its day limits as settings |
| `week` | Seven days with free time | works | Nothing | Free hours other than 9 to 21 |
| `status` | Projects, jobs, agents, what is due | partly | Files that tools write must not count as your work | `--json` without mail and calendar |
| `status yesterday` | What got done since yesterday | partly | Work outside git, and agent sessions without a commit | Only your own commits, in a shared repository |
| `projects` | Finds your projects and shows one on a page | works | A last session that says what it was about | A line on why a folder is listed |
| `init`, `folders`, `projects add` | Choose where Retep looks | not proven | One try of adding and removing | Suggestions that fit other people's folders |
| `todo` | Keeps the list | works | `todo week` should show every project you touched | Lists you name yourself |
| `work` | Turns a sentence into to-dos | not proven | A few tries with real sentences | Lists you name yourself. A signed-in Codex |
| `triage` | Asks about old and new to-dos, one by one | works | More day words, such as "next week" | Nothing more |
| `todo run`, `todo auto jobs` | Turns a to-do into a job | not proven | To say why an item did not start | Nothing more |
| `do <number>` | Acts on one of the first things | not proven | A list that only changes when you saw it | Nothing more |
| `goals` | Habits, yearly goals, resolutions | not proven | Two weeks of real use | Nothing more |
| `school` | Courses and their newest files | partly | A share of files for each course. Better matching of course names | Folders in another order than term, then course |
| `ask`, `status --explain` | Codex answers from stored facts | not proven | To say which projects it left out | Exact words about what is sent |
| `guide`, `help` | Explains the commands | works | Nothing | A first page about setting up |
| `banner` | Your own picture at the top | not proven | One try | Nothing more |

Where to look:

- DO FIRST does not look at the "Waiting on" list: `today.py:130`. It is like a shopping list that tells you to buy what your neighbour promised to bring.
- `school` keeps the newest 100 files of all courses together, so one busy course can push out the others: `collectors/school.py:87`. A course name that starts with a term matches no folder (tried): `docommand.py:58`.
- Only four names of tool files are ignored: `collectors/files.py:22`.
- `status --json` includes unread mail and events: `status.py:160`.
- `today --json`, run by a script, also replaces the list that `do` counts from: `today.py:286`.
- In the prompt, `todo add` drops quotation marks, and one lone mark is an error (tried): `repl.py:21`.
- The names of the lists are fixed, and one is made for the owner: `todo.py:13`.
- `ask` without `--personal` can still send the wording of a job that came from a mail or a note: `explain.py:85`. The guide says that it does not.

### Connected accounts

| Feature | What it does | Works? | For daily use it needs | For somebody else it needs |
|---|---|---|---|---|
| Google sign-in | Reads mail and calendar, changes nothing | works | A word when a sign-in stops working | A guided setup that checks each step |
| Several accounts | One view of all of them | works | Nothing | A Google client for each account |
| `calendar` | The next two weeks | works | Nothing | Nothing more |
| `mail` | Unread mail in Primary | partly | To ask Google for Primary itself | The same, more urgently |
| Mail from course tools | Shows it, and hints that work was handed in | partly | All of the 30 days it promises. One real confirmation to test the hint | Other senders than the two built in |
| `mail <id>`, `calendar <id>`, `notes <id>` | Opens one | not proven | One try. The evaluators opened nothing private | Nothing more |
| Your yes to sending mail to Codex | Turns looking for to-dos on or off | partly | A yes for each account | The same. This is a must |
| Disconnecting Google | Takes the access back | partly | To say so when Google did not take it back | To clear old copies as well |
| Canvas, `assignments` | Lists what is not handed in | works | A warning before the token runs out | Another way to connect. See below |
| To-dos from Canvas | Adds work, and ticks it off | works | Nothing | As above |
| Meeting notes (Granola) | Lists the notes of 30 days | works | Nothing | A paid plan of theirs |
| To-dos from notes | Codex finds tasks in them | partly | To tell your tasks from other people's | A clear word that other people's words are sent |
| To-dos from mail | The same with mail | not proven | The `mail` fix first. Then to say "nothing found" | A yes for each account |
| `github` | Reviews, issues, pull requests | works | Your own pull requests elsewhere | Nothing more. The easiest one to connect |
| Keychain | Keeps the sign-ins | works | Nothing | A plain word on who can ask it for them |

Where to look:

- `mail` takes the newest 100 unread messages of all tabs and only then picks Primary: `collectors/google.py:165`. It is like looking for a letter in the top 100 sheets of a pile of flyers. A small note below says that only 100 are counted, but the big line still says "0 unread".
- The yes for mail ends only when the last account is removed: `googleroutes.py:73`. An account added later is covered by the old yes.
- The answer of Google to "take the access back" is not looked at: `googleroutes.py:114`.
- "Last 30 days" of course mail looks only at the newest 100 messages and the 100 unread ones: `collectors/google.py:165-187`.
- Copies of the database, made before an upgrade, keep what was read from accounts. Disconnecting does not clear them.
- Canvas: its maker does not allow an app to ask other people for their token. It wants a sign-in that each school sets up. For the owner alone this is a smaller matter. (Read on the web on 28 December 2026.)
- Student tokens run out, after 120 days at most. (Read on the web on 28 December 2026. Each school can choose its own limit.)

### Agents that do the work

| Feature | What it does | Works? | For daily use it needs | For somebody else it needs |
|---|---|---|---|---|
| `run` starts a job | Asks what is in the way, then starts | partly | One real task to the end. A limit on time | Clear words on what "allow" gives away |
| Setup, `projects check` | Gets a fresh copy ready | works | A limit on time inside a job too | A fence around it |
| One agent (`--solo`, `read`) | Codex or Claude does it alone | partly | One real edit with each | Other places for tools. A shorter temporary path |
| A team of agents | Plans, builds, tests and reviews | works | Trials on a large project | A word about cost |
| `watch` | Shows who does what | works | Nothing | Nothing more |
| Tokens and `--limit` | Counts, and stops at a limit | works | Nothing | Nothing more |
| ELI5 | Results in simple words first | works | A person who judges if it is simple and true | Nothing more |
| `jobs`, `logs` | Lists jobs, shows one | partly | To show each message and each report | Nothing more |
| `stop` | Ends a job, keeps its work | works | Nothing | Nothing more |
| `resume` | Another round, or the other agent | partly | A real try of changing agents | Nothing more |
| `approve` | Gives a job the network, once | not proven | One real try | To choose which sites. Today it is all or none |
| `--after-reset` | Waits until the plan is fresh | not proven | Real messages of both vendors | The same |
| `review`: look | Shows report, warnings, changes | partly | Fewer false alarms about passwords | The same |
| `review`: test, pull request, fix, discard | Finishes the work | not proven | One real pull request. Text that covers all rounds | To read and change the text before it is sent |
| `jobs copies` | Moves finished copies out of the way | partly | A way to really free the space | The same |
| `handoff` | Goes on in the other agent | partly | The folder where the work really is | A plan for when session files change |
| `sessions` | Finds earlier conversations | not proven | Somebody to look at it. No evaluator did | As for `handoff` |
| `remember`, `forget` | Notes for every new agent | not proven | Use it once | Nothing more |
| `context` | Tells an agent about the project | works | Nothing | Nothing more |
| `agents` | Lists who is at work | works | Old sessions out of the first place | Nothing more |
| `agents stop` | Ends a session | not proven | One try of each kind | Nothing more |
| `usage` | What is left of each plan | works | Nothing | To hide the address in it |
| `skydive` | Opens that app with the task | not proven | One try | Can be left out |

Where to look:

- Nothing ends an agent that hangs. Two such agents fill both places in the queue (`config.py`, `max_jobs`). `projects check` does have a limit, of 15 minutes.
- A job that only reads runs the setup command too: `runner.py`, `_setup_command`.
- After a follow-up, `jobs <id>` shows the first task beside the newest report: `jobrender.py`, `render_job`. The text of a pull request is that newest report alone: `review.py:434`.
- Test results are forgotten when `review` closes: `review.py:264`. The pull request then says "not run by Retep".
- `handoff` takes the first folder that a session names: `collectors/sessions.py:123`. If the work moved to another copy, the other agent is sent to the wrong room.
- A line such as `token = get_token(request)` is masked, and `tokenizer.py` counts as a secret file (tried): `redact.py`.
- `--json` and `--help` are taken out of a task typed in the shell without quotation marks: `commands.py:107`. The prompt of Retep keeps `--json` (tried).
- Agents get eight variables and a fixed list of tool folders: `agents/base.py:49`, `codex_cli.py`.
- Claude cannot work if the path of its temporary folder is over 33 characters: `agents/claude.py:34`. With the usual home folder, that is so for **every user name longer than 8 letters**. The job is accepted, and only then fails. A team uses Claude to plan and review, so the usual `run` would end as "failed" there. `--agent codex` should still work. (Read in the code, not tried.)

### Under the hood

| Feature | What it does | Works? | For daily use it needs | For somebody else it needs |
|---|---|---|---|---|
| Installing | Puts `retep` on this Mac | works | Nothing | A release. Today it is a copy of the code |
| Updating | Takes the newest code | partly | A program that does not change when you switch branches | One update command, and a way back |
| Background service | Starts by itself, keeps jobs going | works | The same surroundings, whoever starts it | Nothing more |
| Start at login | So that it runs after a restart | not proven | No endless restarts if a setting is broken. Then: turn it on | A neutral name. It holds the owner's |
| Database upgrades | Copies first, then changes | works | A regular backup, and a restore command | Steps to get data back |
| `doctor` | Says if all is well | partly | To fail when something is wrong | To be what you paste into a question |
| `notify`, evening reminder | Tells you when something needs you | partly | One look: does it really appear? | An app of its own, so that macOS shows its name |
| `awake` | Keeps the Mac from falling asleep | not proven | To hold while a job runs, without a switch | A word about the battery |
| Jobs by iCloud | A phone drops a job in a folder | not proven | Somebody to build the Shortcut, once | A ready Shortcut. A second lock |
| `retep` over SSH | The whole tool from a phone | not proven | One try of the guide | A key that opens only `retep` |
| `--json` | Answers for programs | partly | Errors in JSON too | A promise that names stay the same |
| Private folder and door | Only you can reach Retep | works | Nothing | A plain word that your own programs count as you |
| Fences around agents | Limit what an agent can touch | partly | A test after each update of Codex or Claude | The same, as `doctor` |
| Commands outside the fence | Setup and `review` tests run as you | partly | Nothing more for your own code | A fence. The largest question of trust |
| Masking secrets | Hides keys before text is shown or sent | partly | Fewer false hits, fewer misses | "Best effort", said out loud |
| Guides and README | Explain it all | partly | A page "when something is wrong" | Pages on privacy, safety and removal |
| Tests | Check the code | partly | A quick set, and several at a time | A run on clean Macs for each change |

Where to look:

- The Mac may sleep during a job unless `awake` is on, and it is off at first: `awake.py:96`.
- With a broken `config.toml`, the login service would start again and again: `launchd.py:60`, `daemon.py:352`. Read in the code, not tried.
- `doctor` says "ok" for a service of another version, and for any database file that is there: `commands.py:483`, `commands.py:489`.
- No versions are fixed for the parts Retep is made of (`pyproject.toml`). One of them is used in a way its makers do not promise to keep: `processes.py:71`. A new version could stop every job on a new install.
- The evening reminder is noted as told before it is shown: `evening.py:47`.
- There is no release and no automatic check on GitHub.
- The last run of all tests: 5,311 passed and 3 failed, in 20 minutes with eight at a time. Two of the three fail only when the Mac is very busy, and passed alone. The third showed a real, small fault, which is fixed. After that fix, the tests of the changed files ran, not all of them.

## 3. What this branch changed

### Jobs that did not start

Real jobs were typed, and they did not reach an agent. There were two reasons:

1. **The folder was not a repository.** It was a box with several projects in it, and Retep may only read there. It said no and stopped.
2. **Setup failed.** The Mac has a new kind of processor, and the installer `uv` was made for the old kind. It fetched the wrong Python, like a plug for another country. The message was the last line of a long output and explained nothing.

| Before | Now |
|---|---|
| A refusal | In a terminal, `run` asks: may agents work here, or which repository do you mean? Then it goes on with your task |
| The wrong Python | Retep names the right one. `doctor` says that `uv` is of the old kind |
| Setup fails, job over | The agent goes on without it, and the job says why |
| The last line of the output | The line that states the error |
| Find out by starting a job | `projects check` tries setup alone, and clears up after itself |
| Setup also ran on other people's pull requests | It runs by itself only on your own code. Otherwise it asks first |
| A copy with installed packages could never be put away | It can. It is moved, not deleted |
| A job that only read was called "merged" | It says "no changes" |

**With real programs:** `projects check` worked on the real project that had failed. The questions of `run` were tried in a real terminal. **By tests only:** the rest.

### `/watch` and tokens

- One picture shows who works on what, with a short recap. No model writes the recap while the job runs, so it costs nothing.
- The number is "new" tokens: what an agent read for the first time, plus what it wrote. Re-reading is cheap and is shown apart.
- **With real agents:** a small Codex job was watched to its end. For one Claude job, the count matched Claude's own number exactly.
- The picture of a team and a stop at the limit were seen with real agents too: see the trials.
- Codex keeps its count in a file whose form it does not promise. If that changes, the number comes later or not at all.

### ELI5

- Each agent now says in simple words what it did and what it decided. The technical text is still there. `eli5 off` puts it first.
- **With real agents:** one Codex job and one Claude job gave it in the right form. Nobody has judged yet whether the words are simple enough.

### Teams

- `run` now starts a team: one plans, one to four build, others test and review. It is like a kitchen: one writes the menu, some cook, and somebody else tastes.
- Problems go back at most two times. Then the job stops and says what is stuck.
- "Tested" is said only if Retep saw a test command end well.
- A job stops at 1,000,000 new tokens unless you say otherwise. This number is a guess.
- **With real agents:** see the trials below. **By tests only:** work of two builders that clashes, a request for permission, a used-up plan, and a reviewer that asks something. Reviewers also killed Retep in the middle of a team's work, hundreds of times, with pretend agents.
- Two faults found in review are fixed: an answer to a request for permission is kept to even if Retep is killed at a bad moment, and with both plans used up, a team waits for the one that is back first.

What a team cannot do yet:

- A package that a builder adds is not installed for the tester. The job then says "not tested".
- Unusual test programs are not known, so good work can be called "not tested".
- Projects that keep large files outside git (Git LFS) give agents only the labels of those files.
- A team makes about five copies of the project. They are moved aside, never deleted, so the disk fills.

### `/goals`

- Four kinds: habits, numbers to reach by a day, values to get to, and goals with steps. Fixed rules read your words, no model does.
- Goals go to no model, no agent and no phone. Nine tests watch over that (`tests/test_goals_private.py`, passed at this commit).
- **By tests only.** One of them plays through two weeks over the end of a year. The first real weeks will show if it is pleasant.

### TRIALS

Nine jobs with real Codex and Claude agents, on two small test projects, on 28 and 29 December:

| Trial | Result |
|---|---|
| A real task, from `run` to a finished recap without help | Done in 1 minute 40 seconds, and the bug was gone |
| A typing mistake | One builder and one checker, 49k tokens |
| Three pieces of work, one after another | Six agents, 7 minutes, 220k tokens. The tester found real bugs, two builders fixed them, the reviewer agreed |
| Claude in every role, two builders at the same time | Done in 3 minutes, 100k tokens |
| Two tests that contradict each other | Stuck after about a minute, with the true reason. After an answer it finished |
| `--limit 60k` | Stopped at 60k and kept the work |
| Retep killed while the checker worked | The same checker went on, no agent started twice, and a round of fixes followed |
| `stop` in the middle | No agent was left running, and the branch with the work was named |
| Tokens in `/watch` against the vendors' own files | Exactly the same, for each of the three agents of one job |
| The owner reads a recap and can say what was done | *open* |

Three faults came out of this and are fixed: `make` could not start for Claude, a recap said "nobody could test this" although tests had passed, and a new home knew no projects until it was refreshed. On a Mac that has the Xcode app but not the Command Line Tools, `make` will probably still fail for Claude.

## 4. What to do next

Small: a change in one place. Medium: several places, or real trials. Large: a project of its own.

### For daily use

| # | What | Size | Why it stands here |
|---|---|---|---|
| 1 | One real task to a merged pull request, with a team and with each agent alone | medium | Most "not proven" lines hang on this one walk |
| 2 | Try `approve` once with a real agent | small | It is about permission, which has to be right |
| 3 | `mail` asks for Primary itself | small | It can say "nothing" while something waits |
| 4 | A yes for each mail account | small | Mail could go to a model without a new yes |
| 5 | Hold off sleep while a job runs | small | Teams run long, and a sleeping Mac does nothing |
| 6 | "Waiting on" out of DO FIRST | small | It is the first thing you see each day |
| 7 | A time limit for an agent and for setup | small | Two that hang stop everything else |
| 8 | Fix the restart loop, then start at login | small | After a restart, nothing runs until you type |
| 9 | Free disk space, after a yes | medium | Five copies for each team add up fast |
| 10 | `handoff` finds the right folder | medium | It fails without a word |
| 11 | `doctor` that notices trouble, and one look at a notification | medium | A smoke alarm must be tested once |
| 12 | Show every round of a job, also in a pull request | medium | A small last fix hides the large work before it |
| 13 | `school`: a share for each course | small | Only matters during a term |

### For sharing

| # | What | Size | Why it stands here |
|---|---|---|---|
| 1 | One page: what Retep may touch, what leaves the Mac, what is not safe | small | Nobody can say yes without it |
| 2 | A fence around setup commands | large | Today they can do all that you can |
| 3 | A short temporary folder for Claude | small | Without it, `run` fails for many people at once |
| 4 | Numbers 3 and 4 of the daily list, a true "disconnected", and `status --json` without private things | medium | Other people's mail needs more care than your own |
| 5 | A release with fixed versions, an update command, a way back | medium | Today a new install can differ from the tested one |
| 6 | Tests on clean Macs for each change, and a quick set | medium | So far it has run on one Mac only |
| 7 | The owner's own things into settings: lists, folders, the built-in Canvas address, the name of the service | medium | Small things, but they are everywhere |
| 8 | Canvas: another way to connect, or leave it out | large | Its maker's rules do not allow today's way |
| 9 | Google setup with a check after each step | medium | It is a task for a programmer now |
| 10 | Better masking of secrets | medium | False alarms teach people to look away |
| 11 | Tool folders and versions of other people's Macs | medium | Their tools may be out of the agent's reach |
| 12 | A ready Shortcut for the phone | medium | Nice to have, and only for iPhones |

## 5. A virtual machine, the cloud, and Grok

Facts about products in this part were read on the web on 28 December 2026. They can change.

**First, one thing to know:** a second machine is a second Retep. It has its own projects, jobs and to-dos. The two do not talk.

| | What it adds | Work | Risk |
|---|---|---|---|
| Virtual machine on this Mac | A box around everything, setup too | Small with macOS inside, large with Linux | It sleeps when the Mac sleeps. More disk, a second sign-in |
| A small Mac that stays on | Jobs go on with the laptop closed | Small. The code is ready | It costs money. A second copy of private code. After a restart, somebody has to sign in |
| A rented Linux machine | Always on, away from your things | Large. The fences, the Keychain and the service exist only for macOS | Private code and sign-ins on somebody else's computer. Whether the plans of Codex and Claude allow it was **not checked** |
| Grok as a third agent | A third plan, another opinion | Medium to large. Its fence is the hard part | See below |

**What was read about Grok:**

- Its tool, Grok Build, can run without a person and give its answer in a fixed form ([guide](https://docs.grok.com/build/cli/headless-scripting)).
- On a Mac, its own fence does not stop programs it starts from using the network. If its built-in fences fail to start, it goes on without them ([guide](https://docs.grok.com/build/features/sandbox)).
- In July 2026 it was reported to send whole repositories to its maker. That was turned off since, by report ([news](https://thehackernews.com/2026/07/grok-build-uploads-entire-git.html)). No later check by an outsider was found.
- Which paid plan covers running it without a person is **not confirmed**.

**Recommendations:**

- **Virtual machine:** only if you want a stronger box, as it does not solve the closed lid.
- **A small Mac:** the first choice if you want jobs to run while the laptop is closed.
- **Rented Linux:** not now, as it means building the safety part again.
- **Grok:** not yet; try it by hand first, in a public repository made for throwing away.

**Decide first:**

1. What do you miss more: jobs with the lid closed, or a stronger box? They have different answers.
2. May your private code and sign-ins live on a second machine? If not, both the small Mac and the cloud fall away.
3. Who is Retep for: you, a few friends, or strangers? Friends need numbers 1 to 5 of the sharing list. Strangers need nearly all of it.

## 6. What was not checked

- Nothing was run against real accounts for this document. What was seen there was seen by the evaluators on 28 December.
- Speed, the look of notifications, iCloud, SSH, other Macs and older versions of macOS.
- How good the to-dos are that Codex finds in notes, compared with the notes.
- The rules of each vendor for running their agents on a server.
