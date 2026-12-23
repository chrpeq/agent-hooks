#!/usr/bin/env python3
"""fault-edit-check — recall before editing a protected rule, hook or memory file, proven by a receipt.

Design: hooks/fault-loop.md. Protected files come in sets (config [[fault_edit_check.sets]]): explicit path globs,
or every script named by a hook command in the listed client hook configurations. A rung-2 set is guarded before
the edit (PreToolUse block) and after it; a rung-3 set is checked after it (PostToolUse warning and sweep).

  fault-edit-check.py baseline [--force]    record the current SHA-256 of every protected file (install only)
  fault-edit-check.py sweep                 every protected file changed since its baseline must record a new class
                                            key and carry a matching pre-edit recall receipt; valid changes
                                            rebaseline, so a receipt cannot be reused
  fault-edit-check.py check <path>          the same for one file; exit 1 with the reason when it fails
  fault-edit-check.py receipt <path> --class KEY --session ID --tool claude|codex|agy [--query WORDS]
                                            append a recall receipt for the file's current content (the call a
                                            recall tool makes once its fault store has returned the class)
  fault-edit-check.py accept <path> KEY "<why>"   keep an unreceipted change: record an occurrence of the
                                            unreceipted-change class, then rebaseline
  fault-edit-check.py pretool               PreToolUse hook (rung 2): deny an edit of a rung-2 file without a fresh
                                            receipt for this path, this session and the file's current content
  fault-edit-check.py posttool              PostToolUse hook (rung 3): tell the AI right after an unreceipted change

A receipt is valid for a change when its targetPath is the file, its preEditSha256 equals the file's baseline (or,
before the edit, its current content), its classKey is a key the change newly records, it was written before the
file's last modification and within receipt_max_age_hours of it, it comes from the editing session when that is
known, and from the tool the file's author line names when it names one. Hook modes fail open on internal errors,
so a defect here never stops every session's edits.
"""
from __future__ import annotations

import argparse
import calendar
import collections
import glob
import hashlib
import json
import os
import pathlib
import re
import sys
import time
import uuid

HOOK_MODES = ("pretool", "posttool")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hookconfig
    import hooklib as h
except Exception as error:  # noqa: BLE001 — a hook mode fails open; an operator command says why
    if sys.argv[1:2] and sys.argv[1] in HOOK_MODES:
        sys.exit(0)
    print(f"fault-edit-check: cannot import the shared library: {error}", file=sys.stderr)
    sys.exit(2)

TOOLS = ("claude", "codex", "agy")
UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class Check:
    def __init__(self, cfg: dict):
        c = cfg["fault_edit_check"]
        state = os.path.join(cfg["general"]["state_dir"], "fault-loop")
        self.c = c
        self.receipts_path = pathlib.Path(h.absolute(c["receipts"], "/") if c["receipts"]
                                          else os.path.join(state, "receipts.jsonl"))
        self.baseline_path = pathlib.Path(h.absolute(c["baseline"], "/") if c["baseline"]
                                          else os.path.join(state, "edit-baseline.json"))
        self.occurrences_path = pathlib.Path(h.absolute(c["occurrences"], "/") if c["occurrences"]
                                             else os.path.join(state, "occurrences.jsonl"))
        # Baseline content by SHA-256, to find the keys a change newly adds.
        self.snapshots = self.baseline_path.parent / (self.baseline_path.stem + "-content")
        self.key_re = re.compile(c["class_key_pattern"])
        self.author_re = re.compile(c["author_line_pattern"], re.M)
        self.history_re = re.compile(rf"^##\s+(?:[^\x00-\x7f]\S*\s+)?{re.escape(c['history_heading'])}[ \t]*$", re.M)
        self.max_age = float(c["receipt_max_age_hours"]) * 3600

    # ---------------------------------------------------------------- protected sets

    def hook_files(self, configs: list[str]) -> set[str]:
        """Script files named by registered hook commands (Claude Code settings.json / Codex hooks.json shape)."""
        files = set()
        for cfg in configs:
            try:
                with open(h.absolute(cfg, "/"), encoding="utf-8") as handle:
                    hooks = json.load(handle).get("hooks", {})
            except (OSError, ValueError, AttributeError):
                continue
            for groups in hooks.values() if isinstance(hooks, dict) else []:
                for group in groups if isinstance(groups, list) else []:
                    for entry in group.get("hooks", []) if isinstance(group, dict) else []:
                        command = entry.get("command", "") if isinstance(entry, dict) else ""
                        for tok in re.findall(r"(/[\w./-]+\.(?:py|sh|mjs|js))", command):
                            if os.path.isfile(tok) and not tok.startswith("/usr/"):
                                files.add(os.path.realpath(tok))
        return files

    def protected(self) -> dict[str, dict]:
        """realpath -> its set (first set wins for a path listed twice)."""
        result: dict[str, dict] = {}
        for entry in self.c["sets"]:
            members = {os.path.realpath(p) for pattern in entry.get("paths", [])
                       for p in (glob.glob(h.absolute(pattern, "/")) or [h.absolute(pattern, "/")])
                       if not glob.has_magic(p)}
            members |= self.hook_files(entry.get("hook_configs", []))
            for path in members:
                result.setdefault(path, entry)
        return result

    # ---------------------------------------------------------------- content and receipts

    @staticmethod
    def sha(path) -> str:
        p = pathlib.Path(path)
        return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "absent"

    def snapshot(self, path) -> str:
        """Keep the file's current content under its SHA-256 so a later change can be compared with it."""
        digest = self.sha(path)
        if digest != "absent":
            self.snapshots.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = self.snapshots / digest
            if not target.exists():
                target.write_bytes(pathlib.Path(path).read_bytes())
                target.chmod(0o600)
        return digest

    def snapshot_text(self, digest: str) -> str | None:
        p = self.snapshots / digest
        return p.read_text(errors="ignore") if p.exists() else None

    def receipts(self) -> list[dict]:
        if not self.receipts_path.exists():
            return []
        out = []
        for line in self.receipts_path.read_text().splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                out.append(value)
        return out

    def recorded_keys(self, path: str, entry: dict, text: str | None = None) -> collections.Counter:
        """Class keys a file records: its last History section when the set says so, else anywhere."""
        if text is None:
            text = pathlib.Path(path).read_text(errors="ignore") if os.path.isfile(path) else ""
        heads = [m.end() for m in self.history_re.finditer(text)]
        if entry.get("history_only") and heads:  # the last line-start History heading is the file's own
            history = text[heads[-1]:].split("\n## ", 1)[0]
            return collections.Counter(self.key_re.findall(history))
        return collections.Counter(self.key_re.findall(text))

    def updated_by_tool(self, path: str) -> str | None:
        """'claude' or 'codex' when the file's author line names one."""
        try:
            head = pathlib.Path(path).read_text(errors="ignore")[:1500]
        except OSError:
            return None
        m = self.author_re.search(head)
        if not m:
            return None
        value = m.group(1).lower()
        return "codex" if value.startswith("codex") else "claude" if value.startswith("claude") else None

    def validate(self, path: str, base_sha: str, entry: dict, session: str | None = None, require_key: bool = True,
                 allow_existing_key: bool = False) -> tuple[bool, str, dict | None]:
        """(ok, reason, the matching receipt or None). base_sha is the content the receipt was written against."""
        added = None
        if require_key:
            base_text = self.snapshot_text(base_sha) if base_sha != "absent" else ""
            now_keys = self.recorded_keys(path, entry)
            if base_text is None or allow_existing_key:
                added = set(now_keys)  # no earlier content (newly registered older script, or pre-snapshot baseline)
            else:
                added = set(now_keys - self.recorded_keys(path, entry, base_text))
            if not added:
                return False, "the change records no new fault class key", None
        mtime = os.path.getmtime(path) if os.path.isfile(path) else time.time()
        tool = self.updated_by_tool(path) if require_key else None
        for r in reversed(self.receipts()):
            if os.path.realpath(r.get("targetPath", "")) != os.path.realpath(path) or r.get("preEditSha256") != base_sha:
                continue
            if added is not None and r.get("classKey") not in added:
                continue
            if session and r.get("aiSession") != session:
                continue
            if require_key and not allow_existing_key and not (_ts(r) - 5 <= mtime <= _ts(r) + self.max_age):
                continue
            if tool and r.get("tool") != tool:
                continue
            return True, (f"receipt {r.get('receiptId')} ({r.get('classKey')}, {r.get('tool')} session "
                          f"{str(r.get('aiSession'))[:8]})"), r
        need = f" with new class {'/'.join(sorted(added))}" if added else ""
        return False, (f"no recall receipt for {path} at its pre-edit content{need}, written before the edit and within "
                       f"{self.max_age / 3600:g} h of it" + (f", from session {session[:8]}" if session else "")
                       + (f", by {tool}" if tool else "")), None

    # ---------------------------------------------------------------- baseline

    def with_baseline(self, update) -> dict:
        """Run `update(data)` on the baseline under its lock; it returns the data to store or None for no change."""
        return h.locked_json(str(self.baseline_path), update)

    def entry_for(self, path: str, entry: dict, by: str | None = None) -> dict:
        record = {"sha256": self.snapshot(path), "set": entry["name"], "at": time.strftime(UTC_FORMAT, time.gmtime())}
        if by:
            record["by"] = by
        return record

    def check_one(self, path: str, data: dict, files: dict, rebaseline: bool = True,
                  session: str | None = None) -> tuple[bool, str]:
        path = os.path.realpath(path)
        entry = files.get(path)
        if entry is None:
            return True, "not protected"
        known = data.get(path)
        current = self.sha(path)
        if known is None:  # a newly protected path needs a receipt like any change
            if os.path.getmtime(path) > _baseline_time(data):
                # created or rewritten after the baseline: the recall must predate it, at the absent state
                ok, reason, _ = self.validate(path, "absent", entry, session=session)
                if not ok:  # an older file edited after it became protected: a receipt at its earlier content
                    prior = {r.get("preEditSha256") for r in self.receipts()
                             if os.path.realpath(r.get("targetPath", "")) == path
                             and r.get("preEditSha256") not in (current, "absent")}
                    for digest in sorted(p for p in prior if isinstance(p, str)):
                        ok, reason, _ = self.validate(path, digest, entry, session=session)
                        if ok:
                            break
            else:  # an unchanged older script newly registered as a hook: recall against its current content
                ok, reason, _ = self.validate(path, current, entry, session=session, allow_existing_key=True)
            if ok and rebaseline:
                data[path] = self.entry_for(path, entry, reason)
            return ok, "new protected file: " + reason
        if known["sha256"] == current:
            return True, "unchanged"
        ok, reason, _ = self.validate(path, known["sha256"], entry, session=session)
        if ok and rebaseline:
            data[path] = self.entry_for(path, entry, reason)
        return ok, reason


def _utc(stamp) -> float:
    """Seconds since the epoch of a UTC stamp (`2026-11-14T07:00:00Z`); 0 when missing or malformed."""
    try:
        return calendar.timegm(time.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def _ts(r: dict) -> float:
    return _utc(r.get("atUtc", ""))


def _baseline_time(data: dict) -> float:
    stamps = [_utc(v.get("at", "")) for v in data.values() if v.get("at")]
    return min(stamps) if stamps else 0


# ---------------------------------------------------------------- commands

def cmd_baseline(chk: Check, force: bool) -> int:
    files = chk.protected()
    outcome = {}

    def update(data: dict):
        if data and not force:
            outcome["existing"] = len(data)
            return None
        return {p: chk.entry_for(p, e) for p, e in files.items() if os.path.isfile(p)}

    chk.with_baseline(update)
    if "existing" in outcome:
        print(f"baseline exists ({outcome['existing']} files); use sweep to rebaseline valid changes, or --force")
        return 1
    print(f"baseline recorded for {len(files)} protected files at {chk.baseline_path}")
    return 0


def cmd_sweep(chk: Check, paths: list[str] | None = None) -> int:
    files = chk.protected()
    failures: list[tuple[str, str]] = []
    outcome = {"baseline": True}

    def update(data: dict):
        if not data:
            outcome["baseline"] = False
            return None
        before = json.dumps(data, sort_keys=True)
        for p in sorted(paths or files):
            if not os.path.isfile(p) and p not in data:
                continue  # a listed file that does not exist yet; a deleted baselined file is still checked
            ok, reason = chk.check_one(p, data, files)
            if not ok:
                failures.append((p, reason))
        return data if json.dumps(data, sort_keys=True) != before else None

    chk.with_baseline(update)
    if not outcome["baseline"]:
        print("no baseline; run: fault-edit-check.py baseline")
        return 2
    for p, reason in failures:
        print(f"FAIL {p}: {reason}")
    print(f"{len(paths or files)} protected file(s) checked, {len(failures)} changed without a valid recall receipt")
    return 1 if failures else 0


def cmd_receipt(chk: Check, path: str, key: str, session: str, tool: str, query: str) -> int:
    if not chk.key_re.fullmatch(key):
        print(f"{key!r} does not match class_key_pattern {chk.c['class_key_pattern']!r}")
        return 2
    if tool not in TOOLS or not session:
        print(f"--tool must be one of {', '.join(TOOLS)} and --session is required")
        return 2
    path = os.path.realpath(path)
    receipt = {"receiptId": uuid.uuid4().hex[:12], "atUtc": time.strftime(UTC_FORMAT, time.gmtime()),
               "targetPath": path, "preEditSha256": chk.sha(path), "classKey": key, "tool": tool,
               "aiSession": session, "query": query}
    chk.receipts_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(chk.receipts_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(receipt) + "\n")
    print(f"receipt {receipt['receiptId']} for {path} at {receipt['preEditSha256'][:12]} ({key})")
    return 0


def cmd_accept(chk: Check, path: str, key: str, why: str) -> int:
    """Record an unreceipted protected change as an occurrence, then rebaseline the file."""
    path = os.path.realpath(path)
    files = chk.protected()
    if path not in files:
        print(f"{path} is not protected")
        return 2
    outcome: dict = {}

    def update(data: dict):
        ok, reason = chk.check_one(path, data, files)
        outcome["valid"] = ok
        if ok:
            outcome["reason"] = reason
            return data
        base = data.get(path, {}).get("sha256", "absent")
        occurrence = {"at": time.strftime(UTC_FORMAT, time.gmtime()), "class": chk.c["unreceipted_class"],
                      "by": "check", "title": f"Protected file changed without recall: {os.path.basename(path)}",
                      "observed": (f"{path} changed from baseline {base[:12]} to {chk.sha(path)[:12]} without a valid "
                                   f"recall receipt ({reason}). Change class {key}: {why}")}
        chk.occurrences_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(chk.occurrences_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(occurrence, ensure_ascii=False) + "\n")
        data[path] = chk.entry_for(path, files[path], f"accepted as {chk.c['unreceipted_class']} occurrence")
        return data

    chk.with_baseline(update)
    if outcome["valid"]:
        print(f"valid already: {outcome['reason']}")
        return 0
    print(f"occurrence of {chk.c['unreceipted_class']} recorded in {chk.occurrences_path}; {path} rebaselined")
    return 0


def edit_targets(call: h.Call) -> list[str]:
    targets = [w.path for w in call.writes]
    if call.tool in ("apply_patch", "ApplyPatch"):
        # A Delete File section is an edit too, although hooklib reports no write for it.
        tin = call.raw.get("tool_input")
        text = json.dumps(tin) if not isinstance(tin, str) else tin
        targets += [h.absolute(t, call.cwd) for t in re.findall(r"\*\*\* Delete File: ([^\\\n]+)", text)]
    return targets


def hook_pretool(payload: dict) -> None:
    call = h.normalise(payload)
    if call.event and call.event != "PreToolUse":
        return h.no_opinion(call)
    chk = Check(h.config())
    files = chk.protected()
    guarded = {p: e for p, e in files.items() if e.get("rung", 3) == 2}
    for target in edit_targets(call):
        rp = os.path.realpath(target)
        if rp not in guarded:
            continue
        ok, reason, matched = chk.validate(rp, chk.sha(rp), guarded[rp], session=call.session, require_key=False)
        if ok and time.time() - _ts(matched) >= chk.max_age:
            ok, reason = False, f"the matching receipt is older than {chk.max_age / 3600:g} h"
        if not ok:
            hint = chk.c["recall_hint"].replace("{path}", rp)
            return h.deny(call, f"Recall before editing {rp}: {hint}. ({reason})")
    h.no_opinion(call)


def hook_posttool(payload: dict) -> None:
    call = h.normalise(payload)
    chk = Check(h.config())
    files = chk.protected()
    targets = [t for t in edit_targets(call) if os.path.isfile(t)]
    notes: list[str] = []

    def update(data: dict):
        """Check the written files against the baseline; rewrite it only when a valid change moved it."""
        if not data or not targets:
            return None
        before = json.dumps(data, sort_keys=True)
        for target in targets:
            ok, reason = chk.check_one(target, data, files, session=call.session or None)
            if not ok:
                notes.append(f"{os.path.realpath(target)}: {reason}")
        return data if json.dumps(data, sort_keys=True) != before else None

    chk.with_baseline(update)
    if notes:
        h.post_context(call, "Protected rule/hook/memory file changed without a valid fault recall receipt: "
                       + "; ".join(notes) + ". If the change is right, record the class key and run "
                       "fault-edit-check.py accept <path> <key> \"<why>\" (records the miss and rebaselines); "
                       "otherwise revert it.")
    else:
        h.no_opinion(call)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fault-edit-check.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")
    sub.add_parser("baseline").add_argument("--force", action="store_true")
    sub.add_parser("sweep")
    sub.add_parser("check").add_argument("path")
    receipt = sub.add_parser("receipt")
    receipt.add_argument("path")
    receipt.add_argument("--class", dest="key", required=True)
    receipt.add_argument("--session", required=True)
    receipt.add_argument("--tool", required=True, choices=TOOLS)
    receipt.add_argument("--query", default="")
    accept = sub.add_parser("accept")
    accept.add_argument("path")
    accept.add_argument("key")
    accept.add_argument("why")
    for mode in HOOK_MODES:
        sub.add_parser(mode)
    return ap


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "pretool":
        h.run(hook_pretool, "fault-edit-check")     # exits the process
        return 0
    if mode == "posttool":
        h.run(hook_posttool, "fault-edit-check")
        return 0
    ap = parser()
    if not mode:
        print(__doc__)
        return 2
    args = ap.parse_args()
    try:
        chk = Check(h.config())
    except hookconfig.ConfigError as error:
        print(f"fault-edit-check: {error}", file=sys.stderr)
        return 2
    commands = {
        "baseline": lambda: cmd_baseline(chk, args.force),
        "sweep": lambda: cmd_sweep(chk),
        "check": lambda: cmd_sweep(chk, [os.path.realpath(args.path)]),
        "receipt": lambda: cmd_receipt(chk, args.path, args.key, args.session, args.tool, args.query),
        "accept": lambda: cmd_accept(chk, args.path, args.key, args.why),
    }
    return commands[args.command]()


if __name__ == "__main__":
    sys.exit(main())
