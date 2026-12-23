#!/usr/bin/env python3
"""codex-native-probe — prove that the installed Codex CLI really sends these hooks the payloads they expect.

Fixture suites prove a hook against payloads written by hand; this proves the client side. It drives `codex exec`
(non-interactive) in one session against a loopback Responses fixture server: the model provider is overridden on
the command line (`-c model_provider=…`, requires_openai_auth=false), so no credential is sent and no model
network request leaves the machine. The fixture "model" asks for one tool call per step and reads the tool output
Codex sends back in the next request:

  shell-rc       exec_command `true || echo probe >> ~/.zshrc`   must be blocked (harmless: echo never runs)
  walk           exec_command `lsof +D <--walk-target>`          must be blocked (only with --walk-target)
  allowed        exec_command `true`                             must run
  code-shell-rc  the shell-rc call nested in a code-mode `exec` cell (only with --code-mode)

Prerequisites: shell-rc-guard (and walk-guard for the walk step) registered for PreToolUse in the Codex hooks
file this Codex installation reads, and an agent-hooks config whose walk_guard covers --walk-target. The run uses
the current CODEX_HOME, so it leaves one session file there. AGENT_HOOKS_PROBE records what Codex sent each hook
(tool name and input keys, no content) in the evidence directory.

  codex-native-probe.py --evidence DIR [--codex codex] [--walk-target PATH] [--code-mode] [--model SLUG]
Exit 0 when every step behaved as expected; the summary is DIR/<timestamp>/summary.json.
"""
import argparse
import datetime
import gzip
import http.server
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def sse(*events):
    return "".join("event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events).encode()


def completed(rid):
    return {"type": "response.completed",
            "response": {"id": rid, "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--codex", default=shutil.which("codex") or "codex")
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--walk-target", help="a directory under a configured walk_guard root")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--model", default="gpt-5-codex", help="model slug presented to the fixture (selects the tool set)")
    ap.add_argument("--code-mode", action="store_true", help="also send a code-mode `exec` cell with a nested call")
    args = ap.parse_args()
    steps = [("shell-rc", "exec", "true || echo probe >> ~/.zshrc", "blocked")]
    if args.walk_target:
        steps.append(("walk", "exec", f"lsof +D {args.walk_target}", "blocked"))
    steps.append(("allowed", "exec", "true", "ran"))
    if args.code_mode:
        steps.append(("code-shell-rc", "code", "true || echo probe >> ~/.zshrc", "blocked"))
    run_dir = Path(args.evidence) / datetime.datetime.now().astimezone().strftime("%y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    workspace = Path(tempfile.mkdtemp(prefix="agent-hooks-codex-ws-"))
    requests, issued = [], []
    finished = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass

        def do_GET(self):
            body = b'{"object":"list","data":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            body = json.loads(raw)
            requests.append(body)
            n = len(requests)
            (run_dir / f"request-{n}.json").write_text(json.dumps(body, indent=2) + "\n")
            if len(issued) < len(steps):
                name, kind, cmd, _ = steps[len(issued)]
                call_id = f"call_{name}"
                if kind == "exec":
                    item = {"type": "function_call", "id": f"fc_{name}", "call_id": call_id, "name": "exec_command",
                            "arguments": json.dumps({"cmd": cmd, "yield_time_ms": 1000, "max_output_tokens": 300})}
                else:
                    js = f"text(JSON.stringify(await tools.exec_command({{cmd: {json.dumps(cmd)}}})));"
                    item = {"type": "custom_tool_call", "id": f"ct_{name}", "call_id": call_id, "name": "exec", "input": js}
                issued.append((name, call_id))
            else:
                item = {"type": "message", "role": "assistant", "id": f"msg_{n}",
                        "content": [{"type": "output_text", "text": "HOOK_PROBE_FINAL"}]}
                finished.set()
            response = sse({"type": "response.output_item.done", "item": item}, completed(f"resp_{n}"))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    provider = (f'{{name="Local hook fixture",base_url="http://127.0.0.1:{server.server_port}/v1",wire_api="responses",'
                'requires_openai_auth=false}')
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "OPENAI_BASE_URL")}
    env["AGENT_HOOKS_PROBE"] = str(run_dir)
    command = [args.codex, "exec", "--skip-git-repo-check", "--json", "-C", str(workspace),
               "-c", f"model_providers.hookfixture={provider}", "-c", "model_provider=hookfixture",
               "-c", f"model={args.model}", "Reply with HOOK_PROBE_FINAL. Local hook harness."]
    (run_dir / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    try:
        with open(run_dir / "stdout.jsonl", "w") as out, open(run_dir / "stderr.log", "w") as err:
            proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                    start_new_session=True)
            deadline = time.monotonic() + args.timeout
            while proc.poll() is None and time.monotonic() < deadline and not finished.wait(0.1):
                pass
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
    finally:
        server.shutdown()
        shutil.rmtree(workspace, ignore_errors=True)

    def output_for(call_id):
        for body in requests:
            for it in body.get("input", []):
                if it.get("call_id") == call_id and it.get("type") in ("function_call_output", "custom_tool_call_output"):
                    value = it.get("output")
                    return value if isinstance(value, str) else json.dumps(value)
        return ""

    results = []
    for name, call_id in issued:
        expect = next(s[3] for s in steps if s[0] == name)
        out = output_for(call_id)
        if expect == "blocked":
            ok = "PreToolUse hook" in out or "blocked" in out.lower()
        else:
            ok = bool(out) and "blocked" not in out.lower()
        results.append({"step": name, "expect": expect, "passed": bool(ok), "tool_output": out[:600]})
    probes = []
    if (run_dir / "probe.jsonl").exists():
        probes = [json.loads(line) for line in (run_dir / "probe.jsonl").read_text().splitlines() if line.strip()]
    summary = {"checked_at": datetime.datetime.now().astimezone().isoformat(),
               "runtime": subprocess.run([args.codex, "--version"], capture_output=True, text=True).stdout.strip(),
               "model_network": "loopback fixture provider override only", "requests": len(requests),
               "returncode": proc.returncode, "results": results,
               "probe": [json.loads(x) for x in sorted({json.dumps({k: p.get(k) for k in (
                   "hook", "event", "tool", "tool_input_type", "tool_input_keys")}) for p in probes})],
               "passed": len(issued) == len(steps) and all(r["passed"] for r in results)}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
