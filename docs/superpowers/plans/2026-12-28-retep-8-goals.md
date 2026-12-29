# Goals: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/goals` tracks habits, counts, measures and resolutions in the terminal.

**Architecture:** `goals.py` holds pure rules: reading words and working out progress. `goalstore.py` holds the queries, `goalroutes.py` the daemon's routes, `goalcommands.py` the command and its rendering. `today` and the evening notification ask `goals.py`. Later the reading of words moved to `goalreading.py`.

**Tech Stack:** As the rest of Retep: Python 3.13, SQLite, FastAPI over the Unix socket, Rich.

**Spec:** `docs/superpowers/specs/2026-12-28-goals-design.md`

## Global Constraints
- Explicit loops and plain statements, no `isinstance()`, no new dependency, no network port.
- Never change an entry of `schema.MIGRATIONS`; append one.
- Nothing about goals goes to a model, an agent, `context`, `ask`, the phone or a log.
- Every text shown goes through `render.clean`. Wide characters are measured by cells.
- User-facing text is short and plain, and names the next command. It never scolds.
- The repository is public: tests and documents use made-up goals only.
- Tests give the time; none reads the clock for its result.

## Review Focus
- The week, month and year turn, daylight saving, and a Mac that changes its time zone: an entry stays on the day it was made for. (Task 1)
- A pasted list with numbers, bullets, blank lines and Windows line ends. (Task 1)
- A target of 0, a measure that starts at its target or beyond it, a decimal comma, `1,000`. (Task 1)
- Two goals with the same word in their titles. (Task 2)
- No goals at all: `today` and the evening say nothing about them. (Task 3)

### Task 1: Rules and storage
**Files:** Create `src/retep/goals.py`, `src/retep/goalstore.py`; modify `src/retep/schema.py`; test `tests/test_goals.py`, `tests/test_goalstore.py`, `tests/test_upgrade.py`

**Interfaces, produced:**
- `goals.parse(text: str, today: date) -> list[dict]`: each `{"title", "kind": "habit"|"count"|"measure"|"steps", "target": float|None, "unit": str, "due": date|None, "steps": [str]}`. For a habit, target is days a week, 1 to 7
- `goals.understood(goal: dict, today: date) -> str`: one line, such as `Read 20 books · 20 books by 31 Dec 2027 · about 2 a month`
- `goals.progress(goal: dict, entries: list[dict], steps: list[dict], today: date) -> dict`: `{"state": "on_pace"|"behind"|"ahead"|"met"|"open"|"unstarted", "value", "target", "fraction": 0..1|None, "week": [bool|None]*7 (None for days to come), "done_this_week", "streak", "streak_unit": "days"|"weeks", "behind": float, "needs": str, "next_step": str|None, "needs_today": bool}`
- `goals.find(items: list[dict], words: str) -> list[dict]`: by number or by words of the title
- `GoalStore(path, read_only=False)`: `goals(state="active")`, `add(goal, now)`, `edit(id, goal)`, `entries(id)`, `log(id, day, value, now) -> dict | None` (None if a habit has that day), `undo(now) -> dict | None`, `add_step`, `finish_step`, `move(id, state, now)` with `"active"|"done"|"dropped"`
- Tables `goals`, `goal_entries` (day as `YYYY-MM-DD`), `goal_steps`

- [ ] **Step 1: Failing tests.** At least, with today 2026-12-28:

| Words | Result |
|---|---|
| `Swim 3x a week`, `Swim 3 times a week`, `3 swims per week`, `Swim 3x/week` | habit, 3 |
| `Practice piano daily`, `every day` | habit, 7 |
| `1. Read 20 books by end of year` | count 20 "books", due 2027-12-31 |
| `Row 500 km` | count 500 "km", due 2027-12-31 |
| `Get to 70 kg by 3/1`, `Reach 70 kg by March 1` | measure 70 "kg", due 2027-03-01 |
| `Save 5,000 dollars` | count 5000 |
| `Tidy the shed (shelves, tools, paint tins, etc.)` | steps "shelves", "tools", "paint tins" |
| `Plan the 2029 family reunion`, `Donate the old sofa to a shelter` | steps, none; title whole, no target of 2029 |
| `Swim 9x a week` | not a habit of 9: says that a week has seven days |

  And: pace on the first, a middle and the last day; streaks over a missed day, over the current unfinished week, and over a year's turn; `needs_today` for a habit of 3 with 1 done on Friday, Saturday and Sunday.
- [ ] **Step 2:** run them, see them fail. **Step 3:** implement. **Step 4:** run `uv run pytest tests/test_goals.py tests/test_goalstore.py tests/test_upgrade.py tests/test_store.py -q`. **Step 5:** commit `feat: keep goals and work out how they stand`

### Task 2: `/goals`
**Files:** Create `src/retep/goalroutes.py`, `src/retep/goalcommands.py`; modify `src/retep/daemon.py`, `src/retep/commands.py`, `src/retep/completion.py`, `src/retep/guide.py`, `README.md`; test `tests/test_goalroutes.py`, `tests/test_goalcommands.py`

**Interfaces:** `GET /goals?all=` → `{"goals": [goal with "progress", "steps"]}`, `GET /goals/{id}` with `"entries"`, `POST /goals` (`{"text"}`, and with `"save": false` only what was understood), `POST /goals/{id}/log|step|edit|move`, `POST /goals/undo`; `goalcommands.run_goals(args, as_json) -> int`, `goalcommands.render_goals(answer, now) -> Group`

- [ ] **Step 1: Failing tests:** the picture in the spec at 80 columns, exactly; 60 and 40 columns without a line wider than the window; every command of the spec; a pasted list of four lines asked about once and saved with Enter, not saved with n; no terminal: `add` saves and says how it was understood; two goals that fit ask which; logging twice; a day in the future is refused; `goals` without goals explains how to start, with two examples; `--json`; control characters in a title.
- [ ] **Steps 2 to 4** as in Task 1, with the neighbours' tests (`test_commands`, `test_completion`, `test_guide`, `test_interface`, `test_daemon`, as far as they exist). **Step 5:** commit `feat: track goals, habits and resolutions`

### Task 3: Today, the evening, and who never sees them
**Files:** Modify `src/retep/today.py`, `src/retep/evening.py`, `src/retep/daemon.py`, `README.md`, `docs/decisions.md`; test `tests/test_today.py`, `tests/test_evening.py`, `tests/test_goals_private.py`

- [ ] **Step 1: Failing tests:** `today` shows at most three lines in a section GOALS, and none without goals or if they cannot be read; the evening names habits that need today and are not logged, alone or with what is due, still once a day and never with `notify off`; a goal with a marker word appears in no prompt of `ask` (also `--personal`), `status --explain`, `work`, a job, `context`, a result file for the phone, or the daemon's log.
- [ ] **Steps 2 to 4** as above, with `tests/test_notifier.py`, `test_home.py` and `test_context.py`, as far as they exist. **Step 5:** add decisions G1 to G5 for the calls in the spec, and commit `feat: remind of goals in today and the evening`
