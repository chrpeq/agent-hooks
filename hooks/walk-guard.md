# walk-guard — no unbounded recursive walk of a guarded tree

A PreToolUse guard that refuses recursive searches and listings (`find`, `grep -r`, `rg`, `fd`, `du`, `tree`, `ls -R`, `lsof +D`, and the search tools of the clients) over configured trees, except inside allowed subtrees.

## Why

It was built for a read-write NTFS mount. On Linux's `ntfs3` driver, a read-only recursive traversal makes the driver correct hardlink counts, which are real metadata writes on the shared Windows volume; about 15,900 corrections were measured in one session. The operator's rule was to walk only the project subtrees, bound every `find` with `-maxdepth`, and never run `lsof +D` on the mount. The same guard fits any tree that is expensive or risky to walk: a network share, a large archive, a cloud-synced folder.

## Allowed walks

- `allowed_roots`: subtrees that may be walked (a `find` there still needs `-maxdepth` while `require_maxdepth_inside_allowed` is true).
- `allowed_patterns`: regular expressions over resolved paths, for exceptions such as dated leaf directories (`…/logs/2026/10/19` but not `…/logs/2026/10`).
- `registry_file`: one more allowed root per line (`#` comments), for workspaces registered elsewhere. A line counts only when it is at least `registry_min_depth` (2) components below a guarded root, so the root and its direct children never qualify. The file is read only when a refusal is about to happen.

## What it refuses

**Table-1 Refused shapes**

| Command or tool | Refused when |
|---|---|
| `lsof +D <dir>` | the directory is anywhere under a guarded root, allowed roots included |
| `grep`/`egrep`/`fgrep`/`zgrep -r`, `-R`, `--recursive`, `-d recurse`; `rgrep` | a directory target (or the implicit cwd) is under a guarded root outside the allowed roots |
| `rg` (always recursive; `--files` too) | as above; a pattern given positionally is never mistaken for a path |
| `find` | start point under a guarded root: outside the allowed roots unless `-maxdepth` is 1 or less; inside them unless `-maxdepth` is given |
| `fd`/`fdfind` (unless `-d 1`; paths after the pattern, or `--search-path`) | a search path (or the implicit cwd) is under a guarded root outside the allowed roots |
| `du`, `tree` (unless `-L 1`), `ls -R` | target under a guarded root outside the allowed roots |
| Claude Code `Grep`, Antigravity `grep_search` | search path (or default cwd) is a guarded directory outside the allowed roots |
| Claude Code `Glob` | the pattern contains `**` and its base is under a guarded root outside the allowed roots |

Paths are resolved through symlinks, `cd` earlier in the same line, `sh -c` strings and the session cwd. A path naming an existing regular file is not a walk. Words built from variables or substitutions are ignored rather than guessed. A line that names no guarded root or alias, has no `cd` or `..`, and runs from a cwd that is neither inside a guarded tree nor above one is passed without parsing (the fast path), so a relative start point such as `find ../ntfs` from a sibling directory is still parsed; list symlinked spellings of a root in `aliases` so they reach the parser.

## Configuration

`[walk_guard]`: `guarded_roots` (empty disables the guard), `allowed_roots`, `allowed_patterns`, `registry_file`, `registry_min_depth`, `aliases`, `require_maxdepth_inside_allowed`, `reason`.

## Output and failure

Deny: the PreToolUse deny shape of each client, with the refused shape named (`Refused recursive walk (find /srv/ntfs -maxdepth 5). <reason>`). Pass: no output for Claude Code and Codex, `{"decision":"allow"}` for Antigravity. Fails open on any internal error, with the reason logged.

## Registration

Claude Code: PreToolUse, matcher `Bash|Grep|Glob`. Codex: PreToolUse without a matcher. Antigravity: PreToolUse, matcher `*`. Timeout 5 seconds.

## Test

`python3 tests/test-walk-guard.py` builds a guarded tree with allowed roots, a registry, a dated pattern, regular files and a symlinked alias inside its fixture directory: 43 refusals across the three clients (including relative paths from a sibling or parent cwd and `fd`), 43 passes (patterns and echo text that name the root, heredocs and comments, allowed roots, the dated exception, single files, bounded `fd`), fail-open probes, the disabled state and a reported timing bound. In the origin deployment a replay of 37,099 historical Claude Code shell and search calls gave 20 refusals, every one a real violation of the rule (deep `find` and `du` over the mount, and `find` without `-maxdepth` inside project folders).

## Limits

Copy and archive tools (`cp -r`, `rsync -r`, `tar`), other recursive searchers (`ag`, `ack`), scripts that walk internally and interpreter code (`os.walk`) are not inspected.
