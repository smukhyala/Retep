# `/watch` and ELI5: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One terminal view shows a job's plain recap, diagram, agents and tokens, live and afterwards.

**Architecture:** Reports gain ELI5 fields. The runner stores each attempt's tokens as it follows it. The daemon turns a job into one snapshot, a pure function lays the snapshot out, and `/watch` redraws it. Everything works for single-agent jobs here, and plan 7 only adds agents to the snapshot.

**Tech Stack:** As plan 5.

**Spec:** `docs/superpowers/specs/2026-12-28-agent-team-design.md`, Part 2.

## Global Constraints

Those of plan 5. In addition:

- The number shown is new tokens: input not read from cache, plus output.
- While a job runs, no model writes the recap.
- Under 80 columns, or with more than four workers, the diagram is a tree.

## Review Focus

- Jobs from before this change have reports without the new fields and attempts without tokens: they open, and show their summary and "not counted". (Tasks 1, 4)
- Codex's session file is missing, moved or in a new format: the job goes on, and the number comes at the end. (Task 2)
- An agent writes control characters, very long words or an empty `eli5`: the layout holds, and the summary stands in for an empty text. (Tasks 1, 5)
- The window is resized, or the daemon restarts, while `/watch` is open: it lays itself out again, and goes on once the daemon answers. (Task 6)
- `/watch` runs without a terminal, as in a pipe: it prints one view and ends. (Task 6)

---

### Task 1: Reports that explain themselves

**Files:**
- Create: `src/retep/eli5.py`
- Modify: `src/retep/models.py` (`Report`), `src/retep/agents/base.py` (`REPORT_SCHEMA`, `RULES`), `src/retep/agents/output.py` (`parse_report`)
- Test: `tests/test_agents_base.py`, `tests/test_job_pieces.py`, `tests/test_jobstore.py`, `tests/test_eli5.py`

**Interfaces:**
- Produces:
  - `Report` gains `did: str = ""`, `eli5: str = ""`, `decisions: list[dict] = field(default_factory=list)` (each `{"what": str, "why": str}`), `result: dict | None = None` (used by plan 7)
  - `base.report_schema(result: dict | None = None) -> dict`: the schema, with a `result` property only when one is given. `REPORT_SCHEMA = report_schema()`
  - `eli5.RULES: str`, part of what every agent is told
  - `eli5.told(report: dict, simple: bool) -> str`: the text to show first. It is `eli5` if `simple` and there is one, or else `summary`

- [ ] **Step 1: Write the failing tests**

```python
NEW = {"outcome": "done", "summary": "Awaited flush().", "requested_profile": None, "reason": None,
       "did": "Fixed the export", "eli5": "It saves every picture now.",
       "decisions": [{"what": "Wait for the last picture", "why": "It got lost before."}]}

def test_a_report_with_an_explanation_is_read():
    report = parse_report(dict(NEW))
    assert (report.did, report.eli5) == ("Fixed the export", "It saves every picture now.")
    assert report.decisions == NEW["decisions"]

def test_a_report_of_the_old_form_is_still_read(): ...     # the four old fields -> did == "" and decisions == []
def test_a_long_label_is_cut_to_five_words(): ...          # "one two three four five six" -> "one two three four five"
def test_only_five_decisions_are_kept(): ...
def test_a_decision_without_a_reason_makes_the_report_invalid(): ...   # None
def test_secrets_are_redacted_in_every_new_field(): ...
def test_a_stored_report_from_before_opens(jobs): ...      # a row whose report JSON has four fields
def test_every_object_in_the_schema_is_strict(): ...       # each has additionalProperties False and all its properties required
def test_the_rules_reach_the_agent():
    assert eli5.RULES in base.build_prompt("x", make_project(Path("/app")), [])
def test_the_summary_stands_in_for_a_missing_explanation():
    assert eli5.told({"eli5": " ", "summary": "S"}, True) == "S"
    assert eli5.told({"eli5": "E", "summary": "S"}, False) == "S"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_eli5.py tests/test_agents_base.py tests/test_job_pieces.py tests/test_jobstore.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** `RULES`, word for word:

```
Explain your work twice. summary is for an engineer. did, eli5 and decisions are for the person who
asked, as if they were five years old:
- did: at most five words that say what you did, such as "Fixed the export".
- eli5: one to four short sentences. Say what was wrong or missing, what is different now, and why it
  matters to them. Use everyday words. Compare it with something from daily life where that helps.
  Name no files or functions unless they need them to do something.
- decisions: at most five choices you made that they might have made differently, each with what and
  why, in the same words. Leave the list empty if there were none.
Say what is broken, risky or untested as plainly as what works. Never leave out a problem to keep it
simple.
```

- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat: have every agent explain its work in plain words`

### Task 2: Tokens per attempt

**Files:**
- Create: `src/retep/tokens.py`
- Modify: `src/retep/schema.py` (append a migration), `src/retep/models.py` (`Attempt`), `src/retep/agents/base.py`, `src/retep/agents/codex.py`, `src/retep/agents/claude.py`, `src/retep/runner.py`, `tests/fake_agent.py`
- Test: `tests/test_tokens.py`, `tests/test_codex_agent.py`, `tests/test_claude_agent.py`, `tests/test_runner.py`, `tests/test_upgrade.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) tokens.Tokens: new: int = 0; cached: int = 0`
  - `tokens.add(counts: list[Tokens]) -> Tokens`, `tokens.minus(total: Tokens, earlier: Tokens) -> Tokens` (never below 0)
  - `tokens.short(number: int) -> str`: `0`, `950`, `64k`, `1.2M`
  - `Agent.tokens(self, output: Path, session_id: str | None, ended: bool) -> Tokens | None`: what the vendor reports for this output. Default `None`
  - `Agent.counts_whole_session: bool = False`; `True` for Codex
  - `Attempt.new_tokens: int | None = None`, `Attempt.cached_tokens: int | None = None`, with columns of these names

- [ ] **Step 1: Write the failing tests**, with lines copied from real output and stripped of content:

```python
def test_codex_counts_a_resumed_session_once(...):
    # session file totals: attempt 1 input 99070, cached 75877, output 627
    #                      attempt 2 input 199438, cached 173734, output 1398
    # attempt 1 -> new 23820, cached 75877
    # attempt 2 -> new 3282,  cached 97857

def test_codex_reads_the_latest_count_while_it_runs(...):      # the last token_count line of the session file
def test_without_a_session_file_codex_counts_at_the_end(...):  # None while running; from turn.completed once ended
def test_claude_counts_each_message_once(...):
    # one message ID on three lines, input 2, cache_creation 56733, cache_read 20701, output 565
    # -> new 57300, cached 20701
def test_claudes_final_result_replaces_the_running_count(...):
@pytest.mark.parametrize("number, text", [(0, "0"), (950, "950"), (1000, "1k"), (63_800, "64k"), (999_600, "1M"), (1_240_000, "1.2M")])
def test_short(number, text): ...

def test_the_runner_stores_tokens_while_a_job_runs(running):   # "fake:wait" -> new_tokens == 15 before release()
def test_a_reader_that_fails_does_not_hurt_the_job(running, monkeypatch):   # tokens() raises -> succeeded, new_tokens is None
```

- [ ] **Step 2: Run** `uv run pytest tests/test_tokens.py -q`. Expected: import error.
- [ ] **Step 3: Implement.** The runner asks at most every 3 seconds per attempt, and once at the end. For an agent with `counts_whole_session`, it takes off the total at the end of the session's earlier attempts, which is the sum of their stored counts. Codex's file is found as `$CODEX_HOME or ~/.codex` + `/sessions/**/rollout-*<session>.jsonl`, looked up once per attempt and read from its end. Usage events stay as they are. The fake agent reports 10 in, 5 out as soon as it starts.
- [ ] **Step 4: Run** `uv run pytest tests/test_tokens.py tests/test_codex_agent.py tests/test_claude_agent.py tests/test_runner.py tests/test_fake_agent.py tests/test_schema.py tests/test_upgrade.py -q`. Expected: pass.
- [ ] **Step 5: Check with real files,** reading only: the totals for job `e8a40d` equal its session file's last line. Then **commit** `feat: count each agent's tokens as it works`

### Task 3: The ELI5 setting

**Files:**
- Modify: `src/retep/config.py` (`eli5: bool = True`), `src/retep/phoneroutes.py` and `src/retep/phonecommands.py` (beside `notify`), `src/retep/jobroutes.py`, `src/retep/jobrender.py`, `src/retep/review.py`, `src/retep/livestate.py`, `src/retep/commands.py`, `src/retep/guide.py`, `src/retep/completion.py`, `README.md`
- Test: `tests/test_config.py`, `tests/test_jobrender.py`, `tests/test_phonecommands.py`, `tests/test_jobs_interface.py`

**Interfaces:**
- Consumes: `eli5.told`
- Produces: `GET /eli5` → `{"on": bool}`, `POST /eli5` with `{"on": bool}`; every `Job` the daemon sends has `"simple": bool`, the setting now

- [ ] **Step 1: Write the failing tests**

```python
def test_a_job_opens_with_its_explanation(...):
    # simple True: "In short" with the eli5 text, "Decisions" with "Wait for the last picture. It got lost before.",
    # then "In detail" with the summary
def test_with_eli5_off_the_summary_comes_first(...):       # "Report", then "In short"
def test_an_old_report_shows_only_its_summary(...):        # no "In short", no "Decisions"
def test_the_line_for_an_ended_job_says_what_was_done(...):
    # "Job 7f3a01 succeeded · app · Fixed the export   /review 7f3a01"; the task instead when did is empty
def test_eli5_off_and_on(...):                             # saved in config.toml, applied at once, bare /eli5 says which
```

- [ ] **Step 2: Run** those files. Expected: the new tests fail.
- [ ] **Step 3: Implement.** The words printed by the command: `Results are explained simply. The technical version first: retep eli5 off` and `Results start with the technical version. Simple first: retep eli5 on`.
- [ ] **Step 4: Run** `uv run pytest tests/test_config.py tests/test_jobrender.py tests/test_phonecommands.py tests/test_jobs_interface.py tests/test_guide.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `feat: show results simply first, with a switch`

### Task 4: One snapshot of a job

**Files:**
- Create: `src/retep/snapshot.py`
- Modify: `src/retep/jobroutes.py`
- Test: `tests/test_snapshot.py`, `tests/test_jobroutes.py`

**Interfaces:**
- Produces: `snapshot.build(job: Job, members: list[Member], limit: int | None, simple: bool, now: float) -> dict`, with
  `@dataclass Member: job: Job; attempts: list[Attempt]; name: str; doing: str; about: str`, and `GET /jobs/{id}/watch`, which returns it:

```
{"id", "project_name", "state", "headline", "recap",
 "started_at": float, "finished_at": float | null,
 "agents": [{"id", "name", "role": str | null, "piece": int | null, "agent",
             "state": "waiting" | "working" | "done" | "failed" | "needs_you",
             "label", "about", "decisions": [{"what", "why"}], "summary",
             "new_tokens": int | null, "cached_tokens": int | null, "fix": int}],
 "links": [[from id, to id]],
 "tokens": {"new": int, "by_agent": {agent: int}, "limit": int | null, "complete": bool},
 "next": {"words", "command"} | null}
```

For a single-agent job the one member is named "Agent", `label` is `did` or the task's first line, and `about` is `eli5.told`. The person is not in the list; the layout adds "You". `complete` is false while any count is missing. Plan 7 passes several members.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_running_job(...):      # headline "app · running for 12 minutes", recap "The agent is working on it.", state "working"
def test_a_finished_job(...):     # headline "app · finished in 31 minutes", recap is the eli5 text, next is ("Look at the changes", "review 7f3a01")
def test_a_failed_job_says_why(...):              # recap starts with job.error; state "failed"
def test_a_failed_setup_opens_the_recap(...):     # job.note has "Setup failed: ..." -> it is the recap's first sentence
def test_a_job_from_before_has_no_count(...):     # new_tokens None, complete False
def test_two_attempts_with_two_agents_count_for_each(...):   # by_agent {"codex": 10, "claude": 5}
def test_the_route_answers_for_the_start_of_an_id(...):
```

- [ ] **Step 2: Run** `uv run pytest tests/test_snapshot.py -q`. Expected: import error.
- [ ] **Step 3: Implement** `build` as a pure function, and the route.
- [ ] **Step 4: Run** `uv run pytest tests/test_snapshot.py tests/test_jobroutes.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `feat: describe a job in one snapshot`

### Task 5: The layout

**Files:**
- Create: `src/retep/diagram.py`, `src/retep/watchview.py`
- Test: `tests/test_diagram.py`, `tests/test_watchview.py`

**Interfaces:**
- Produces:
  - `diagram.draw(snapshot: dict, width: int, chosen: str | None) -> Text`: the graph, or the tree if it does not fit
  - `watchview.render(snapshot: dict, plans: list[dict] | None, width: int, chosen: str | None, opened: bool) -> Group`

- [ ] **Step 1: Write the failing tests.** Five agents, as in the spec's sketch. At 80 columns the plain text is exactly:

```
                   ╭──▶ ◐ Worker 1 ──╮
                   │      codex · 64k│
 ● Orchestrator ───┤                 ├──▶ ○ Tester ──▶ ○ Reviewer ──▶ ○ You
   claude · 22k    │                 │      codex        claude
                   ╰──▶ ● Worker 2 ──╯
                          codex · 27k
```

At 60 columns, and with five workers at 120:

```
● Orchestrator  claude  split the job in two  22k
├─◐ Worker 1    codex   fixing the export     64k
├─● Worker 2    codex   rewrote the notes     27k
└─○ Tester      codex   waiting               -
  └─○ Reviewer  claude  waiting               -
```

```python
def test_one_agent(...):                       # " ● Agent ──▶ ○ You" with "codex · 24k" below the name
def test_one_three_and_four_workers(...):      # every line has the same connectors in the same column; none is wider than 80
@pytest.mark.parametrize("width", [60, 80, 120])
def test_no_line_is_wider_than_the_window(width): ...
def test_shapes_say_the_state(...):            # ○ waiting, ◐ working, ● done, ✕ failed, ! needs_you
def test_a_fix_is_named(...):                  # "fix 1 of 2" on that agent
def test_control_characters_and_long_words(...):
def test_the_view_has_its_parts_in_order(...): # headline, recap, diagram, chosen agent, tokens, plans, next command
def test_tokens_line(...):                     # "Used so far: 113k tokens    Claude 22k    Codex 91k"; "Used: ..." once ended; "counting" if not complete
def test_plans_are_for_the_account(...):       # "Left for your whole account: Claude 97%   Codex 98%"
def test_opened_shows_details(...):            # decisions, summary, and "64k new, 210k re-read"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_diagram.py tests/test_watchview.py -q`. Expected: import error.
- [ ] **Step 3: Implement.** `diagram` places cells by column and measures with `rich.cells.cell_len`. Done and working agents use `home.ACCENT`, trouble uses the red and yellow already in `interface.STYLE`, and waiting is dim.
- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat: draw who works on what`

### Task 6: `/watch`

**Files:**
- Create: `src/retep/watchcommand.py`
- Modify: `src/retep/commands.py`, `src/retep/jobcommands.py` (`_print_started`), `src/retep/interface.py` (`_toolbar`), `src/retep/jobroutes.py` (`"new_tokens"` on each `Job`), `src/retep/guide.py`, `src/retep/completion.py`, `README.md`
- Test: `tests/test_watchcommand.py`, `tests/test_interface.py`

**Interfaces:**
- Consumes: `GET /jobs/{id}/watch`, `watchview.render`, `usage.READERS`
- Produces: `watchcommand.run_watch(args: list[str], as_json: bool) -> int`, `watchcommand.newest(jobs: list[dict]) -> dict | None`

- [ ] **Step 1: Write the failing tests**

```python
def test_newest_prefers_a_running_job(): ...               # or else the newest; None without jobs
def test_without_a_terminal_it_prints_once(...):           # exit code 0, no escape codes
def test_json_prints_the_snapshot(...):
def test_keys(...):                                        # with prompt_toolkit's create_pipe_input: right and left choose, Enter opens, q leaves
def test_leaving_keeps_the_last_view_and_the_job(...):     # the view is printed, and no request but GETs was sent
def test_it_stops_by_itself_when_the_job_ends(...):        # the recap is the last thing printed, with the next command
def test_it_goes_on_after_the_daemon_restarts(...):        # DaemonUnavailable twice, then an answer
def test_plans_come_later_and_may_fail(...):               # the view shows without them first; a UsageProblem leaves the line out
def test_the_toolbar_adds_tokens(...):                     # "1 job running · 113k tokens"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_watchcommand.py tests/test_interface.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement** a `prompt_toolkit` `Application` with `full_screen=False` and `erase_when_done=True`, fed by a thread that asks every second. When it ends, the last view is printed once with Rich. Plans are read by another thread, at the start and at the end. `run` now ends with `Watch it: retep watch <id>`.
- [ ] **Step 4: Run** the same command and `tests/test_guide.py tests/test_jobcommands.py`. Expected: pass.
- [ ] **Step 5: Commit** `feat: watch a job in the terminal`
- [ ] **Step 6: Look at it.** Run it on a fake job at 60, 80 and 120 columns, and on the real job `e8a40d`. Then run the full suite, and add decisions W1 to W4 to `docs/decisions.md`: new tokens as the number, Codex's session file, no model for the live recap, ELI5 first.
