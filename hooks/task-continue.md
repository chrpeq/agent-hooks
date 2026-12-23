# task-continue — finish the task before ending the turn

A Stop hook. When the session was asked to execute a task record and the record still has open checklist items that nobody parked, it refuses the turn-end and tells the agent which items remain.

## Why

The rule it enforces was already written down: the owner's request to execute a task authorises its whole requested scope, so the agent should not stop mid-phase to report progress or ask for another go. Agents kept doing it anyway. A rule the agent may or may not apply at the moment it decides to stop is weak; a Stop hook applies it at that moment. On its first live day the hook blocked a session that had only been asked to create and tidy a task file, which led to the execution-authority rule below. A later false block, after an owner asked for Phase A only, led to phase scoping.

## When it engages

On the main-agent `Stop` event only, and only for an active-lane record: a direct child `.md` of `<workspace>/<control_dir>/<lane>/` (defaults `.agent` and `tasks`/`fixes`), where `<workspace>` is the nearest folder at or above the session cwd that holds `<control_dir>`. Records named in a prompt are found by absolute path, or by bare basename (`record_basename_pattern`) in the workspace lanes and `extra_lane_dirs`. Everything is judged within the **current owner turn**: everything after the latest real owner prompt. A record is engaged when one of these holds:

- **tick** — a tool call in this turn completed an item in the record itself: a Claude `Edit`/`MultiEdit` that turns an unticked box into a ticked one, a whole-file `Write` containing `- [x]`, a Codex patch section for the record that removes an unticked line and adds a ticked one, or a shell/exec call that names the record, contains `- [x]` and writes (`.replace(`, `sed -i`, redirection, `tee`, `apply_patch`). Editing the note on an already-done line is not a tick.
- **prompt** — the latest owner prompt is an execution request that names the record. Its first line starts with an execution word (execute, complete, continue, finish, implement, proceed, resume, do, go, run, start, build, carry on, keep going, or a configured `exec_codes` shorthand) after optional filler (please, ok, now …), or ends with an `exec_codes` shorthand. A question mark, a negation ("do not", "don't", "read-only", "no changes") or a review cue (review, advise, explain, what, why, how, "do you", or a configured `non_exec_codes` shorthand) disqualifies it. "Do not stop" never counts as a negation.
- **resume** — the latest prompt's first line leads with a continuation word (continue, carry on, keep going, proceed, resume, go on, or a `continue_codes` shorthand), is not a question, and the record was ticked in an earlier turn.

**Execution authority.** A tick or resume engages only when an owner prompt in this session asked to execute that record, or this session created the record and an owner go or continuation came in that turn or later. A housekeeping tick in a record nobody asked this session to execute does not engage. Side questions, review briefs and notes files that quote a tick do not engage. Messages a client injects as user-role text (Stop hook feedback, Codex `<hook_prompt>`, task notifications, system reminders) are not owner prompts; owner messages queued during a running Claude turn are.

**Antigravity.** Its Stop payload carries the latest prompt (`lastUserInput`) but its transcript schema is undocumented, so only the **prompt** trigger can engage there. A termination other than `model_stop` (an error, the step limit) is not an early stop and is allowed.

## What it counts

Open items are the unchecked lines under a checklist heading (`checklist_headings`); `## Final Checklist Snapshot` and other sections are ignored. Headings match with or without one leading icon token that starts with a non-ASCII character (`## 📋 Task Checklist`). An open item is **covered** when its text carries a cover marker (`Parked:`, `Blocked:`, `Moved:` by default), or when a well-formed unanswered row of the `## Deferred Issue Log` table names its item ID. The Answer column is found by its header, the row must have exactly the header's number of cells, and an Answer cell counts as unanswered when it is one of `open_answers`. A table without an Answer header, or a malformed row, covers nothing, so an answer appended as an extra cell cannot leave work looking covered.

When the owner explicitly requests one phase of a named record (`complete - phase A of: <record>`), only that phase's item IDs (`A.1`, `A.2` …) are evaluated; unnumbered items stay in scope. Ambiguous, multiple-phase and whole-task requests keep whole-task counting.

## Decision

**Table-1 Results**

| Class | Decision | When |
|---|---|---|
| `uncovered` | block | open items without cover remain |
| `broad-coverage` | block once per owner turn | three or more items are covered by the same `Q<n>` blocker: the agent is asked to check each dependency and continue independent work; the next stop is allowed (`coverage-reminded`) |
| `complete`, `covered`, `phase-complete` | allow | nothing uncovered remains (in the requested phase) |
| `owner-stop` | allow | the latest prompt's first line is a stop cue: starts with stop, pause, hold, halt, wait or a `stop_codes` shorthand; contains "stop/pause/hold here/there/now/for now/for today"; ends with stop/pause/halt; or mentions plan mode |
| `background` | allow | Claude reports `background_tasks` or `session_crons`, or Antigravity reports `fullyIdle: false` |
| `plan` | allow | the session is in plan mode |
| `stalled` | allow | `stall_limit` (3) consecutive refusals in one owner turn produced no progress; the last refusal says so |
| `fail-open` | allow | any error, a missing transcript or the `budget_seconds` (25 s) budget running out |

A block is `{"decision":"block","reason":"[task-continue] …"}` for Claude Code and Codex and `{"decision":"continue","reason":…}` for Antigravity. The reason lists up to five uncovered items per record and tells the agent to continue, or to record a genuinely reserved decision or residual blocker with a cover marker. Claude Code shows each refusal as "Stop hook error occurred", its generic label for a blocking Stop hook; the reason reaches the model as Stop hook feedback and the turn continues. Claude Code also ends the turn itself after 8 consecutive blocks without a tool call (as recorded when the hook was built), which bounds the hook independently of the stall cap.

## Measurement

Every engaged decision and every fail-open is appended to `<state_dir>/task-continue/events.jsonl`: time, client, hashed session, decision, class and, per record, its path, open, covered and uncovered counts and trigger. No prompt, message or item text is logged.

```
python3 hooks/task-continue.py --report [days]    # per-day decision counts and the most refused records
python3 hooks/task-continue.py --check <record>   # what the hook sees in one record
```

## Configuration

`[task_continue]` in the configuration file: `control_dir`, `lanes`, `extra_lane_dirs`, `record_basename_pattern`, `excluded_names`, `checklist_headings`, `deferred_heading`, `open_answers`, `cover_markers`, `exec_codes`, `continue_codes`, `stop_codes`, `non_exec_codes`, `mark`, `stall_limit`, `budget_seconds`, `rule_reference` (the sentence the refusal cites). Defaults and comments: `agent-hooks.example.toml`.

## Test

`python3 tests/test-task-continue.py`: Claude, Codex and Antigravity Stop payloads; each trigger; every allow class; markers and Deferred Issue Log rows; phase-limited versus whole-task requests; the stall cap and progress reset; the configured vocabulary; budget and configuration failures; `--report` and `--check`.
