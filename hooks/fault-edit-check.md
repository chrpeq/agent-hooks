# fault-edit-check — recall before changing a rule, hook or memory lesson

The enforcement end of the fault loop described in [fault-loop.md](fault-loop.md): before an agent edits a file that carries a lesson (an agent-context rule file, a standard, a registered hook, a memory note), it must have looked up the fault class the change answers, and it proves that with a receipt.

## Before you edit

1. Run your recall tool for the file (the lookup in your fault store). When the store returns the class, the tool records a receipt:
   `python3 hooks/fault-edit-check.py receipt /abs/path/file.md --class FC-12 --session <session id> --tool claude --query "<words>"`
2. Make the change and record the class key in it: a History line for a Markdown rule file (`history_only` sets), or a comment for a hook or memory file.

## Protected sets and controls

Sets are `[[fault_edit_check.sets]]` tables in the configuration file: `name`, `paths` (globs), `hook_configs` (Claude Code `settings.json` or Codex `hooks.json` files; every script their hook commands name is protected, except under `/usr/`), `rung` and `history_only`.

**Table-1 Rungs**

| Rung | Control | Mechanism |
|---|---|---|
| 2 (enforce) | PreToolUse block, plus detection | an `Edit`, `Write`, `MultiEdit`, `NotebookEdit` or Codex `apply_patch` (including `Delete File`) on the file is denied unless this session holds a receipt for this path at its current content, younger than `receipt_max_age_hours` (4 h) |
| 3 (detect) | PostToolUse warning and `sweep` | a change is reported to the model right after the edit, and by any later sweep |

## What makes a change valid

A protected file whose SHA-256 differs from its baseline passes only when all of these hold:

- the change **adds** a class-key mention (`class_key_pattern`, default `FC-<n>`), compared with the baseline content kept beside the baseline file;
- a receipt exists for that path at the baseline content and names one of the added keys;
- the receipt was written before the file's last modification and within the age limit of it;
- on the PostToolUse path, the receipt comes from the editing session;
- when the file's author line (`author_line_pattern`, a `Updated By:` line) names Claude or Codex, the receipt comes from that tool.

A valid change moves the baseline, so a receipt cannot be reused. A remembered or copied class key without a receipt fails. A newly created or newly registered protected file needs a receipt like any change. Shell edits bypass the edit-tool hooks; `sweep` (run it at session start) catches them.

## Commands

```
python3 hooks/fault-edit-check.py baseline [--force]       # record every protected file (install or recovery)
python3 hooks/fault-edit-check.py sweep                    # check every protected file; exit 1 lists failures
python3 hooks/fault-edit-check.py check /abs/path          # one file
python3 hooks/fault-edit-check.py receipt /abs/path --class KEY --session ID --tool claude|codex|agy [--query WORDS]
python3 hooks/fault-edit-check.py accept /abs/path KEY "<why>"   # keep an unreceipted change, counted as a miss
python3 hooks/fault-edit-check.py pretool                  # PreToolUse hook mode
python3 hooks/fault-edit-check.py posttool                 # PostToolUse hook mode
```

`accept` appends an occurrence of `unreceipted_class` (the class "protected file changed without recall") to the occurrences file, then rebaselines, so the miss is counted rather than lost. Sweep exit codes: 0 all valid, 1 failures listed, 2 no baseline yet.

## State

`receipts`, `baseline` and `occurrences` default to `<state_dir>/fault-loop/`. The receipts file is audit evidence for this check, one JSON object per line: `receiptId`, `atUtc`, `targetPath`, `preEditSha256` (`absent` for a new file), `classKey`, `tool`, `aiSession`, `query`. In a full deployment the recall tool writes it after the fault store returned the class; the `receipt` command is that write. The baseline (stamps in UTC) is read and rewritten under an exclusive lock with an atomic replace, and only when a valid change moved it, so concurrent sessions never discard each other's rebaseline.

## Output and failure

PreToolUse deny: the deny shape of each client, naming the recall step (`recall_hint`). PostToolUse: `additionalContext` naming each failing file and the `accept` route. Both hook modes fail open on any internal error, with the reason logged, so a defect here never stops every session's edits.

## Registration

Claude Code: PreToolUse matcher `Write|Edit|MultiEdit|NotebookEdit` running `fault-edit-check.py pretool`; PostToolUse with the same matcher running `posttool`. Codex: PreToolUse and PostToolUse without a matcher.

## Test

`python3 tests/test-fault-edit-check.py`: baseline and sweep, a change without a receipt, `accept`, a receipted change, a change with no new key, a receipt for another class, a receipt reused after the baseline moved, the tool binding, the PreToolUse block for a rung-2 file and a registered hook script (Claude and Codex), another session's receipt, a fresh receipt, a matching receipt that is itself too old, a PostToolUse call that leaves the baseline file untouched, rung-3 and unprotected files, the PostToolUse warning, a new protected file, and the fail-open paths.
