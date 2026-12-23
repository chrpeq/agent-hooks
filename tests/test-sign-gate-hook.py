#!/usr/bin/env python3
"""Fixture suite for hooks/sign-gate-hook.py with tools/text-sign-gate.py as the gate.

Covers ownership, the Stop block on an owner blank, clearing by a clean verdict, report-only files, another
session's pending files, every fail-closed path (gate crash, invalid report, classifier failure, missing owned file,
unusable state directory), concurrent pending-set updates and the fail-open path for unexpected errors.
Run: python3 tests/test-sign-gate-hook.py   (exit 0 = all pass)
"""
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import PACKAGE, Fixture  # noqa: E402

HOOK = "sign-gate-hook.py"
fx = Fixture("sign-gate-hook")
PROJECT = fx.path("project")
fx.write(os.path.join(PROJECT, "PROJECT"), "marker\n")
OWNER = "A. Operator"
GATE = [sys.executable, os.path.join(PACKAGE, "tools", "text-sign-gate.py"), "--owner", OWNER]
SIGN_STATE = fx.path("sign-state")


def configure(**sign):
    settings = {"gate": GATE, "project_marker": "PROJECT", "state_dir": SIGN_STATE}
    settings.update(sign)
    return fx.configure({"sign_gate": settings})


configure()
UNSIGNED = f"# Letter\n\nPrepared by {OWNER}\n\nSignature:\nDate:\n"
SIGNED = f"# Letter\n\nPrepared by {OWNER}\n\nSignature: /s/ {OWNER}\nDate: 2026-11-13\n"
THIRD = "# Form\n\nApplicant: Sam Example\n\nSignature:\n"


def payload(event, sid="s1", path=None, client="claude", cwd=PROJECT):
    p = {"hook_event_name": event, "session_id": sid, "cwd": cwd}
    if client == "codex":
        p["turn_id"] = "t1"
    if event == "PostToolUse" and path:
        if client == "codex":
            p.update(tool_name="apply_patch", tool_input={"command": f"*** Begin Patch\n*** Update File: {path}\n+x\n*** End Patch\n"})
        else:
            p.update(tool_name="Write", tool_input={"file_path": path, "content": "x"}, tool_response={"filePath": path})
    return p


def ctx(out):
    return ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")


def blocked(out):
    return bool(out) and out.get("decision") == "block"


def owned(sid="s1"):
    ws = hashlib.sha256(PROJECT.encode()).hexdigest()[:16]
    sh = hashlib.sha256(sid.encode()).hexdigest()[:16]
    path = pathlib.Path(SIGN_STATE, f"ws-{ws}-{sh}.owned")
    return path.read_text().split() if path.exists() else []


def pending():
    ws = hashlib.sha256(PROJECT.encode()).hexdigest()[:16]
    path = pathlib.Path(SIGN_STATE, f"ws-{ws}.pending")
    return path.read_text().split() if path.exists() else []


letter = fx.write(os.path.join(PROJECT, "outbox", "letter.md"), UNSIGNED)
draft = fx.write(os.path.join(PROJECT, "notes", "draft.md"), UNSIGNED)

rc, out, took, err = fx.run(HOOK, payload("SessionStart"))
fx.check(rc == 0 and not out and os.path.isdir(SIGN_STATE), "SessionStart creates state silently", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", path=draft))
fx.check(rc == 0 and not out and owned() == [], "write outside a deliverable directory is ignored", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", path=letter))
fx.check(rc == 0 and "unfinished fields" in ctx(out) and "unsigned" in ctx(out) and owned() == [letter],
         "owner blank in a deliverable: findings as context, file becomes session-owned", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop"))
fx.check(rc == 0 and blocked(out) and "blank OWNER" in out["reason"] and letter in out["reason"] and pending() == [letter],
         "Stop blocks on the owner blank and records it pending", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop"))
fx.check(blocked(out) and "Block 2 this session" in out["reason"], "Stop keeps blocking (no cap) and counts", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="other"))
fx.check(rc == 0 and not out, "another session is not blocked by this session's pending file", took, (out, err))
fx.write(letter, SIGNED)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", path=letter))
fx.check(rc == 0 and not out and owned() == [] and pending() == [], "clean verdict on the written version clears ownership and pending",
         took, (out, err, owned(), pending()))
rc, out, took, err = fx.run(HOOK, payload("Stop"))
fx.check(rc == 0 and not out, "Stop allowed once the file is signed", took, (out, err))

# Codex apply_patch writes are attributed the same way.
fx.write(letter, UNSIGNED)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="cx", path=letter, client="codex"))
fx.check(rc == 0 and "unfinished fields" in ctx(out) and owned("cx") == [letter], "Codex apply_patch write is gated and owned",
         took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="cx", client="codex"))
fx.check(blocked(out), "Codex Stop blocks in the same shape", took, (out, err))
fx.write(letter, SIGNED)
fx.run(HOOK, payload("PostToolUse", sid="cx", path=letter, client="codex"))

# Third-party blank: shown, never blocks.
form = fx.write(os.path.join(PROJECT, "outbox", "form.md"), THIRD)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="tp", path=form))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="tp"))
fx.check(rc == 0 and out and "systemMessage" in out and "none an owner field" in out["systemMessage"],
         "third-party blank: Stop shows findings without blocking", took, (out, err))

# Version tokens: a removal carrying a stale token re-adds the file as unknown state; the current token removes it.
os.environ["AGENT_HOOKS_CONFIG"] = fx.config_path
sys.path.insert(0, os.path.join(PACKAGE, "hooks"))
spec = importlib.util.spec_from_file_location("sign_gate_hook", os.path.join(PACKAGE, "hooks", HOOK))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
gate = module.Gate(module.h.config(), module.h.normalise(payload("Stop", sid="tok")))
gate.update_set(gate.pending, "remove", [f"{letter}\t0:0:0:0"])
stale_readded = letter in pending()
gate.update_set(gate.pending, "remove", module.tokens([letter]))
fx.check(stale_readded and letter not in pending(), "stale token re-adds the file; the current token removes it", 0.0,
         (stale_readded, pending()))

# Report-only classification: findings as context, no Stop obligation.
CLASSIFIER = fx.write(fx.path("classifier.py"), "import json, sys\n"
                      "p = sys.argv[sys.argv.index('--classify-path') + 1]\n"
                      "print(json.dumps({'classification': 'report-only' if 'draft' in p else 'authorised'}))\n")
configure(classifier=[sys.executable, CLASSIFIER])
report_draft = fx.write(os.path.join(PROJECT, "report", "draft-1.md"), UNSIGNED)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="ro", path=report_draft))
fx.check("report-only findings" in ctx(out) and owned("ro") == [], "report-only file: findings, not owned", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="ro"))
fx.check(rc == 0 and not out, "report-only file never blocks Stop", took, (out, err))

# Fail closed: classifier failure, gate crash, invalid report, missing owned file, unusable state.
BADCLASS = fx.write(fx.path("badclass.py"), "import sys\nprint('not json'); sys.exit(3)\n")
configure(classifier=[sys.executable, BADCLASS])
pkg = fx.write(os.path.join(PROJECT, "outbox", "pkg.md"), SIGNED)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="fc", path=pkg))
fx.check("classification failed" in ctx(out) and owned("fc") == [pkg], "classifier failure keeps the file owned", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="fc"))
fx.check(blocked(out) and "classification failed" in out["reason"], "classifier failure at Stop blocks", took, (out, err))

# A classifier that cannot start (missing binary) is a classification failure too, not a fail-open.
configure(classifier=[fx.path("no-such-classifier")])
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="nc", path=pkg))
fx.check(rc == 0 and "classification failed" in ctx(out) and "FileNotFoundError" in ctx(out) and owned("nc") == [pkg]
         and "failing open" not in err, "missing classifier binary: PostToolUse keeps the file owned", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="nc"))
fx.check(blocked(out) and "classification failed" in out["reason"] and "failing open" not in err,
         "missing classifier binary at Stop blocks (fail closed)", took, (out, err))

CRASH = fx.write(fx.path("crash.py"), "import sys\nsys.stderr.write('gate exploded\\n'); sys.exit(4)\n")
configure(gate=[sys.executable, CRASH])
fx.write(letter, SIGNED)
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="cr", path=letter))
fx.check("could not run" in ctx(out) and "unfinished fields" not in ctx(out) and "gate exploded" in ctx(out)
         and owned("cr") == [letter], "gate crash at PostToolUse is reported as no verdict, file stays owned", took, (out, err))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="cr"))
fx.check(blocked(out) and "could not reach a verdict" in out["reason"] and "gate exploded" in out["reason"],
         "gate crash at Stop blocks (fail closed)", took, (out, err))

configure(gate=[fx.path("no-such-gate")])
rc, out, took, err = fx.run(HOOK, payload("PostToolUse", sid="ng", path=letter))
fx.check("could not run" in ctx(out) and "FileNotFoundError" in ctx(out) and "unfinished fields" not in ctx(out),
         "missing gate binary at PostToolUse is reported as no verdict", took, (out, err))

BADREPORT = fx.write(fx.path("badreport.py"), "import json, sys\n"
                     "out = sys.argv[sys.argv.index('--json') + 1] if '--json' in sys.argv else None\n"
                     "out and open(out, 'w').write(json.dumps({'exit': 0, 'hits': 'nope'}))\n")
configure(gate=[sys.executable, BADREPORT])
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="cr"))
fx.check(blocked(out) and "unreadable report" in out["reason"] and "hits is not a list" in out["reason"],
         "schema-invalid report at Stop blocks", took, (out, err))

configure()
gone = fx.write(os.path.join(PROJECT, "outbox", "gone.md"), UNSIGNED)
fx.run(HOOK, payload("PostToolUse", sid="mi", path=gone))
os.rename(gone, fx.path("moved-away.md"))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="mi"))
fx.check(blocked(out) and "missing" in out["reason"] and gone in out["reason"], "missing owned deliverable blocks", took, (out, err))

blocker = fx.write(fx.path("not-a-dir"), "file\n")
configure(state_dir=os.path.join(blocker, "state"))
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="st"))
fx.check(blocked(out) and "hook state failure" in out["reason"], "unusable state directory blocks Stop", took, (out, err))

# Outside a project root the Stop check does not run.
configure()
rc, out, took, err = fx.run(HOOK, payload("Stop", sid="s1", cwd=fx.path("tx")))
fx.check(rc == 0 and not out, "Stop outside a project root is not checked", took, (out, err))

# Antigravity payloads are not gated, but still get the decision its contract requires.
AGY_STOP = {"executionNum": 1, "terminationReason": "model_stop", "fullyIdle": True, "conversationId": "ag",
            "workspacePaths": [PROJECT], "lastUserInput": "go"}
rc, out, took, err = fx.run(HOOK, AGY_STOP)
fx.check(rc == 0 and out == {"decision": "stop"}, "Antigravity Stop gets the explicit stop decision", took, (out, err))
rc, out, took, err = fx.run(HOOK, {"toolCall": {"name": "write_to_file", "args": {"TargetFile": letter, "CodeContent": "x"}},
                                   "conversationId": "ag", "workspacePaths": [PROJECT]})
fx.check(rc == 0 and out == {"decision": "allow"}, "Antigravity tool event gets the explicit allow decision", took, (out, err))

# Housekeeping: Stop reports older than REPORT_KEEP_DAYS are pruned; recent ones stay.
old_report = fx.write(os.path.join(SIGN_STATE, "deadbeef-stop.old.json"), "{}")
recent_report = fx.write(os.path.join(SIGN_STATE, "deadbeef-stop.new.json"), "{}")
stale = time.time() - 9 * 86400
os.utime(old_report, (stale, stale))
fx.run(HOOK, payload("Stop", sid="s1"))
fx.check(not os.path.exists(old_report) and os.path.exists(recent_report), "old Stop reports are pruned, recent kept", 0.0,
         (os.path.exists(old_report), os.path.exists(recent_report)))

# Concurrency: twelve sessions adding at once lose no pending entries.
files = [fx.write(os.path.join(PROJECT, "outbox", f"c{n}.md"), UNSIGNED) for n in range(12)]


def write_and_stop(n):
    fx.run(HOOK, payload("PostToolUse", sid=f"cc{n}", path=files[n]))
    return fx.run(HOOK, payload("Stop", sid=f"cc{n}"))


with ThreadPoolExecutor(max_workers=12) as pool:
    outs = list(pool.map(write_and_stop, range(12)))
fx.check(all(blocked(o[1]) for o in outs) and set(files) <= set(pending()), "12 concurrent sessions keep every pending entry",
         0.0, (len(pending()), [o[1] for o in outs if not blocked(o[1])]))

# Unexpected internal error: fail open with the reason logged (a broken config here).
broken = fx.write(fx.path("broken.toml"), "[sign_gate]\ngate = 'not-a-list'\n")
rc, out, took, err = fx.run(HOOK, payload("Stop"), env={"AGENT_HOOKS_CONFIG": broken})
fx.check(rc == 0 and not out and "failing open" in err, "invalid config → fail open with stderr reason", took, (out, err))
rc, out, took, err = fx.run(HOOK, raw="{garbage")
fx.check(rc == 0 and not out, "garbage stdin → fail open", took, (out, err))

# The reference gate on its own: exit codes and JSON contract.
ref = subprocess.run([*GATE, letter, "--json", fx.path("ref.json")], capture_output=True, text=True)
data = json.loads(pathlib.Path(fx.path("ref.json")).read_text())
fx.check(ref.returncode == 0 and data["exit"] == 0 and data["hits"] == [], "reference gate: signed file exits 0", 0.0, ref.stdout)
fx.write(letter, UNSIGNED)
ref = subprocess.run([*GATE, letter, "--json", fx.path("ref.json")], capture_output=True, text=True)
data = json.loads(pathlib.Path(fx.path("ref.json")).read_text())
kinds = sorted({h["kind"] for h in data["hits"]})
fx.check(ref.returncode == 1 and kinds == ["date-blank", "unsigned"] and all(h["party"] == "owner" for h in data["hits"]),
         "reference gate: owner blanks exit 1 with owner party", 0.0, (ref.returncode, data["hits"]))
fx.check(subprocess.run([*GATE], capture_output=True).returncode == 2, "reference gate: usage error exits 2")
sys.exit(fx.finish())
