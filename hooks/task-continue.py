#!/usr/bin/env python3
"""task-continue — refuse an AI turn-end while the task record it was asked to execute has uncovered open items.

Registered on the main-agent Stop event (Claude Code, Codex; Antigravity from its documented Stop contract).
Engages only when, in the current owner turn, this session is executing an active-lane task record: a direct child
`.md` of `<workspace>/<control_dir>/<lane>/` (config [task_continue]). It counts the record's unchecked checklist
items, treats an item as covered when it carries a cover marker (`Parked:`, `Blocked:`, `Moved:`) or an unanswered
Deferred Issue Log row names its ID, and blocks the stop while anything is uncovered, unless an allow condition
holds. Every engaged decision and every fail-open is appended to <state_dir>/task-continue/events.jsonl. Any
internal error, missing input or exceeded time budget allows the stop.

  task-continue.py                  hook mode (payload on stdin)
  task-continue.py --report [DAYS]  summarise the event log (default 7 days)
  task-continue.py --check RECORD   print the parsed open/covered items of one record
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sys
import time

OPERATOR_COMMANDS = ("--report", "--check")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hooklib as h
except Exception as error:  # noqa: BLE001 — hook mode fails open; an operator command says why
    if sys.argv[1:2] and sys.argv[1] in OPERATOR_COMMANDS:
        print(f"task-continue: cannot import the shared library: {error}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)

RECORD_LIMIT = 4 * 1024 * 1024
TICK_RE = re.compile(r"-\s\[[xX]\]")   # checkbox list syntax, not prose that merely quotes `[x]`
BOX_DONE_RE = re.compile(r"\[[xX]\]")
BOX_OPEN_RE = re.compile(r"\[ \]")
WRITE_RE = re.compile(r"\.replace\(|\bwrite|\bsed\s+-\w*i|\bperl\s+-\w*i|\btee\b|>>?\s*\S|apply_patch|\bmv\b")
FILLER = r"^(?:(?:please|ok|okay|now|then|and|right|so|good|great|yes|thanks)[\s,.!]+)*"
EXEC_WORDS = r"execute|complete|continue|finish|implement|proceed|resume|do|go|run|start|build|carry on|keep going"
CONTINUE_WORDS = r"continue|carry on|keep going|proceed|resume|go(?: on)?"
KEEP_GOING_RE = re.compile(r"\b(?:do not|don'?t)\s+stop\b", re.I)
NOT_EXEC_WORDS = (r"\bdo not\b|\bdon'?t\b|\bwithout chang|\bno (?:changes|edits)\b|\bread[- ]only\b|\bjust advise\b"
                  r"|\breview\b|\badvise\b|\bexplain\b|\bdo you\b|\bcan you tell\b|\bwhat\b|\bwhy\b|\bhow\b")
STOP_WORDS = (r"^\s*(?:stop|pause|hold|halt|wait)\b"
              r"|\b(?:stop|pause|hold|halt)(?:\s+(?:it|work|working|the task|this))?\s+(?:here|there|now|for now"
              r"|for today|at this point)\b|\b(?:stop|pause|halt)[.!]?\s*$|\bplan mode\b")
PHASE_REF_RE = re.compile(r"\bphase\s+([A-Z])\b", re.I)
PHASE_LIMIT_RE = re.compile(r"\bphase\s+([A-Z])\b\s*(?:of\b|for\b|only\b|:?\s*$)", re.I)
ITEM_ID_RE = re.compile(r"\*\*([A-Z][A-Za-z]{0,3}\.\d+[a-z]?)\*\*|^\s*([A-Z][A-Za-z]{0,3}\.\d+[a-z]?)\b")
ID_ANY_RE = re.compile(r"[A-Z][A-Za-z]{0,3}\.\d+[a-z]?")
# A heading may carry one icon token that starts with a non-ASCII character (`## 📋 Task Checklist`).
ICON_TOKEN = r"(?:[^\x00-\x7f]\S*\s+)?"


class Settings:
    """Compiled vocabulary from [task_continue]; built once per process in configure()."""

    def __init__(self, cfg: dict):
        c = cfg["task_continue"]
        self.c = c
        self.state_dir = os.path.join(cfg["general"]["state_dir"], "task-continue")
        self.deadline = time.monotonic() + float(c["budget_seconds"])
        lanes = "|".join(re.escape(lane) for lane in c["lanes"])
        stop = r"[^\s'\"`<>|;:(){}\[\]\\,]"
        self.path_re = re.compile(rf"(/{stop}*?/{re.escape(c['control_dir'])}/(?:{lanes})/[^/\s'\"`<>|;:(){{}}\[\]\\,]+\.md)")
        self.base_re = re.compile(rf"(?<![\w.-])({c['record_basename_pattern']})\b")
        exec_codes = _codes(c["exec_codes"])
        continue_codes = _codes(c["continue_codes"])
        self.exec_lead = re.compile(FILLER + rf"(?:{EXEC_WORDS}{exec_codes})(?![\w-])", re.I)
        self.exec_tail = re.compile(rf"(?:^|\s)(?:{exec_codes.lstrip('|') or '(?!)'})[.!]?\s*$", re.I)
        self.continue_lead = re.compile(FILLER + rf"(?:{CONTINUE_WORDS}{continue_codes})(?![\w-])", re.I)
        non_exec = "".join(rf"|(?<![\w-]){_code(code)}(?![\w-])" for code in c["non_exec_codes"])
        self.not_exec = re.compile(NOT_EXEC_WORDS + non_exec, re.I)
        stop_codes = "".join(rf"|^\s*{_code(code)}(?![\w-])" for code in c["stop_codes"])
        self.owner_stop = re.compile(STOP_WORDS + stop_codes, re.I)
        headings = "|".join(re.escape(x) for x in c["checklist_headings"])
        self.checklist_head = re.compile(rf"^##\s+{ICON_TOKEN}(?:{headings})\b")
        self.dil_head = re.compile(rf"^##\s+{ICON_TOKEN}{re.escape(c['deferred_heading'])}\b")
        markers = "|".join(re.escape(m) for m in c["cover_markers"]) or "(?!)"
        self.marker = re.compile(rf"\b(?:{markers}):")
        self.marker_source = re.compile(rf"\b(?:{markers}):\s*(Q\d+)\b")
        self.open_answers = {a.lower() for a in c["open_answers"]}


S: Settings | None = None


def _code(code: str) -> str:
    """A configured shorthand as a pattern: literal, with any internal space matching optional whitespace."""
    return r"\s*".join(re.escape(part) for part in code.split())


def _codes(codes: list[str]) -> str:
    return "".join("|" + _code(code) for code in sorted(codes, key=len, reverse=True))


def configure() -> Settings:
    global S
    if S is None:
        S = Settings(h.config())
    return S


def check_time() -> None:
    if S.deadline - time.monotonic() <= 0:
        raise TimeoutError("time budget exhausted")


# ---------------------------------------------------------------- transcript

def _text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _injected(text: str) -> bool:
    """Client-generated user-role messages that are not owner prompts."""
    head = text.lstrip()[:200]
    return (S.c["mark"] in text or head.startswith("Stop hook feedback") or head.startswith("<environment_context")
            or head.startswith("# AGENTS.md instructions") or head.startswith("<user_instructions")
            or head.startswith("<turn_aborted") or head.startswith("[Request interrupted")
            or "<hook_prompt" in head or head.startswith("<task-notification") or head.startswith("<system-reminder"))


def read_transcript(path: str) -> list[tuple]:
    """Ordered entries ("prompt", text) and ("tool", name, input, text) for Claude or Codex JSONL transcripts.

    No size cap: the time budget bounds the scan, and running out of time fails open and is logged."""
    entries: list[tuple] = []
    if not path or not os.path.isfile(path) or os.path.islink(path):
        return entries
    with open(path, "rb") as handle:
        for count, raw in enumerate(handle):
            if count % 500 == 0:
                check_time()
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            payload = item.get("payload")
            if isinstance(payload, dict) and item.get("type") == "response_item":   # Codex
                kind = payload.get("type")
                if kind == "function_call":
                    value = payload.get("arguments")
                    entries.append(("tool", str(payload.get("name") or ""), value, _text(value)))
                elif kind in ("custom_tool_call", "local_shell_call"):
                    value = payload.get("input", payload.get("action"))
                    entries.append(("tool", str(payload.get("name") or ""), value, _text(value)))
                elif kind == "message" and payload.get("role") == "user":
                    parts = [c.get("text", "") for c in payload.get("content") or []
                             if isinstance(c, dict) and c.get("type") in ("input_text", "text")]
                    text = "\n".join(p for p in parts if isinstance(p, str))
                    if text.strip() and not _injected(text):
                        entries.append(("prompt", text))
                continue
            attachment = item.get("attachment")
            if item.get("type") == "attachment" and isinstance(attachment, dict) \
                    and attachment.get("type") == "queued_command" and isinstance(attachment.get("prompt"), str):
                if attachment["prompt"].strip() and not _injected(attachment["prompt"]):
                    entries.append(("prompt", attachment["prompt"]))
                continue
            message = item.get("message")
            if not isinstance(message, dict):
                continue
            if item.get("type") == "assistant":                                       # Claude
                for part in message.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "tool_use":
                        value = part.get("input")
                        entries.append(("tool", str(part.get("name") or ""), value, _text(value)))
            elif item.get("type") == "user" and not item.get("isMeta") and not item.get("isCompactSummary"):
                content = message.get("content")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    text = "\n".join(p.get("text", "") for p in content
                                     if isinstance(p, dict) and p.get("type") == "text")
                else:
                    text = ""
                if text.strip() and not _injected(text):
                    entries.append(("prompt", text))
    return entries


def turns(entries: list[tuple]) -> tuple[str, list[list[tuple]]]:
    """(latest real prompt, tool entries grouped by owner turn; the last group is the current turn)."""
    groups: list[list[tuple]] = [[]]
    last = ""
    for entry in entries:
        if entry[0] == "prompt":
            last = entry[1]
            groups.append([])
        else:
            groups[-1].append(entry)
    return last, groups


def first_line(text: str) -> str:
    for line in text.strip().splitlines():
        if line.strip():
            return line.strip()[:300]
    return ""


def created_then_go(entries: list[tuple], record: str, cwd: str) -> bool:
    """This session created the record (whole-file Write or patch Add File) and an owner go or continuation
    came in the creating turn or later, e.g. "go" and the AI frames, creates and executes its own task."""
    prompt_at = ""
    created = False
    for entry in entries:
        if entry[0] == "prompt":
            prompt_at = entry[1]
            if created and (is_exec_request(prompt_at) or is_continue(prompt_at)):
                return True
            continue
        _, name, value, text = entry
        made = (isinstance(value, dict) and isinstance(value.get("content"), str)
                and isinstance(value.get("file_path"), str) and same_target(value["file_path"], record, cwd))
        made = made or bool(re.search(r"\*\*\* Add File:\s*" + re.escape(record), text.replace("\\n", "\n")))
        if made and not created:
            created = True
            if is_exec_request(prompt_at) or is_continue(prompt_at):
                return True
    return False


def is_exec_request(prompt: str) -> bool:
    line = first_line(prompt)
    if not line or line.endswith("?") or S.not_exec.search(KEEP_GOING_RE.sub(" ", line)):
        return False
    return bool(S.exec_lead.search(line) or S.exec_tail.search(line))


def is_continue(prompt: str) -> bool:
    """A continuation of earlier work: the first line leads with a continue word and is not a question."""
    line = first_line(prompt)
    return (bool(line) and not line.endswith("?") and S.continue_lead.match(line) is not None
            and not S.not_exec.search(KEEP_GOING_RE.sub(" ", line)))


def owner_stop(prompt: str) -> bool:
    return S.owner_stop.search(first_line(prompt)) is not None


def requested_phase(prompt: str) -> str | None:
    """Return one explicitly requested phase; ambiguous or whole-task requests stay whole-task."""
    if not is_exec_request(prompt):
        return None
    line = first_line(prompt)
    if re.search(r"\b(?:all|every)\s+phases?\b|\b(?:whole|entire)\s+task\b", line, re.I):
        return None
    if len(PHASE_REF_RE.findall(line)) != 1:
        return None
    match = PHASE_LIMIT_RE.search(line)
    return match.group(1).upper() if match else None


# ---------------------------------------------------------------- record discovery

def active_record(path: str) -> bool:
    path = os.path.normpath(path)
    lane = os.path.dirname(path)
    return (os.path.basename(lane) in S.c["lanes"] and os.path.basename(os.path.dirname(lane)) == S.c["control_dir"]
            and os.path.basename(path) not in S.c["excluded_names"] and os.path.isfile(path))


def lane_dirs(cwd: str, paths: set[str]) -> list[str]:
    dirs: list[str] = []
    probe = os.path.normpath(cwd or "/")
    while True:
        if os.path.isdir(os.path.join(probe, S.c["control_dir"])):
            dirs += [os.path.join(probe, S.c["control_dir"], lane) for lane in S.c["lanes"]]
            break
        if probe == "/":
            break
        probe = os.path.dirname(probe)
    dirs += [h.absolute(d, "/") for d in S.c["extra_lane_dirs"]]
    dirs += sorted({os.path.dirname(os.path.normpath(p)) for p in paths})
    seen: list[str] = []
    for d in dirs:
        if d not in seen and os.path.isdir(d):
            seen.append(d)
    return seen


def find_records(cwd: str, texts: list[str]) -> set[str]:
    absolute: set[str] = set()
    bases: set[str] = set()
    for text in texts:
        for match in S.path_re.findall(text):
            absolute.add(os.path.normpath(match))
        bases.update(S.base_re.findall(text))
    found = {p for p in absolute if active_record(p)}
    for directory in lane_dirs(cwd, absolute):
        for base in bases:
            candidate = os.path.join(directory, base)
            if active_record(candidate):
                found.add(candidate)
    return found


def mentions(text: str, record: str) -> bool:
    return record in text or re.search(rf"(?<![\w.-]){re.escape(os.path.basename(record))}", text) is not None


def same_target(target: str, record: str, cwd: str) -> bool:
    target = target.strip().strip("'\"")
    if not target:
        return False
    if os.path.isabs(target):
        return os.path.normpath(target) == record
    return os.path.normpath(os.path.join(cwd, target)) == record or record.endswith("/" + os.path.normpath(target))


def patch_ticks(text: str, record: str, cwd: str) -> bool:
    """A patch section for the record that removes an open box and adds a done one (an Add File may only add)."""
    current, added_file, removed_open, added_done = None, False, 0, 0
    for line in text.splitlines():
        match = re.match(r"^\*\*\* (Update|Add|Delete) File:\s*(.+)$", line.strip())
        if match:
            if current and added_done and (removed_open or added_file):
                return True
            current = same_target(match.group(2), record, cwd)
            added_file, removed_open, added_done = match.group(1) == "Add", 0, 0
            continue
        if current and line.startswith("-") and BOX_OPEN_RE.search(line):
            removed_open += 1
        elif current and line.startswith("+") and BOX_DONE_RE.search(line):
            added_done += 1
    return bool(current and added_done and (removed_open or added_file))


def tick_evidence(entry: tuple, record: str, cwd: str) -> bool:
    """True when this tool call completed an item in `record` itself (not merely quoted it)."""
    _, name, value, text = entry
    if isinstance(value, dict) and isinstance(value.get("file_path"), str):          # Claude file tools
        if not same_target(value["file_path"], record, cwd):
            return False
        if isinstance(value.get("content"), str):                                   # whole-file Write
            return bool(TICK_RE.search(value["content"]))
        pairs = [(value.get("old_string"), value.get("new_string"))]
        pairs += [(e.get("old_string"), e.get("new_string")) for e in value.get("edits") or [] if isinstance(e, dict)]
        return any(isinstance(old, str) and isinstance(new, str) and BOX_DONE_RE.search(new)
                   and len(BOX_OPEN_RE.findall(new)) < len(BOX_OPEN_RE.findall(old)) for old, new in pairs)
    if "*** Begin Patch" in text:                                                    # Codex apply_patch
        return patch_ticks(text.replace("\\n", "\n"), record, cwd)
    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return False
    return mentions(text, record) and bool(TICK_RE.search(text)) and bool(WRITE_RE.search(text))


# ---------------------------------------------------------------- record parsing

def parse_record(path: str) -> dict:
    with open(path, "rb") as handle:
        data = handle.read(RECORD_LIMIT + 1)
    if len(data) > RECORD_LIMIT:
        raise ValueError("record exceeds bounded inspection")
    lines = data.decode("utf-8", "replace").splitlines()
    items: list[dict] = []
    section = None
    current = None
    for line in lines:
        if line.startswith("## "):
            section = "checklist" if S.checklist_head.match(line) else None
            current = None
            continue
        if section != "checklist":
            continue
        box = re.match(r"^\s*- \[([ xX])\]\s*(.*)$", line)
        if box:
            current = {"done": box.group(1) != " ", "text": box.group(2)}
            items.append(current)
        elif current is not None and line.strip() and not line.lstrip().startswith(("#", "<!--")):
            current["text"] += " " + line.strip()
        elif not line.strip():
            current = None
    covered_ids: set[str] = set()
    dil_sources: dict[str, set[str]] = {}
    in_dil = False
    answer_col = None
    dil_columns = None
    for line in lines:
        if line.startswith("## "):
            in_dil = bool(S.dil_head.match(line))
            answer_col = None
            dil_columns = None
            continue
        if not in_dil or not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and cells[0].strip("* ").upper() == "ID":
            heads = [c.strip("* ").lower() for c in cells]
            answer_col = next((i for i, c in enumerate(heads) if c.startswith("answer")), None)
            dil_columns = len(cells)
            continue
        if len(cells) < 2 or not re.match(r"^Q\d+$", cells[0].strip("* ")):
            continue
        # A table without an Answer header, or a row with the wrong number of cells, cannot establish an
        # unanswered question: an answer appended as an extra cell must not leave work looking covered.
        if answer_col is None or dil_columns is None or len(cells) != dil_columns:
            continue
        answer = cells[answer_col]
        if answer.strip("*` ").lower() in S.open_answers:
            ids = ID_ANY_RE.findall(cells[1])
            covered_ids.update(ids)
            for ident in ids:
                dil_sources.setdefault(ident, set()).add(cells[0].strip("* "))
    marked_ids = {item_id(i["text"]) for i in items if not i["done"] and S.marker.search(i["text"])} - {None}
    marker_sources: dict[str, set[str]] = {}
    for item in items:
        ident = item_id(item["text"])
        if not item["done"] and ident:
            marker_sources.setdefault(ident, set()).update(S.marker_source.findall(item["text"]))
    return {"items": items, "dil_covered": covered_ids, "dil_sources": dil_sources,
            "marked_ids": marked_ids, "marker_sources": marker_sources}


def item_id(text: str) -> str | None:
    match = ITEM_ID_RE.search(text)
    return (match.group(1) or match.group(2)) if match else None


def classify(open_items: list[dict], parsed: dict) -> tuple[list[dict], list[dict]]:
    covered, uncovered = [], []
    for item in open_items:
        ident = item_id(item["text"])
        if S.marker.search(item["text"]) or (ident and (ident in parsed["dil_covered"] or ident in parsed["marked_ids"])):
            covered.append(item)
        else:
            uncovered.append(item)
    return covered, uncovered


# ---------------------------------------------------------------- state and log

def log_event(event: dict) -> None:
    os.makedirs(S.state_dir, mode=0o700, exist_ok=True)
    path = os.path.join(S.state_dir, "events.jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- decision

def gather(payload: dict, call: h.Call) -> list[tuple]:
    if call.client == "agy":
        # The Antigravity transcript schema is undocumented; its Stop payload carries the latest prompt only,
        # so only the "prompt" trigger can engage there.
        prompt = payload.get("lastUserInput")
        return [("prompt", prompt)] if isinstance(prompt, str) and prompt.strip() else []
    return read_transcript(str(payload.get("transcript_path") or ""))


def evaluate(payload: dict, call: h.Call) -> dict:
    """Decision for one Stop payload: {decision, reason_class, records, engaged, ...}."""
    if str(payload.get("permission_mode") or "") == "plan":
        return {"decision": "allow", "reason_class": "plan", "records": [], "engaged": False}
    cwd = call.cwd
    entries = gather(payload, call)
    last_prompt, groups = turns(entries)
    exec_prompts = [e[1] for e in entries if e[0] == "prompt" and is_exec_request(e[1])]
    current = groups[-1]
    earlier = [e for g in groups[:-1] for e in g]
    exec_request = is_exec_request(last_prompt)
    continue_only = is_continue(last_prompt)
    texts = [e[3] for e in current] + [last_prompt] + ([e[3] for e in earlier] if continue_only else [])
    engaged: list[dict] = []
    for record in sorted(find_records(cwd, texts)):
        check_time()
        parsed = parse_record(record)
        trigger = None
        # A tick or resume engages only when an owner prompt in this session asked to execute this record;
        # a housekeeping tick in a record nobody asked this session to execute is not execution.
        authorised = any(mentions(p, record) for p in exec_prompts) or created_then_go(entries, record, cwd)
        scope_prompt = next((p for p in reversed(exec_prompts) if mentions(p, record)), "")
        phase_scope = requested_phase(scope_prompt)
        if authorised and any(tick_evidence(e, record, cwd) for e in current):
            trigger = "tick"
        elif exec_request and mentions(last_prompt, record):
            trigger = "prompt"
        elif authorised and continue_only and any(tick_evidence(e, record, cwd) for e in earlier):
            trigger = "resume"
        if not trigger:
            continue
        open_items = [i for i in parsed["items"] if not i["done"]]
        if phase_scope:
            # Unnumbered items stay in scope; only explicit other-phase IDs are excluded.
            open_items = [i for i in open_items if not item_id(i["text"])
                          or item_id(i["text"]).startswith(phase_scope + ".")]
        covered, uncovered = classify(open_items, parsed)
        # One blocker covering many items may be broader than the real dependency; flag it for a re-check
        # without deciding whether any single dependency is valid.
        source_counts: dict[str, set[str]] = {}
        for item in covered:
            ident = item_id(item["text"])
            if not ident:
                continue
            sources = set(parsed["dil_sources"].get(ident, set()))
            sources.update(parsed["marker_sources"].get(ident, set()))
            sources.update(S.marker_source.findall(item["text"]))
            for source in sources:
                source_counts.setdefault(source, set()).add(ident)
        broad = {source: sorted(ids) for source, ids in source_counts.items() if len(ids) >= 3}
        engaged.append({"record": record, "open": len(open_items), "covered": len(covered),
                        "uncovered": uncovered, "trigger": trigger, "phase_scope": phase_scope, "broad": broad})
    if not engaged:
        return {"decision": "allow", "reason_class": "not-engaged", "records": [], "engaged": False}
    pending = [e for e in engaged if e["uncovered"]]
    prompts = len(groups) - 1
    base = {"records": engaged, "engaged": True, "prompts": prompts}
    if owner_stop(last_prompt):
        return {**base, "decision": "allow", "reason_class": "owner-stop"}
    if payload.get("background_tasks") or payload.get("session_crons") or payload.get("fullyIdle") is False:
        return {**base, "decision": "allow", "reason_class": "background"}
    if pending:
        return {**base, "decision": "block", "reason_class": "uncovered", "pending": pending}
    suspect = [e for e in engaged if e["broad"]]
    if suspect:
        return {**base, "decision": "block", "reason_class": "broad-coverage", "suspect": suspect}
    cls = ("covered" if any(e["open"] for e in engaged)
           else "phase-complete" if any(e["phase_scope"] for e in engaged) else "complete")
    return {**base, "decision": "allow", "reason_class": cls}


def message(pending: list[dict], final: bool) -> str:
    parts = []
    for entry in pending:
        shown = []
        for item in entry["uncovered"][:5]:
            ident = item_id(item["text"])
            text = re.sub(r"\*\*", "", item["text"]).strip()
            shown.append(text[:140] if not ident else f"{ident} {text[len(ident):].strip()[:120]}")
        more = len(entry["uncovered"]) - len(shown)
        parts.append(f"{entry['record']} has {len(entry['uncovered'])} open item(s) without a cover marker: "
                     + "; ".join(shown) + (f"; and {more} more" if more > 0 else ""))
    markers = ", ".join(f"`{m}: Q<n>`" for m in S.c["cover_markers"]) or "a cover marker"
    text = (f"{S.c['mark']} Task work remains. " + " ".join(parts) + f" {S.c['rule_reference']} Continue with the "
            "next item now; do not end the turn to report progress or ask permission. Stopping is allowed only when "
            f"every remaining item is done or covered: {markers} on the item, or an unanswered "
            f"`## {S.c['deferred_heading']}` row naming its ID (Answer column empty), for a genuinely owner-reserved "
            "decision or a residual blocker after alternatives failed.")
    if final:
        text += " This is the last refusal without progress: the next stop will be allowed and logged as stalled."
    return text


def signature(records: list[dict]) -> str:
    return json.dumps(sorted((r["record"], r["open"], r["covered"]) for r in records))


def now() -> str:
    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def apply_caps(result: dict, sid: str) -> tuple[str, str, bool]:
    """Apply the per-session caps to an engaged decision: (decision, class, this is the last refusal).

    A broad-coverage reminder is given once per owner turn and record set; a block counts towards the stall cap
    and turns into an allowed, logged `stalled` stop once the cap is exceeded without progress."""
    decision, cls, final = result["decision"], result["reason_class"], False
    session_state = os.path.join(S.state_dir, f"session-{sid}.json")
    if cls == "broad-coverage":
        # One reminder per owner turn and affected record set; it is not a verdict on the blocker and does
        # not reset the stall cap.
        key = json.dumps(sorted((r["record"], r["phase_scope"]) for r in result["suspect"]))

        def remember(state: dict) -> dict:
            seen = state.get("seen", []) if state.get("prompts") == result["prompts"] else []
            prior = key in seen
            return {"prompts": result["prompts"], "seen": seen + ([] if prior else [key]), "prior": prior}

        remembered = h.locked_json(os.path.join(S.state_dir, f"coverage-{sid}.json"), remember)
        if remembered["prior"]:
            return "allow", "coverage-reminded", False
        previous = h.locked_json(session_state, lambda state: None)
        if previous.get("prompts") == result["prompts"] and previous.get("blocks", 0) >= S.c["stall_limit"]:
            return "allow", "stalled", False
    if decision == "block":
        sig = signature(result["records"])

        def update(state: dict) -> dict:
            same_turn = state.get("prompts") == result["prompts"]
            blocks = state.get("blocks", 0) + 1 if same_turn and state.get("sig") == sig else 1
            return {"prompts": result["prompts"], "sig": sig, "blocks": blocks}

        state = h.locked_json(session_state, update)
        if state["blocks"] > S.c["stall_limit"]:
            decision, cls = "allow", "stalled"
        final = state["blocks"] == S.c["stall_limit"]
    return decision, cls, final


def hook(payload: dict) -> None:
    configure()
    call = h.normalise(payload)
    if call.event != "Stop":
        return
    if call.client == "agy" and str(payload.get("terminationReason") or "model_stop") != "model_stop":
        return h.stop_allow(call)   # an error or step-limit termination is not an early stop by the model
    sid = hashlib.sha256(call.session.encode()).hexdigest()[:16]
    try:
        result = evaluate(payload, call)
    except Exception as error:  # noqa: BLE001 — fail open, but count it
        try:
            log_event({"at": now(), "client": call.client, "session": sid, "decision": "allow",
                       "class": "fail-open", "error": type(error).__name__, "records": []})
        except OSError:
            pass
        return h.stop_allow(call)
    if not result["engaged"]:
        return h.stop_allow(call)
    decision, cls, final = apply_caps(result, sid)
    log_event({"at": now(), "client": call.client, "session": sid, "decision": decision, "class": cls,
               "records": [{"path": r["record"], "open": r["open"], "covered": r["covered"],
                            "uncovered": len(r["uncovered"]), "trigger": r["trigger"]} for r in result["records"]]})
    if decision != "block":
        return h.stop_allow(call)
    if cls == "broad-coverage":
        names = "; ".join(r["record"] for r in result["suspect"])
        reason = (f"{S.c['mark']} Three or more open items are covered by one shared blocker in {names}. Check the "
                  "specific dependency for each item, complete all independent authorised work and narrow any "
                  "overbroad blocker. A genuine blocker remains valid. This is a one-time reminder for this turn; "
                  "do not ask for a new go.")
    else:
        reason = message(result["pending"], final)
    h.stop_block(call, reason)


# ---------------------------------------------------------------- operator commands

def report(days: int) -> int:
    path = os.path.join(S.state_dir, "events.jsonl")
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    rows: dict[str, dict[str, int]] = {}
    per_record: dict[str, int] = {}
    try:
        handle = open(path, encoding="utf-8")
    except OSError:
        print(f"no events at {path}")
        return 0
    with handle:
        for line in handle:
            try:
                event = json.loads(line)
                at = dt.datetime.fromisoformat(event["at"])
                key = f"{event['decision']}:{event['class']}"
                records = [r["path"] for r in event.get("records", [])]
            except (ValueError, KeyError, TypeError):
                continue    # a malformed line never stops the report
            if at < since:
                continue
            day = at.date().isoformat()
            rows.setdefault(day, {}).setdefault(key, 0)
            rows[day][key] += 1
            if event["decision"] == "block" or event["class"] == "stalled":
                for path in records:
                    per_record[path] = per_record.get(path, 0) + 1
    print(f"task-continue events, last {days} day(s), from {path}")
    for day in sorted(rows):
        print(day, " ".join(f"{k}={v}" for k, v in sorted(rows[day].items())))
    for record, count in sorted(per_record.items(), key=lambda kv: -kv[1])[:10]:
        print(f"refused/stalled {count:>4}  {record}")
    return 0


def check(record: str) -> int:
    parsed = parse_record(record)
    open_items = [i for i in parsed["items"] if not i["done"]]
    covered, uncovered = classify(open_items, parsed)
    print(json.dumps({"record": record, "open": len(open_items),
                      "covered": [item_id(i["text"]) or i["text"][:60] for i in covered],
                      "uncovered": [item_id(i["text"]) or i["text"][:60] for i in uncovered]}, indent=1))
    return 0


def operator_command(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="task-continue.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--report", nargs="?", const=7, type=int, metavar="DAYS", help="summarise the event log")
    group.add_argument("--check", metavar="RECORD", help="print the parsed open/covered items of one record")
    args = ap.parse_args(argv)
    configure()
    if args.report is not None:
        return report(args.report)
    return check(os.path.abspath(args.check))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in OPERATOR_COMMANDS:
        sys.exit(operator_command(sys.argv[1:]))
    h.run(hook, "task-continue")
