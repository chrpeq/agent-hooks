#!/usr/bin/env python3
"""Fixture suite for hooks/task-continue.py: Claude Code, Codex and Antigravity Stop payloads.

Builds a workspace with task records and Claude/Codex transcripts inside the fixture directory.
Run: python3 tests/test-task-continue.py   (exit 0 = all pass)
"""
import itertools
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import Fixture, toml  # noqa: E402

HOOK = "task-continue.py"
fx = Fixture("task-continue")
WS = fx.path("ws")
LANE = os.path.join(WS, ".agent", "tasks")
MARK = "[task-continue]"
SETTINGS = {"task_continue": {"exec_codes": ["ct", "cc", "cnc", "c", "g"], "continue_codes": ["cc", "c", "ct", "g"],
                              "stop_codes": ["x"], "non_exec_codes": ["r&a"]}}
fx.configure(json.loads(json.dumps(SETTINGS)))
EVENTS = os.path.join(fx.state, "task-continue", "events.jsonl")
sessions = (f"s{n}" for n in itertools.count(1))


def record(name, items, dil=None, snapshot=None, lane=LANE, icon=False):
    ic = (lambda glyph: glyph + " ") if icon else (lambda glyph: "")
    lines = ["# Fixture", ""]
    if dil:
        lines += [f"## {ic('⚠️')}Deferred Issue Log", "",
                  "| ID | Item | Kind | Class | What happened | Disposition applied | Question | Answer (time) |",
                  "|---|---|---|---|---|---|---|---|"] + dil + [""]
    lines += [f"## {ic('📋')}Task Checklist", "", "### Phase A", ""] + items + [""]
    if snapshot:
        lines += [f"## {ic('🏁')}Final Checklist Snapshot", ""] + snapshot + [""]
    return fx.write(os.path.join(lane, name), "\n".join(lines))


def claude_transcript(name, entries):
    rows = []
    for kind, value in entries:
        if kind == "prompt":
            rows.append({"type": "user", "message": {"role": "user", "content": value}})
        elif kind == "tool":
            rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t", "name": value[0], "input": value[1]}]}})
            rows.append({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}})
    return fx.write(fx.path("tx", name), "\n".join(json.dumps(r) for r in rows) + "\n")


def codex_transcript(name, entries):
    rows = [{"type": "session_meta", "payload": {"id": "s"}}]
    for kind, value in entries:
        if kind == "prompt":
            rows.append({"type": "response_item", "payload": {"type": "message", "role": "user",
                                                              "content": [{"type": "input_text", "text": value}]}})
        elif kind == "patch":
            rows.append({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": value}})
        elif kind == "exec":
            rows.append({"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input": value}})
    return fx.write(fx.path("tx", name), "\n".join(json.dumps(r) for r in rows) + "\n")


def stop(transcript, client="claude", session=None, cwd=WS, **extra):
    payload = {"hook_event_name": "Stop", "session_id": session or next(sessions), "transcript_path": transcript,
               "cwd": cwd, "stop_hook_active": False}
    if client == "codex":
        payload["turn_id"] = "turn-1"
    payload.update(extra)
    return payload


def agy_stop(prompt, **extra):
    payload = {"executionNum": 1, "terminationReason": "model_stop", "error": "", "fullyIdle": True,
               "conversationId": next(sessions), "workspacePaths": [WS], "transcriptPath": fx.path("tx", "agy.jsonl"),
               "artifactDirectoryPath": fx.path("agy"), "modelName": "fixture", "lastUserInput": prompt}
    payload.update(extra)
    return payload


def events():
    if not os.path.exists(EVENTS):
        return []
    with open(EVENTS, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def case(name, payload, expect, contains=(), excludes=(), log_class=None, raw=None, env=None, shape=None):
    before = len(events())
    rc, out, took, err = fx.run(HOOK, payload, raw=raw, env=env)
    blocked = bool(out) and out.get("decision") in ("block", "continue")
    ok = rc == 0 and blocked == (expect == "block") and took < 30
    text = (out or {}).get("reason", "")
    ok = ok and all(t in text for t in contains) and not any(t in text for t in excludes)
    if shape is not None:
        ok = ok and out is not None and set(out) == set(shape) and all(out[k] == v for k, v in shape.items() if v)
    if log_class is not None:
        new = events()[before:]
        ok = ok and bool(new) and new[-1]["class"] == log_class
    fx.check(ok, name, took, f"rc={rc} out={json.dumps(out)[:200] if out else None} err={err.strip()[:200]}")


items3 = ["- [x] **A.1** First.", "- [ ] **A.2** Second.", "- [ ] **A.3** Third."]
rec = record("261021-fixture-a.md", items3)
tick_edit = ("Edit", {"file_path": rec, "old_string": "- [ ] **A.1** First.", "new_string": "- [x] **A.1** First."})
base_tx = claude_transcript("c-tick.jsonl", [("prompt", f"ct {rec}"), ("tool", tick_edit)])

# Wire format of a block, per client
case("claude tick → block naming next items", stop(base_tx), "block", contains=("A.2", "A.3", MARK),
     log_class="uncovered", shape={"decision": "block", "reason": None})
case("codex execution request → block in the same shape", stop(codex_transcript("x-req.jsonl", [
    ("prompt", f"execute {rec}")]), client="codex"), "block", contains=("A.2",), shape={"decision": "block", "reason": None})
case("agy execution request → continue decision", agy_stop(f"execute {rec}"), "block", contains=("A.2", MARK),
     log_class="uncovered", shape={"decision": "continue", "reason": None})
case("agy question → explicit stop decision", agy_stop(f"what is {rec} about?"), "allow", shape={"decision": "stop"})
case("agy error termination → stop", agy_stop(f"execute {rec}", terminationReason="error"), "allow", shape={"decision": "stop"})
case("agy not fully idle → allow background", agy_stop(f"execute {rec}", fullyIdle=False), "allow", log_class="background",
     shape={"decision": "stop"})

# Phase scope
phase_done = record("261103-phase-only.md", ["- [x] **A.1** done.", "- [x] **A.2** done.", "- [ ] **B.1** later."])
case("phase A-only request → allow after A is done", stop(codex_transcript("x-phase-done.jsonl", [
    ("prompt", f"complete - phase A of:\n{phase_done}"),
    ("patch", f"*** Begin Patch\n*** Update File: {phase_done}\n@@\n-- [ ] **A.2** done.\n+- [x] **A.2** done.\n*** End Patch\n")]),
    client="codex"), "allow", log_class="phase-complete")
phase_open = record("261103-phase-open.md", ["- [x] **A.1** done.", "- [ ] **A.2** still open.", "- [ ] **B.1** later."])
case("phase A-only request → block unfinished A only", stop(codex_transcript("x-phase-open.jsonl", [
    ("prompt", f"complete - phase A of:\n{phase_open}")]), client="codex"),
    "block", contains=("A.2",), excludes=("B.1",), log_class="uncovered")
case("whole task request still blocks on B", stop(codex_transcript("x-whole-open.jsonl", [
    ("prompt", f"complete {phase_done}")]), client="codex"), "block", contains=("B.1",), log_class="uncovered")

# Engagement
case("codex apply_patch tick → block", stop(codex_transcript("x-patch.jsonl", [
    ("prompt", f"continue {rec}"),
    ("patch", f"*** Begin Patch\n*** Update File: {rec}\n@@\n-- [ ] **A.1** First.\n+- [x] **A.1** First.\n*** End Patch\n")]),
    client="codex"), "block", contains=("A.2",))
case("codex exec heredoc by basename → block", stop(codex_transcript("x-exec.jsonl", [
    ("prompt", f"execute {rec}"),
    ("exec", "const r = await tools.exec_command({cmd:\"python3 - <<'EOF'\\np='.agent/tasks/261021-fixture-a.md'\\n"
             "s=s.replace('- [ ] **A.1**','- [x] **A.1**')\\nEOF\"});")]), client="codex"), "block", contains=("A.2",))
case("prompt cue names record, no tick yet → block", stop(claude_transcript("c-cue.jsonl", [
    ("prompt", f"complete {rec}")])), "block", contains=("A.2",))
case("prompt by basename only → block", stop(claude_transcript("c-base.jsonl", [
    ("prompt", "finish 261021-fixture-a.md")])), "block", contains=("A.2",))

# Not engaged
case("prose quoting `[x]` beside the path is not a tick", stop(claude_transcript("c-prose.jsonl", [
    ("prompt", "write the framing"), ("tool", ("Write", {"file_path": fx.path("framing.md"),
                                                        "content": f"Derived task {rec}; a checklist tick `[x]` counts."}))])),
    "allow", log_class=None)
case("record read only, prompt without cue → no opinion", stop(claude_transcript("c-read.jsonl", [
    ("prompt", f"what is {rec} about?"), ("tool", ("Read", {"file_path": rec}))])), "allow")
done = record("261021-fixture-c.md", ["- [ ] **A.1** x."], lane=os.path.join(LANE, "c"))
case("record outside an active lane is ignored", stop(claude_transcript("c-done.jsonl", [
    ("prompt", f"ct {done}"), ("tool", ("Edit", {"file_path": done, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "allow")
case("agy tool payload ignored", {"toolCall": {"name": "x", "args": {}}}, "allow")
case("malformed stdin fails open", {}, "allow", raw="{not json")
case("missing transcript → no opinion", stop(fx.path("missing", "t.jsonl")), "allow")

# Allowed stops
complete = record("261021-fixture-b.md", ["- [x] **A.1** a.", "- [x] **A.2** b."], snapshot=["- [ ] **A.1** a."])
case("all done (snapshot ignored) → allow complete", stop(claude_transcript("c-complete.jsonl", [
    ("prompt", f"ct {complete}"), ("tool", ("Edit", {"file_path": complete, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "allow", log_class="complete")
parked = record("261021-fixture-d.md", ["- [x] **A.1** a.", "- [ ] **A.2** b. Parked: Q1", "- [ ] **A.3** c. `Moved: /x/act.md A.1`"])
case("remaining items parked or moved → allow covered", stop(claude_transcript("c-parked.jsonl", [
    ("prompt", f"ct {parked}"), ("tool", ("Edit", {"file_path": parked, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "allow", log_class="covered")
dil_open = record("261021-fixture-e.md", ["- [x] **A.1** a.", "- [ ] **A.2** b."],
                  dil=["| Q1 | A.2 | Question | C2 | money figure | prepared | Fee? Options (a) | — |"])
case("open Deferred Issue Log row covers item → allow", stop(claude_transcript("c-dil.jsonl", [
    ("prompt", f"ct {dil_open}"), ("tool", ("Edit", {"file_path": dil_open, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "allow", log_class="covered")
dil_done = record("261021-fixture-f.md", ["- [x] **A.1** a.", "- [ ] **A.2** b."],
                  dil=["| Q1 | A.2 | Question | C2 | money figure | prepared | Fee? | answered 261021-120000 |"])
case("answered Deferred Issue Log row does not cover → block", stop(claude_transcript("c-dil2.jsonl", [
    ("prompt", f"ct {dil_done}"), ("tool", ("Edit", {"file_path": dil_done, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "block", contains=("A.2",))
case("owner x after earlier ticks → not engaged", stop(claude_transcript("c-x.jsonl", [
    ("prompt", f"ct {rec}"), ("tool", tick_edit), ("prompt", "x")])), "allow")
case("owner stop mid-sentence while ticking → allow owner-stop", stop(claude_transcript("c-pause.jsonl", [
    ("prompt", f"ct {rec}"), ("prompt", "ok thanks, please stop here for today"), ("tool", tick_edit)])),
    "allow", log_class="owner-stop")
case("leading pause while ticking → allow owner-stop", stop(claude_transcript("c-pause2.jsonl", [
    ("prompt", f"ct {rec}"), ("prompt", "pause there, I need to check something"), ("tool", tick_edit)])),
    "allow", log_class="owner-stop")
case("hook feedback is not mistaken for an owner prompt", stop(claude_transcript("c-fb.jsonl", [
    ("prompt", f"ct {rec}"), ("tool", tick_edit), ("prompt", f"Stop hook feedback: {MARK} x stop")])),
    "block", contains=("A.2",))
case("plan mode → allow", stop(base_tx, permission_mode="plan"), "allow")
case("background task in flight → allow", stop(base_tx, background_tasks=[{"type": "subagent"}]), "allow", log_class="background")
case("scheduled wakeup → allow", stop(base_tx, session_crons=[{"id": "c"}]), "allow", log_class="background")

# Stall cap and progress reset
case("stall 1 → block", stop(base_tx, session="stall"), "block")
case("stall 2 → block", stop(base_tx, session="stall"), "block")
case("stall 3 → final block warns", stop(base_tx, session="stall"), "block", contains=("last refusal",))
case("stall 4 → allow logged stalled", stop(base_tx, session="stall"), "allow", log_class="stalled")
prog = record("261021-fixture-g.md", items3)
prog_tx = claude_transcript("c-prog.jsonl", [("prompt", f"ct {prog}"), ("tool", (
    "Edit", {"file_path": prog, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])
for n in range(3):
    case(f"progress run block {n + 1}", stop(prog_tx, session="prog"), "block")
record("261021-fixture-g.md", ["- [x] **A.1** First.", "- [x] **A.2** Second.", "- [ ] **A.3** Third."])
case("progress resets stall counter → block again", stop(prog_tx, session="prog"), "block")
case("next turn prompt resets counter", stop(claude_transcript("c-prog2.jsonl", [
    ("prompt", f"ct {prog}"), ("tool", ("Edit", {"file_path": prog, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"})),
    ("prompt", "cc")]), session="prog"), "block")

# Question and review cues
case("side question after earlier tick → not engaged", stop(claude_transcript("c-side.jsonl", [
    ("prompt", f"ct {rec}"), ("tool", tick_edit), ("prompt", "what does the disk report say?"),
    ("tool", ("Bash", {"command": "du -sh /srv/data"}))])), "allow")
case("question naming record → not engaged", stop(claude_transcript("c-q.jsonl", [
    ("prompt", f"what do you think of {rec}?")])), "allow")
case("review shorthand naming record → not engaged", stop(claude_transcript("c-ra.jsonl", [
    ("prompt", f"r&a {rec} — do not change anything, just advise")])), "allow")
case("reviewer brief naming record → not engaged", stop(codex_transcript("x-review.jsonl", [
    ("prompt", f"You are an independent reviewer. Do NOT edit any file. Review Phase A of task {rec}. Run: python3 x.py")]),
    client="codex"), "allow")
case("notes file quoting a tick and the path → not engaged", stop(claude_transcript("c-notes.jsonl", [
    ("prompt", "write my notes"), ("tool", ("Write", {"file_path": fx.path("notes.md"), "content": f"- [x] reviewed {rec}\n"}))])),
    "allow")
case("bare continue resumes record ticked in an earlier turn → block", stop(claude_transcript("c-resume.jsonl", [
    ("prompt", f"ct {rec}"), ("tool", tick_edit), ("prompt", "continue")])), "block", contains=("A.2",))
case("path then short code engages → block", stop(claude_transcript("c-tail.jsonl", [
    ("prompt", f"{rec} ct")])), "block", contains=("A.2",))

# Deferred Issue Log robustness and shared blockers
dil_nonstd = record("261021-fixture-h.md", ["- [x] **A.1** a.", "- [ ] **A.2** b."],
                    dil=["| Q1 | A.2 | Question | C2 | money | prepared | Fee? | 261021-120000 |"])
with open(dil_nonstd, encoding="utf-8") as handle:
    body = handle.read().replace("| Answer (time) |", "| Raised |")
fx.write(dil_nonstd, body)
case("Deferred Issue Log without an Answer column cannot cover work", stop(claude_transcript("c-nonstd.jsonl", [
    ("prompt", f"ct {dil_nonstd}")])), "block", contains=("A.2",), log_class="uncovered")
dil_extra = record("261110-fixture-extra.md", ["- [ ] **A.2** b.", "- [ ] **A.3** c."],
                   dil=["| Q1 | A.2, A.3 | Question | C4 | review | prepared | decide | — | Owner accepted |"])
case("an answer appended as an extra cell cannot cover work", stop(claude_transcript("c-extra.jsonl", [
    ("prompt", f"ct {dil_extra}")])), "block", contains=("A.2", "A.3"), log_class="uncovered")
broad = record("261110-fixture-broad.md", ["- [ ] **A.1** one. Blocked: Q1", "- [ ] **A.2** two. Blocked: Q1",
                                           "- [ ] **A.3** three. Blocked: Q1"])
broad_tx = stop(claude_transcript("c-broad.jsonl", [("prompt", f"ct {broad}")]), session="broad")
case("one blocker covering three items prompts a dependency check", broad_tx, "block",
     contains=("specific dependency", "independent"), log_class="broad-coverage")
case("shared blocker reminder only once per turn", broad_tx, "allow", log_class="coverage-reminded")
case("phase scope excludes covered other phases", stop(claude_transcript("c-broad-phase.jsonl", [
    ("prompt", f"complete phase B of {broad}")])), "allow", log_class="phase-complete")
case("owner stop overrides the shared-blocker reminder", stop(claude_transcript("c-broad-stop.jsonl", [
    ("prompt", f"ct {broad}"), ("prompt", "stop now"), ("tool", ("Edit", {"file_path": broad,
      "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])), "allow", log_class="owner-stop")

# Edge forms
case("dashless tick edit counts", stop(claude_transcript("c-dashless.jsonl", [("prompt", f"ct {rec}"), ("prompt", "go on"), ("tool", (
    "Edit", {"file_path": rec, "old_string": "[ ] **A.1** First.", "new_string": "[x] **A.1** First."}))])), "block", contains=("A.2",))
case("editing a done line's note is not a tick", stop(claude_transcript("c-note.jsonl", [("prompt", "add a note to A.1"), ("tool", (
    "Edit", {"file_path": rec, "old_string": "- [x] **A.1** First.", "new_string": "- [x] **A.1** First. Note."}))])), "allow")
case("'continue, finish phase A' resumes", stop(claude_transcript("c-cont2.jsonl", [
    ("prompt", f"ct {rec}"), ("tool", tick_edit), ("prompt", "continue, finish phase A")])), "block", contains=("A.2",))
case("\"execute <rec> and don't stop until done\" engages", stop(claude_transcript("c-dontstop.jsonl", [
    ("prompt", f"execute {rec} and don't stop until done")])), "block", contains=("A.2",))
case("codex hook_prompt feedback does not regroup the turn", stop(codex_transcript("x-hookprompt.jsonl", [
    ("prompt", f"ct {rec}"), ("patch", f"*** Begin Patch\n*** Update File: {rec}\n@@\n-- [ ] **A.1** First.\n+- [x] **A.1** First.\n*** End Patch\n"),
    ("prompt", "<hook_prompt hook_run_id=\"x\">report-check: unresolved.</hook_prompt>")]), client="codex"), "block", contains=("A.2",))
queued = claude_transcript("c-queued.jsonl", [("prompt", f"ct {rec}"), ("tool", tick_edit)])
with open(queued, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"type": "attachment", "attachment": {"type": "queued_command", "prompt": "please stop here for today"}}) + "\n")
    handle.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t2", "name": "Edit", "input": tick_edit[1]}]}}) + "\n")
case("queued owner stop mid-turn → allow owner-stop", stop(queued), "allow", log_class="owner-stop")
notif = claude_transcript("c-notif.jsonl", [("prompt", f"ct {rec}"), ("tool", tick_edit)])
with open(notif, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"type": "attachment", "attachment": {"type": "queued_command", "prompt": "<task-notification>\n<summary>x</summary>"}}) + "\n")
case("queued task notification is not an owner prompt", stop(notif), "block", contains=("A.2",))

# Execution authority: a housekeeping tick in a record nobody asked this session to execute
case("tick without any execution request for the record → not engaged", stop(claude_transcript("c-housekeep.jsonl", [
    ("prompt", "create the task file in that ws"), ("prompt", "there are two task files there"), ("tool", tick_edit)])), "allow")
own = os.path.join(LANE, "261021-fixture-own.md")
own_body = "## Task Checklist\n\n- [ ] **A.1** a.\n- [ ] **A.2** b.\n"
own_tick = ("Edit", {"file_path": own, "old_string": "- [ ] **A.1** a.", "new_string": "- [x] **A.1** a."})
fx.write(own, "## Task Checklist\n\n- [x] **A.1** a.\n- [ ] **A.2** b.\n")
case("session-created task after an owner go, then ticked → block", stop(claude_transcript("c-own-go.jsonl", [
    ("prompt", "go"), ("tool", ("Write", {"file_path": own, "content": own_body})), ("tool", own_tick)])), "block", contains=("A.2",))
case("session-created task, later owner continue → block", stop(claude_transcript("c-own-cont.jsonl", [
    ("prompt", "frame this properly"), ("tool", ("Write", {"file_path": own, "content": own_body})),
    ("prompt", "continue"), ("tool", own_tick)])), "block", contains=("A.2",))
case("session-created task on 'create the task file', housekeeping tick → not engaged", stop(claude_transcript("c-own-make.jsonl", [
    ("prompt", "create the task file in that ws for this"), ("tool", ("Write", {"file_path": own, "content": own_body})),
    ("prompt", "there are two task files there"), ("tool", own_tick)])), "allow")

# Icon-form headings
icon_rec = record("261103-fixture-icon.md", items3, icon=True)
case("icon form: `## 📋 Task Checklist` open items → block", stop(claude_transcript("c-icon.jsonl", [
    ("prompt", f"ct {icon_rec}"), ("tool", ("Edit", {"file_path": icon_rec, "old_string": "- [ ] **A.1** First.",
                                                  "new_string": "- [x] **A.1** First."}))])),
    "block", contains=("A.2", "A.3"), log_class="uncovered")
icon_dil = record("261103-fixture-icon-e.md", ["- [x] **A.1** a.", "- [ ] **A.2** b."],
                  dil=["| Q1 | A.2 | Question | C2 | money figure | prepared | Fee? Options (a) | — |"], icon=True)
case("icon form: open `## ⚠️ Deferred Issue Log` row covers item → allow covered", stop(claude_transcript("c-icon-e.jsonl", [
    ("prompt", f"ct {icon_dil}"), ("tool", ("Edit", {"file_path": icon_dil, "old_string": "- [ ] **A.1**", "new_string": "- [x] **A.1**"}))])),
    "allow", log_class="covered")
ascii_tok = record("261103-fixture-icon-x.md", ["- [x] **A.1** a.", "- [ ] **A.2** b."])
with open(ascii_tok, encoding="utf-8") as handle:
    body = handle.read().replace("## Task Checklist", "## X Task Checklist")
fx.write(ascii_tok, body)
case("ASCII token before heading is not an icon → no checklist → allow", stop(claude_transcript("c-icon-x.jsonl", [
    ("prompt", f"ct {ascii_tok}")])), "allow")

# Vocabulary comes from the config: without the shorthand, "ct <record>" is not an execution request.
plain = fx.write(fx.path("plain.toml"), toml({"general": {"home": fx.home, "state_dir": fx.path("state-plain")}}))
case("default vocabulary: shorthand is not an execution request", stop(claude_transcript("c-plain.jsonl", [
    ("prompt", f"ct {rec}")])), "allow", env={"AGENT_HOOKS_CONFIG": plain})
case("default vocabulary: plain 'execute' engages", stop(claude_transcript("c-plain2.jsonl", [
    ("prompt", f"execute {rec}")])), "block", contains=("A.2",), env={"AGENT_HOOKS_CONFIG": plain})

# Failure modes: an exceeded budget is an internal error that allows the stop and is logged as fail-open.
budget = fx.write(fx.path("budget.toml"), toml({"general": {"home": fx.home, "state_dir": fx.state},
                                                "task_continue": {**SETTINGS["task_continue"], "budget_seconds": 0.0}}))
case("budget exhausted → allow and log fail-open", stop(base_tx), "allow", log_class="fail-open",
     env={"AGENT_HOOKS_CONFIG": budget})
broken = fx.write(fx.path("broken.toml"), "[task_continue]\nstall_limit = \"three\"\n")
rc, out, took, err = fx.run(HOOK, stop(base_tx), env={"AGENT_HOOKS_CONFIG": broken})
fx.check(rc == 0 and not out and "failing open" in err, "invalid config → no decision, reason on stderr", took, (out, err))

# Report mode
rep = fx.command([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", HOOK),
                  "--report", "1"])
fx.check(rep.returncode == 0 and "block:uncovered=" in rep.stdout and "allow:stalled=1" in rep.stdout,
         "--report summarises the event log", 0.0, rep.stdout.strip()[:300])
chk = fx.command([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", HOOK),
                  "--check", parked])
fx.check(chk.returncode == 0 and json.loads(chk.stdout)["covered"] == ["A.2", "A.3"], "--check lists covered items", 0.0,
         chk.stdout[:300])
bad = fx.command([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", HOOK),
                  "--report", "abc"])
fx.check(bad.returncode == 2 and "Traceback" not in bad.stderr and "invalid int value" in bad.stderr,
         "--report with a non-numeric day count is a usage error, not a traceback", 0.0, bad.stderr[-300:])
sys.exit(fx.finish())
