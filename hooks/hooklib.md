# hooklib — shared hook plumbing

`hooklib.py` is imported by every hook in this directory (each hook puts its own directory first on `sys.path`). It has four parts: configuration access, a payload model, output helpers and a shell splitter. Every hook imports it inside a guard: if the import fails (for example `tomllib` missing on Python 3.10), a hook mode exits 0 with no output, so the tool call proceeds; the operator commands of `fault-edit-check` and `task-continue` print the import error and exit 2 instead. `tests/test-contract.py` checks both.

## Configuration

`config()` loads the one configuration file once per process through `hookconfig.load()` (see `agent-hooks.example.toml` for every key and its default). A file that does not parse, or has an unknown key or a wrongly typed value, raises `hookconfig.ConfigError`, which `run()` turns into the hook's fail-open result.

## Payload model

`normalise(payload)` returns a `Call`:

**Table-1 Call fields**

| Field | Meaning |
|---|---|
| `client` | `claude`, `codex` or `agy` |
| `event` | `PreToolUse`, `PostToolUse`, `Stop`, `SessionStart` or whatever the client named |
| `tool` | the client's tool name |
| `cwd` | absolute working directory (a `workdir`/`Cwd` argument wins over the session cwd) |
| `shell` | the command line of a shell call, or `None` |
| `writes` | `FileWrite(path, content, full, created)` per file the call writes |
| `search_path`, `search_is_default`, `glob_pattern` | target of a search tool |
| `session` | `session_id` (Claude Code, Codex) or `conversationId` (Antigravity) |
| `raw` | the payload as received |

Client detection: a `toolCall` object means an Antigravity tool event; `executionNum`, `terminationReason` or `fullyIdle` without `hook_event_name` means an Antigravity Stop; `turn_id` means Codex; anything else is Claude Code. The per-client field names are in the README, "Client wire formats".

Paths are made absolute against the call's cwd and normalised, but not resolved through symlinks; each hook resolves when its rule needs it. `~`, `$HOME` and `${HOME}` expand to `general.home`.

## Output helpers

**Table-2 Output helpers**

| Helper | Claude Code | Codex | Antigravity |
|---|---|---|---|
| `deny(call, reason)` | `hookSpecificOutput` with `permissionDecision: deny` | same as Claude Code | `{"decision":"deny","reason":…}` |
| `no_opinion(call)` | no output | no output | PreToolUse: `{"decision":"allow"}`; Stop: `{"decision":"stop"}` |
| `pre_context(call, text)` | `hookSpecificOutput.additionalContext` | same | `{"decision":"allow"}` (no context channel) |
| `post_feedback(call, text)` | `{"decision":"block","reason":…}` (feedback; the write already happened) | `additionalContext` | `{}` |
| `post_context(call, text)` | `additionalContext` | `additionalContext` | `{}` |
| `stop_block(call, reason)` | `{"decision":"block","reason":…}` | same | `{"decision":"continue","reason":…}` |
| `stop_allow(call)` | no output | no output | `{"decision":"stop"}` |

Codex `post_feedback` uses `additionalContext` because a Codex PostToolUse `block` makes a code-mode cell throw and abandon its remaining statements (observed natively with Codex 0.162). Antigravity's PreToolUse contract requires a decision; a hook that prints nothing, or `{}`, was observed being treated as a deny with an empty reason, so every Antigravity path prints an explicit decision.

## Failure handling

`run(main, name)` reads at most 8 MiB of stdin, calls the hook body and always exits 0. A larger payload is a logged failure like any other; its first bytes decide whether it was an Antigravity tool event, which still gets the allowing decision. Any exception is a fail-open: one line on stderr (`<hook>: internal error, failing open: <type>: <detail>`), one JSON line in `<state_dir>/errors.jsonl` (unless `general.error_log = false`) and no decision output. For an Antigravity payload it still prints the allowing decision, for the reason above. Hooks that fail closed on purpose (`sign-gate-hook` at Stop) raise their own named exception inside the body and print the blocking decision themselves; only unexpected errors reach `run()`.

`locked_json(path, update)` is the one read-modify-write route for shared JSON state (used by `fault-edit-check` and `task-continue`): an exclusive `flock` with a 30-second wait, then `update(value)` returns the object to store or `None` to leave the file untouched, written through `mkstemp` and an atomic replace.

`probe(hook, call)` is diagnostic only: when the environment variable `AGENT_HOOKS_PROBE` names a directory, each hook appends the client, event, tool name, input type and input keys (no content) to `probe.jsonl` there. `tools/codex-native-probe.py` uses it.

## Shell splitting

`segments(command, cwd)` drops comments and heredoc bodies, joins backslash-newlines, turns newlines into separators, splits on `; && || | & ( )`, records redirections (`> >> &> >| <`), follows `cd`/`pushd` for later relative paths and recurses (depth 3) into `sh|bash|zsh|dash|ksh -c '<script>'`. `unwrap(words)` strips assignments and launchers (`env`, `sudo`, `timeout`, `nice`, `ionice`, `stdbuf`, `chrt`, `taskset`, `time`, `flock`, `xargs`, `command`, `builtin`, `nohup`, `exec`, `setsid`, `doas`) and returns the program's basename and arguments. Text given to `echo`, `printf`, `grep` and the like is not treated as a command, and neither is a string that a shell executes later (`eval '…'`, a heredoc body or pipe fed to `bash`): callers that need those must treat them as unparsed. A digit glued to a redirection (`2>&1`) is a file descriptor; a separate numeric word (`echo 1 > f`) stays an argument. A line that cannot be tokenised (unbalanced quotes) returns no segments; each hook chooses its own fallback.

## Registration form

Register every hook as `/bin/sh -c 'python3 /path/to/hooks/<name>.py; exit 0'`. The trailing `exit 0` keeps a missing or broken file from returning exit 2, which Claude Code treats as a block. The form works whether a client runs the command through a shell or splits it into an argument list.
