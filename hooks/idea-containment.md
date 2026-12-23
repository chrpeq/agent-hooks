# idea-containment — a reminder before a new file lands in the wrong tree

A PreToolUse hook that never blocks. Before an AI creates a **new** file under `watched_prefix`, it adds the configured `text` to the model's context and lets the write proceed.

## Why

A shared notes tree attracted material that belonged elsewhere: notes about an unbuilt product (which belong in an ideas area) and material about an existing application (which belongs in that application's own repository). A deny would be too strong, since most new files there are legitimate; a just-in-time reminder at the moment of creation is enough.

## What it does

It reacts to a whole-file write (Claude Code `Write`, Antigravity `write_to_file`) or a Codex `apply_patch` `Add File` whose target is under the watched prefix (also through symlinks) and does not exist yet. It runs before the write because only then can it tell that the file is new. Overwrites and edits of existing files are silent.

## Configuration

`[idea_containment]`: `watched_prefix` (empty disables the hook) and `text`.

## Output and failure

Reminder: `hookSpecificOutput.additionalContext` for Claude Code and Codex. Antigravity has no PreToolUse context channel, so it receives only the required `{"decision":"allow"}`. Fails open on any internal error, with the reason logged.

## Registration

Claude Code: PreToolUse, matcher `Write`. Codex: PreToolUse (the hook reads `apply_patch` input). Timeout 5 seconds.

## Test

`python3 tests/test-idea-containment.py`: reminder and quiet cases (new file, nested new directory, relative path, Codex `Add File`, existing file, a sibling tree with the same prefix, other events), the Antigravity decision, fail-open probes and a timing bound.
