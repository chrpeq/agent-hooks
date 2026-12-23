# report-std-guard — read the document standard before any report work

A PreToolUse guard. Before a tool call that is report or controlled-document work, it checks the session transcript for proof that the governing document standard was actually read. Without proof it denies the call and tells the agent to read the standard first.

## Why

The owner's instruction, after AI-written reports repeatedly broke the document standard's revision and sign-off rules: "make it read the required standard every time it creates a technical report". A rule in the agent's context still depends on the agent choosing to open the standard; this guard takes the choice away.

## What counts as report work

- A write (Claude `Write`/`Edit`/`MultiEdit`/`NotebookEdit`, Codex `apply_patch`, Antigravity `write_to_file`/`replace_file_content`) to a path with a `report_dirs` component (`report`, `reports`), to a word-processor file (`doc_extensions`) anywhere, or to a file matching `builder_pattern` (`build-report*`).
- A shell command whose program is not a read-only viewer (`ls`, `cat`, `pdftotext`, `sed` without `-i`, `grep` …) and whose arguments or write redirects name such a path, match `tool_pattern` (a builder or a report checker), or whose inline code (`python -c …`) mentions a report directory or word-processor file.

Not report work: the standard itself and anything under `exempt_prefixes`. Reading a report is never blocked.

## Read proof

The transcript must hold a **tool result** containing every string in `markers`: strings chosen so that they occur only in the standard (for example the heading of its operative checklist and of its revision rule). A Claude Code `Read` result and Codex command output (`cat`, `sed -n`) both count. Edit and Write results are excluded (Claude echoes the written text in `structuredPatch`), so writing the standard is not reading it, and the agent quoting the markers in its own text does not count. Once proved, a per-session marker file under `<state_dir>/report-std/` skips later scans.

When a payload carries no readable transcript, and always for Antigravity (its transcript schema is undocumented), the first report call of the session is denied with the reason and later calls pass. A payload with no session id is keyed on its working directory instead, so the fallback still passes the second call.

If a marker string in the standard is reworded, change `markers` in the same edit, or every report call will be denied.

## Configuration

`[report_std_guard]`: `standard` (empty disables the guard), `markers` (required when `standard` is set; otherwise a configuration error and the guard fails open), `exempt_prefixes`, `report_dirs`, `doc_extensions`, `builder_pattern`, `tool_pattern`, `reason` (`{standard}` is replaced by the path). The reason is the place for the operator's own rule text, for example how revisions are numbered.

## Output and failure

Deny: the PreToolUse deny shape of each client (README, "Client wire formats"). Pass: no output for Claude Code and Codex, `{"decision":"allow"}` for Antigravity. Fails open on any internal error, with the reason logged.

## Registration

Claude Code: PreToolUse, matcher `Write|Edit|MultiEdit|NotebookEdit|Bash`. Codex: PreToolUse without a matcher (the hook selects by input shape). Antigravity: PreToolUse, matcher `*` (deny-once fallback only).

## Test

`python3 tests/test-report-std-guard.py`: 15 deny cases (Claude and Codex writes, builders, a report checker, `soffice`, `python -c`, copy and redirect into `report/`, markers only in AI text or in an Edit result), 12 quiet cases (read proved for Claude and Codex, read-only commands, non-report paths, exemptions, PostToolUse), the no-transcript (with and without a session id) and Antigravity deny-once paths, fail-open on bad input and on a configuration error. In the origin deployment the guard was also proved natively: a fresh Claude Code session and a fresh Codex session were each denied their first report write, read the standard, and then succeeded.
