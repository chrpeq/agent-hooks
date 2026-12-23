#!/usr/bin/env python3
"""Fixture suite for hooks/walk-guard.py: Claude Code, Codex and Antigravity payloads.

Builds a small guarded tree inside the fixture directory (allowed roots, a registry root, a dated-directory
pattern, regular files and a symlinked alias), so every refusal and pass is tested against real paths without
touching any real mount. Run: python3 tests/test-walk-guard.py   (exit 0 = all pass; the timing bound is reported, enforced with AGENT_HOOKS_TEST_TIMING=1)
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import Fixture, agy, codex, denied, pre  # noqa: E402

HOOK = "walk-guard.py"
fx = Fixture("walk-guard")
G = fx.path("ntfs")
for d in ("control/x", "projects/active", "shared/team/notes", "logs/2026/10/19", "old archive", "people"):
    os.makedirs(os.path.join(G, d), exist_ok=True)
for f in ("data.bin", ".editorconfig", "logs/2026/10/19/x.jsonl", "control/i.md"):
    fx.write(os.path.join(G, f), "x\n")
os.makedirs(fx.path("media"))
ALIAS = fx.path("media", "ntfs-link")
os.symlink(G, ALIAS)
OTHER = fx.path("srv")
os.makedirs(os.path.join(OTHER, "app", "src"))
SIBLING = fx.path("sibling")     # a cwd beside the guarded tree: `../ntfs` reaches it without naming it
os.makedirs(SIBLING)
REGISTRY = fx.write(fx.path("registry.txt"), f"# extra walkable roots\n{G}/shared/team\n{G}/shared\n{G}\n")
REASON = "Fixture rule: scope the walk."
fx.configure({"walk_guard": {
    "guarded_roots": [G], "allowed_roots": [f"{G}/control", f"{G}/projects"],
    "allowed_patterns": [rf"^{re.escape(G)}/logs/\d{{4}}/\d{{2}}/\d{{2}}(?:/|$)"],
    "registry_file": REGISTRY, "aliases": [fx.path("media")], "reason": REASON}})


def bash(cmd, cwd=None):
    return pre("Bash", {"command": cmd}, cwd=cwd or fx.home)


DENY = [
    ("lsof +D root", bash(f"lsof +D {G}")),
    ("lsof +D under allowed root still denied", bash(f"lsof +D {G}/control/x")),
    ("grep -r on root", bash(f"grep -r foo {G}")),
    ("grep -rn on people", bash(f"grep -rn 'pattern' {G}/people 2>/dev/null | head")),
    ("grep -R with -e", bash(f"grep -R -e foo {G}/people")),
    ("grep --recursive, escaped space", bash(f"grep --recursive foo {G}/old\\ archive")),
    ("rgrep", bash(f"rgrep foo {G}/people")),
    ("grep -r implicit cwd under root", bash("grep -r foo", cwd=f"{G}/people")),
    ("cd then grep -r .", bash(f"cd {G}/people && grep -rl foo .")),
    ("rg on root", bash(f"rg foo {G}")),
    ("rg --files people", bash(f"rg --files {G}/people")),
    ("rg implicit cwd", bash("rg TODO", cwd=G)),
    ("find root", bash(f"find {G} -name '*.dwg'")),
    ("find people -maxdepth 3", bash(f"find {G}/people -maxdepth 3 -type f")),
    ("find under allowed root without -maxdepth", bash(f"find {G}/control -name '*.md'")),
    ("find under projects without -maxdepth", bash(f"find {G}/projects/active -type d")),
    ("find via symlinked alias", bash(f"find {ALIAS}/people -type f")),
    ("find relative from a sibling cwd", bash("find ../ntfs -type f", cwd=SIBLING)),
    ("find relative from the parent cwd", bash("find ntfs/people -name '*.pdf'", cwd=fx.root)),
    ("grep -r relative via ..", bash("grep -r foo ../ntfs/people", cwd=SIBLING)),
    ("fd on root", bash(f"fd . {G}")),
    ("fd -e pattern people", bash(f"fd -e pdf report {G}/people")),
    ("fdfind --search-path", bash(f"fdfind --search-path {G}/people -t f")),
    ("find relative after cd", bash(f"cd {G} && find . -type f")),
    ("du on people", bash(f"du -sh {G}/people")),
    ("tree on root", bash(f"tree {G}")),
    ("tree -L 3 people", bash(f"tree -L 3 {G}/people")),
    ("ls -R root", bash(f"ls -laR {G}")),
    ("bash -c wrapping find", bash(f"bash -lc 'find {G} -type f | wc -l'")),
    ("timeout wrapper", bash(f"timeout 30 grep -r foo {G}/people")),
    ("month dir is not the dated pattern", bash(f"grep -r foo {G}/logs/2026/10")),
    ("find shared -maxdepth 5 (registry line too shallow)", bash(f"find {G}/shared -maxdepth 5 -type d -name notes")),
    ("find in registry root without -maxdepth", bash(f"cd {G}/shared/team && find . -type f")),
    ("multi-line second line", bash(f"echo start\nfind {G} -type f\necho end")),
    ("Grep tool on people", pre("Grep", {"pattern": "x", "path": f"{G}/people"})),
    ("Grep tool default cwd root", pre("Grep", {"pattern": "x"}, cwd=G)),
    ("Glob ** with base root", pre("Glob", {"pattern": "**/*.dwg", "path": G})),
    ("Glob absolute ** pattern", pre("Glob", {"pattern": f"{G}/people/**/*.pdf"})),
    ("Codex shell string", codex("Bash", {"command": f"find {G} -type f"}, model="m",
                                 permission_mode="bypassPermissions", transcript_path=None, tool_use_id="u")),
    ("Codex exec_command cmd", codex("exec_command", {"cmd": f"grep -r x {G}/people"})),
    ("Codex argv list", codex("shell", {"command": ["bash", "-lc", f"du -sh {G}/people"]})),
    ("agy run_command", agy("run_command", {"CommandLine": f"grep -r x {G}/people", "Cwd": "/"})),
    ("agy grep_search", agy("grep_search", {"SearchPath": f"{G}/people", "Query": "x"})),
]

ALLOW = [
    ("ordinary ls", bash("ls -la")),
    ("grep -r elsewhere", bash(f"grep -rn 'ntfs' {OTHER}/app/src 2>/dev/null | head")),
    ("pattern naming the root", bash(f"grep -r '{G}/people' {OTHER}")),
    ("rg pattern naming lsof +D root", bash(f"rg -n 'lsof +D {G}' {OTHER}/app")),
    ("rg -e pattern root, path elsewhere", bash(f"rg -e '{G}' {OTHER}/app")),
    ("find elsewhere", bash(f"find {OTHER} -name '*.md' -newer /tmp/x")),
    ("echo text naming find root", bash(f"echo 'never run find {G} or lsof +D {G}'")),
    ("comment naming find root", bash(f"ls /tmp # find {G} would be bad")),
    ("heredoc containing find root", bash(f"cat <<'EOF' > /tmp/x.txt\nfind {G} -type f\nEOF\necho ok")),
    ("ls root (not recursive)", bash(f"ls -la {G}")),
    ("stat a file", bash(f"stat {G}/data.bin")),
    ("grep -r on a single file", bash(f"grep -r foo {G}/data.bin")),
    ("grep without -r", bash(f"grep foo {G}/.editorconfig")),
    ("grep -r under allowed root", bash(f"grep -rn foo {G}/control/x")),
    ("rg under projects", bash(f"rg foo {G}/projects/active")),
    ("find allowed root with -maxdepth", bash(f"find {G}/control -maxdepth 2 -name '*.md'")),
    ("find root -maxdepth 1", bash(f"find {G} -maxdepth 1 -type d")),
    ("du under allowed root", bash(f"du -sh {G}/projects")),
    ("tree -L 1 root", bash(f"tree -L 1 {G}")),
    ("dated pattern, file", bash(f"grep -l foo {G}/logs/2026/10/19/x.jsonl")),
    ("dated pattern, recursive", bash(f"rg foo {G}/logs/2026/10/19")),
    ("grep -rn in registry root", bash("grep -rn foo --include=*.md .", cwd=f"{G}/shared/team")),
    ("rg in registry root", bash(f"rg -l foo {G}/shared/team/notes")),
    ("lsof +D elsewhere", bash(f"lsof +D {OTHER}")),
    ("lsof plain root", bash(f"lsof {G}")),
    ("cp a single file", bash(f"cp {G}/data.bin /tmp/")),
    ("fd -d 1 on root", bash(f"fd -d 1 . {G}")),
    ("fd under allowed root", bash(f"fd foo {G}/control")),
    ("fd elsewhere from a sibling cwd", bash("fd . ../srv", cwd=SIBLING)),
    ("relative find elsewhere from the parent cwd", bash("find srv -type f", cwd=fx.root)),
    ("variable path ignored", bash("find \"$W\" -type f")),
    ("ordinary build", bash(f"cd {OTHER}/app && pnpm build")),
    ("python heredoc", bash(f"python3 - <<'EOF'\nimport os\nprint(os.listdir('{G}'))\nEOF")),
    ("unbalanced quote", bash("echo 'unterminated")),
    ("Grep tool elsewhere", pre("Grep", {"pattern": "x", "path": OTHER})),
    ("Grep tool default cwd elsewhere", pre("Grep", {"pattern": G}, cwd=OTHER)),
    ("Grep tool allowed root", pre("Grep", {"pattern": "x", "path": f"{G}/control"})),
    ("Grep tool single file", pre("Grep", {"pattern": "x", "path": f"{G}/.editorconfig"})),
    ("Glob ** elsewhere", pre("Glob", {"pattern": "**/*.ts", "path": OTHER})),
    ("Glob single level on root", pre("Glob", {"pattern": "*.dat", "path": G})),
    ("Write tool ignored", pre("Write", {"file_path": f"{G}/control/x.md", "content": "x"})),
    ("agy view_file", agy("view_file", {"AbsolutePath": f"{G}/control/i.md"})),
    ("Codex ordinary", codex("Bash", {"command": "rg -n foo src"}, cwd=OTHER)),
]

for name, payload in DENY:
    rc, out, took, err = fx.run(HOOK, payload)
    shape_ok = (out or {}).get("decision") == "deny" if "toolCall" in payload else "hookSpecificOutput" in (out or {})
    fx.check(rc == 0 and denied(out) and shape_ok and REASON in str(out), "DENY  " + name, took, (out, err))
for name, payload in ALLOW:
    rc, out, took, err = fx.run(HOOK, payload)
    agy_ok = out == {"decision": "allow"} if "toolCall" in payload else not out
    fx.check(rc == 0 and not denied(out) and agy_ok, "ALLOW " + name, took, (out, err))

for name, raw in (("garbage stdin", "not json"), ("empty stdin", ""), ("array", "[1,2]")):
    rc, out, _, err = fx.run(HOOK, raw=raw)
    fx.check(rc == 0 and not out, "FAILOPEN " + name, 0.0, (out, err))

# With no guarded roots configured the hook is inert.
fx.configure({})
rc, out, took, err = fx.run(HOOK, bash(f"find {G} -type f"))
fx.check(rc == 0 and not out, "ALLOW nothing guarded when guarded_roots is empty", took, (out, err))
sys.exit(fx.finish(mean_limit=0.1, max_limit=0.3))
