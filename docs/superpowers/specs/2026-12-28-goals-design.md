# Goals, habits and resolutions

Status: approved on 28 December 2026, as sketched. Calls marked **(call)** were made while writing.

## Why
The person wants to see how they stand with habits, yearly goals and resolutions, in the place they open every day. `todo` is for things that are done once.

**Goals:** add a goal in one's own words, also a whole pasted list. Log progress in a few keystrokes. See at a glance what is on pace, what is behind and what it takes. Be reminded only where that helps.
**Non-goals:** logging by itself from other sources, sharing, charts, reminders at chosen hours.
**Anti-goals:** a missed day that wipes out history, scolding, a goal that reaches a model or an agent.

## Approaches
1. **An area of its own, with its own tables (chosen).** Progress over months has little in common with an item that is ticked off once.
2. Repeating to-dos. Less code, but it cannot hold numbers, and a missed habit would pile up as late work.
3. A text file. Simple, but nothing can remind or work out a pace.

## Four kinds
The sketch had three. A value that goes up or down to a target needs its own **(call)**.

| Kind | Example | Progress |
|---|---|---|
| habit | `Swim 3x a week` | days logged this week, Monday to Sunday; weeks in a row, or days for a daily one |
| count | `Read 20 books by end of year` | the sum of what was logged, against an even pace |
| measure | `Get to 70 kg by 3/1` | the last value, against the way from the first value to the target |
| steps | `Learn piano (scales, one sonata)` | steps done, and the next one. Without steps it is simply open or done |

## What it looks like
```
GOALS                                    Mon 28 Dec
Habits
  1  Swim            ■ ■ □ ■ □ □ ·   3 of 4 this week
  2  Piano practice  ■ ■ ■ ■ ■ ■ ·   6 days in a row
Progress
  3  Read 24 books        ━━━━━━──────  11 of 24 · 2 behind · 2 a month gets you there
  4  Get to 70 kg         ━━━─────────  74 kg, from 76 · on pace
Resolutions
  5  Learn piano          1 of 3 · next: one sonata

Log: goals done swim, goals log books 1
```

## Commands
- `goals`, `goals all` (with finished and dropped ones), `goals <goal>` for its history
- `goals add <words>`: says how it was understood, and Enter saves it. Several lines, numbered or not, are several goals
- `goals done <goal> [day]`, `goals log <goal> <number> [day]`, `goals undo` for the last entry, finished step, or goal finished, dropped or opened. It never reaches past a change that it cannot take back
- `goals step <goal> <words>` adds a step, `goals done <goal> <step>` finishes it
- `goals edit <goal> <words>` keeps the history, `goals drop <goal>` keeps it too
- A goal is named by its number or by words of its title. If several fit, it asks

## Rules
- **Reading the words uses fixed rules and no model (call).** What is not understood becomes a goal with steps, never an error.
- `by 5/1` is the next such day. "By end of year" in December means the coming year; the line shown before saving says the date **(call)**. A count without a date runs to the same end of year **(call)**.
- A habit counts a day once. Logging it twice says so.
- An entry can be for today or the last 31 days, not for a day to come. The day is the Mac's own.
- "Behind" is told only when it is a whole unit or more, and at least what an even pace has in one period of the rate that is shown (a week's worth for "10 a week"), and in a week while the due day is a week or more away, with what gets the person there. A habit that can no longer be met this week is not counted down; it starts afresh on Monday.
- The first value logged for a measure is where it starts. Until then it says `Where are you now? goals log <goal> <number>`.
- `today` shows a GOALS section of at most three lines: habits that need today to be met this week, then what is behind. Nothing of it goes into DO FIRST **(call)**.
- The one evening notification adds habits that need today and are not logged. It is still one a day, and off until `notify on`.
- *Changed on 31 December 2026: they go to a model when the person asks something in their own words. See G6 in the decisions.* Goals and entries never go to a model, an agent, `context`, `ask`, the phone or a log **(call)**.
