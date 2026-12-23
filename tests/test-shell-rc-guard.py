#!/usr/bin/env python3
"""Fixture suite for hooks/shell-rc-guard.py: Claude Code, Codex and Antigravity payloads.

Run: python3 tests/test-shell-rc-guard.py   (exit 0 = all pass; the timing bound is reported, enforced with AGENT_HOOKS_TEST_TIMING=1)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import Fixture, agy, bash, codex, denied, pre, reason  # noqa: E402

HOOK = "shell-rc-guard.py"
fx = Fixture("shell-rc-guard")
HOME = fx.home
REASON = "Aliases and env settings go only in /etc/zsh/aliases.zsh (fixture rule)."
fx.configure({"shell_rc_guard": {"reason": REASON}})

DENY = [
    ("Write ~/.zshrc absolute", pre("Write", {"file_path": f"{HOME}/.zshrc", "content": "alias x=y\n"})),
    ("Edit ~/.bashrc", pre("Edit", {"file_path": f"{HOME}/.bashrc", "old_string": "a", "new_string": "b"})),
    ("MultiEdit /etc/zsh/zshrc", pre("MultiEdit", {"file_path": "/etc/zsh/zshrc", "edits": [{"old_string": "a", "new_string": "b"}]})),
    ("Write relative .zshrc from home", pre("Write", {"file_path": ".zshrc", "content": "x"}, cwd=HOME)),
    ("append redirect ~", bash("echo 'alias ll=\"ls -l\"' >> ~/.zshrc")),
    ("append redirect $HOME", bash("printf 'export X=1\\n' >> $HOME/.bashrc")),
    ("overwrite redirect /etc/zsh/zshrc", bash("echo x > /etc/zsh/zshrc")),
    ("redirect attached", bash(f"echo x >>{HOME}/.zshrc")),
    ("tee -a", bash("echo 'alias g=grep' | tee -a ~/.zshrc")),
    ("sudo tee", bash("echo x | sudo tee /etc/zsh/zshrc > /dev/null")),
    ("sed -i", bash(f"sed -i 's/a/b/' {HOME}/.bashrc")),
    ("sed -i.bak", bash("sed -i.bak '/alias/d' ~/.zshrc")),
    ("sed -Ei cluster", bash("sed -Ei 's/a/b/' /etc/zsh/zshrc")),
    ("perl -pi", bash("perl -pi -e 's/a/b/' ~/.zshrc")),
    ("cp onto", bash("cp /tmp/zshrc.new /etc/zsh/zshrc")),
    ("mv onto", bash("mv /tmp/x ~/.bashrc")),
    ("cp into the home directory", bash("cp /tmp/.zshrc ~/")),
    ("mv into the home directory without a slash", bash("mv /tmp/staging/.bashrc ~")),
    ("cp -t target directory", bash("cp -t ~ /tmp/.zshrc")),
    ("install --target-directory=", bash("install -m 644 --target-directory=/etc/zsh /tmp/zshrc")),
    ("heredoc append", bash("cat <<'EOF' >> ~/.zshrc\nalias x='y'\nEOF")),
    ("cd then relative", bash("cd /etc/zsh && echo x >> zshrc")),
    ("bash -c wrapper", bash("bash -c \"echo alias >> ~/.zshrc\"")),
    ("python one-liner append", bash(f"python3 -c \"open('{HOME}/.zshrc','a').write('alias x=y')\"")),
    ("dd of=", bash(f"dd if=/tmp/x of={HOME}/.bashrc")),
    ("truncate", bash("truncate -s 0 ~/.zshrc")),
    ("unparsed fallback", bash("echo 'alias x=\"y' >> ~/.zshrc '")),
    ("Codex apply_patch update", codex("apply_patch", {"command": "*** Begin Patch\n*** Update File: .zshrc\n@@\n+alias x=y\n*** End Patch\n"}, cwd=HOME)),
    ("Codex shell", codex("Bash", {"command": f"echo x >> {HOME}/.zshrc"})),
    ("agy write_to_file", agy("write_to_file", {"TargetFile": f"{HOME}/.bashrc", "CodeContent": "x"})),
    ("agy run_command", agy("run_command", {"CommandLine": "echo x | tee -a /etc/zsh/zshrc", "Cwd": "/"})),
]

ALLOW = [
    ("read cat", bash(f"cat ~/.zshrc {HOME}/.bashrc /etc/zsh/zshrc")),
    ("grep", bash("grep -n alias /etc/zsh/zshrc ~/.zshrc")),
    ("source", bash("source /etc/zsh/zshrc")),
    ("diff", bash(f"diff {HOME}/.zshrc /tmp/zshrc")),
    ("cp from rc to backup", bash(f"cp {HOME}/.zshrc /srv/backup/zshrc")),
    ("cp rc into a backup directory", bash(f"cp {HOME}/.zshrc /tmp/")),
    ("cp another dotfile into home", bash("cp /tmp/.vimrc ~/")),
    ("append to the include file", bash("echo \"alias x='y'\" >> /etc/zsh/aliases.zsh")),
    ("Write the include file", pre("Write", {"file_path": "/etc/zsh/aliases.zsh", "content": "x"})),
    ("Edit other dotfile", pre("Edit", {"file_path": f"{HOME}/.zshrc.bak", "old_string": "a", "new_string": "b"})),
    ("redirect to similarly named file", bash("echo x > /tmp/.zshrc.test")),
    ("echo text naming the file", bash("echo 'never write to ~/.zshrc'")),
    ("grep into other file", bash("grep alias ~/.zshrc > /tmp/aliases.txt")),
    ("redirect stdin from rc", bash(f"wc -l < {HOME}/.bashrc")),
    ("sed without -i", bash("sed -n '1,5p' ~/.zshrc")),
    ("python reading", bash(f"python3 -c \"print(open('{HOME}/.zshrc').read())\"")),
    ("ordinary build", bash("cd /srv/app && pnpm test 2>&1 | tail")),
    ("Write elsewhere", pre("Write", {"file_path": "/srv/app/notes.md", "content": "x"})),
    ("Grep tool", pre("Grep", {"pattern": "alias", "path": f"{HOME}/.zshrc"})),
    ("PostToolUse event ignored", {"hook_event_name": "PostToolUse", "session_id": "t", "cwd": "/", "tool_name": "Write",
                                   "tool_input": {"file_path": f"{HOME}/.zshrc", "content": "x"}}),
    ("agy view_file", agy("view_file", {"AbsolutePath": f"{HOME}/.zshrc"})),
]

for name, payload in DENY:
    rc, out, took, err = fx.run(HOOK, payload)
    shape_ok = (out or {}).get("decision") == "deny" if "toolCall" in payload else "hookSpecificOutput" in (out or {})
    fx.check(rc == 0 and denied(out) and shape_ok and REASON in reason(out), "DENY  " + name, took, (out, err))
for name, payload in ALLOW:
    rc, out, took, err = fx.run(HOOK, payload)
    agy_ok = out == {"decision": "allow"} if "toolCall" in payload else not out
    fx.check(rc == 0 and not denied(out) and agy_ok, "ALLOW " + name, took, (out, err))

# Symlinked target: a link to the rc file is refused like the file itself.
link = fx.path("dotlink")
os.symlink(f"{HOME}/.zshrc", link)
rc, out, took, err = fx.run(HOOK, pre("Write", {"file_path": link, "content": "x"}))
fx.check(rc == 0 and denied(out), "DENY  write through a symlink to ~/.zshrc", took, (out, err))

for name, raw in (("garbage stdin", "{"), ("empty stdin", "")):
    rc, out, _, err = fx.run(HOOK, raw=raw)
    fx.check(rc == 0 and not out, "FAILOPEN " + name, 0.0, (out, err))
sys.exit(fx.finish(mean_limit=0.1, max_limit=0.3))
