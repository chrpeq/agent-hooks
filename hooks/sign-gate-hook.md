# sign-gate-hook — the finalisation gate runs by itself

A Claude Code and Codex hook on three events that runs a document finalisation gate automatically on every deliverable write and refuses the turn-end while a document this session is answerable for still has a blank owner signature or date.

## Why

A finalisation gate that finds blank signature and date fields already existed, but the agent had to remember to run it. The owner's requirement: "change it so it does not happen again, this needs to be an automatic process". With this hook no session decides whether the gate runs; the client runs it.

## Events

**Table-1 Events**

| Event | Trigger | What the hook does | Effect |
|---|---|---|---|
| `SessionStart` | every session | resets this session's refusal counter | none |
| `PostToolUse` | a write (Claude `Write`/`Edit`, Codex `apply_patch`) to a file with a gated extension under a deliverable directory | classifies the file (`authorised` or `report-only`), runs the gate on it, feeds findings back as context; an authorised file becomes session-owned; a clean verdict on the exact version written clears its ownership | findings reach the model at once; a gate that gives no verdict (cannot start, times out, exits above 1) is reported as such, not as findings |
| `Stop` | the turn is about to end, inside a project root | re-classifies and gates the files this session owns | a blank **owner** field blocks every Stop until signed (no cap); other findings are shown, not blocked on |

`Stop` also blocks, failing closed, when the gate crashes or exits above 1, when its JSON report is missing or fails the schema check, when a classification fails (including a classifier that cannot start or times out), when an owned file has gone missing (its verdict is unresolved), and when the hook cannot keep its state (state directory, lock, set files). Any other, unexpected internal error fails open with the reason logged, like every hook here, so a defect in the hook cannot lock every session.

## Ownership and pending evidence

A session answers only for files it wrote and the classifier called authorised. A workspace pending set, keyed by the cwd, keeps unresolved files as evidence across sessions; a file pending from another session is recorded but never blocks this one. Both sets are updated under `flock` (30-second wait) with an atomic replace, so concurrent sessions in one workspace never lose each other's entries. A clean verdict removes an entry only while the file still has the `device:inode:size:mtime_ns` token captured when the verdict was formed; a file changed in between re-joins the set as unknown state and is gated again at the next Stop.

## Gate contract

The gate is any program: `<gate argv> FILE... [--json OUT]`. Exit 0 means no finding, 1 findings, anything higher an error. With `--json` it writes:

```json
{"exit": 1, "files_scanned": 1, "paths": ["outbox/letter.md"], "exempt": [],
 "hits": [{"file": "outbox/letter.md", "kind": "unsigned", "id": "3f9a1c0e2b", "where": "l5",
           "text": "Signature:", "party": "owner", "owner": true}]}
```

`party` is `owner`, `third`, `mixed` or `unknown`; only owner hits whose `kind` is in `owner_kinds` (`unsigned`, `widget`, `underscore`, `date-blank`) block Stop. The report is checked strictly: `exit` must be the integer 0 or 1 and equal the process status, `files_scanned` a non-negative integer, every hit complete and its `owner` flag consistent with `party`.

`tools/text-sign-gate.py` is a small reference gate for text documents (`.md`, `.txt`, `.html`) that implements this contract. It checks field completeness only; a production gate should prove the signature itself, for example by matching an authorised signature image, and is out of this package's scope.

The optional classifier is `<classifier argv> --classify-path FILE --scope ROOT` and prints `{"classification": "authorised" | "report-only", ...}`. Without a classifier every gated deliverable is authorised. A classifier lets a project separate finalisation packages (signed automatically, Stop obligation) from working drafts (findings only).

## Configuration

`[sign_gate]`: `gate` (empty disables the hook; `{pkg}` expands to the package root), `classifier`, `extensions`, `deliverable_dirs` (path components; multi-component values such as `dwg/pub` work), `project_marker` (a file that marks a project root; empty means any directory), `state_dir`, `owner_kinds`, `gate_timeout_seconds`, `sign_hint` (the sentence that tells the agent how to sign).

## Output

PostToolUse: `hookSpecificOutput.additionalContext`. Stop: `{"decision":"block","reason":…}` to refuse, `{"systemMessage":…}` to show non-blocking findings, nothing otherwise. Antigravity payloads are not gated (its hook contract has no PostToolUse feedback channel); they get the client's allowing decision (`{"decision":"allow"}` or `{"decision":"stop"}`). Each Stop that reaches the gate leaves its JSON report in the state directory so a block can quote it; reports older than seven days are pruned when the state directory is next prepared.

## Registration

Claude Code: `SessionStart` (timeout 10 s), `PostToolUse` matcher `Write|Edit` (60 s), `Stop` (180 s). Codex: the same events; the Codex payload paths are covered by the fixture suite but were not verified natively.

## Test

`python3 tests/test-sign-gate-hook.py` runs the hook with the reference gate: ownership, the Stop block and its counter, another session's pending file, clearing by a clean verdict, Codex `apply_patch` attribution, third-party findings, version-token removal, report-only classification, every fail-closed path (including a missing classifier and a missing or crashing gate at PostToolUse), the Antigravity decisions, report pruning, twelve concurrent sessions, the fail-open path and the reference gate's own exit codes.

## Origin

Ported from a Bash hook with three embedded Python programs and a `jq` dependency. The port keeps the decision logic, adds Codex write attribution through `hooklib`, hashes session and workspace identifiers before using them in file names, and drops a per-session marker file that the Bash version still maintained but no longer read.
