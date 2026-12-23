# shell-rc-guard — AI tools do not edit shell rc files

A PreToolUse guard. The operator's convention keeps aliases, shell functions and environment settings in one include file; the rc files themselves carry a banner saying so. Agents asked to "add an alias" still appended to `~/.zshrc`. This hook refuses direct AI writes to the protected files through the file tools and the common shell forms.

## What it refuses

- A file tool whose target resolves (through symlinks) to a protected file: Claude Code `Write`, `Edit`, `MultiEdit`; a Codex `apply_patch` file; an Antigravity `write_to_file` or `replace_file_content` target.
- A shell command that writes one: a redirection (`>`, `>>`, `&>`, `>|`), `tee`, `sed -i`, `perl -i`, `awk -i inplace`, the destination of `cp`, `mv`, `install`, `ln` or `rsync` (a protected file named as the destination, or a source copied into a directory destination or `-t` directory under a protected basename, as in `cp /tmp/.zshrc ~/`), `dd of=`, `truncate`, or an interpreter one-liner that names the file beside a write call. `~`, `$HOME`, `${HOME}`, relative paths after `cd`, and `sh -c` strings are resolved. A line that cannot be parsed falls back to a plain pattern for the redirection, `tee` and `sed -i` shapes.

Reading, `source`, `grep`, `diff`, copying the files elsewhere (a backup) and writing the include file stay allowed. A deliberate operator edit is made at the terminal; the hook only sees AI tool calls.

## Configuration

`[shell_rc_guard]`: `protected` (default `~/.zshrc`, `~/.bashrc`, `/etc/zsh/zshrc`) and `reason`, the sentence returned to the model; name your include file there.

## Output and failure

Deny: the PreToolUse deny shape of each client. Pass: no output for Claude Code and Codex, `{"decision":"allow"}` for Antigravity. Fails open on any internal error, with the reason logged.

## Registration

Claude Code: PreToolUse, matcher `Write|Edit|MultiEdit|Bash`. Codex: PreToolUse without a matcher. Antigravity: PreToolUse, matcher `*`. Timeout 5 seconds.

## Test

`python3 tests/test-shell-rc-guard.py`: 32 refusals across the three clients (including a symlinked target and copies into a directory), 21 reads and ordinary writes that must pass, fail-open probes, and a reported timing bound (mean at most 100 ms, max at most 300 ms per call; enforced with `AGENT_HOOKS_TEST_TIMING=1`). In the origin deployment a replay of 37,099 historical Claude Code shell and search calls produced no refusal from this hook, and a native Codex run (`tools/codex-native-probe.py`) showed the refusal for both a direct call and a call nested in a code-mode cell.

## Limits

A write hidden inside a script file, a path built in a variable (`"$F"`), interpreter code read from disk, or command text a shell runs later is not seen: `eval 'echo x >> ~/.zshrc'`, a heredoc body fed to a shell (`bash <<EOF`), and a pipe into a shell (`echo '…' | bash`) all pass. The hook is a guard against the habitual mistake, not a sandbox.
