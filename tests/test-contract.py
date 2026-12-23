#!/usr/bin/env python3
"""Cross-hook contract suite: the failure mode of every hook, and the configuration file itself.

For each hook it injects (1) a configuration file that does not parse, (2) a type-valid configuration that makes
the hook raise at run time (an invalid regular expression), and (3) garbage on stdin, and checks the documented
result: exit 0, no decision for Claude Code and Codex (an allowing decision for Antigravity), a one-line reason on
stderr and a record in <state_dir>/errors.jsonl. It also checks that agent-hooks.example.toml parses, matches the
built-in defaults key for key, and that unknown keys and wrong types are rejected with a named error.
Run: python3 tests/test-contract.py   (exit 0 = all pass)
"""
import json
import os
import sys
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hooktest import HOOKS, PACKAGE, Fixture, agy, bash, codex, pre, toml  # noqa: E402

fx = Fixture("contract")
XDG = fx.path("xdg-state")
GENERAL = {"home": fx.home, "state_dir": fx.state}
STOP = {"hook_event_name": "Stop", "session_id": "s", "cwd": fx.root, "transcript_path": fx.path("none.jsonl")}
AGY_STOP = {"executionNum": 1, "terminationReason": "model_stop", "fullyIdle": True, "conversationId": "c",
            "workspacePaths": [fx.root], "lastUserInput": "execute it"}
WRITE = pre("Write", {"file_path": "/srv/x/report/a.docx", "content": "x"})
# hook, extra argv, Claude/Codex payload, Antigravity payload (or None), runtime-failure settings
HOOKSPEC = [
    ("task-continue.py", (), STOP, AGY_STOP, {"task_continue": {"record_basename_pattern": "("}}),
    ("report-std-guard.py", (), WRITE, agy("write_to_file", {"TargetFile": "/srv/x/report/a.docx", "CodeContent": "x"}),
     {"report_std_guard": {"standard": "/srv/std.md", "markers": ["m"], "builder_pattern": "("}}),
    ("shell-rc-guard.py", (), bash("echo x >> ~/.zshrc"), agy("run_command", {"CommandLine": "echo x >> ~/.zshrc"}), None),
    ("walk-guard.py", (), bash("find /srv/big -type f"), agy("run_command", {"CommandLine": "find /srv/big"}),
     {"walk_guard": {"guarded_roots": ["/srv/big"], "allowed_patterns": ["("]}}),
    ("idea-containment.py", (), WRITE, agy("write_to_file", {"TargetFile": "/srv/n.md", "CodeContent": "x"}), None),
    ("sign-gate-hook.py", (), STOP, None, None),
    ("fault-edit-check.py", ("pretool",), codex("apply_patch", {"command": "*** Begin Patch\n*** Update File: /srv/a.md\n+x\n*** End Patch\n"}),
     None, {"fault_edit_check": {"class_key_pattern": "(", "sets": [{"name": "s", "paths": ["/srv/a.md"], "rung": 2}]}}),
    ("fault-edit-check.py", ("posttool",), {**WRITE, "hook_event_name": "PostToolUse"}, None,
     {"fault_edit_check": {"class_key_pattern": "("}}),
]


def logged(state_dir: str, hook: str) -> list[dict]:
    path = os.path.join(state_dir, "errors.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [e for e in (json.loads(line) for line in handle if line.strip()) if e["hook"] == hook]


def expect_open(name, hook, args, payload, env, state_dir, agy_payload=False, raw=None):
    stem = os.path.splitext(hook)[0]
    before = len(logged(state_dir, stem))
    rc, out, took, err = fx.run(hook, payload, raw=raw, args=args, env=env)
    allow = {"decision": "stop"} if payload is AGY_STOP else {"decision": "allow"}
    decision_ok = out == allow if agy_payload else out is None
    log_ok = raw is not None or len(logged(state_dir, stem)) == before + 1
    fx.check(rc == 0 and decision_ok and (raw is not None or "failing open" in err) and log_ok,
             f"{hook} {' '.join(args)}: {name}", took, (rc, out, err.strip()[:200]))


broken = fx.write(fx.path("broken.toml"), "[general\nthis is not toml\n")
for hook, args, payload, agy_payload, runtime in HOOKSPEC:
    env = {"AGENT_HOOKS_CONFIG": broken, "XDG_STATE_HOME": XDG}
    expect_open("unparseable config → fail open, reason logged", hook, args, payload, env, os.path.join(XDG, "agent-hooks"))
    if agy_payload is not None:
        expect_open("unparseable config, Antigravity payload → allowing decision", hook, args, agy_payload, env,
                    os.path.join(XDG, "agent-hooks"), agy_payload=True)
    if runtime is not None:
        cfg = fx.write(fx.path(f"runtime-{os.path.splitext(hook)[0]}-{'-'.join(args)}.toml"), toml({"general": GENERAL, **runtime}))
        expect_open("runtime exception → fail open, reason logged", hook, args, payload,
                    {"AGENT_HOOKS_CONFIG": cfg}, fx.state)
    fx.configure({})
    expect_open("garbage stdin → no decision", hook, args, None, None, fx.state, raw="\x00{not json")

# The shared library cannot be imported (as on Python 3.10, where tomllib is missing): every hook mode exits 0
# with no output; the two operator CLIs say why and exit 2.
NOLIB = fx.path("nolib")
os.makedirs(NOLIB)
for name in os.listdir(HOOKS):
    if name.endswith(".py") and name not in ("hooklib.py", "hookconfig.py"):
        with open(os.path.join(HOOKS, name), encoding="utf-8") as src:
            fx.write(os.path.join(NOLIB, name), src.read())
fx.write(os.path.join(NOLIB, "hooklib.py"), "raise ModuleNotFoundError(\"No module named 'tomllib'\")\n")
for hook, args, payload, _agy, _runtime in HOOKSPEC:
    proc = fx.command([sys.executable, os.path.join(NOLIB, hook), *args], input_text=json.dumps(payload))
    fx.check(proc.returncode == 0 and not proc.stdout and not proc.stderr,
             f"{hook} {' '.join(args)}: shared library missing → exit 0, no output", 0.0,
             (proc.returncode, proc.stdout[:200], proc.stderr[-200:]))
for hook, args in (("fault-edit-check.py", ("sweep",)), ("task-continue.py", ("--report",))):
    proc = fx.command([sys.executable, os.path.join(NOLIB, hook), *args])
    fx.check(proc.returncode == 2 and "cannot import the shared library" in proc.stderr and "Traceback" not in proc.stderr,
             f"{hook} {' '.join(args)}: shared library missing → operator error, exit 2", 0.0,
             (proc.returncode, proc.stderr[-200:]))

# The example configuration documents the defaults exactly.
sys.path.insert(0, HOOKS)
import hookconfig  # noqa: E402

with open(os.path.join(PACKAGE, "agent-hooks.example.toml"), "rb") as handle:
    example = tomllib.load(handle)
missing = [f"{s}.{k}" for s, keys in hookconfig.DEFAULTS.items() for k in keys
           if k != "sets" and k not in example.get(s, {})]
differs = [f"{s}.{k}" for s, keys in example.items() for k, v in keys.items() if hookconfig.DEFAULTS[s][k] != v]
fx.check(not missing and not differs, "example config lists every key with its built-in default", 0.0, (missing, differs))
merged = hookconfig.merge(example)
fx.check(merged["fault_edit_check"]["sets"] == [], "example config loads with no protected sets", 0.0)
filled = hookconfig.load(os.path.join(PACKAGE, "examples", "config.toml"))
fx.check(len(filled["fault_edit_check"]["sets"]) == 3, "examples/config.toml loads", 0.0)
registrations = {}
for name in ("claude-settings.json", "codex-hooks.json", "antigravity-hooks.json"):
    with open(os.path.join(PACKAGE, "examples", name), encoding="utf-8") as handle:
        registrations[name] = json.load(handle)
scripts = {os.path.basename(h["command"].split("python3 ", 1)[1].split()[0].rstrip(";"))
           for group in registrations["claude-settings.json"]["hooks"].values() for entry in group for h in entry["hooks"]}
fx.check(scripts == {f for f in os.listdir(HOOKS) if f.endswith(".py") and f not in ("hooklib.py", "hookconfig.py")},
         "the Claude Code example registers every hook script", 0.0, scripts)
for label, text, needle in (
        ("unknown section", "[nope]\nx = 1\n", "unknown section"),
        ("unknown key", "[walk_guard]\nroots = []\n", "unknown key"),
        ("wrong type", "[task_continue]\nstall_limit = \"3\"\n", "expected int"),
        ("bad set rung", "[[fault_edit_check.sets]]\nname = 'x'\nrung = 4\n", "rung"),
        ("list of non-strings", "[shell_rc_guard]\nprotected = [1]\n", "expected list")):
    path = fx.write(fx.path(f"bad-{label.replace(' ', '-')}.toml"), text)
    try:
        hookconfig.load(path)
        fx.check(False, f"config rejects {label}", 0.0, "accepted")
    except hookconfig.ConfigError as error:
        fx.check(needle in str(error) and path in str(error), f"config rejects {label} with a named error", 0.0, str(error))
sys.exit(fx.finish())
