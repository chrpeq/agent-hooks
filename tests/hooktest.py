"""hooktest — shared fixture plumbing for the hook test suites (standard library only).

Every suite runs the real hook script as a subprocess, exactly as a client would: JSON payload on stdin, decision
JSON on stdout. Each suite works in its own temporary directory with its own configuration file, passed through
AGENT_HOOKS_CONFIG, so nothing outside that directory is read or written. The directory is removed at the end
unless AGENT_HOOKS_TEST_KEEP=1. Per-call timing is reported; AGENT_HOOKS_TEST_TIMING=1 makes a suite's bound fail it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(PACKAGE, "hooks")


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(type(value))


def toml(sections: dict) -> str:
    lines = []
    for section, values in sections.items():
        tables = {k: v for k, v in values.items() if isinstance(v, list) and v and isinstance(v[0], dict)}
        lines.append(f"[{section}]")
        lines += [f"{k} = {toml_value(v)}" for k, v in values.items() if k not in tables]
        for key, entries in tables.items():
            for entry in entries:
                lines.append(f"[[{section}.{key}]]")
                lines += [f"{k} = {toml_value(v)}" for k, v in entry.items()]
        lines.append("")
    return "\n".join(lines)


class Fixture:
    def __init__(self, name: str):
        self.name = name
        self.root = os.path.realpath(tempfile.mkdtemp(prefix=f"{name}-"))
        self.state = os.path.join(self.root, "state")
        self.home = os.path.join(self.root, "home", "op")
        os.makedirs(self.home)
        self.config_path = os.path.join(self.root, "config.toml")
        self.results: list[tuple[bool, str, float, str]] = []

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def write(self, path: str, text: str) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def configure(self, sections: dict) -> str:
        general = {"home": self.home, "state_dir": self.state}
        general.update(sections.pop("general", {}))
        return self.write(self.config_path, toml({"general": general, **sections}))

    def env(self, extra: dict | None = None) -> dict:
        env = dict(os.environ, AGENT_HOOKS_CONFIG=self.config_path, HOME=self.home)
        env.pop("AGENT_HOOKS_PROBE", None)
        env.update(extra or {})
        return env

    def run(self, hook: str, payload=None, raw: str | None = None, args=(), env: dict | None = None,
            timeout: float = 60):
        """(exit code, parsed stdout or None, seconds, stderr) for one hook invocation."""
        start = time.monotonic()
        proc = subprocess.run([sys.executable, os.path.join(HOOKS, hook), *args],
                              input=raw if raw is not None else json.dumps(payload),
                              capture_output=True, text=True, timeout=timeout, env=self.env(env))
        elapsed = time.monotonic() - start
        out = proc.stdout.strip()
        try:
            parsed = json.loads(out) if out else None
        except ValueError:
            parsed = {"_unparsed": out}
        return proc.returncode, parsed, elapsed, proc.stderr

    def command(self, argv: list[str], env: dict | None = None, timeout: float = 60, input_text: str = ""):
        return subprocess.run(argv, input=input_text, capture_output=True, text=True, timeout=timeout,
                              env=self.env(env))

    def check(self, ok: bool, name: str, elapsed: float = 0.0, detail="") -> bool:
        self.results.append((bool(ok), name, elapsed, "" if ok else str(detail)[:400]))
        return bool(ok)

    def errors_logged(self) -> list[dict]:
        path = os.path.join(self.state, "errors.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def finish(self, mean_limit: float | None = None, max_limit: float | None = None) -> int:
        """Print every result and the summary line; exit status 1 on any failed case.

        The per-call timing bound (mean_limit, max_limit, seconds) is always reported but fails the suite only
        when AGENT_HOOKS_TEST_TIMING=1, so a loaded or slow machine does not report a code defect."""
        failed = [r for r in self.results if not r[0]]
        for ok, name, elapsed, detail in self.results:
            timing = f"{elapsed * 1000:6.1f} ms  " if elapsed else ""
            print(("PASS " if ok else "FAIL ") + timing + name + ("" if ok else f"  -> {detail}"))
        times = [r[2] for r in self.results if r[2]]
        summary = f"{len(self.results) - len(failed)}/{len(self.results)} passed"
        slow = False
        if times:
            mean, worst = sum(times) / len(times), max(times)
            summary += f"; mean {mean * 1000:.1f} ms, max {worst * 1000:.1f} ms"
            if mean_limit is not None and max_limit is not None:
                enforced = os.environ.get("AGENT_HOOKS_TEST_TIMING") == "1"
                exceeded = mean > mean_limit or worst > max_limit
                summary += (f" (bound mean <= {mean_limit * 1000:.0f} ms, max <= {max_limit * 1000:.0f} ms: "
                            + ("exceeded" if exceeded else "met")
                            + ("" if enforced else ", reported only; AGENT_HOOKS_TEST_TIMING=1 enforces") + ")")
                slow = exceeded and enforced
        print(f"{self.name}: {summary}")
        if os.environ.get("AGENT_HOOKS_TEST_KEEP") == "1":
            print(f"{self.name}: fixture kept at {self.root}")
        else:
            shutil.rmtree(self.root, ignore_errors=True)
        return 1 if failed or slow else 0


def denied(out) -> bool:
    if not out:
        return False
    if out.get("decision") == "deny":
        return True
    return (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


def reason(out) -> str:
    out = out or {}
    return out.get("reason") or (out.get("hookSpecificOutput") or {}).get("permissionDecisionReason", "")


def pre(tool: str, tin: dict, cwd: str = "/", sid: str = "t", **extra) -> dict:
    return {"hook_event_name": "PreToolUse", "session_id": sid, "cwd": cwd, "tool_name": tool, "tool_input": tin,
            **extra}


def bash(cmd: str, cwd: str = "/") -> dict:
    return pre("Bash", {"command": cmd}, cwd=cwd)


def codex(tool: str, tin, cwd: str = "/", sid: str = "c", **extra) -> dict:
    return {"hook_event_name": "PreToolUse", "session_id": sid, "turn_id": "1", "cwd": cwd, "tool_name": tool,
            "tool_input": tin, **extra}


def agy(name: str, args: dict, roots=("/",)) -> dict:
    return {"toolCall": {"name": name, "args": args}, "stepIdx": 1, "conversationId": "a",
            "workspacePaths": list(roots)}
