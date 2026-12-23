#!/usr/bin/env python3
"""Unit suite for hooks/hooklib.py: payload normalisation for the three clients, the decision shapes each client
receives, and the quote-aware shell splitter.

Run: python3 tests/test-hooklib.py   (exit 0 = all pass)
"""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import HOOKS, Fixture, agy, bash, codex, pre  # noqa: E402

fx = Fixture("hooklib")
fx.configure({})
os.environ["AGENT_HOOKS_CONFIG"] = fx.config_path
sys.path.insert(0, HOOKS)
import hooklib as h  # noqa: E402

HOME = fx.home


def emitted(fn, *args) -> dict | None:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        fn(*args)
    text = buffer.getvalue().strip()
    return json.loads(text) if text else None


# ---------------------------------------------------------------- normalisation
c = h.normalise(bash("echo hi", cwd="/srv"))
fx.check((c.client, c.event, c.tool, c.shell, c.cwd) == ("claude", "PreToolUse", "Bash", "echo hi", "/srv"), "claude Bash")
c = h.normalise(pre("Write", {"file_path": "~/a.md", "content": "x"}))
fx.check(c.writes[0].path == f"{HOME}/a.md" and c.writes[0].full, "claude Write expands ~ and is a whole-file write")
c = h.normalise(pre("MultiEdit", {"file_path": "/srv/a", "edits": [{"new_string": "p"}, {"new_string": "q"}]}))
fx.check(c.writes[0].content == "p\nq" and not c.writes[0].full, "claude MultiEdit joins new strings")
c = h.normalise(pre("Grep", {"pattern": "x"}, cwd="/srv/app"))
fx.check(c.search_path == "/srv/app" and c.search_is_default, "claude Grep without path searches cwd")
c = h.normalise(codex("Bash", {"command": "ls"}))
fx.check(c.client == "codex" and c.shell == "ls", "codex is detected by turn_id")
c = h.normalise(codex("shell", {"command": ["bash", "-lc", "du -sh /srv"]}))
fx.check(c.shell == "du -sh /srv", "codex argv list unwraps bash -lc")
c = h.normalise(codex("shell", {"command": ["bash", "--rcfile", "/tmp/rc", "ls"]}))
fx.check(c.shell == "bash --rcfile /tmp/rc ls", "codex argv list: --rcfile is not a -c cluster")
c = h.normalise(codex("exec_command", {"cmd": "rg x", "workdir": "/srv/app"}))
fx.check(c.shell == "rg x" and c.cwd == "/srv/app", "codex exec_command cmd and workdir")
patch = "*** Begin Patch\n*** Add File: new.md\n+one\n*** Update File: old.md\n*** Move to: moved.md\n+two\n*** Delete File: gone.md\n*** End Patch\n"
c = h.normalise(codex("apply_patch", {"command": patch}, cwd="/srv"))
fx.check([(w.path, w.content, w.full, w.created) for w in c.writes] ==
         [("/srv/new.md", "one", True, True), ("/srv/moved.md", "two", False, False)], "codex apply_patch: add, move, delete")
c = h.normalise(agy("run_command", {"CommandLine": "ls", "Cwd": "/srv"}))
fx.check((c.client, c.event, c.shell, c.cwd) == ("agy", "PreToolUse", "ls", "/srv"), "agy run_command")
c = h.normalise(agy("write_to_file", {"TargetFile": '"/srv/a.md"', "CodeContent": "x"}))
fx.check(c.writes[0].path == "/srv/a.md", "agy double-encoded argument is decoded")
c = h.normalise(agy("replace_file_content", {"TargetFile": "/srv/a", "ReplacementChunks": [{"ReplacementContent": "r"}]}))
fx.check(c.writes[0].content == "r", "agy replacement chunks")
stop = {"executionNum": 1, "terminationReason": "model_stop", "fullyIdle": True, "conversationId": "cv",
        "workspacePaths": ["/srv/ws"], "lastUserInput": "go"}
c = h.normalise(stop)
fx.check((c.client, c.event, c.cwd, c.session) == ("agy", "Stop", "/srv/ws", "cv"), "agy Stop from its documented fields")

# ---------------------------------------------------------------- decision shapes
claude, cdx, ag = h.normalise(bash("x")), h.normalise(codex("Bash", {"command": "x"})), h.normalise(agy("x", {}))
fx.check(emitted(h.deny, claude, "r") == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                                  "permissionDecisionReason": "r"}}, "deny: claude shape")
fx.check(emitted(h.deny, cdx, "r") == emitted(h.deny, claude, "r"), "deny: codex uses the claude shape")
fx.check(emitted(h.deny, ag, "r") == {"decision": "deny", "reason": "r"}, "deny: agy shape")
fx.check(emitted(h.no_opinion, claude) is None and emitted(h.no_opinion, ag) == {"decision": "allow"},
         "no opinion: silent for claude, explicit allow for agy PreToolUse")
fx.check(emitted(h.pre_context, ag, "t") == {"decision": "allow"}, "pre_context: agy still gets a decision")
fx.check(emitted(h.post_feedback, claude, "t") == {"decision": "block", "reason": "t"}
         and emitted(h.post_feedback, cdx, "t") == {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "t"}},
         "post_feedback: block for claude, additionalContext for codex")
agy_stop = h.normalise(stop)
fx.check(emitted(h.stop_block, claude, "r") == {"decision": "block", "reason": "r"}
         and emitted(h.stop_block, agy_stop, "r") == {"decision": "continue", "reason": "r"}, "stop_block per client")
fx.check(emitted(h.stop_allow, claude) is None and emitted(h.stop_allow, agy_stop) == {"decision": "stop"}, "stop_allow per client")

# ---------------------------------------------------------------- shell splitting
segs = h.segments("cd /srv && FOO=1 sudo -u op timeout 5 grep -r x . > out.txt; echo done", "/")
fx.check([(h.unwrap(s.words)[0], s.cwd) for s in segs] == [("cd", "/"), ("grep", "/srv"), ("echo", "/srv")],
         "segments follow cd and unwrap env, sudo and timeout")
fx.check(segs[1].redirects == [(">", "out.txt")], "redirect recorded on its segment")
segs = h.segments("cat <<'EOF' > /tmp/x\nrm -rf /\nEOF\n# comment rm\nls", "/")
fx.check([h.unwrap(s.words)[0] for s in segs] == ["cat", "ls"], "heredoc bodies and comments are not commands")
segs = h.segments("bash -c 'cd /srv && find . -type f'", "/")
fx.check(any(h.unwrap(s.words)[0] == "find" and s.cwd == "/srv" for s in segs), "sh -c strings are split recursively")
fx.check(h.segments("echo 'unbalanced", "/") == [], "unbalanced quotes yield no segments")
fx.check(h.unwrap(["xargs", "-n", "1", "grep", "x"]) == ("grep", ["x"]), "xargs wrapper with a value option")
seg = h.segments("echo 1 > /tmp/x", "/")[0]
fx.check(seg.words == ["echo", "1"] and seg.redirects == [(">", "/tmp/x")], "a numeric argument before > is not a descriptor")
seg = h.segments("make 2>&1 1>>/tmp/log", "/")[0]
fx.check(seg.words == ["make"] and seg.redirects == [(">&", "1"), (">>", "/tmp/log")], "glued descriptors are dropped")
fx.check(h.shell_c_script(["--rcfile", "/tmp/rc", "-c", "ls"]) == "ls" and h.shell_c_script(["--rcfile", "x"]) is None,
         "shell_c_script: option clusters only")

# Shared state helper: locked read-modify-write; None leaves the file untouched.
state = fx.path("state", "shared.json")
fx.check(h.locked_json(state, lambda v: {**v, "n": v.get("n", 0) + 1}) == {"n": 1}
         and h.locked_json(state, lambda v: None) == {"n": 1} and h.locked_json(state, lambda v: {**v, "n": v["n"] + 1}) == {"n": 2},
         "locked_json updates atomically and skips the write on None")

# An oversized payload fails open with the reason logged; an Antigravity tool event still gets its decision.
big = json.dumps(agy("run_command", {"CommandLine": "ls", "Cwd": "/", "pad": "x" * (h.MAX_PAYLOAD + 10)}))
rc, out, took, err = fx.run("shell-rc-guard.py", raw=big)
fx.check(rc == 0 and out == {"decision": "allow"} and "exceeds" in err, "oversized Antigravity payload → logged, allowing decision",
         took, (out, err[:200]))
rc, out, took, err = fx.run("shell-rc-guard.py", raw=json.dumps(bash("x" * (h.MAX_PAYLOAD + 10))))
fx.check(rc == 0 and out is None and "exceeds" in err, "oversized Claude payload → logged, no decision", took, (out, err[:200]))
sys.exit(fx.finish())
