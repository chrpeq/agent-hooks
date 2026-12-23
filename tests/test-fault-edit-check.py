#!/usr/bin/env python3
"""Fixture suite for hooks/fault-edit-check.py: baseline, receipts, sweep, the PreToolUse block, the PostToolUse
warning and accept, against protected sets inside the fixture directory.

Run: python3 tests/test-fault-edit-check.py   (exit 0 = all pass)
"""
import json
import os
import pathlib
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import HOOKS, Fixture, codex, denied, pre  # noqa: E402

HOOK = "fault-edit-check.py"
SCRIPT = os.path.join(HOOKS, HOOK)
fx = Fixture("fault-edit-check")
CONTEXT = fx.write(fx.path("ai", "context.md"), "# Context\n\nRule one.\n\n## History\n\n- created (FC-3)\n")
STD = fx.write(fx.path("ai", "std", "naming.md"), "# Naming\n\n## History\n\n- created (FC-3)\n")
HOOKFILE = fx.write(fx.path("hooks", "guard.py"), "# guard hook\n")
fx.write(fx.path("claude-settings.json"), json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
    {"type": "command", "command": f"/bin/sh -c 'python3 {HOOKFILE}; exit 0'"}]}]}}))
fx.configure({"fault_edit_check": {"sets": [
    {"name": "context", "paths": [CONTEXT], "rung": 2, "history_only": True},
    {"name": "hooks", "hook_configs": [fx.path("claude-settings.json")], "rung": 2},
    {"name": "standards", "paths": [fx.path("ai", "std", "*.md")], "rung": 3, "history_only": True}]}})


def cli(*args):
    proc = fx.command([sys.executable, SCRIPT, *args])
    return proc.returncode, proc.stdout + proc.stderr


def receipt(path, key, session="sess-a", tool="claude"):
    return cli("receipt", path, "--class", key, "--session", session, "--tool", tool, "--query", "fixture words")


def edit(path, old, new):
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    fx.write(path, text.replace(old, new))
    time.sleep(0.01)


rc, out = cli("sweep")
fx.check(rc == 2 and "no baseline" in out, "sweep without a baseline exits 2", 0.0, out)
rc, out = cli("baseline")
fx.check(rc == 0 and "3 protected files" in out, "baseline records the three protected files", 0.0, out)
rc, out = cli("baseline")
fx.check(rc == 1 and "baseline exists" in out, "a second baseline needs --force", 0.0, out)
rc, out = cli("sweep")
fx.check(rc == 0 and "0 changed" in out, "unchanged files pass the sweep", 0.0, out)

# A change with no receipt fails; so does a change whose receipt names a key the change does not add.
edit(STD, "- created (FC-3)", "- created (FC-3)\n- renamed a rule (FC-7)")
rc, out = cli("check", STD)
fx.check(rc == 1 and "no recall receipt" in out, "change without a receipt fails", 0.0, out)
rc, out = cli("accept", STD, "FC-7", "intended rename")
occ_path = os.path.join(fx.state, "fault-loop", "occurrences.jsonl")
occurrences = pathlib.Path(occ_path).read_text() if os.path.exists(occ_path) else ""
fx.check(rc == 0 and '"class": "FC-1"' in occurrences, "accept records an occurrence of the unreceipted class", 0.0, out)
rc, out = cli("check", STD)
fx.check(rc == 0, "accepted change is rebaselined", 0.0, out)

# A receipt written before the change, naming the key the change adds, validates it.
receipt(STD, "FC-8")
edit(STD, "- renamed a rule (FC-7)", "- renamed a rule (FC-7)\n- split a rule (FC-8)")
rc, out = cli("check", STD)
fx.check(rc == 0 and "0 changed" in out, "receipted change with the new key passes and rebaselines", 0.0, out)
edit(STD, "# Naming\n", "# Naming\n\nA new rule with no History line.\n")
rc, out = cli("check", STD)
fx.check(rc == 1 and "no new fault class key" in out, "a change that records no new class key mention fails", 0.0, out)
cli("accept", STD, "FC-8", "fixture reset")

receipt(STD, "FC-9")
edit(STD, "- split a rule (FC-8)", "- split a rule (FC-8)\n- unrelated (FC-10)")
rc, out = cli("check", STD)
fx.check(rc == 1 and "FC-10" in out, "receipt for another class does not cover the change", 0.0, out)
cli("accept", STD, "FC-10", "fixture reset")

# Remembered key: a receipt bound to an earlier content no longer matches after the baseline moved.
rc, out = cli("check", STD)
edit(STD, "- unrelated (FC-10)", "- unrelated (FC-10)\n- remembered (FC-9)")
rc, out = cli("check", STD)
fx.check(rc == 1, "a receipt cannot be reused after the baseline moves", 0.0, out)
cli("accept", STD, "FC-9", "fixture reset")

# Tool binding: the file's author line names Codex, so a Claude receipt does not count.
edit(STD, "# Naming\n", "- Updated By: Codex (fixture)\n# Naming\n")
cli("accept", STD, "FC-9", "author line added")
receipt(STD, "FC-11", tool="claude")
edit(STD, "- remembered (FC-9)", "- remembered (FC-9)\n- by codex (FC-11)")
rc, out = cli("check", STD)
fx.check(rc == 1 and "by codex" in out, "receipt from the wrong tool fails", 0.0, out)
cli("accept", STD, "FC-11", "fixture reset")

# PreToolUse block on rung-2 files.
edit_ctx = pre("Edit", {"file_path": CONTEXT, "old_string": "Rule one.", "new_string": "Rule one, amended."}, sid="sess-a")
rc, out, took, err = fx.run(HOOK, edit_ctx, args=("pretool",))
fx.check(rc == 0 and denied(out) and "Recall before editing" in str(out), "pretool: edit of the context file without a receipt is denied",
         took, (out, err))
rc, out, took, err = fx.run(HOOK, codex("apply_patch", {"command": f"*** Begin Patch\n*** Update File: {HOOKFILE}\n+x\n*** End Patch\n"},
                                        sid="sess-a"), args=("pretool",))
fx.check(rc == 0 and denied(out), "pretool: Codex patch of a registered hook script is denied", took, (out, err))
receipt(CONTEXT, "FC-12", session="sess-b")
rc, out, took, err = fx.run(HOOK, edit_ctx, args=("pretool",))
fx.check(rc == 0 and denied(out), "pretool: a receipt from another session does not count", took, (out, err))
receipt(CONTEXT, "FC-12", session="sess-a")
rc, out, took, err = fx.run(HOOK, edit_ctx, args=("pretool",))
fx.check(rc == 0 and not out, "pretool: a fresh receipt from this session allows the edit", took, (out, err))
stale_cfg = fx.write(fx.path("stale.toml"), pathlib.Path(fx.config_path).read_text(encoding="utf-8")
                     .replace("[fault_edit_check]", "[fault_edit_check]\nreceipt_max_age_hours = 0.0"))
rc, out, took, err = fx.run(HOOK, edit_ctx, args=("pretool",), env={"AGENT_HOOKS_CONFIG": stale_cfg})
fx.check(rc == 0 and denied(out) and "older than" in str(out), "pretool: the matching receipt itself must be fresh", took, (out, err))
baseline_path = os.path.join(fx.state, "fault-loop", "edit-baseline.json")
rc, out, took, err = fx.run(HOOK, pre("Edit", {"file_path": STD, "old_string": "a", "new_string": "b"}, sid="sess-a"),
                            args=("pretool",))
fx.check(rc == 0 and not out, "pretool: rung-3 files are not blocked before the edit", took, (out, err))
rc, out, took, err = fx.run(HOOK, pre("Edit", {"file_path": fx.path("free.md"), "old_string": "a", "new_string": "b"}),
                            args=("pretool",))
fx.check(rc == 0 and not out, "pretool: unprotected files pass", took, (out, err))

# PostToolUse: the receipted edit recording its key passes; an edit without the key is reported.
edit(CONTEXT, "- created (FC-3)", "- created (FC-3)\n- amended rule one (FC-12)")
rc, out, took, err = fx.run(HOOK, {**edit_ctx, "hook_event_name": "PostToolUse"}, args=("posttool",))
fx.check(rc == 0 and not out, "posttool: receipted change with its key is accepted", took, (out, err))
stamp_after_valid = os.stat(baseline_path).st_mtime_ns
rc, out, took, err = fx.run(HOOK, {**edit_ctx, "hook_event_name": "PostToolUse"}, args=("posttool",))
fx.check(rc == 0 and not out and os.stat(baseline_path).st_mtime_ns == stamp_after_valid,
         "posttool: an unchanged file does not rewrite the baseline", took, (out, err))
edit(CONTEXT, "Rule one", "Rule 1")
rc, out, took, err = fx.run(HOOK, {**edit_ctx, "hook_event_name": "PostToolUse"}, args=("posttool",))
note = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
fx.check(rc == 0 and "without a valid fault recall receipt" in note and "accept" in note,
         "posttool: unreceipted change is reported to the model", took, (out, err))

# A new file matching a protected glob needs a receipt like any change.
new_std = fx.write(fx.path("ai", "std", "new.md"), "# New\n\n## History\n\n- created (FC-13)\n")
rc, out = cli("check", new_std)
fx.check(rc == 1 and "new protected file" in out, "new protected file without a receipt fails", 0.0, out)

# Fail open and usage.
rc, out, took, err = fx.run(HOOK, raw="{nope", args=("pretool",))
fx.check(rc == 0 and not out, "pretool: garbage stdin fails open", took, (out, err))
broken = fx.write(fx.path("broken.toml"), "[fault_edit_check]\nsets = [{ name = 'x', rung = 5 }]\n")
rc, out, took, err = fx.run(HOOK, edit_ctx, args=("pretool",), env={"AGENT_HOOKS_CONFIG": broken})
fx.check(rc == 0 and not out and "failing open" in err, "pretool: invalid config fails open with the reason", took, (out, err))
rc, out = cli("receipt", STD, "--class", "nonsense", "--session", "s", "--tool", "claude")
fx.check(rc == 2, "receipt refuses a key that does not match class_key_pattern", 0.0, out)
rc, out = cli()
fx.check(rc == 2 and "fault-edit-check" in out, "no command prints usage and exits 2", 0.0, out[:200])
sys.exit(fx.finish())
