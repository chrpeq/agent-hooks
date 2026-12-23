"""hooklib — shared payload, shell and output helpers for the hooks in this package.

Normalises three hook wire formats into one `Call`:
  claude  Claude Code: hook_event_name, tool_name, tool_input (Bash command; Write/Edit/MultiEdit file_path;
          Grep/Glob path and pattern), cwd, session_id, transcript_path.
  codex   Codex CLI: the same field names plus turn_id; a shell call carries tool_input.command (string or argv
          list) or tool_input.cmd, an apply_patch call carries the patch text ("*** Begin Patch").
  agy     Antigravity: no event name in the payload. A tool event carries toolCall {name, args}: run_command
          {CommandLine, Cwd}; write_to_file {TargetFile, CodeContent}; replace_file_content {TargetFile,
          ReplacementContent | ReplacementChunks}; grep_search {SearchPath, Query}. A Stop event carries
          executionNum, terminationReason and fullyIdle beside the common conversationId, workspacePaths,
          transcriptPath and lastUserInput.
Every hook wraps its body in `run()`, which turns any internal exception into exit 0 with no decision output
(for Antigravity, which needs one, the allowing decision): fail open, with a one-line stderr note and, unless
disabled, a line in <state_dir>/errors.jsonl.
Standard library only.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import shlex
import sys
import tempfile
import time
from dataclasses import dataclass, field

import hookconfig

MAX_PAYLOAD = 8 * 1024 * 1024
_CONFIG: dict | None = None
_EMITTED = False


class PayloadTooLarge(ValueError):
    """stdin held more than MAX_PAYLOAD bytes; `head` keeps the first bytes so run() can still pick the client."""

    def __init__(self, head: bytes):
        super().__init__(f"payload exceeds {MAX_PAYLOAD // (1024 * 1024)} MiB")
        self.head = head


def config() -> dict:
    """The merged configuration, loaded once per process (ConfigError propagates to run())."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = hookconfig.load()
    return _CONFIG


def home() -> str:
    return config()["general"]["home"]


# ---------------------------------------------------------------- payload normalisation

@dataclass
class FileWrite:
    path: str                 # absolute, normalised (not realpath'd)
    content: str | None       # new text (whole file when full=True, otherwise the inserted fragment)
    full: bool = False        # content is the complete file
    created: bool = False     # the patch or tool declares a new file


@dataclass
class Call:
    client: str               # claude | codex | agy
    event: str                # PreToolUse | PostToolUse | Stop | SessionStart | other
    tool: str
    cwd: str
    shell: str | None = None
    writes: list[FileWrite] = field(default_factory=list)
    search_path: str | None = None      # Grep-like tool target (absolute) or None
    search_is_default: bool = False     # search_path came from cwd, not from the call
    glob_pattern: str | None = None
    session: str = ""
    raw: dict = field(default_factory=dict)


def read_payload() -> dict | None:
    data = sys.stdin.buffer.read(MAX_PAYLOAD + 1)
    if len(data) > MAX_PAYLOAD:
        raise PayloadTooLarge(data[:4096])
    value = json.loads(data.decode("utf-8", "surrogatepass"))
    return value if isinstance(value, dict) else None


def agy_post_event() -> bool:
    """An Antigravity registration passes `--event PostToolUse` (or `--event=PostToolUse`); the payload has no event."""
    return "--event=PostToolUse" in sys.argv[1:] or "PostToolUse" in sys.argv[1:]


def _decode_maybe_json_string(value):
    """agy carries some arguments JSON-encoded a second time ("\\"/path\\""); undo that."""
    if isinstance(value, str) and len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            inner = json.loads(value)
            if isinstance(inner, str):
                return inner
        except ValueError:
            pass
    return value


def absolute(path: str, cwd: str) -> str:
    path = expand_home(path)
    if not os.path.isabs(path):
        path = os.path.join(cwd or "/", path)
    return os.path.normpath(path)


def expand_home(word: str) -> str:
    if word == "~" or word.startswith("~/"):
        return home() + word[1:]
    for var in ("${HOME}", "$HOME"):
        if word.startswith(var):
            return home() + word[len(var):]
    return word


def parse_patch(text: str, cwd: str) -> list[FileWrite]:
    """Parse a Codex apply_patch envelope into per-file writes (added lines only)."""
    writes: list[FileWrite] = []
    current: FileWrite | None = None
    lines: list[str] = []

    def flush():
        if current is not None:
            current.content = "\n".join(lines)
            writes.append(current)

    for line in text.splitlines():
        m = re.match(r"\*\*\* (Add|Update|Delete) File: (.+?)\s*$", line)
        if m:
            flush()
            lines = []
            kind, path = m.group(1), m.group(2)
            if kind == "Delete":
                current = None
                continue
            current = FileWrite(absolute(path, cwd), "", full=(kind == "Add"), created=(kind == "Add"))
            continue
        m = re.match(r"\*\*\* Move to: (.+?)\s*$", line)
        if m and current is not None:
            current.path = absolute(m.group(1), cwd)
            continue
        if line.startswith("*** "):
            continue
        if current is not None and line.startswith("+"):
            lines.append(line[1:])
    flush()
    return writes


def _shell_from_value(value) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        # ["bash", "-lc", "<script>"] style argv: analyse the script; otherwise quote the argv.
        if len(value) >= 3 and os.path.basename(value[0]) in SHELLS and SHORT_C_OPTION.fullmatch(value[1]):
            return value[2]
        return shlex.join(value)
    return None


def _agy_stop(payload: dict) -> bool:
    return "toolCall" not in payload and "hook_event_name" not in payload and (
        "terminationReason" in payload or "executionNum" in payload or "fullyIdle" in payload)


def _agy_cwd(payload: dict) -> str:
    roots = payload.get("workspacePaths")
    return roots[0] if isinstance(roots, list) and roots and isinstance(roots[0], str) else "/"


def normalise(payload: dict) -> Call:
    if isinstance(payload.get("toolCall"), dict):
        return _normalise_agy(payload)
    if _agy_stop(payload):
        return Call("agy", "Stop", "", _agy_cwd(payload), session=str(payload.get("conversationId") or ""), raw=payload)
    return _normalise_claude_codex(payload)


def _normalise_claude_codex(payload: dict) -> Call:
    event = str(payload.get("hook_event_name") or "")
    tool = str(payload.get("tool_name") or "")
    cwd = str(payload.get("cwd") or "/")
    client = "codex" if "turn_id" in payload else "claude"
    tin = payload.get("tool_input")
    call = Call(client, event, tool, cwd, session=str(payload.get("session_id") or ""), raw=payload)
    if isinstance(tin, str):
        if "*** Begin Patch" in tin:
            call.writes = parse_patch(tin, cwd)
        elif client == "codex":
            call.shell = tin
        return call
    if not isinstance(tin, dict):
        return call
    workdir = tin.get("workdir") or tin.get("cwd")
    if isinstance(workdir, str) and workdir:
        call.cwd = absolute(workdir, cwd)
    patch = _patch_text(tin)
    file_path = tin.get("file_path") or tin.get("notebook_path")
    if patch is not None:
        call.writes = parse_patch(patch, call.cwd)
    elif tool in ("Bash", "shell", "exec_command", "local_shell", "container.exec", "unified_exec") or (
        client == "codex" and ("command" in tin or "cmd" in tin)
    ):
        call.shell = _shell_from_value(tin.get("command", tin.get("cmd")))
    elif isinstance(file_path, str) and file_path:
        call.writes = [_file_tool_write(tool, tin, absolute(file_path, call.cwd))]
    elif tool in ("Grep", "Glob"):
        _search_fields(call, tin)
    return call


def _patch_text(tin: dict) -> str | None:
    """Codex apply_patch text under any of its observed keys, or None."""
    for key in ("input", "patch", "command", "cmd"):
        value = tin.get(key)
        if isinstance(value, str) and "*** Begin Patch" in value:
            return value
        if isinstance(value, list) and len(value) >= 2 and value[0] == "apply_patch" and isinstance(value[1], str):
            return value[1]
    return None


def _file_tool_write(tool: str, tin: dict, path: str) -> FileWrite:
    """Claude Write (whole file), MultiEdit (joined new strings), Edit/NotebookEdit (one new string)."""
    if tool == "Write" or "content" in tin:
        return FileWrite(path, tin.get("content") if isinstance(tin.get("content"), str) else None, full=True)
    if tool == "MultiEdit" or isinstance(tin.get("edits"), list):
        parts = [e.get("new_string", "") for e in tin.get("edits") or [] if isinstance(e, dict)]
        return FileWrite(path, "\n".join(p for p in parts if isinstance(p, str)))
    new = tin.get("new_string", tin.get("new_source"))
    return FileWrite(path, new if isinstance(new, str) else None)


def _search_fields(call: Call, tin: dict) -> None:
    path = tin.get("path")
    if isinstance(path, str) and path:
        call.search_path = absolute(path, call.cwd)
    else:
        call.search_path = os.path.normpath(call.cwd)
        call.search_is_default = True
    if call.tool == "Glob":
        pattern = tin.get("pattern")
        call.glob_pattern = pattern if isinstance(pattern, str) else None


def _normalise_agy(payload: dict) -> Call:
    tc = payload["toolCall"]
    tool = str(tc.get("name") or "")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    args = {k: _decode_maybe_json_string(v) for k, v in args.items()}
    cwd = _agy_cwd(payload)
    event = "PostToolUse" if agy_post_event() else "PreToolUse"
    call = Call("agy", event, tool, cwd, session=str(payload.get("conversationId") or ""), raw=payload)
    if isinstance(args.get("Cwd"), str) and args["Cwd"]:
        call.cwd = absolute(args["Cwd"], cwd)
    if isinstance(args.get("CommandLine"), str):
        call.shell = args["CommandLine"]
        return call
    target = args.get("TargetFile")
    if isinstance(target, str) and target:
        path = absolute(target, call.cwd)
        if isinstance(args.get("CodeContent"), str):
            call.writes = [FileWrite(path, args["CodeContent"], full=True)]
        elif isinstance(args.get("ReplacementContent"), str):
            call.writes = [FileWrite(path, args["ReplacementContent"])]
        elif isinstance(args.get("ReplacementChunks"), list):
            parts = [c.get("ReplacementContent", "") for c in args["ReplacementChunks"] if isinstance(c, dict)]
            call.writes = [FileWrite(path, "\n".join(p for p in parts if isinstance(p, str)))]
        else:
            call.writes = [FileWrite(path, None)]
        return call
    for key in ("SearchPath", "SearchDirectory"):
        if isinstance(args.get(key), str) and args[key]:
            call.search_path = absolute(args[key], call.cwd)
            return call
    return call


# ---------------------------------------------------------------- output

def emit(obj: dict) -> None:
    global _EMITTED
    _EMITTED = True
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")


def deny(call: Call, reason: str) -> None:
    if call.client == "agy":
        emit({"decision": "deny", "reason": reason})
    else:
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                     "permissionDecisionReason": reason}})


def pre_context(call: Call, text: str) -> None:
    if call.client == "agy":
        emit({"decision": "allow"})
    else:
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}})


def post_feedback(call: Call, text: str) -> None:
    """Feed a finding back to the model after a completed write (the tool result itself is unchanged)."""
    if call.client == "agy":
        emit({})
    elif call.client == "codex":
        # A Codex PostToolUse "block" makes a code-mode cell throw and abort its remaining statements;
        # additionalContext reaches the model without interrupting the cell.
        emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}})
    else:
        emit({"decision": "block", "reason": text})


def post_context(call: Call, text: str) -> None:
    """Add context after a completed tool call without the Claude Code block form."""
    if call.client == "agy":
        emit({})
    else:
        emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}})


def stop_block(call: Call, reason: str) -> None:
    """Refuse the turn-end: the reason reaches the model and the agent continues."""
    if call.client == "agy":
        emit({"decision": "continue", "reason": reason})
    else:
        emit({"decision": "block", "reason": reason})


def stop_allow(call: Call) -> None:
    if call.client == "agy":
        # The Antigravity Stop contract requires a decision; any value other than "continue" lets it stop.
        emit({"decision": "stop"})


def no_opinion(call: Call) -> None:
    if call.client == "agy" and call.event == "PreToolUse":
        # PreToolUse requires an explicit decision; "allow" passes the call to the next hook and then the
        # default permission policy.
        emit({"decision": "allow"})
    elif call.client == "agy" and call.event == "Stop":
        stop_allow(call)


def probe(hook: str, call: Call) -> None:
    """Diagnostic only: when AGENT_HOOKS_PROBE names a directory, record what the client sent (no content)."""
    target = os.environ.get("AGENT_HOOKS_PROBE")
    if not target or not os.path.isdir(target):
        return
    tin = call.raw.get("tool_input")
    record = {"hook": hook, "client": call.client, "event": call.event, "tool": call.tool,
              "tool_input_type": type(tin).__name__,
              "tool_input_keys": sorted(tin.keys()) if isinstance(tin, dict) else None,
              "shell": call.shell, "writes": [w.path for w in call.writes]}
    try:
        with open(os.path.join(target, "probe.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except OSError:
        pass


def log_failure(hook: str, error: BaseException) -> None:
    """Record why a hook failed open: stderr always, <state_dir>/errors.jsonl unless general.error_log is off."""
    line = f"{hook}: internal error, failing open: {type(error).__name__}: {error}"
    try:
        sys.stderr.write(line + "\n")
    except Exception:  # noqa: BLE001 — stderr itself may be gone
        pass
    try:
        settings = config()
        if not settings["general"]["error_log"]:
            return
        state = settings["general"]["state_dir"]
    except Exception:  # noqa: BLE001 — a broken config still gets logged at the default location
        state = hookconfig.merge({})["general"]["state_dir"]
    try:
        os.makedirs(state, mode=0o700, exist_ok=True)
        record = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "hook": hook,
                  "error": type(error).__name__, "detail": str(error)[:500]}
        with open(os.path.join(state, "errors.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def run(main, hook: str | None = None) -> None:
    """Run a hook body; any internal error lets the call or the stop proceed (fail open).

    Claude Code and Codex read "no output, exit 0" as no opinion. Antigravity requires a decision and denies a
    PreToolUse call that gets none, so a failure on an Antigravity payload still emits the allowing decision.
    """
    name = hook or os.path.splitext(os.path.basename(sys.argv[0]))[0]
    payload = None
    try:
        payload = read_payload()
        if payload is not None:
            main(payload)
    except Exception as error:  # noqa: BLE001 — fail open by design
        log_failure(name, error)
        if _EMITTED:
            pass    # the body already printed its decision
        elif isinstance(payload, dict):
            _emit_failure_decision(isinstance(payload.get("toolCall"), dict), _agy_stop(payload))
        elif isinstance(error, PayloadTooLarge):
            # The client is read from the first bytes: an Antigravity tool event still needs its allowing decision.
            _emit_failure_decision(b'"toolCall"' in error.head, False)
    sys.exit(0)


def _emit_failure_decision(agy_tool: bool, agy_stop: bool) -> None:
    try:
        if agy_tool and not agy_post_event():
            emit({"decision": "allow"})
        elif agy_stop:
            emit({"decision": "stop"})
    except Exception:  # noqa: BLE001 — stdout itself may be gone
        pass


# ---------------------------------------------------------------- shared state files

LOCK_WAIT_S = 30


def locked_json(path: str, update, lock_wait: float = LOCK_WAIT_S):
    """Read-modify-write a JSON object file under an exclusive lock with an atomic replace.

    `update(value)` receives the current object ({} when the file is missing or unreadable) and returns the object
    to store, or None to leave the file untouched. Returns the stored (or unchanged) object. Concurrent hooks
    sharing one state file never interleave their load/save and never see a half-written file. OSError propagates:
    each hook maps it to its own failure mode.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as lock:
        deadline = time.monotonic() + lock_wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"lock {path}.lock not acquired within {lock_wait:g} s") from None
                time.sleep(0.05)
        try:
            with open(path, encoding="utf-8") as handle:
                value = json.load(handle)
            if not isinstance(value, dict):
                value = {}
        except (OSError, ValueError):
            value = {}
        new = update(value)
        if new is None:
            return value
        handle, tmp = tempfile.mkstemp(dir=directory, prefix=".json-")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(new, out, indent=1, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return new


# ---------------------------------------------------------------- shell parsing

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
OPERATORS = ["&&", "||", ";;", "|&", "&>>", "&>", ">>", ">|", ">&", "<<<", "<<-", "<<", "<&", "<>",
             ";", "&", "|", "(", ")", ">", "<"]
SEPARATORS = {"&&", "||", ";;", "|&", ";", "&", "|", "(", ")"}
REDIRECTS = {"&>>", "&>", ">>", ">|", ">&", "<<<", "<&", "<>", ">", "<", "<<", "<<-"}
WRITE_REDIRECTS = {"&>>", "&>", ">>", ">|", ">&", ">", "<>"}
WRAPPERS_PLAIN = {"command", "builtin", "nohup", "exec", "setsid", "doas"}
SHORT_C_OPTION = re.compile(r"-[A-Za-z]*c[A-Za-z]*")   # a short-option cluster containing -c (not --rcfile)
FD_PREFIX = re.compile(r"\d+(?=[<>])")                 # `2>&1`, `1>>f`: a descriptor glued to its operator


@dataclass
class Segment:
    words: list[str]
    redirects: list[tuple[str, str]]
    cwd: str


def _prepass(command: str) -> str:
    """Quote-aware: drop comments and heredoc bodies, join backslash-newlines, turn newlines into ';'."""
    out: list[str] = []
    i, n = 0, len(command)
    quote: str | None = None
    pending_heredocs: list[tuple[str, bool]] = []
    at_word_start = True
    while i < n:
        ch = command[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                out.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                out.append(" ")
                i += 2
                continue
            out.append(ch + command[i + 1])
            i += 2
            at_word_start = False
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            at_word_start = False
            continue
        if ch == "#" and at_word_start:
            while i < n and command[i] != "\n":
                i += 1
            continue
        if ch.isdigit() and at_word_start:
            # A file descriptor glued to a redirection (`2>&1`) is dropped here, so a separate numeric word
            # (`echo 1 > f`) stays an argument.
            m = FD_PREFIX.match(command, i)
            if m:
                i = m.end()
                continue
        if ch == "<" and command.startswith("<<", i) and not command.startswith("<<<", i):
            m = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2", command[i:])
            if m:
                pending_heredocs.append((m.group(3), m.group(1) == "-"))
                out.append(" ")
                i += m.end()
                at_word_start = False
                continue
        if ch == "\n":
            out.append(" ; ")
            i += 1
            at_word_start = True
            for word, strip in pending_heredocs:
                while i < n:
                    end = command.find("\n", i)
                    line = command[i:] if end == -1 else command[i:end]
                    i = n if end == -1 else end + 1
                    if (line.lstrip("\t") if strip else line) == word:
                        break
            pending_heredocs = []
            continue
        at_word_start = ch in " \t;&|()"
        out.append(ch)
        i += 1
    return "".join(out)


def _split_operator(token: str) -> list[str]:
    parts: list[str] = []
    while token:
        for op in OPERATORS:
            if token.startswith(op):
                parts.append(op)
                token = token[len(op):]
                break
        else:
            parts.append(token)
            break
    return parts


def tokens(command: str) -> list[str]:
    lexer = shlex.shlex(_prepass(command), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    result: list[str] = []
    for token in lexer:
        if token and set(token) <= set(";&|()<>"):
            result.extend(_split_operator(token))
        else:
            result.append(token)
    return result


def segments(command: str, cwd: str, depth: int = 0) -> list[Segment]:
    """Split into simple commands with their redirects; follow `cd`; recurse into `sh -c` strings."""
    try:
        toks = tokens(command)
    except ValueError:
        return []
    result: list[Segment] = []
    words: list[str] = []
    redirects: list[tuple[str, str]] = []
    i = 0
    state = {"cwd": cwd}

    def close():
        nonlocal words, redirects
        if words or redirects:
            seg = Segment(words, redirects, state["cwd"])
            program, args = unwrap(words)
            if program in ("cd", "pushd") and args:
                target = [a for a in args if not a.startswith("-")]
                if target and not any(c in target[0] for c in "$`*?"):
                    state["cwd"] = absolute(target[0], state["cwd"])
            elif program in SHELLS and depth < 3:
                script = shell_c_script(args)
                if script is not None:
                    result.extend(segments(script, state["cwd"], depth + 1))
            result.append(seg)
        words, redirects = [], []

    while i < len(toks):
        tok = toks[i]
        if tok in SEPARATORS:
            close()
        elif tok in REDIRECTS:
            target = toks[i + 1] if i + 1 < len(toks) and toks[i + 1] not in SEPARATORS | REDIRECTS else ""
            redirects.append((tok, target))
            i += 1 if target else 0
        else:
            words.append(tok)
        i += 1
    close()
    return result


def shell_c_script(args: list[str]) -> str | None:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-o", "-O", "+o", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if SHORT_C_OPTION.fullmatch(arg):
            return args[i + 1] if i + 1 < len(args) else None
        if not arg.startswith(("-", "+")):
            return None
        i += 1
    return None


def _drop_options(w: list[str], takes_value: set[str]) -> None:
    while w and w[0].startswith("-"):
        takes = w[0] in takes_value
        w.pop(0)
        if takes and w:
            w.pop(0)


def unwrap(words: list[str]) -> tuple[str, list[str]]:
    """Strip assignments and launcher wrappers; return (program basename, its arguments)."""
    w = list(words)
    for _ in range(8):
        while w and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w[0]):
            w.pop(0)
        if not w:
            return "", []
        prog = os.path.basename(w[0])
        if prog in WRAPPERS_PLAIN:
            w.pop(0)
            continue
        if prog == "env":
            w.pop(0)
            while w and (w[0].startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w[0])):
                takes = w[0] in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string")
                w.pop(0)
                if takes and w:
                    w.pop(0)
            continue
        if prog == "sudo":
            w.pop(0)
            _drop_options(w, {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"})
            continue
        if prog == "timeout":
            w.pop(0)
            _drop_options(w, {"-s", "--signal", "-k", "--kill-after"})
            if w:
                w.pop(0)
            continue
        if prog in ("nice", "ionice", "stdbuf", "chrt", "taskset", "time", "flock"):
            w.pop(0)
            _drop_options(w, {"-n", "-c", "-p", "-i", "-o", "-e", "-w", "-E"})
            if prog in ("chrt", "taskset", "flock") and w:
                w.pop(0)
            continue
        if prog == "xargs":
            w.pop(0)
            _drop_options(w, {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter",
                              "--max-args", "--max-procs", "--max-chars", "--max-lines"})
            continue
        return prog, w[1:]
    return (os.path.basename(w[0]), w[1:]) if w else ("", [])
