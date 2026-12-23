#!/usr/bin/env python3
"""Fixture suite for hooks/idea-containment.py: Claude Code, Codex and Antigravity payloads.

Run: python3 tests/test-idea-containment.py   (exit 0 = all pass; the timing bound is reported, enforced with AGENT_HOOKS_TEST_TIMING=1)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import Fixture, agy, codex, pre  # noqa: E402

HOOK = "idea-containment.py"
fx = Fixture("idea-containment")
INFO = fx.path("ctrl", "info")
TEXT = "Ideas for unbuilt products belong in ctrl/idea/<name>/ (fixture rule)."
EXISTING = fx.write(os.path.join(INFO, "existing.md"), "x\n")
MISSING = os.path.join(INFO, "zz-new-note.md")
fx.configure({"idea_containment": {"watched_prefix": INFO, "text": TEXT}})


def reminded(out) -> bool:
    ctx = (out or {}).get("hookSpecificOutput") or {}
    return (ctx.get("hookEventName") == "PreToolUse" and "permissionDecision" not in ctx
            and TEXT in ctx.get("additionalContext", ""))


REMIND = [
    ("Write new file", pre("Write", {"file_path": MISSING, "content": "x"})),
    ("Write new nested dir", pre("Write", {"file_path": os.path.join(INFO, "zz-dir", "a.md"), "content": "x"})),
    ("relative path", pre("Write", {"file_path": "info/zz-new-note.md", "content": "x"}, cwd=fx.path("ctrl"))),
    ("Codex apply_patch Add File", codex("apply_patch", {"command": f"*** Begin Patch\n*** Add File: {MISSING}\n+x\n*** End Patch\n"})),
]
QUIET = [
    ("overwrite existing", pre("Write", {"file_path": EXISTING, "content": "x"})),
    ("Edit existing", pre("Edit", {"file_path": EXISTING, "old_string": "a", "new_string": "b"})),
    ("new file elsewhere", pre("Write", {"file_path": fx.path("ctrl", "idea", "zz", "i.md"), "content": "x"})),
    ("new file in a sibling with the same prefix", pre("Write", {"file_path": fx.path("ctrl", "infox", "a.md"), "content": "x"})),
    ("PostToolUse ignored", {"hook_event_name": "PostToolUse", "session_id": "t", "cwd": "/", "tool_name": "Write",
                             "tool_input": {"file_path": MISSING, "content": "x"}}),
    ("Bash ignored", pre("Bash", {"command": f"touch {MISSING}"})),
]
for name, payload in REMIND:
    rc, out, took, err = fx.run(HOOK, payload)
    fx.check(rc == 0 and reminded(out), "REMIND " + name, took, (out, err))
for name, payload in QUIET:
    rc, out, took, err = fx.run(HOOK, payload)
    fx.check(rc == 0 and not out, "QUIET  " + name, took, (out, err))

# Antigravity PreToolUse needs an explicit decision even when the hook only adds context.
rc, out, took, err = fx.run(HOOK, agy("write_to_file", {"TargetFile": MISSING, "CodeContent": "x"}))
fx.check(rc == 0 and out == {"decision": "allow"}, "AGY    new file gets an explicit allow decision", took, (out, err))

for name, raw in (("garbage stdin", "]"), ("empty stdin", "")):
    rc, out, _, err = fx.run(HOOK, raw=raw)
    fx.check(rc == 0 and not out, "FAILOPEN " + name, 0.0, (out, err))
sys.exit(fx.finish(mean_limit=0.1, max_limit=0.3))
