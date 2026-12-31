"""What Retep can do, told with examples. It needs no daemon, so it works before setup too."""

from dataclasses import dataclass

from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

COMMAND_STYLE = "bold #6b9e5b"


@dataclass
class Topic:
    """One part of the guide. An example is what to type and what that does."""

    title: str
    intro: str
    examples: list[tuple[str, str]]
    notes: list[str]


TOPICS: dict[str, Topic] = {
    "today": Topic(
        "START HERE",
        "Your day on one screen, and answers about your own work.",
        [
            ("/today", "Calendar, what is due, goals that need you, mail, pull requests, issues, and what to do first. Uses no AI."),
            ("/morning", "What agents did overnight, your day by the clock, and what to start with."),
            ("/plan", "Your part goes into your free hours, and agents start theirs."),
            ("/week", "The next seven days: events, what is due, and the free time between events. Uses no AI."),
            (
                "what should I do first?",
                "Just say it, without a command. Codex answers from all of your dashboard, or suggests the command, and a change waits for Enter.",
            ),
            ('/today "what can wait until Monday"', "In quotation marks after a command, a request about what that shows."),
            ("/ask What did I leave unfinished last week?", "Codex answers from facts about your projects and jobs, and says which."),
            ("/do 1", "Act on the first thing in that list: opens it, or suggests a job and asks first."),
        ],
        ["/ask sends Codex nothing from your to-dos, goals, accounts or courses, unless you add --personal. A request without /ask does."],
    ),
    "todo": Topic(
        "YOUR TO-DO LIST",
        "Say what you need to do, and Retep sorts it. Canvas work with a due date adds itself, and leaves when you hand it in.",
        [
            ("/work email Sam the plots by Friday, finish hw5, fix the login page", "Codex splits, sorts and dates it."),
            ("/todo", "What is due this week, and what is new."),
            ("/todo all", "Everything, by category."),
            (
                "/triage",
                "Tidy up: late, new and forgotten items, and Canvas work without a date, one by one. Answer d for done,"
                " x to drop it, k to keep it, or a day such as friday. Uses no AI.",
            ),
            ("/todo 4", "One item: where it came from, its day and its project."),
            ("/todo complete hw5", "Done. A part of the name will do, or numbers: /todo complete 3 5."),
            ("/todo assign date login page Jan 3", "Also: today, friday, in 2 weeks, 2027-01-03, or none."),
            ("/todo move login page Projects", "Another category. Your own ones are named in config.toml, as lists."),
            ("/todo delete 4", "Off the list. What came from mail does not come back."),
            ("/todo run 3", "Suggest an agent job for an item. Asks first, also for a project if it has none."),
            ("/todo week", "A look back: what you finished, what slipped, your projects, and what agents did."),
            ("/harvest", "Find to-dos in notes you copied, such as from Granola. Shows them and asks first."),
            ("/harvest mail 7b02de", "The same for one mail in /mail. With note, for one in /notes."),
            ("/todo auto mail on", "From now on, look through new unread Primary mail by itself."),
            ("/todo block newsletter@example.com", "Never send this sender's mail."),
            ("/todo auto jobs on", "Let read-only jobs start by themselves for items you typed. At most 3 a day."),
        ],
        [
            "Canvas work without a due date is not added by itself. /triage asks about it.",
            "With auto mail on, the text of Primary mail goes to Codex (OpenAI). Newsletters and sign-in codes do not.",
            "What came from a mail or note never starts an agent by itself, because somebody else wrote it.",
        ],
    ),
    "goals": Topic(
        "HABITS, GOALS AND RESOLUTIONS",
        "Say a goal in your own words, log what you did, and see what is on pace. No AI reads them, unless you ask it something.",
        [
            ("/goals add Swim 3x a week", "A habit. Shows how it was understood, and Enter saves it."),
            ("/goals add Read 20 books by end of year", "A number to add up to, against an even pace."),
            ("/goals add Get to 70 kg by March 1", "A value to reach. It starts at the first one you log."),
            ("/goals add Learn piano (scales, one sonata)", "A resolution with steps. Without them, it is open or done."),
            ("/goals add", "Asks for them, one per line. A whole list can be pasted, here or after /goals add."),
            ("/goals", "How all of them stand this week, with their numbers."),
            ("/goals done swim", "Done today. Also: /goals done swim yesterday, monday, 4th, 4 Jan, 1/4 (month first) or 2 days ago."),
            ("/goals done swim tue and thu", "Several days at once. /goals swim yesterday is enough, too."),
            ('/goals "what day of the week am I least consistent?"', "Any question about them. Your goals and what you logged go to Codex for it."),
            ("/goals log run 5", "A run also counts as a day of a cardio habit, if you have one."),
            ("/goals log books 1", "One more. With -1, one less. For a value, the new one: /goals log 4 74 kg."),
            ("/goals done piano scales", "Finish a step. Add one: /goals step piano a duet"),
            ("/goals swim", "One goal and its history. A number from the list will do too."),
            ("/goals edit books Read 30 books by June", "Say it anew. What you logged stays."),
            ("/goals drop 3", "Off the list. Its history stays in /goals all."),
            ("/goals open 3", "Take a dropped or finished one up again."),
            ("/goals undo", "Take back what you logged, finished, dropped or opened last. A new or edited goal it leaves, and says what to do."),
        ],
        [
            "An entry can be for today or the last 31 days.",
            "To finish a goal for good and take it off the list: /goals done 3 all",
        ],
    ),
    "status": Topic(
        "SEE WHERE THINGS STAND",
        "Retep looks at your folders itself, so there is nothing to keep up to date.",
        [
            ("/status", "What is running, your active projects and their latest commits. Uses no AI."),
            ("/status --refresh", "Look again now. Without it, that happens when the facts are over a minute old."),
            ("/status --explain", "Add a summary written by Codex, marked as inferred."),
            ("/status yesterday", "What happened since yesterday: commits, merged work, jobs and to-dos, by project."),
            ("/projects", "Every project Retep found."),
            ("/back", "What you left unfinished: work that is not committed or pushed."),
            ("/quiet", "Projects you left without a word, one by one: go on, park or drop."),
            ("/quiet park PuzzleEngine Waiting for the new API", "Keep where you were, for when you are back in some months."),
            ("/back PuzzleEngine", "Where was I? What you were doing there, where you stopped and what is next. Codex reads your last conversations there for it."),
            (
                "/projects PuzzleEngine",
                "One project on a page: unfinished work, commits, pull requests, to-dos, notes, jobs and your last session.",
            ),
            ("/status projects all", "Which projects count as active, and which do not."),
            ("/status project mint off", "Keep a project off the active list. Nothing in it changes."),
            ("/status project mint on", "Keep it active, however quiet. With auto, its activity decides again."),
            ("/github", "Reviews asked of you, issues assigned to you, and open pull requests of each project on GitHub."),
            ("/github PuzzleEngine", "One project: its pull requests, failing checks and latest commits."),
            ("/agents", "Every agent at work: Retep's jobs, and Claude and Codex sessions you opened."),
            (
                "/handoff PuzzleEngine",
                "Go on with your last Claude session there in Codex, or the other way. Asks first.",
            ),
            ("/handoff PuzzleEngine --show", "Only read what the other agent would be told."),
            ("/sessions", "Your last conversations with Claude and Codex, and what you asked."),
            ("/sessions find login redirect", "Search what was said in them. The search stays on this Mac."),
            ("/sessions 4f21ab", "What that one was about, and the command to go on with it."),
            ("/agents stop bfbb1a92", "End a Claude or Codex session. Shows which one, and asks first."),
            (
                "/skydive Export my invoices as PDFs",
                "Open Skydive with the task copied, to paste. It works on your real desktop: watch it.",
            ),
            ("/skydive Export my invoices as PDFs --later", "Keep it for when you are at your Mac. Then: /skydive next"),
            ("/usage", "What is left of your Codex and Claude plans, on which accounts, and which to use first."),
        ],
        [],
    ),
    "jobs": Topic(
        "GIVE AN AGENT A JOB",
        "A team of agents plans, does, tests and reviews it in the background, also after you close the terminal.",
        [
            ("/projects allow PuzzleEngine", "Let agents work in a project. Once per project."),
            ("/projects check PuzzleEngine", "Try its setup command alone, in a fresh copy. No agent, no tokens."),
            (
                "/run PuzzleEngine What should I work on next? --profile read",
                "Look, but do not edit. One agent does this.",
            ),
            (
                "/run PuzzleEngine Add a test for the grading endpoint",
                "Edit in a separate copy. The changes wait on a retep/<id> branch for you.",
            ),
            (
                "/run PuzzleEngine Fix the slow page --agent claude",
                "Use only Claude Code. Without this, Codex works and tests, and Claude plans and reviews.",
            ),
            ("/run PuzzleEngine Fix the typo in the title --solo", "One agent instead of a team. Faster, but nobody else tests or reviews it."),
            ("/run PuzzleEngine Rewrite the import --limit 300k", "Stop at 300,000 new tokens. Without this, at 1,000,000."),
            ("/run PuzzleEngine Rename the helpers --agent claude --model haiku", "Choose the model too, by the name its agent uses."),
            (
                "/run PuzzleEngine Write tests for the parser --async",
                "You are leaving: the agent decides small things itself and lists them. Keep the lid open.",
            ),
            (
                "/run PuzzleEngine Fix the failing check --from origin/parser",
                "Start from another branch. If it is not yours, Retep asks before setup runs its code.",
            ),
            (
                "/night",
                "Before bed: choose to-dos that teams do one after the other until 7:00. In the morning: what is ready to look at.",
            ),
            ("/night start --until 6 --limit 500k", "End earlier, and give each job a lower limit."),
            ("/scoreboard", "Codex or Claude: whose work you merged and whose you discarded, by project."),
            ("/night stop", "Start no more. The job at work goes on."),
            ("/remember PuzzleEngine We chose SQLite, so add no other database", "Tell every agent from now on."),
            ("/learn", "What you keep telling Claude and Codex, found in your own conversations. A yes makes it a note for all of them."),
            ("/remember --everywhere Use explicit loops", "The same for all projects."),
            ("/remember", "All your notes, with numbers."),
            ("/context setup", "Let Claude and Codex sessions you open yourself ask for these too. Asks first."),
            ("/context PuzzleEngine", "What such a session gets: notes, recent jobs and to-dos you typed."),
            ("/forget 3", "Remove a note."),
        ],
        [
            "Where a project is not allowed yet, /run asks and then goes on with your task.",
            "In a folder without a repository, /run lists the repositories inside, or only reads it.",
            "Notes from /remember go to every new job, whichever agent does it.",
            "A task needs no quotation marks. Options go before or after it.",
        ],
    ),
    "track": Topic(
        "FOLLOW YOUR JOBS",
        "Every job has a short ID, such as e8a40d. Tab completes it.",
        [
            (
                "/watch",
                "The newest job, live: how it stands, who works on it, and the tokens used. Arrow keys choose"
                " an agent, Enter shows its details, q leaves. The job goes on.",
            ),
            ("/watch e8a40d", "One job. Once it has ended, this is its recap, with the next command."),
            ("/last", "Go back to what you did last, also after closing the terminal: a job, or a question with its answer. Before that: /last 2."),
            ("/jobs", "All jobs, newest first."),
            ("/jobs PuzzleEngine", "Only those of one project."),
            ("/jobs copies", "What finished jobs left on your disk, with sizes. Sets aside what is not needed, and asks first. It deletes nothing."),
            ("/jobs e8a40d", "One job's report, branch and next step."),
            ("/review e8a40d", "See what changed, run the tests, then open a pull request, ask for a fix or drop it."),
            ("/eli5 off", "Results start with the technical version. /eli5 on puts simple words first, as at the start."),
            ("/notify on", "A notification when a job ends or an agent needs you. Off until you turn it on."),
            ("/notify evening 21", "Then also hear, from 21:00, what is due by tomorrow and habits still open. Usually from 19:00."),
            ("/logs e8a40d --follow", "Every step as it happens. Ctrl-C ends only the watching."),
            ("/resume e8a40d Show me the smallest fix", "Ask a follow-up, or continue a stopped job."),
            ("/resume e8a40d --agent claude", "Hand it over to Claude."),
            (
                "/resume e8a40d --after-reset",
                "Its agent's plan was used up: go on by itself once that has reset. Only if you ask.",
            ),
            ("/stop e8a40d", "Cancel it. Its work is kept."),
            ("/approve e8a40d", "Answer a job that asks for more permission."),
        ],
        [],
    ),
    "folders": Topic(
        "CHOOSE WHERE RETEP LOOKS",
        "Retep finds projects only in folders you have chosen, and never moves or changes them.",
        [
            ("/folders", "The folders it looks in, and those it skips."),
            ("/folders add ~/Documents/school", "Look there too. Tab completes the path."),
            ("/folders skip ~/projects/archive", "Leave out a part of a chosen folder."),
            ("/folders remove ~/Documents/school", "Take a folder off the lists. Its files stay."),
            ("/projects add ~/Desktop/essay", "Add one single folder as a project."),
        ],
        [
            "A project is a git repository, or a folder with a README or a file such as package.json.",
            "macOS may ask whether to allow access to Documents, Desktop or Downloads.",
            "/init goes through your agents, these folders and where agents may work. It asks only about what is missing.",
        ],
    ),
    "connect": Topic(
        "CONNECT CANVAS, GMAIL, CALENDAR, GRANOLA AND SCHOOL FILES",
        "Retep only reads them. What is coming up also shows in /status and on the opening screen.",
        [
            (
                "/connect canvas",
                "Asks for your school's Canvas address, then for your token, invisibly. Make one in Canvas: Account, Settings, New Access Token.",
            ),
            ("/assignments", "What you have not handed in."),
            ("/connect canvas off", "Disconnect, and remove the token from this Mac."),
            ("/connect google", "Gmail and Calendar together. Explains the steps, then opens your browser."),
            ("/connect google add", "Add another account, such as your school one. It needs its own Google client."),
            ("/connect google add --mail-only", "The same without its calendar, such as when that is shared with your main one."),
            ("/later call the bank tomorrow 9am", "A reminder for yourself. Retep tells you then, with a notification."),
            ("/later the talk had a good idea about maps", "Without a time, it is a note. /later lists them all."),
            ("/later done 3", "Take one off."),
            ("/calendar", "A recap of the next day, then the next week."),
            ("/calendar day", "Only the next 24 hours. Also: week, and all for two weeks."),
            ("/calendar 3f9a1c", "One event, with its description and guests. IDs are in the list."),
            ("/prepare", "Your next meeting: last time, what you said you would do, and what to raise."),
            ("/prepare budget", "The next meeting with that word in its title."),
            ("/mail", "Unread mail in Primary, from all your inboxes together. Important first."),
            ("/mail --all", "Also what was left out: updates, promotions, social, forums and newsletters."),
            ("/mail 7b02de", "Open one message. It stays unread, and Retep does not keep what it says."),
            ("/connect google off", "Disconnect, and remove the sign-in from this Mac."),
            ("/connect school ~/Desktop/school", "Your school folder, with a folder per term in it, such as Fall2026."),
            ("/school", "Your courses by term, and the documents changed last. Only names and dates are read."),
            ("/connect granola", "Meeting notes. Asks for a key, invisibly. Granola gives keys on its Business plan."),
            ("/notes", "Your notes of the last 30 days. /notes and an ID opens the summary."),
        ],
        [
            "Tokens and sign-ins stay in your Mac's Keychain. What is read goes to no model, except with requests in your own words, /ask --personal, /harvest and /todo auto.",
            "Canvas cannot see work handed in elsewhere, such as on Gradescope. Retep marks it.",
            "To drop such an item from the list, tick it off in the to-do list on your Canvas dashboard.",
            "A school may not allow connecting its accounts. Google then says so, and nothing changes.",
            "Connected Google before Retep could open mail? Sign in again: /connect google <address>",
            "Instinct has no way in for other programs. Mail and events it makes in Google show here.",
            "Gradescope and Pensieve have no way in for students, and their terms forbid bots.",
            "Gradescope mails a confirmation for many submissions. With Gmail connected, Retep shows it.",
            "Never paste a token or password into a task: tasks are stored, and sent to the agent.",
        ],
    ),
    "phone": Topic(
        "FROM YOUR PHONE",
        "Built, but not tried with a real phone yet. Both are off until you turn them on.",
        [
            ("/inbox on", "Take jobs from a folder in iCloud Drive. Explains and asks first."),
            ("/awake on", "Keep the Mac awake on power, and while a job runs."),
        ],
        ["The steps for the phone itself are in docs/phone.md."],
    ),
    "around": Topic(
        "GETTING AROUND",
        "Everything also works in the shell: retep status, retep jobs. There, quote the task.",
        [
            ("/", "See the commands while you type. Tab completes."),
            ("/guide folders", "One part of this guide. /guide alone lists them, and /guide all shows everything."),
            ("/help run", "What one command takes, with examples. /help alone lists all commands."),
            ("/home", "Clear the screen and show the overview."),
            ("/banner ~/Pictures/me.png", "Your own picture at the top. Only a small copy is kept, on this Mac."),
            ("/banner off", "The turtle again."),
            ("/doctor", "Check the installation."),
            ("/quit", "Leave. Retep and its jobs keep running."),
        ],
        [],
    ),
}

START = "today"  # the topic to begin with
# The others, as /guide lists them.
MORE = {
    "todo": "Keep a to-do list that sorts itself",
    "goals": "Follow habits, yearly goals and resolutions",
    "status": "See your projects, pull requests, agents and plans",
    "jobs": "Give an agent a job, and leave notes for agents",
    "track": "Follow jobs, review what they did, answer them",
    "folders": "Choose where Retep looks for projects",
    "connect": "Canvas, Gmail, Calendar, Granola and school files",
    "phone": "Send jobs from your phone",
    "around": "Get around in the interface",
}

# Every command, by what it is for, as /help lists them.
GROUPS: dict[str, list[str]] = {
    "YOUR DAY": ["morning", "today", "plan", "week", "do", "last", "ask", "work", "later", "todo", "triage", "goals", "harvest", "calendar", "prepare", "mail", "assignments", "school", "notes"],
    "YOUR PROJECTS": ["status", "back", "quiet", "projects", "github", "folders"],
    "AGENTS AND JOBS": [
        "run", "night", "jobs", "watch", "review", "logs", "resume", "approve", "stop", "learn", "remember", "forget",
        "context", "agents", "sessions", "handoff", "usage", "scoreboard", "skydive",
    ],
    "SETTINGS": ["init", "connect", "eli5", "notify", "inbox", "awake", "banner", "doctor", "daemon"],
    "GETTING AROUND": ["guide", "help"],
}  # fmt: skip


def render_help(about: dict[str, str]) -> RenderableType:
    """List every command below what it is for. about holds what each does."""
    parts = []
    width = max(len(name) for name in about) + 1
    for title, names in GROUPS.items():
        table = Table.grid(padding=(0, 2))
        table.add_column(width=width, no_wrap=True)
        table.add_column()
        for name in names:
            table.add_row(Text("/" + name, style=COMMAND_STYLE), Text(about[name]))
        parts.extend([Text("\n" + title, style="bold"), Padding(table, (0, 0, 0, 2))])
    parts.append(Text("\nIn the interface also: /home shows the overview again, and /quit leaves.", style="dim"))
    parts.append(Text("One of them, with examples: /help run · In the shell: retep help run", style="dim"))
    return Group(*parts)


def render_command_help(name: str, about: str) -> RenderableType:
    """Say what one command does, with the guide's examples of it."""
    parts = [Text("/" + name, style=COMMAND_STYLE), Text(about)]
    for topic in TOPICS.values():
        for example, meaning in topic.examples:
            if example.split()[0] == "/" + name:
                parts.append(Padding(Text("\n" + example, style=COMMAND_STYLE), (0, 0, 0, 2)))
                parts.append(Padding(Text(meaning), (0, 0, 0, 4)))
    return Group(*parts)


def render_contents() -> RenderableType:
    """Lay out how to begin, and then what each other topic is about."""
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column()
    for name, about in MORE.items():
        table.add_row(Text("/guide " + name, style=COMMAND_STYLE), Text(about))
    end = Text("Everything at once: /guide all · In the shell: retep guide todo", style="dim")
    return Group(render_guide([START]), Text("\nMORE", style="bold"), Padding(table, (0, 0, 1, 2)), end)


def render_guide(names: list[str]) -> RenderableType:
    """Lay out the named topics, with each explanation below its example."""
    parts = []
    for name in names:
        topic = TOPICS[name]
        parts.append(Text("\n" + topic.title, style="bold"))
        parts.append(Text(topic.intro, style="dim"))
        for example, meaning in topic.examples:
            parts.append(Text(""))
            parts.append(Padding(Text(example, style=COMMAND_STYLE), (0, 0, 0, 2)))
            parts.append(Padding(Text(meaning), (0, 0, 0, 4)))
        if topic.notes:
            parts.append(Text(""))
        for note in topic.notes:
            parts.append(Padding(Text(note, style="dim"), (0, 0, 0, 2)))
    return Group(*parts)
