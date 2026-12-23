#!/usr/bin/env python3
"""report-std-guard — PreToolUse: no report or controlled-document work until the session has read the standard.

A rule that tells the AI to read the document standard still leaves the choice to the AI; this hook removes it.

Report work (any one):
  a write (Write/Edit/MultiEdit/NotebookEdit, Codex apply_patch, agy write_to_file) to a path with a report
    directory component, to a word-processor file, or to a report builder;
  a shell command whose program is not a read-only viewer and whose words or write redirects name such a path,
    a builder or a configured report tool, or whose inline code mentions one.
Not report work: the standard itself and the configured exempt prefixes. Reading a report is never blocked.

Read proof: the session transcript holds a tool result containing every configured marker string (strings that
occur only in the standard), i.e. the standard's text was actually loaded by some read route; an Edit or Write
result does not count. Once proved, a private per-session marker skips later scans. With no readable transcript
the first report call of a session is denied and later calls pass. Fails open on any internal error.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hookconfig
    import hooklib as h
except Exception:  # noqa: BLE001 — fail open
    sys.exit(0)

# Claude tool results; Codex function/custom tool outputs and CommandExecution items (event_msg item_completed).
RESULT_KEYS = ('"tool_result"', '"function_call_output"', '"custom_tool_call_output"', '"toolUseResult"',
               '"CommandExecution"')
READONLY = {"ls", "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "find", "pdftotext",
            "pdfinfo", "pdffonts", "pdfimages", "pdftoppm", "sha256sum", "md5sum", "stat", "wc", "file", "echo",
            "printf", "awk", "diff", "cmp", "jq", "date", "readlink", "realpath", "du", "test", "[", "basename",
            "dirname", "tree", "true", "cd", "pwd", "which", "type", "column", "sort", "uniq", "cut", "tr", "xxd"}


class Guard:
    def __init__(self, cfg: dict):
        c = cfg["report_std_guard"]
        self.standard = h.absolute(c["standard"], "/") if c["standard"] else ""
        if self.standard and not c["markers"]:
            raise hookconfig.ConfigError("[report_std_guard] standard is set but markers is empty")
        self.markers = tuple(c["markers"])
        self.exempt_prefixes = tuple(h.absolute(p, "/").rstrip("/") + "/" for p in c["exempt_prefixes"])
        self.report_dirs = {d.lower() for d in c["report_dirs"]}
        self.doc_ext = tuple(e.lower() for e in c["doc_extensions"])
        self.builder = re.compile(c["builder_pattern"], re.I)
        self.tool_word = re.compile(c["tool_pattern"], re.I)
        dirs = "|".join(re.escape(d) for d in c["report_dirs"]) or "(?!)"
        exts = "|".join(re.escape(e.lstrip(".")) for e in c["doc_extensions"]) or "(?!)"
        self.inline = re.compile(rf"(/(?:{dirs})/|\.(?:{exts})\b|build-?report)", re.I)
        self.state = os.path.join(cfg["general"]["state_dir"], "report-std")
        self.reason = c["reason"].replace("{standard}", self.standard)

    def exempt(self, path: str) -> bool:
        return path == self.standard or path.startswith(self.exempt_prefixes)

    def report_path(self, path: str) -> bool:
        if not path or self.exempt(path):
            return False
        parts = path.split("/")
        if any(p.lower() in self.report_dirs for p in parts[:-1]):
            return True
        name = parts[-1].lower()
        return name.endswith(self.doc_ext) or bool(self.builder.search(name))

    def shell_is_report(self, command: str, cwd: str) -> bool:
        for seg in h.segments(command, cwd):
            program, args = h.unwrap(seg.words)
            targets = [t for op, t in seg.redirects if op in h.WRITE_REDIRECTS and t]
            if any(self.report_path(h.absolute(t, seg.cwd)) for t in targets if "$" not in t):
                return True
            if program in READONLY or (program == "sed" and not any(a.startswith("-i") for a in args)):
                continue
            for word in args:
                if self.tool_word.search(word):
                    return True
                if " " in word or "\n" in word:  # inline code (python -c and the like)
                    if self.inline.search(word):
                        return True
                    continue
                if ("/" in word or word.lower().endswith(self.doc_ext)) and "$" not in word and not word.startswith("-"):
                    if self.report_path(h.absolute(word, seg.cwd)):
                        return True
        return False

    def is_report_work(self, call: h.Call) -> bool:
        if any(self.report_path(w.path) for w in call.writes):
            return True
        return bool(call.shell) and self.shell_is_report(call.shell, call.cwd)

    def marker_file(self, key: str, kind: str) -> str:
        return os.path.join(self.state, f"{kind}-{key}")

    def touch(self, path: str) -> None:
        os.makedirs(self.state, mode=0o700, exist_ok=True)
        with open(path, "a", encoding="utf-8"):
            pass

    def transcript_has_standard(self, path: str) -> bool:
        found = [False] * len(self.markers)
        with open(path, encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                # Claude Edit/Write results echo the written text (structuredPatch); writing is not reading.
                if not any(k in line for k in RESULT_KEYS) or '"structuredPatch"' in line:
                    continue
                for i, m in enumerate(self.markers):
                    if not found[i] and m in line:
                        found[i] = True
                if all(found):
                    return True
        return False


def session_key(call: h.Call) -> str:
    """Per-session marker key; a payload without a session id is keyed on its working directory instead, so the
    deny-once fallback still passes the second call rather than denying forever."""
    scope = f"{call.client}:{call.session}" if call.session else f"cwd:{call.cwd}"
    return hashlib.sha256(scope.encode()).hexdigest()[:32]


def main(payload: dict) -> None:
    call = h.normalise(payload)
    h.probe("report-std-guard", call)
    guard = Guard(h.config())
    if not guard.standard or (call.event and call.event != "PreToolUse") or not guard.is_report_work(call):
        return h.no_opinion(call)
    key = session_key(call)
    if os.path.exists(guard.marker_file(key, "read")):
        return h.no_opinion(call)
    # Antigravity's transcript schema is undocumented, so its sessions use the deny-once fallback below.
    transcript = str(call.raw.get("transcript_path") or "")
    if transcript and os.path.isfile(transcript):
        if guard.transcript_has_standard(transcript):
            guard.touch(guard.marker_file(key, "read"))
            return h.no_opinion(call)
        return h.deny(call, guard.reason)
    # No transcript to prove the read: deny the first report call of the session, then pass.
    if os.path.exists(guard.marker_file(key, "told")):
        return h.no_opinion(call)
    guard.touch(guard.marker_file(key, "told"))
    return h.deny(call, guard.reason)


if __name__ == "__main__":
    h.run(main, "report-std-guard")
