#!/usr/bin/env python3
"""Fixture suite for hooks/report-std-guard.py: Claude Code, Codex and Antigravity payloads.

Run: python3 tests/test-report-std-guard.py   (exit 0 = all pass)
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import Fixture, agy, codex, pre  # noqa: E402

HOOK = "report-std-guard.py"
fx = Fixture("report-std-guard")
STANDARD = fx.write(fx.path("std", "doc-style.md"), "# Document standard\n")
TOOLS = fx.path("tools", "doc")
M1, M2 = "Before authoring a formal report", "Issue-based revisions and single authorship"
fx.configure({"report_std_guard": {"standard": STANDARD, "markers": [M1, M2],
                                   "exempt_prefixes": [fx.path("std"), TOOLS]}})
REPORT = "/srv/work/zz-fixture/report/261108-x-report.docx"


def transcript(name, rows):
    return fx.write(fx.path("tx", name), "".join(json.dumps(r) + "\n" for r in rows))


UNREAD = transcript("unread.jsonl", [{"type": "user", "message": {"content": [{"type": "tool_result", "content": "hello"}]}}])
READ = transcript("read.jsonl", [{"type": "user", "message": {"content": [{"type": "tool_result", "content":
                  f"24\t1. **{M1}**, record\n...\n680\t**{M2}.** We are"}]}}])
QUOTED = transcript("quoted.jsonl", [{"type": "assistant", "message": {"content": [{"type": "text", "text": f"{M1}; {M2}"}]}}])
CODEX_READ = transcript("codex-read.jsonl", [{"type": "event_msg", "payload": {"type": "item_completed", "item": {
    "type": "CommandExecution", "command": ["/usr/bin/zsh", "-lc", f"cat {STANDARD}"],
    "aggregated_output": f"1. **{M1}**, record\n**{M2}.**"}}}])
WRITTEN = transcript("written.jsonl", [{"type": "user", "message": {"content": [{"type": "tool_result", "content": "updated"}]},
                                        "toolUseResult": {"filePath": STANDARD, "newString": f"{M1} {M2}", "structuredPatch": []}}])


def p(tool, tin, tx=UNREAD, sid="s1", cwd="/"):
    return pre(tool, tin, cwd=cwd, sid=sid, transcript_path=tx)


def denied(out):
    hso = (out or {}).get("hookSpecificOutput") or {}
    return hso.get("permissionDecision") == "deny" and STANDARD in hso.get("permissionDecisionReason", "")


PATCH = f"*** Begin Patch\n*** Update File: {REPORT[:-5]}.md\n+x\n*** End Patch\n"
DENY = [
    ("Write report docx", p("Write", {"file_path": REPORT, "content": "x"})),
    ("Edit report notes", p("Edit", {"file_path": "/srv/work/zz/report/notes.md", "old_string": "a", "new_string": "b"})),
    ("Write builder", p("Write", {"file_path": "/srv/work/zz/tools/report/build-report.py", "content": "x"})),
    ("Write docx letter anywhere", p("Write", {"file_path": "/srv/app/out/letter.docx", "content": "x"})),
    ("Bash run builder", p("Bash", {"command": "cd '/srv/work/2 Main St/tools/report' && python3 build-report.py"})),
    ("Bash relative builder", p("Bash", {"command": "python3 tools/report/build-report.py"}, cwd="/srv/work/zz")),
    ("Bash report-check", p("Bash", {"command": f"python3 {TOOLS}/report-check.py {REPORT}"})),
    ("Bash cp into report dir", p("Bash", {"command": "cp /tmp/a.pdf /srv/work/zz/report/a.pdf"})),
    ("Bash redirect into report", p("Bash", {"command": "echo x > /srv/work/zz/report/notes.md"})),
    ("Bash python -c docx", p("Bash", {"command": "python3 -c \"import docx; d=docx.Document('x.docx'); d.save('x.docx')\""})),
    ("Bash soffice convert", p("Bash", {"command": f"soffice --headless --convert-to pdf {REPORT}"})),
    ("markers only in AI text", p("Write", {"file_path": REPORT, "content": "x"}, tx=QUOTED)),
    ("markers only in an Edit result", p("Write", {"file_path": REPORT, "content": "x"}, tx=WRITTEN)),
    ("Codex apply_patch report", codex("apply_patch", {"command": PATCH}, sid="c1", transcript_path=UNREAD)),
    ("Codex shell builder", codex("shell", {"command": ["bash", "-lc", "python3 /srv/work/zz/tools/report/build-report.py"]},
                                  sid="c1", transcript_path=UNREAD)),
]
QUIET = [
    ("read proved", p("Write", {"file_path": REPORT, "content": "x"}, tx=READ, sid="s2")),
    ("read proved, marker reused", p("Bash", {"command": "python3 build-report.py"}, sid="s2")),
    ("Codex read proved", codex("apply_patch", {"command": PATCH}, sid="c9", transcript_path=CODEX_READ)),
    ("non-report write", p("Write", {"file_path": "/srv/app/src/a.ts", "content": "x"})),
    ("record whose name contains report", p("Write", {"file_path": "/srv/work/.agent/fixes/261108-report-layout.md", "content": "x"})),
    ("standard itself", p("Edit", {"file_path": STANDARD, "old_string": "a", "new_string": "b"})),
    ("doc tooling", p("Write", {"file_path": f"{TOOLS}/report-check.md", "content": "x"})),
    ("Bash pdftotext report", p("Bash", {"command": f"pdftotext {REPORT[:-5]}.pdf - | head"})),
    ("Bash ls report", p("Bash", {"command": "ls -la '/srv/work/2 Main St/report/'"})),
    ("Bash sed -n report", p("Bash", {"command": "sed -n 1,20p /srv/work/zz/report/notes.md"})),
    ("Bash unrelated", p("Bash", {"command": "pnpm test"})),
    ("PostToolUse ignored", {"hook_event_name": "PostToolUse", "session_id": "s1", "transcript_path": UNREAD, "cwd": "/",
                             "tool_name": "Write", "tool_input": {"file_path": REPORT, "content": "x"}}),
]
for name, payload in DENY:
    rc, out, took, err = fx.run(HOOK, payload)
    fx.check(rc == 0 and denied(out), "DENY  " + name, took, (out, err))
for name, payload in QUIET:
    rc, out, took, err = fx.run(HOOK, payload)
    fx.check(rc == 0 and not out, "QUIET " + name, took, (out, err))

# No transcript: the first report call of a session is denied, the next passes.
first = fx.run(HOOK, p("Write", {"file_path": REPORT, "content": "x"}, tx="", sid="s3"))
second = fx.run(HOOK, p("Write", {"file_path": REPORT, "content": "x"}, tx="", sid="s3"))
fx.check(denied(first[1]) and not second[1], "NOTRANSCRIPT deny once then pass", 0.0, (first[1], second[1]))
# Without a session id the marker is keyed on the working directory, so the second call still passes.
nosid = {"hook_event_name": "PreToolUse", "cwd": "/srv/x", "tool_name": "Write", "tool_input": {"file_path": REPORT, "content": "x"}}
first = fx.run(HOOK, nosid)
second = fx.run(HOOK, nosid)
fx.check(denied(first[1]) and not second[1], "NOTRANSCRIPT no session id: deny once per cwd then pass", 0.0, (first[1], second[1]))

# Antigravity has no documented transcript schema: deny once per conversation, then an explicit allow.
agy_call = agy("write_to_file", {"TargetFile": REPORT, "CodeContent": "x"})
first = fx.run(HOOK, agy_call)
second = fx.run(HOOK, agy_call)
first_out = first[1] or {}
fx.check(first_out.get("decision") == "deny" and STANDARD in first_out.get("reason", "")
         and second[1] == {"decision": "allow"},
         "AGY deny once then explicit allow", 0.0, (first[1], second[1]))

for name, raw in (("garbage stdin", "]"), ("empty stdin", "")):
    rc, out, _, err = fx.run(HOOK, raw=raw)
    fx.check(rc == 0 and not out, "FAILOPEN " + name, 0.0, (out, err))

# A configured standard without markers is a configuration error: the guard fails open and logs why.
fx.configure({"report_std_guard": {"standard": STANDARD}})
rc, out, _, err = fx.run(HOOK, p("Write", {"file_path": REPORT, "content": "x"}, sid="s4"))
logged = [e for e in fx.errors_logged() if e["hook"] == "report-std-guard" and e["error"] == "ConfigError"]
fx.check(rc == 0 and not out and "failing open" in err and logged, "FAILOPEN config error is logged", 0.0, (out, err, logged))
sys.exit(fx.finish())
