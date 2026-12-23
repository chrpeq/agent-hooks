# agent-hooks

Policy hooks for AI coding agents (Claude Code, Codex CLI and Google Antigravity) on one shared library that normalises the three clients' hook payloads, splits shell command lines quote-aware, and fails open or closed by explicit choice per hook. Standard-library Python, configured by one TOML file, with a fixture suite per hook.

These hooks were built to run the author's own Linux workstation, where several agents work across many projects under one set of working rules.

## The problem

Agent instructions ("never edit the shell rc files", "read the document standard before writing a report", "finish the task you were asked to execute", "look the fault up before changing a rule") are prose the agent may or may not apply at the moment that matters. Each rule here kept being broken after it was written down, so each became a hook that applies it at the moment of action: before the tool call, after the write, or when the agent tries to end its turn.

**Table-1 Hooks**

| Hook | Event | What it enforces | On its own error |
|---|---|---|---|
| [task-continue](hooks/task-continue.md) | Stop | refuses the turn-end while the task record the agent was asked to execute has open items that nobody parked | fail open |
| [report-std-guard](hooks/report-std-guard.md) | PreToolUse | denies report and controlled-document work until the session has provably read the document standard | fail open |
| [shell-rc-guard](hooks/shell-rc-guard.md) | PreToolUse | denies direct AI writes to the shell rc files in the file tools and the common shell forms | fail open |
| [walk-guard](hooks/walk-guard.md) | PreToolUse | denies unbounded recursive walks (`find`, `grep -r`, `rg`, `fd`, `du`, `lsof +D` …) of configured trees | fail open |
| [idea-containment](hooks/idea-containment.md) | PreToolUse | reminds the agent, without blocking, before it creates a new file in a watched tree | fail open |
| [sign-gate-hook](hooks/sign-gate-hook.md) | SessionStart, PostToolUse, Stop | runs a document finalisation gate on every deliverable write; refuses Stop while an owner signature or date is blank | fail closed at Stop on gate and state failures; fail open on unexpected errors |
| [fault-edit-check](hooks/fault-edit-check.md) | PreToolUse, PostToolUse, CLI | an edit of a protected rule, hook or memory file needs a recall receipt proving the fault class was looked up first | fail open |

The fault-edit check is one part of a larger design, the **fault loop**: fault classes, a six-rung control ladder with a mandatory escalation rule, and recall receipts. It is written up in [hooks/fault-loop.md](hooks/fault-loop.md).

## What is different here

The common alternatives are the vendor hook examples and community hook collections, which are mostly single-client, single-event scripts, and pre-commit-style checks on repository files. This package differs in a few specific ways:

- **One payload model for three clients.** `hooklib.normalise()` turns Claude Code, Codex and Antigravity payloads into one `Call` (client, event, tool, cwd, shell line, file writes, search target, session), and the output helpers emit the right decision shape for each client. The Codex shapes were observed natively by driving the real CLI against a loopback fixture model ([tools/codex-native-probe.py](tools/codex-native-probe.py)).
- **A shell splitter that does not trust substrings.** Command lines are split quote-aware into simple commands with their redirections, heredoc bodies and comments are dropped, `cd` is followed for later relative paths, `sh -c` strings are split recursively, and launchers (`sudo`, `env`, `timeout`, `xargs` …) are unwrapped. Text passed to `echo` or `grep` is not mistaken for a command (a string that a shell later executes, through `eval` or a pipe into `bash`, is not followed either; see Known limitations).
- **A Stop guard that reads the conversation, not a flag.** `task-continue` segments the transcript into owner turns, decides whether the owner's latest prompt authorised execution of a specific record, counts that record's uncovered checklist items, and has a stall cap, phase scoping and an event log.
- **An explicit failure contract.** Every hook states whether it fails open or closed, and the contract suite injects failures into every hook to prove it.
- **Fixture suites per hook** that run the real hook script as a subprocess with client-shaped payloads.

It is not a sandbox: a determined agent can write through a script file or a variable-built path that no hook parses. The hooks stop the habitual mistakes that rules alone did not.

## How it works

```
hooks/hookconfig.py   one TOML file → typed, validated settings (defaults for every key)
hooks/hooklib.py      payload normalisation, decision output per client, fail-open runner, shell splitter
hooks/<hook>.py       one policy each; reads its [section] of the config
tools/                reference gate for sign-gate-hook; native Codex probe
tests/                one fixture suite per hook, a hooklib unit suite and a cross-hook contract suite
```

Each client runs the hook as a command, passes the event as JSON on stdin, and reads a decision as JSON on stdout. A hook that has no opinion prints nothing (Claude Code, Codex) or the explicit allowing decision (Antigravity, which requires one). Key decisions and trade-offs:

- **Fail open by default.** A guard that crashes must not stop every session's work, so `hooklib.run()` turns any internal exception into exit 0 with no decision, a stderr line and a record in `<state_dir>/errors.jsonl`. The cost is that a broken guard silently stops guarding; the error log is how that is noticed.
- **Fail closed where the purpose demands it.** `sign-gate-hook` blocks Stop when the gate crashes or returns an invalid report, because "no verdict" must not read as "signed". It still fails open on unexpected errors in its own code, so a bug cannot lock every session.
- **Registration wrapper.** Every hook is registered as `/bin/sh -c 'python3 …/<hook>.py; exit 0'` so that a missing interpreter or file never returns exit 2, which Claude Code treats as a block.
- **Vocabulary is configuration.** Task-record locations, cover markers, operator shorthand, protected paths, guarded roots and every refusal sentence live in the config file, so the code carries no site-specific words.

## Client wire formats

**Table-2 Input: how each client describes a call**

| | Claude Code | Codex CLI | Antigravity |
|---|---|---|---|
| Detected by | no `turn_id`, no `toolCall` | `turn_id` present | `toolCall` object (tool events); `executionNum` / `terminationReason` / `fullyIdle` (Stop) |
| Event name | `hook_event_name` | `hook_event_name` | not sent; implied by the registration (`--event PostToolUse` on the command line for PostToolUse) |
| Session | `session_id`, `transcript_path` | `session_id`, `transcript_path` | `conversationId`, `transcriptPath` (schema undocumented), `lastUserInput` |
| Working directory | `cwd` | `cwd`, or `tool_input.workdir` | `workspacePaths[0]`, or `args.Cwd` |
| Shell call | `Bash` `tool_input.command` | `Bash`/`exec_command`/`shell` `tool_input.command` (string or argv list) or `.cmd` | `run_command` `args.CommandLine` |
| File write | `Write` `content` (whole file); `Edit` `new_string`; `MultiEdit` `edits[].new_string` | `apply_patch` `tool_input.command` = patch envelope (`*** Add/Update/Delete File:`) | `write_to_file` `TargetFile`, `CodeContent`; `replace_file_content` `ReplacementContent` or `ReplacementChunks` |
| Search | `Grep`/`Glob` `path`, `pattern` | (through the shell) | `grep_search` `SearchPath`, `Query` |

Codex reports both direct calls and the tool calls nested inside a code-mode `exec` cell as `Bash` and `apply_patch`, and fires no hook for the cell itself. Antigravity sometimes JSON-encodes a string argument a second time; `hooklib` decodes it.

**Table-3 Output: the decision each client expects**

| Decision | Claude Code | Codex CLI | Antigravity |
|---|---|---|---|
| Allow / no opinion (PreToolUse) | no output | no output | `{"decision":"allow"}` (required) |
| Deny (PreToolUse) | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"…"}}` | same as Claude Code | `{"decision":"deny","reason":"…"}` |
| Add context (PreToolUse) | `hookSpecificOutput.additionalContext` | same | none available; `{"decision":"allow"}` |
| Feedback after a write (PostToolUse) | `{"decision":"block","reason":"…"}` or `hookSpecificOutput.additionalContext` | `additionalContext` only: a `block` makes a code-mode cell throw and abandon its remaining statements | `{}` (no feedback channel) |
| Refuse the turn-end (Stop) | `{"decision":"block","reason":"…"}` | same | `{"decision":"continue","reason":"…"}` |
| Allow the turn-end (Stop) | no output | no output | `{"decision":"stop"}` (any value other than `continue`) |

Antigravity's PreToolUse contract requires a decision: a hook that printed nothing or `{}` was observed being treated as a deny with an empty reason, which is why every Antigravity path, including the fail-open path, prints an explicit decision. The Antigravity Stop shapes follow its published hook documentation and the fixture suites; they have not been verified against a live Antigravity session.

## Fail-open and fail-closed contract

**Table-4 Failure behaviour per hook**

| Hook | Unparseable config, bad stdin or any unexpected exception | Deliberate fail-closed cases |
|---|---|---|
| task-continue | allow the stop; logged (`errors.jsonl`; a budget overrun or evaluation error also as class `fail-open` in its event log) | none: a stall cap (3 refusals without progress) also lets the turn end |
| report-std-guard | allow the call; logged | none (with no transcript to inspect, it denies the first report call per session, or per working directory when the payload has no session id, then passes) |
| shell-rc-guard | allow the call; logged | none |
| walk-guard | allow the call; logged | none |
| idea-containment | no reminder; logged | none (never blocks) |
| sign-gate-hook | no decision; logged | Stop blocks when the gate crashes, cannot start or exits above 1, its report is missing or invalid, classification fails (including a classifier that cannot start or times out), an owned file is missing, or the state directory, lock or set files cannot be kept |
| fault-edit-check | allow the edit; logged | none in hook modes; the `sweep` CLI exits 1 on unreceipted changes |

`tests/test-contract.py` proves the left column for every hook: an unparseable config, a type-valid config that makes the hook raise at run time, and garbage on stdin all give exit 0, no decision (the allowing decision for Antigravity) and a logged reason; with the shared library unimportable every hook mode exits 0 with no output.

## Install and run

Requirements: Python 3.11 or later, for the standard-library `tomllib` module; nothing else. The hooks are scripts, not an installed module, and there is no build step. On Python 3.10 or older the import of `tomllib` at the top of `hooks/hookconfig.py` fails with `ModuleNotFoundError: No module named 'tomllib'`: every hook then exits 0 without acting (so it protects nothing), the two operator commands exit 2 naming the error, and every test suite stops at start-up (simulated by `tests/test-contract.py`; the recorded runs below used Python 3.13.5 only).

Get the files one of three ways: the companion page `https://rpeq.com.au/ai-system/agent-hooks` carries a downloadable archive of this repository; the repository page `https://github.com/chrpeq/agent-hooks` offers the same files under "Code" → "Download ZIP"; or clone it. Unpack or clone to any directory you keep (`/opt/agent-hooks` below is only the example used in `examples/*.json`).

```sh
git clone https://github.com/chrpeq/agent-hooks.git /opt/agent-hooks   # or unpack the archive there
cd /opt/agent-hooks
python3 tests/run-all.py                         # every suite; exit 0 = all pass
mkdir -p ~/.config/agent-hooks
cp examples/config.toml ~/.config/agent-hooks/config.toml   # then edit it
```

Register the hooks with each client, using the examples as a starting point:

- Claude Code: merge [examples/claude-settings.json](examples/claude-settings.json) into `~/.claude/settings.json` (or review it in the `/hooks` menu).
- Codex CLI: merge [examples/codex-hooks.json](examples/codex-hooks.json) into the hooks file your Codex installation reads (for example `~/.codex/hooks.json`).
- Antigravity: merge [examples/antigravity-hooks.json](examples/antigravity-hooks.json) into `~/.gemini/config/hooks.json` or a workspace `.agents/hooks.json`. Antigravity's documented shape differs by event: tool events take `matcher` plus a nested `hooks` list, while `Stop` takes the handler list directly (its matcher is ignored), which is why the two shapes appear in the example.

Every hook is inert until its section of the config enables it (an empty `standard`, `guarded_roots`, `watched_prefix`, `gate` or `sets` means off), except `shell-rc-guard`, which protects `~/.zshrc`, `~/.bashrc` and `/etc/zsh/zshrc` by default, and `task-continue`, which engages only on records in its configured lanes.

## Configuration

One TOML file: `$AGENT_HOOKS_CONFIG`, else `$XDG_CONFIG_HOME/agent-hooks/config.toml` (`~/.config/agent-hooks/config.toml`), else built-in defaults. [agent-hooks.example.toml](agent-hooks.example.toml) lists every key with its default and a comment; [examples/config.toml](examples/config.toml) is a filled-in workstation setup. Unknown sections or keys and wrongly typed values are rejected with a named `ConfigError` (and the hook fails open, logging why).

The tables below list every key the loader accepts (`hooks/hookconfig.py`, `DEFAULTS`), its built-in default and what it does. Paths accept `~`, `$HOME` and `${HOME}`; command argument lists accept `{pkg}` for this package's root. Regular expressions use Python syntax and are best written as TOML literal strings (`'...'`). A list key takes a list of strings. An empty string or empty list where the table says "off" leaves that hook inert.

**Table-5 `[general]`**

| Key | Default | Meaning |
|---|---|---|
| `home` | `""` = `$HOME` | Home directory used to expand `~`, `$HOME` and `${HOME}` in payload paths and in this file |
| `state_dir` | `""` = `$XDG_STATE_HOME/agent-hooks`, else `~/.local/state/agent-hooks` | Where hooks keep state and the error log |
| `error_log` | `true` | Append each internal hook error (every fail-open) to `<state_dir>/errors.jsonl` |

**Table-6 `[task_continue]`**

| Key | Default | Meaning |
|---|---|---|
| `control_dir` | `".agent"` | Workspace folder that holds the record lanes; the workspace is the nearest folder at or above the session cwd that holds it |
| `lanes` | `["tasks", "fixes"]` | Lane folders under `control_dir` whose direct child `.md` files are task records |
| `extra_lane_dirs` | `[]` | Absolute lane directories searched from every workspace |
| `record_basename_pattern` | `'\d{6}-[A-Za-z0-9][A-Za-z0-9._-]*\.md'` | Bare file names a prompt may use to name a record |
| `excluded_names` | `["README.md", "index.md"]` | Lane files that are never records |
| `checklist_headings` | `["Task Checklist", "Fix Checklist", "Checklist"]` | Headings under which checklist items are counted |
| `deferred_heading` | `"Deferred Issue Log"` | Heading of the table whose open rows count as uncovered work |
| `open_answers` | `["", "—", "-", "–", "pending", "open", "tbd", "awaiting"]` | Answer-cell values that mean "unanswered" |
| `cover_markers` | `["Parked", "Blocked", "Moved"]` | A marker on an item (for example `Parked: Q3`) covers it, so it does not block the stop |
| `exec_codes` | `[]` | Operator shorthand that requests execution when a first line starts or ends with it (built-in words already cover execute, complete, continue, finish, implement, proceed, resume, do, go, run, start, build, carry on, keep going) |
| `continue_codes` | `[]` | Shorthand that continues earlier work when a first line starts with it |
| `stop_codes` | `[]` | Shorthand that ends the turn when a first line starts with it (built-in: stop, pause, hold, halt, wait) |
| `non_exec_codes` | `[]` | Shorthand anywhere in the first line that marks a question or review, never execution |
| `mark` | `"[task-continue]"` | Prefix of every refusal reason |
| `stall_limit` | `3` | Refusals without progress in one owner turn before the next stop is allowed |
| `budget_seconds` | `25.0` | Whole-hook time budget, started after the payload is read; exceeding it allows the stop and logs a fail-open |
| `rule_reference` | `"The owner's task request is the go-ahead for its whole requested scope."` | Sentence quoted in the refusal reason |

**Table-7 `[report_std_guard]`**

| Key | Default | Meaning |
|---|---|---|
| `standard` | `""` (off) | Absolute path of the document standard the session must have read |
| `markers` | `[]` | Strings that occur only in the standard; all must appear in one session's tool results. A set `standard` with no markers is a `ConfigError` |
| `exempt_prefixes` | `[]` | Path prefixes that are never report work (the standard's own tree, the document tooling) |
| `report_dirs` | `["report", "reports"]` | A write under one of these path components is report work |
| `doc_extensions` | `[".docx", ".dotx", ".doc", ".odt", ".ott", ".fodt", ".rtf"]` | File extensions that are controlled-document work anywhere |
| `builder_pattern` | `'(^|/)build-?report[^/]*$'` | Regular expression over a written path that marks a report builder |
| `tool_pattern` | `'(build-?report|report-check\.py)'` | Regular expression over a shell command line that marks report tooling |
| `reason` | `"Report or controlled-document work is blocked until this session has read the governing standard {standard}. …"` | Deny reason; `{standard}` is substituted |

**Table-8 `[shell_rc_guard]`**

| Key | Default | Meaning |
|---|---|---|
| `protected` | `["~/.zshrc", "~/.bashrc", "/etc/zsh/zshrc"]` | Files no AI tool may write, in any tool or shell form |
| `reason` | `"Shell rc files are not edited by AI tools; put aliases, functions and environment settings in the include file your shell convention names."` | Deny reason, appended after the detected write |

**Table-9 `[walk_guard]`**

| Key | Default | Meaning |
|---|---|---|
| `guarded_roots` | `[]` (off) | Trees where an unbounded recursive walk is refused |
| `allowed_roots` | `[]` | Subtrees under a guarded root that may be walked (`find` still needs `-maxdepth`) |
| `allowed_patterns` | `[]` | Regular expressions over resolved paths that may be walked (for example dated leaf directories) |
| `registry_file` | `""` | Optional text file naming one more allowed root per line, `#` comments allowed |
| `registry_min_depth` | `2` | Path components below a guarded root a registry root needs, so the root itself never counts |
| `aliases` | `[]` | Other spellings of a guarded root, such as a symlink |
| `require_maxdepth_inside_allowed` | `true` | `find` inside an allowed root still needs `-maxdepth` |
| `reason` | `"Scope the walk to an allowed root and bound find with -maxdepth; never lsof +D a guarded root."` | Deny reason, appended after the detected walk |

**Table-10 `[idea_containment]`**

| Key | Default | Meaning |
|---|---|---|
| `watched_prefix` | `""` (off) | Tree in which a new file triggers the reminder; compared literally and through its real path |
| `text` | `"Before creating a new file here, check that it belongs in this tree and not elsewhere."` | Reminder text added as context (never a block) |

**Table-11 `[sign_gate]`**

| Key | Default | Meaning |
|---|---|---|
| `gate` | `[]` (off) | Argument list of the gate command, run on each gated write and at Stop; it must print the JSON report described in [hooks/sign-gate-hook.md](hooks/sign-gate-hook.md) |
| `classifier` | `[]` | Optional argument list called with `--classify-path FILE --scope ROOT`; prints `{"classification": "authorised"|"report-only"}` |
| `extensions` | `[".pdf", ".md", ".docx", ".html", ".htm", ".txt"]` | Written files with these extensions are candidates for gating |
| `deliverable_dirs` | `["outbox", "report"]` | A written file is gated when one of these is a path component |
| `project_marker` | `""` = any directory | File that marks a project root; Stop is checked only in such a root |
| `state_dir` | `""` = `<general.state_dir>/sign-gate` | Ownership lists and pending sets |
| `owner_kinds` | `["unsigned", "widget", "underscore", "date-blank"]` | Gate finding kinds that block Stop |
| `gate_timeout_seconds` | `150.0` | Gate run time after which Stop is blocked as a gate failure |
| `sign_hint` | `"Sign the owner field with your signing tool, then run the gate again."` | Appended to the Stop refusal |

**Table-12 `[fault_edit_check]`**

| Key | Default | Meaning |
|---|---|---|
| `receipts` | `""` = `<general.state_dir>/fault-loop/receipts.jsonl` | Recall receipts written by the `receipt` command |
| `baseline` | `""` = `<general.state_dir>/fault-loop/edit-baseline.json` | Content baseline used by `sweep` |
| `occurrences` | `""` = `<general.state_dir>/fault-loop/occurrences.jsonl` | Where `accept` records an occurrence |
| `class_key_pattern` | `'\bFC-\d{1,6}\b'` | Regular expression of a fault class key in a change |
| `unreceipted_class` | `"FC-1"` | The class recorded when a protected file changed without a recall |
| `receipt_max_age_hours` | `4.0` | A receipt older than this no longer covers an edit |
| `history_heading` | `"History"` | For `history_only` sets, keys count only in the file's last section with this heading |
| `author_line_pattern` | `'^- (?:[^\x00-\x7f]\S* )?(?:\*\*)?Updated By:(?:\*\*)? (.*)$'` | Regular expression that finds the author line of a record |
| `recall_hint` | `"run your recall command for {path} from this session first (it writes the receipt), then record the class key in the change"` | Appended to the deny reason; `{path}` is substituted |
| `sets` | `[]` (off) | Protected sets, written as `[[fault_edit_check.sets]]` tables with the keys in Table-13 |

**Table-13 Keys of one `[[fault_edit_check.sets]]` table**

| Key | Default | Meaning |
|---|---|---|
| `name` | required | Name of the set, used in reasons and the sweep report |
| `paths` | `[]` | Globs of protected files |
| `hook_configs` | `[]` | Hook registration files whose referenced hook scripts are protected too |
| `rung` | `3` | `2`: denied before the edit without a fresh receipt, and checked after it; `3`: checked after the edit and by `sweep` |
| `history_only` | `false` | The class key is looked for only in the file's history section |

## Example

With `examples/config.toml` as the configuration, a Claude Code call that appends an alias to `~/.zshrc`, and an Antigravity call that walks the guarded mount:

```console
$ export AGENT_HOOKS_CONFIG=examples/config.toml
$ printf '%s' '{"hook_event_name":"PreToolUse","session_id":"demo","cwd":"/","tool_name":"Bash","tool_input":{"command":"echo \"alias ll=ls\" >> ~/.zshrc"}}' | python3 hooks/shell-rc-guard.py
{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"Refused shell write to a shell rc file (redirection >> ~/.zshrc). Aliases, functions and environment settings go only in /etc/zsh/aliases.zsh."}}
$ printf '%s' '{"toolCall":{"name":"run_command","args":{"CommandLine":"find /srv/ntfs -name \"*.pdf\"","Cwd":"/"}},"conversationId":"demo","workspacePaths":["/"]}' | python3 hooks/walk-guard.py
{"decision":"deny","reason":"Refused recursive walk (find /srv/ntfs). On the read-write NTFS mount a recursive read walk writes metadata: scope it to /srv/ntfs/projects and bound find with -maxdepth."}
$ printf '%s' '{"hook_event_name":"PreToolUse","session_id":"demo","cwd":"/","tool_name":"Bash","tool_input":{"command":"ls ~"}}' | python3 hooks/walk-guard.py
$
```

The suites in `tests/` are the fuller examples: each builds its own workspace, transcripts and payloads.

## Tests

```sh
python3 tests/run-all.py              # all suites with a summary line each
python3 tests/test-task-continue.py   # any single suite
```

Each suite runs the real hook scripts as subprocesses in a private temporary directory with its own configuration, and removes the directory afterwards (set `AGENT_HOOKS_TEST_KEEP=1` to keep it). Three PreToolUse suites (shell-rc-guard, walk-guard, idea-containment) also report a timing bound: mean at most 100 ms and maximum at most 300 ms per call, interpreter start included. The bound is reported only, so a slow or loaded machine does not fail the run; set `AGENT_HOOKS_TEST_TIMING=1` to make an exceeded bound fail its suite.

Recorded result, 24 December 2026, Python 3.13.5 on Linux, from a fresh copy of this package in a clean environment (`env -i PATH=/usr/bin:/bin HOME=… python3 tests/run-all.py`): 403 of 403 cases passed in 9 suites, exit 0 (contract 45, fault-edit-check 27, hooklib 33, idea-containment 13, report-std-guard 33, shell-rc-guard 55, sign-gate-hook 34, task-continue 73, walk-guard 90). The three timed suites met their bound: mean / maximum per call 37.5 / 49.8 ms (idea-containment), 38.4 / 53.4 ms (shell-rc-guard), 41.5 / 57.7 ms (walk-guard), against bounds of 100 / 300 ms; the same run with `AGENT_HOOKS_TEST_TIMING=1` also exited 0. On 13 November 2026, against the suites of that date (359 cases), seven defects injected into copies of the package (cover markers never matching, the Antigravity deny shape, owner findings ignored by the sign gate hook, receipts always valid, the runner failing closed, the Antigravity Stop shape, the stall cap removed) were each caught by at least one suite: the failing counts were 68/72, 47/49, 23/27, 17/25, 9/35, 71/72 and 70/72. The same day, nine Stop and PreToolUse probes run from the package (block with uncovered items in each client's shape, a parked marker allowing the stop, an injected exception failing open with a logged reason, a report write denied until the standard was read, and configuration discovery from `~/.config/agent-hooks/config.toml`) gave the documented results.

`tools/codex-native-probe.py` is the client-side proof: it drives an installed Codex CLI against a loopback fixture model and checks that the registered hooks really block. It needs Codex installed with these hooks registered, so it is not part of `run-all.py`, and it has not been run from this package (see Known limitations).

## Known limitations

- **Not a sandbox.** Writes through a script file, paths built in variables, interpreter code read from disk, and command text that a shell executes later (`eval '…'`, a heredoc or pipe fed to `bash`) are not parsed. Copy and archive tools, `ag` and `ack` are not inspected by `walk-guard`.
- **Antigravity Stop is unverified natively.** The Stop input and output shapes come from the published hook documentation; its transcript schema is undocumented, so `task-continue` can engage there only on the latest prompt, and `report-std-guard` uses its deny-once fallback.
- **The Codex native probe is unverified in its packaged form.** The method (drive the installed Codex CLI against a loopback fixture model) was used on the original hooks, but `tools/codex-native-probe.py` as shipped here, with its machine-specific steps removed and a default model slug, has not been run; the Codex wire formats in Table-2 and Table-3 are those observed by the original probe and pinned by the fixture suites.
- **Codex coverage of sign-gate-hook is fixture-only.** The hook attributes Codex `apply_patch` writes and blocks Codex Stop in tests; it was deployed on Claude Code only.
- **The reference sign gate checks field completeness, not signatures.** `tools/text-sign-gate.py` reads text documents only and treats any text after `Signature:` as filled; a production gate must prove the signature itself.
- **The fault loop is partly here.** The store, capture, ranked recall and escalation reporting are described in [hooks/fault-loop.md](hooks/fault-loop.md) but not shipped; `fault-edit-check` writes and checks receipts locally.
- **Wire formats move.** Hook payloads changed during development (an Antigravity contract change was observed within days). The fixture suites pin today's shapes; re-run `tools/codex-native-probe.py` after a client upgrade.
- **Shorthand detection is lexical.** `task-continue` decides whether a prompt is an execution request from its first line with fixed word lists plus the configured codes; unusual phrasing can be missed in either direction. The stall cap and the owner's stop words bound the cost of a false block.

## Maintenance

Extracted in November 2026 from hooks in daily use on the author's workstation, and maintained as the author uses them: changes follow observed client behaviour, issues are read, and no release cadence or support commitment is promised.

## Authorship and AI role

Specified, designed and directed by Craig Harris: each hook enforces a rule he set after correcting agent behaviour, and he reviewed the results. The code was implemented largely by AI coding agents under his review and gated tests: Claude Opus 5.5 (the shared library and most hooks, the fault-edit check), Codex GPT-6 (the Antigravity contract repair, phase scoping in `task-continue`, review and fixes), and Claude Fable 5.1 (the original Bash sign gate hook, revised through Codex close reviews). This public package, its configuration layer, the Python port of the sign gate hook and the new test suites were prepared by Claude Opus 5.5 from those sources; this README was finished by Claude Fable 5.1.

## Licence

MIT. See [LICENSE](LICENSE). The package has no third-party code and no dependencies beyond the Python standard library, so there are no third-party notices.

The companion page `https://rpeq.com.au/ai-system/agent-hooks` carries the downloadable archive of this repository and its write-up.
