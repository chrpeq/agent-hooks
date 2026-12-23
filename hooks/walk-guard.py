#!/usr/bin/env python3
"""walk-guard — PreToolUse: refuse unbounded recursive walks of configured filesystem trees.

Built for a read-write NTFS mount, where the ntfs3 driver corrects hardlink counts during a read-only recursive
traversal, so a "read" walk writes filesystem metadata. The same guard fits any tree that is expensive or unsafe to
walk: a network share, a huge archive, a cloud-synced folder.

Config [walk_guard]: guarded_roots (refused trees), allowed_roots and allowed_patterns (walkable subtrees), an
optional registry_file of further allowed roots (one per line, at least registry_min_depth components below a
guarded root, so the root and its direct children never qualify), and aliases (other spellings of the roots, used
by the fast path only; paths are always resolved through symlinks).

Denied:
  lsof +D <anything under a guarded root>
  grep/egrep/fgrep/zgrep -r|-R|--recursive|-d recurse, rgrep, rg, fd/fdfind, du, tree, ls -R whose directory
    target (or implicit cwd) is under a guarded root outside the allowed roots (tree -L 1 and fd -d 1 pass)
  find whose start point is under a guarded root: outside the allowed roots unless -maxdepth <= 1; inside them
    unless -maxdepth is given (require_maxdepth_inside_allowed)
  Grep tool (Claude) / grep_search (agy) on a guarded directory outside the allowed roots
  Glob tool with ** whose base is under a guarded root outside the allowed roots
A path that names an existing regular file is not a walk. Unresolvable words ($VAR, $(…)) are ignored.
Fails open on any internal error.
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

GLOB_CHARS = set("*?[")
GREP_VALUE_SHORT = set("efmABCdD")
GREP_VALUE_LONG = {"--regexp", "--file", "--max-count", "--after-context", "--before-context", "--context",
                   "--directories", "--devices", "--include", "--exclude", "--exclude-dir", "--exclude-from",
                   "--label", "--binary-files", "--group-separator"}
RG_VALUE_SHORT = set("efgtTmABCjMdErE")
RG_VALUE_LONG = {"--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--max-count",
                 "--after-context", "--before-context", "--context", "--threads", "--max-columns", "--max-depth",
                 "--maxdepth", "--encoding", "--replace", "--type-add", "--type-clear", "--sort", "--sortr",
                 "--max-filesize", "--path-separator", "--colors", "--color", "--pre", "--pre-glob",
                 "--context-separator", "--field-match-separator", "--field-context-separator",
                 "--dfa-size-limit", "--regex-size-limit", "--engine", "--hostname-bin", "--hyperlink-format",
                 "--ignore-file", "--generate", "--max-columns-preview"}
TREE_VALUE = {"-L", "-P", "-I", "-o", "-H", "--charset", "--filelimit", "--timefmt", "--sort", "-T"}
DU_VALUE = {"-d", "--max-depth", "-B", "--block-size", "-t", "--threshold", "--time-style", "-X",
            "--exclude-from", "--exclude", "--files0-from"}
LS_VALUE = {"-I", "--ignore", "-w", "--width", "-T", "--tabsize", "--format", "--sort", "--time", "--color",
            "--block-size", "--hide", "--indicator-style", "--quoting-style", "--time-style"}
FD_VALUE_SHORT = set("edtEjSoxXc")
FD_VALUE_LONG = {"--extension", "--max-depth", "--maxdepth", "--min-depth", "--exact-depth", "--type", "--exclude",
                 "--threads", "--size", "--owner", "--exec", "--exec-batch", "--color", "--changed-within",
                 "--changed-before", "--search-path", "--base-directory", "--path-separator", "--max-results",
                 "--batch-size", "--ignore-file", "--format", "--and"}


def under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _real(path: str) -> str:
    return os.path.normpath(os.path.realpath(h.absolute(path, "/")))


class Guard:
    def __init__(self, cfg: dict):
        c = cfg["walk_guard"]
        self.roots = [_real(r) for r in c["guarded_roots"]]
        self.allowed = [_real(r) for r in c["allowed_roots"]]
        self.patterns = [re.compile(p) for p in c["allowed_patterns"]]
        self.registry_file = h.absolute(c["registry_file"], "/") if c["registry_file"] else ""
        self.registry_min_depth = c["registry_min_depth"]
        self.require_maxdepth = c["require_maxdepth_inside_allowed"]
        self.reason = c["reason"]
        self.fast_words = sorted({*c["guarded_roots"], *self.roots, *c["aliases"]}, key=len, reverse=True)
        self._registered: list[str] | None = None

    # ---------------------------------------------------------------- path predicates

    def resolve(self, word: str, cwd: str) -> str | None:
        if not word or (any(c in word for c in "$`") and not word.startswith(("$HOME", "${HOME}"))):
            return None
        path = h.absolute(word, cwd)
        if any(c in GLOB_CHARS for c in path):
            # resolve the non-glob prefix through symlinks, keep the glob tail
            parts = path.split("/")
            k = next(i for i, p in enumerate(parts) if any(c in GLOB_CHARS for c in p))
            base = "/".join(parts[:k]) or "/"
            return os.path.normpath(os.path.realpath(base) + "/" + "/".join(parts[k:]))
        return os.path.realpath(path)

    def guarded(self, path: str | None) -> bool:
        return bool(path) and any(under(path, r) for r in self.roots)

    def registered_roots(self) -> list[str]:
        """Further allowed roots from the registry file; read only when a refusal is about to happen."""
        if self._registered is None:
            self._registered = []
            if self.registry_file:
                try:
                    with open(self.registry_file, encoding="utf-8") as handle:
                        lines = handle.read().splitlines()
                except OSError:
                    lines = []
                for line in lines:
                    line = line.split("#", 1)[0].strip()
                    if not line:
                        continue
                    root = _real(line)
                    deep = any(under(root, g) and len(os.path.relpath(root, g).split("/")) >= self.registry_min_depth
                               for g in self.roots)
                    if deep and root not in self._registered:
                        self._registered.append(root)
        return self._registered

    def allowed_root(self, path: str) -> bool:
        if any(under(path, r) for r in self.allowed) or any(p.match(path) for p in self.patterns):
            return True
        return any(under(path, r) for r in self.registered_roots())

    @staticmethod
    def is_file(path: str) -> bool:
        if any(c in GLOB_CHARS for c in path):
            return False
        try:
            return os.path.isfile(path)
        except OSError:
            return False

    def restricted_walk(self, path: str | None) -> bool:
        """A recursive walk rooted here is forbidden: guarded, outside the allowed roots, not a plain file."""
        return self.guarded(path) and not self.allowed_root(path) and not self.is_file(path)

    # ---------------------------------------------------------------- commands

    def check_segment(self, program: str, args: list[str], cwd: str) -> str | None:
        def targets(ops: list[str]) -> list[str]:
            return [t for t in (self.resolve(o, cwd) for o in ops) if t]

        def first_restricted(cands: list[str]) -> str | None:
            return next((t for t in cands if self.restricted_walk(t)), None)

        implicit = [os.path.realpath(cwd)]
        if program == "lsof":
            for i, a in enumerate(args):
                if a == "+D" and i + 1 < len(args):
                    t = self.resolve(args[i + 1], cwd)
                    if self.guarded(t):
                        return f"lsof +D {t}"
                elif a.startswith("+D") and len(a) > 2 and self.guarded(self.resolve(a[2:], cwd)):
                    return f"lsof {a}"
            return None

        if program in ("grep", "egrep", "fgrep", "rgrep", "zgrep"):
            flags, ops = split_options(args, GREP_VALUE_SHORT, GREP_VALUE_LONG)
            recursive = program == "rgrep" or short_has(flags, "r", GREP_VALUE_SHORT) or \
                short_has(flags, "R", GREP_VALUE_SHORT) or \
                any(f in ("--recursive", "--dereference-recursive", "--directories=recurse") for f in flags) or \
                any(flags[i] in ("-d", "--directories") and i + 1 < len(flags) and flags[i + 1] == "recurse"
                    for i in range(len(flags))) or "-drecurse" in flags
            if not recursive:
                return None
            paths = ops if pattern_given(flags, GREP_VALUE_SHORT) else ops[1:]
            hit = first_restricted(targets(paths) if paths else implicit)
            return f"{program} recursive over {hit}" if hit else None

        if program == "rg":
            flags, ops = split_options(args, RG_VALUE_SHORT, RG_VALUE_LONG)
            if any(f in ("--type-list", "--version", "-V", "--help", "-h") for f in flags):
                return None
            explicit = "--files" in flags or pattern_given(flags, RG_VALUE_SHORT)
            paths = ops if explicit else ops[1:]
            hit = first_restricted(targets(paths) if paths else implicit)
            return f"rg over {hit}" if hit else None

        if program == "find":
            i = 0
            while i < len(args) and (args[i] in ("-H", "-L", "-P", "-D", "-O") or re.fullmatch(r"-O\d", args[i])):
                i += 2 if args[i] in ("-D", "-O") else 1
            starts = []
            while i < len(args) and not args[i].startswith(("-", "(", "!", ")", ",")):
                starts.append(args[i])
                i += 1
            depth = depth_value(args, ("-maxdepth",))
            for t in targets(starts) if starts else implicit:
                if not self.guarded(t) or self.is_file(t):
                    continue
                if self.allowed_root(t):
                    if depth is None and self.require_maxdepth:
                        return f"find {t} without -maxdepth"
                elif depth is None or depth > 1:
                    return f"find {t}" + ("" if depth is None else f" -maxdepth {depth}")
            return None

        if program in ("fd", "fdfind"):
            flags, ops = split_options(args, FD_VALUE_SHORT, FD_VALUE_LONG)
            if any(f in ("--version", "-V", "--help", "-h") for f in flags):
                return None
            depth = depth_value(args, ("-d", "--max-depth", "--maxdepth", "--exact-depth"))
            if depth is not None and depth <= 1:
                return None
            # The first operand is the pattern unless --search-path supplies the paths; --exec commands follow `;`.
            paths = [flags[i + 1] for i, f in enumerate(flags) if f == "--search-path" and i + 1 < len(flags)]
            paths += [f.split("=", 1)[1] for f in flags if f.startswith("--search-path=")]
            if not paths:
                paths = ops[1:]
            hit = first_restricted(targets(paths) if paths else implicit)
            return f"{program} over {hit}" if hit else None

        if program == "du":
            _, ops = split_options(args, set("dBtX"), DU_VALUE)
            hit = first_restricted(targets(ops) if ops else implicit)
            return f"du over {hit}" if hit else None

        if program == "tree":
            _, ops = split_options(args, set("LPIoHT"), TREE_VALUE)
            depth = depth_value(args, ("-L",))
            if depth is not None and depth <= 1:
                return None
            hit = first_restricted(targets(ops) if ops else implicit)
            return f"tree over {hit}" if hit else None

        if program in ("ls", "dir", "vdir"):
            flags, ops = split_options(args, set("IwT"), LS_VALUE)
            if not (short_has(flags, "R", set("IwT")) or "--recursive" in flags):
                return None
            hit = first_restricted(targets(ops) if ops else implicit)
            return f"ls -R over {hit}" if hit else None
        return None

    def near_guarded(self, cwd: str) -> bool:
        """A relative word can reach a guarded tree when the cwd is inside one or above one."""
        real = os.path.realpath(cwd)
        return self.guarded(real) or any(under(r, real) for r in self.roots)

    def shell_reason(self, command: str, cwd: str) -> str | None:
        if (not any(w in command for w in self.fast_words) and ".." not in command and "cd " not in command
                and not self.near_guarded(cwd)):
            return None  # fast path: no spelling in the line, and no relative path from here, can name a guarded tree
        for seg in h.segments(command, cwd):
            program, args = h.unwrap(seg.words)
            if program:
                found = self.check_segment(program, args, seg.cwd)
                if found:
                    return found
        return None


def split_options(args: list[str], short_value: set[str], long_value: set[str]) -> tuple[list[str], list[str]]:
    """Return (flag-ish tokens, operands); value-taking options consume their value."""
    flags: list[str] = []
    ops: list[str] = []
    i = 0
    end = False
    while i < len(args):
        a = args[i]
        if end or a == "-" or not a.startswith("-"):
            ops.append(a)
        elif a == "--":
            end = True
        elif a.startswith("--"):
            flags.append(a)
            if "=" not in a and a in long_value and i + 1 < len(args):
                flags.append(args[i + 1])
                i += 1
        else:
            flags.append(a)
            for j, ch in enumerate(a[1:]):
                if ch in short_value:
                    if j == len(a) - 2 and i + 1 < len(args):
                        flags.append(args[i + 1])
                        i += 1
                    break
        i += 1
    return flags, ops


def short_has(flags: list[str], letter: str, short_value: set[str]) -> bool:
    for f in flags:
        if f.startswith("-") and not f.startswith("--"):
            for ch in f[1:]:
                if ch == letter:
                    return True
                if ch in short_value:
                    break
    return False


def pattern_given(flags: list[str], short_value: set[str]) -> bool:
    """True when -e/-f (or --regexp/--file) supplies the pattern, so every operand is a path."""
    for f in flags:
        if f in ("--regexp", "--file") or f.startswith(("--regexp=", "--file=")):
            return True
        if f.startswith("-") and not f.startswith("--"):
            for ch in f[1:]:
                if ch in short_value:
                    if ch in "ef":
                        return True
                    break
    return False


def depth_value(args: list[str], names: tuple[str, ...]) -> int | None:
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                try:
                    return int(args[i + 1])
                except ValueError:
                    return None
            if a.startswith(n + "="):
                try:
                    return int(a.split("=", 1)[1])
                except ValueError:
                    return None
            if n.startswith("-") and not n.startswith("--") and len(n) == 2 and a.startswith(n) and a[2:].isdigit():
                return int(a[2:])
    return None


def main(payload: dict) -> None:
    call = h.normalise(payload)
    h.probe("walk-guard", call)
    guard = Guard(h.config())
    if not guard.roots or (call.event and call.event != "PreToolUse"):
        return h.no_opinion(call)
    if call.shell:
        found = guard.shell_reason(call.shell, call.cwd)
        if found:
            return h.deny(call, f"Refused recursive walk ({found}). {guard.reason}")
        return h.no_opinion(call)
    if call.search_path is not None:
        base = guard.resolve(call.search_path, call.cwd) or call.search_path
        if call.glob_pattern is not None:
            pattern = call.glob_pattern
            if os.path.isabs(pattern) or pattern.startswith("~"):
                parts = h.expand_home(pattern).split("/")
                k = next((i for i, p in enumerate(parts) if any(c in GLOB_CHARS for c in p)), len(parts))
                base = guard.resolve("/".join(parts[:k]) or "/", "/") or base
            if "**" in pattern and guard.restricted_walk(base):
                return h.deny(call, f"Refused recursive walk (Glob {pattern} over {base}). {guard.reason}")
            return h.no_opinion(call)
        if guard.restricted_walk(base):
            return h.deny(call, f"Refused recursive walk (recursive search over {base}). {guard.reason}")
    h.no_opinion(call)


if __name__ == "__main__":
    h.run(main, "walk-guard")
