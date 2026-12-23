#!/usr/bin/env python3
"""sign-gate-hook — run a document finalisation gate automatically and refuse Stop while an owner field is blank.

The gate itself is a separate program (config [sign_gate] gate); this hook decides when it runs, which files a
session is answerable for, and what a verdict means for the turn.

  SessionStart  resets this session's refusal counter.
  PostToolUse   when a write (Claude Write/Edit, Codex apply_patch) touched a file with a gated extension under a
                deliverable directory, classifies it (authorised or report-only), runs the gate on it and feeds the
                findings back as context. Only authorised files become session-owned; a clean verdict on the exact
                file version written clears that ownership.
  Stop          inside a project root, re-classifies and gates the files this session owns. A blank OWNER
                signature or date blocks every Stop (no cap) until the file is signed; a gate crash, an invalid
                report, a classification failure, a missing owned file or a state failure also blocks (fail
                closed). Other findings are shown without blocking.

Pending evidence is a workspace set (keyed by the cwd) that survives sessions; it is updated under flock with an
atomic replace, so concurrent sessions in one workspace never lose each other's entries. A clean verdict removes an
entry only while the file still has the device:inode:size:mtime_ns token it had when the verdict was formed; a
changed file re-joins the set as unknown state. Files pending from another session are recorded but never block
this one. An unexpected internal exception fails open with a logged reason, like every hook in this package.

Gate contract: `<gate argv> FILE... [--json OUT]` exits 0 (clean), 1 (findings) or >1 (error) and, with --json,
writes {"exit": 0|1, "files_scanned": int, "paths": [...], "exempt": [...], "hits": [{"file", "kind", "id",
"where", "text", "party": owner|third|mixed|unknown, "owner"?: true}]}. Classifier contract:
`<classifier argv> --classify-path FILE --scope ROOT` prints {"classification": "authorised"|"report-only", ...}.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hookconfig
    import hooklib as h
except Exception:  # noqa: BLE001 — fail open
    sys.exit(0)

LOCK_WAIT_S = 30
REPORT_KEEP_DAYS = 7          # Stop reports older than this are pruned from the state directory
PREFIX = "sign-gate (automatic)"


class StateFailure(Exception):
    """The hook cannot keep its own state, or the gate gave no valid verdict: Stop fails closed."""


class Gate:
    def __init__(self, cfg: dict, call: h.Call):
        c = cfg["sign_gate"]
        home = cfg["general"]["home"]
        self.c = c
        self.gate = [hookconfig.expand(a, home) for a in c["gate"]]
        self.classifier = [hookconfig.expand(a, home) for a in c["classifier"]]
        self.ext = tuple(e.lower() for e in c["extensions"])
        dirs = "|".join(re.escape(d.strip("/")) for d in c["deliverable_dirs"]) or "(?!)"
        self.deliverable = re.compile(rf"(^|/)(?:{dirs})(/|$)")
        self.state = (h.absolute(c["state_dir"], "/") if c["state_dir"]
                      else os.path.join(cfg["general"]["state_dir"], "sign-gate"))
        self.cwd = call.cwd
        ws = hashlib.sha256(self.cwd.encode()).hexdigest()[:16]
        sid = hashlib.sha256((call.session or "nosession").encode()).hexdigest()[:16]
        self.pending = os.path.join(self.state, f"ws-{ws}.pending")
        self.lock = os.path.join(self.state, f"ws-{ws}.lock")
        self.owned = os.path.join(self.state, f"ws-{ws}-{sid}.owned")
        self.blocks = os.path.join(self.state, f"{sid}.blocks")
        self.sid = sid

    # ---------------------------------------------------------------- state

    def ensure_state(self) -> None:
        try:
            os.makedirs(self.state, mode=0o700, exist_ok=True)
        except OSError as error:
            raise StateFailure(f"state directory {self.state} cannot be created ({error.strerror})") from error
        if not os.access(self.state, os.W_OK):
            raise StateFailure(f"state directory {self.state} is not writable")
        self.prune_reports()

    def prune_reports(self) -> None:
        """Drop Stop reports (`<sid>-stop.*.json`) older than REPORT_KEEP_DAYS; a quoted path stays that long."""
        cutoff = time.time() - REPORT_KEEP_DAYS * 86400
        try:
            with os.scandir(self.state) as entries:
                for entry in entries:
                    if "-stop." in entry.name and entry.name.endswith(".json") and entry.is_file():
                        if entry.stat().st_mtime < cutoff:
                            os.unlink(entry.path)
        except OSError:
            pass    # pruning is housekeeping; it never changes a verdict

    def update_set(self, path: str, op: str, lines: list[str]) -> None:
        """add: union of paths. remove: lines "path\\ttoken"; dropped only while the file still has that token."""
        self.ensure_state()
        try:
            fd = os.open(self.lock, os.O_WRONLY | os.O_CREAT, 0o600)
        except OSError as error:
            raise StateFailure(f"cannot open the lock {self.lock}") from error
        with os.fdopen(fd, "w") as lock:
            deadline = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise StateFailure(f"lock {self.lock} not acquired within {LOCK_WAIT_S} s") from None
                    time.sleep(0.05)
            try:
                current = read_set(path)
                if op == "add":
                    current |= {line.strip() for line in lines if line.strip()}
                else:
                    for line in lines:
                        target, _, token = line.partition("\t")
                        if not target:
                            continue
                        if not token or file_token(target) in (token, None):
                            current.discard(target)   # unchanged since the verdict, or gone: nothing left to sign
                        else:
                            current.add(target)       # changed since the verdict: unknown state, re-gated next Stop
                handle, tmp = tempfile.mkstemp(dir=self.state, prefix=".set-")
                with os.fdopen(handle, "w", encoding="utf-8") as out:
                    out.write("".join(f"{p}\n" for p in sorted(current)))
                os.replace(tmp, path)
            except OSError as error:
                raise StateFailure(f"cannot update {path} ({error.strerror})") from error

    def bump_blocks(self) -> int:
        try:
            with open(self.blocks, encoding="utf-8") as handle:
                count = int(handle.read().strip() or 0)
        except (OSError, ValueError):
            count = 0
        try:
            with open(self.blocks, "w", encoding="utf-8") as handle:
                handle.write(f"{count + 1}\n")
        except OSError as error:
            raise StateFailure(f"cannot write {self.blocks}") from error
        return count + 1

    # ---------------------------------------------------------------- external programs

    def classify(self, path: str) -> str:
        if not self.classifier:
            return "authorised"
        try:
            proc = subprocess.run([*self.classifier, "--classify-path", path, "--scope", self.cwd],
                                  capture_output=True, text=True, timeout=self.c["gate_timeout_seconds"])
        except (OSError, subprocess.TimeoutExpired) as error:
            # A classifier that cannot start or hangs is a classification failure, not an internal error.
            raise StateFailure(f"package classification failed for {path}: {type(error).__name__}: {error}") from error
        try:
            value = json.loads(proc.stdout).get("classification")
        except (ValueError, AttributeError):
            value = None
        if proc.returncode or value not in ("authorised", "report-only"):
            raise StateFailure(f"package classification failed for {path}: {(proc.stdout + proc.stderr).strip()[:300]}")
        return value

    def run_gate(self, files: list[str], report: str | None = None) -> tuple[int, str]:
        argv = [*self.gate, *files] + (["--json", report] if report else [])
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.c["gate_timeout_seconds"])
        except (OSError, subprocess.TimeoutExpired) as error:
            return 99, f"{type(error).__name__}: {error}"
        return proc.returncode, (proc.stdout + proc.stderr).strip()

    def gated_file(self, path: str) -> bool:
        return path.lower().endswith(self.ext) and bool(self.deliverable.search(path)) and os.path.isfile(path)


def read_set(path: str) -> set[str]:
    try:
        with open(path, encoding="utf-8") as handle:
            return {line.strip() for line in handle if line.strip()}
    except FileNotFoundError:
        return set()


def file_token(path: str) -> str | None:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def tokens(paths: list[str]) -> list[str]:
    return [f"{p}\t{t}" for p in paths if (t := file_token(p)) is not None]


def validate_report(data, rc: int) -> list[dict]:
    """The gate's JSON verdict, checked strictly; ValueError names the first defect."""
    def need(cond, msg):
        if not cond:
            raise ValueError(msg)
    need(type(data) is dict, "report is not an object")
    hits = data.get("hits")
    need(type(hits) is list, "hits is not a list")
    ex = data.get("exit")
    need(type(ex) is int and ex in (0, 1), f"report exit {ex!r} is not the integer 0 or 1")
    need(ex == rc, f"report exit {ex!r} disagrees with process status {rc}")
    fs = data.get("files_scanned")
    need(type(fs) is int and fs >= 0, f"files_scanned {fs!r} is not a non-negative integer")
    need(type(data.get("paths")) is list and type(data.get("exempt")) is list, "top-level fields malformed")
    for hit in hits:
        need(type(hit) is dict, "hit is not an object")
        for key in ("file", "kind", "id", "where", "text"):
            need(type(hit.get(key)) is str and hit[key] != "", f"hit field {key} malformed")
        need(hit.get("party") in ("owner", "third", "mixed", "unknown"), f"hit party malformed: {hit.get('party')!r}")
        need("owner" not in hit or (hit["owner"] is True and hit["party"] == "owner"), "owner flag disagrees with party")
    for item in data["exempt"]:
        need(type(item) is dict and type(item.get("id")) is str, "exempt member malformed")
    return hits


def describe(hit: dict) -> str:
    return f"  {hit['kind']} id:{hit['id']} {hit['file']} [{hit['where']}] {hit['text'][:70]}"


# ---------------------------------------------------------------- events

def post_tool(gate: Gate, call: h.Call) -> None:
    notes = []
    for write in call.writes:
        path = write.path
        if not gate.gated_file(path):
            continue
        try:
            classification = gate.classify(path)
        except StateFailure as error:
            # A nominated package without valid state cannot silently be treated as a draft.
            gate.update_set(gate.owned, "add", [path])
            notes.append(f"{PREFIX}: {error}. The file stays session-owned until its package state is repaired.")
            continue
        if classification == "authorised":
            gate.update_set(gate.owned, "add", [path])
        written = tokens([path])
        rc, out = gate.run_gate([path])
        if rc == 0:
            if classification == "authorised":
                gate.update_set(gate.pending, "remove", written)
                gate.update_set(gate.owned, "remove", written)
            continue
        if rc > 1:
            # The gate gave no verdict (could not start, timed out, crashed): say so; an authorised file stays
            # owned and Stop blocks on the same condition.
            notes.append(f"{PREFIX} could not run on {path} (exit {rc}); no verdict was reached"
                         + (". The file stays session-owned and the session cannot finish until the gate runs to a "
                            "verdict." if classification == "authorised" else ".")
                         + f" Output:\n{out[:2000]}")
            continue
        if classification == "report-only":
            notes.append(f"{PREFIX}: report-only findings in {path}. It is not an authorised finalisation package "
                         f"member, so a deliberately unsigned working draft may stay unsigned. {gate.c['sign_hint']} "
                         f"Output:\n{out}")
        else:
            notes.append(f"{PREFIX} found unfinished fields in the authorised file you just wrote. "
                         f"{gate.c['sign_hint']} A third-party blank is exempted by its finding id with a reason. "
                         f"The session cannot finish while an owner blank remains. Output:\n{out}")
    if notes:
        h.post_context(call, "\n\n".join(notes))


def stop(gate: Gate, call: h.Call) -> None:
    marker = gate.c["project_marker"]
    if not gate.cwd or not os.path.isdir(gate.cwd) or (marker and not os.path.isfile(os.path.join(gate.cwd, marker))):
        return
    gate.ensure_state()
    owned = sorted(read_set(gate.owned))
    files = [p for p in owned if os.path.isfile(p)]
    missing = [p for p in owned if not os.path.isfile(p)]
    authorised, report_only = [], []
    for path in files:
        (authorised if gate.classify(path) == "authorised" else report_only).append(path)
    if report_only:
        # A package can stop being nominated while a session is live; its former ownership no longer obliges.
        gone = tokens(report_only)
        gate.update_set(gate.pending, "remove", gone)
        gate.update_set(gate.owned, "remove", gone)
    if missing:
        gate.update_set(gate.pending, "add", missing)
        return h.stop_block(call, f"{PREFIX}: {len(missing)} deliverable(s) written in this session are missing; "
                                  f"their signing verdict remains unresolved: {' '.join(missing)}")
    if not authorised:
        if report_only:
            h.emit({"systemMessage": f"{PREFIX}: {len(report_only)} formerly session-owned file(s) are now "
                                     f"report-only; finalisation is not required at Stop. Recheck them before issue: "
                                     f"{' '.join(report_only)}"})
        return
    scanned = tokens(authorised)    # the state each file was in when this verdict was formed
    handle, report = tempfile.mkstemp(dir=gate.state, prefix=f"{gate.sid}-stop.", suffix=".json")
    os.close(handle)
    rc, out = gate.run_gate(authorised, report)
    try:
        with open(report, encoding="utf-8") as stream:
            text = stream.read()
    except OSError:
        text = ""
    if not text.strip() or rc > 1:
        gate.update_set(gate.pending, "add", authorised)
        gate.bump_blocks()
        return h.stop_block(call, f"{PREFIX} could not reach a verdict on the deliverables changed this session "
                                  f"(exit {rc}, report {report}). The session cannot finish until the gate runs to a "
                                  f"verdict. Output:\n{out[:2000]}")
    try:
        hits = validate_report(json.loads(text), rc)
    except ValueError as error:
        gate.update_set(gate.pending, "add", authorised)
        gate.bump_blocks()
        return h.stop_block(call, f"{PREFIX} produced an unreadable report ({report}): {error}. The session cannot "
                                  "finish until the gate runs to a valid verdict.")
    owner_hits = [x for x in hits if x["party"] == "owner" and x["kind"] in gate.c["owner_kinds"]]
    bad = sorted({x["file"] for x in owner_hits})
    gate.update_set(gate.pending, "remove", [t for t in scanned if t.split("\t", 1)[0] not in bad])
    if owner_hits:
        gate.update_set(gate.pending, "add", bad)
        count = gate.bump_blocks()
        findings = "\n".join(describe(x) for x in owner_hits[:12])
        return h.stop_block(call, f"{PREFIX}: {len(owner_hits)} blank OWNER signature or date field(s) in authorised "
                                  f"files changed by this session. The session cannot finish until they are signed. "
                                  f"{gate.c['sign_hint']} If a field is genuinely a third party's, its block must say "
                                  f"so and it is exempted by id. Block {count} this session. Findings:\n{findings}\n"
                                  f"Full report: {report}")
    if rc == 0:
        gate.update_set(gate.owned, "remove", scanned)
        return
    others = "\n".join(describe(x) for x in hits[:12])
    h.emit({"systemMessage": f"{PREFIX}: findings in deliverables changed this session, none an owner field. Exempt "
                             f"third-party findings by id with a reason, or correct the document. Report: {report}\n"
                             f"{others}"})


def main(payload: dict) -> None:
    call = h.normalise(payload)
    cfg = h.config()
    if not cfg["sign_gate"]["gate"] or call.client == "agy":
        # Antigravity has no PostToolUse feedback channel; its payloads get the client's allowing decision.
        return h.no_opinion(call)
    gate = Gate(cfg, call)
    if call.event == "SessionStart":
        gate.ensure_state()
        with open(gate.blocks, "w", encoding="utf-8") as handle:
            handle.write("0\n")
    elif call.event == "PostToolUse":
        try:
            post_tool(gate, call)
        except StateFailure as error:
            h.post_context(call, f"{PREFIX}: hook state failure: {error}.")
    elif call.event == "Stop":
        try:
            stop(gate, call)
        except StateFailure as error:
            h.stop_block(call, f"{PREFIX}: hook state failure: {error}. The session cannot finish until the gate "
                               f"state can be kept (state dir {gate.state}).")


if __name__ == "__main__":
    h.run(main, "sign-gate-hook")
