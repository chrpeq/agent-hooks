#!/usr/bin/env python3
"""shell-rc-guard — PreToolUse: refuse AI writes to the configured shell rc files.

Denies: a Write/Edit/MultiEdit (Claude), an apply_patch file (Codex) or write_to_file/replace_file_content (agy)
whose target is a protected file (through symlinks); and a shell command that writes one by redirection
(> >> &> >|), tee, sed/perl -i, awk -i inplace, cp/mv/install/ln/rsync destination, dd of=, truncate, or an
interpreter one-liner that names the file beside a write call. Reading, sourcing, grepping, diffing and copying
the files elsewhere stay allowed. Fails open on any internal error.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hooklib as h
except Exception:  # noqa: BLE001 — fail open
    sys.exit(0)

COPIERS = {"cp", "mv", "install", "ln", "rsync"}
INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "php", "lua"}
WRITE_WORDS = re.compile(r"write|append|open\([^)]*['\"][wa+]|>>|\bprint\s*>|writeFile|appendFile|fs\.write")
WRITE_SHAPES = r"(?:>>?|>\||&>>?|\btee\b[^|;&]*?|\bsed\s+-i\S*[^|;&]*?)\s*['\"]?"


class Guard:
    def __init__(self, cfg: dict):
        c = cfg["shell_rc_guard"]
        home = cfg["general"]["home"].rstrip("/")
        self.protected = {h.absolute(p, "/") for p in c["protected"]}
        self.reason = c["reason"]
        spellings = []
        for path in sorted(self.protected):
            if home and path.startswith(home + "/"):
                rest = re.escape(path[len(home):])
                spellings.append(rf"(?:~|\$HOME|\$\{{HOME\}}|{re.escape(home)}){rest}(?![\w])")
            else:
                spellings.append(re.escape(path) + r"(?![\w])")
        names = "|".join(spellings) or "(?!)"
        self.protected_text = re.compile(rf"(?:{names})")
        self.fallback = re.compile(WRITE_SHAPES + rf"(?:{names})")

    def is_protected(self, word: str, cwd: str) -> bool:
        if not word or (any(c in word for c in "$`") and not word.startswith(("$HOME", "${HOME}"))):
            return False
        path = h.absolute(word, cwd)
        if path in self.protected:
            return True
        try:
            return os.path.realpath(path) in self.protected
        except OSError:
            return False

    def shell_reason(self, command: str, cwd: str) -> str | None:
        segs = h.segments(command, cwd)
        if not segs and command.strip():
            # Unparseable (unbalanced quotes): fall back to the plain write shapes.
            m = self.fallback.search(command)
            return f"unparsed command writing {m.group(0).strip()}" if m else None
        for seg in segs:
            for op, target in seg.redirects:
                if op in h.WRITE_REDIRECTS and self.is_protected(target, seg.cwd):
                    return f"redirection {op} {target}"
            program, args = h.unwrap(seg.words)
            if program:
                found = self.program_reason(program, args, seg.cwd)
                if found:
                    return found
        return None

    def program_reason(self, program: str, args: list[str], cwd: str) -> str | None:
        operands = [a for a in args if not a.startswith("-")]

        def hit(words: list[str]) -> str | None:
            return next((a for a in words if self.is_protected(a, cwd)), None)

        if program == "tee" and hit(operands):
            return f"tee {hit(operands)}"
        if program == "sed" and any(a == "-i" or a.startswith(("-i", "--in-place")) or
                                    (a.startswith("-") and not a.startswith("--") and "i" in a[1:]) for a in args):
            if hit(operands):
                return f"sed -i {hit(operands)}"
        if program == "perl" and any(a.startswith("-") and not a.startswith("--") and "i" in a[1:] for a in args):
            if hit(args):
                return f"perl -i {hit(args)}"
        if program in ("awk", "gawk") and "inplace" in args and hit(args):
            return f"awk -i inplace {hit(args)}"
        if program in COPIERS:
            found = self.copier_target(program, args, operands, cwd)
            if found:
                return found
        if program == "dd":
            target = next((a for a in args if a.startswith("of=") and self.is_protected(a[3:], cwd)), None)
            if target:
                return f"dd {target}"
        if program == "truncate" and hit(operands):
            return f"truncate {hit(operands)}"
        if program in INTERPRETERS or re.fullmatch(r"python3(\.\d+)?", program):
            code = " ".join(args)
            if self.protected_text.search(code) and WRITE_WORDS.search(code):
                return f"{program} one-liner writing a shell rc file"
        return None

    def copier_target(self, program: str, args: list[str], operands: list[str], cwd: str) -> str | None:
        """cp/mv/install/ln/rsync: the destination is the last operand or the -t directory; a directory destination
        receives each source under its own basename (`cp /tmp/.zshrc ~/`)."""
        target_dir = None
        sources = operands
        for i, a in enumerate(args):
            if a in ("-t", "--target-directory") and i + 1 < len(args):
                target_dir = args[i + 1]
                sources = [o for o in operands if o != target_dir]
            elif a.startswith("--target-directory="):
                target_dir = a.split("=", 1)[1]
        if target_dir is None:
            if len(operands) < 2:
                return None
            dest, sources = operands[-1], operands[:-1]
            if self.is_protected(dest, cwd):
                return f"{program} … {dest}"
            if not (dest.endswith("/") or os.path.isdir(h.absolute(dest, cwd))):
                return None
        else:
            dest = target_dir
        for src in sources:
            name = os.path.basename(src.rstrip("/"))
            if name and self.is_protected(os.path.join(dest, name), cwd):
                return f"{program} {src} into {dest}"
        return None


def main(payload: dict) -> None:
    call = h.normalise(payload)
    h.probe("shell-rc-guard", call)
    if call.event and call.event != "PreToolUse":
        return h.no_opinion(call)
    guard = Guard(h.config())
    for write in call.writes:
        if write.path in guard.protected or os.path.realpath(write.path) in guard.protected:
            return h.deny(call, f"Refused write to {write.path}. {guard.reason}")
    if call.shell:
        found = guard.shell_reason(call.shell, call.cwd)
        if found:
            return h.deny(call, f"Refused shell write to a shell rc file ({found}). {guard.reason}")
    h.no_opinion(call)


if __name__ == "__main__":
    h.run(main, "shell-rc-guard")
