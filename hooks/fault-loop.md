# The fault loop — classes, control rungs and recall receipts

A design for making AI coding agents stop repeating the same mistakes. It was built for one operator's workstation running several agents (Claude Code, Codex, Antigravity) over many projects. This package ships one part of it, `fault-edit-check.py`; this document describes the whole loop so that part makes sense and so the idea can be rebuilt on any store.

## The problem

When an owner corrects an agent, the usual responses are weak:

- **A new rule line** in the agent's context file. The agent may or may not apply it at the moment that matters, and every line added costs context on every turn.
- **A lesson in one tool's memory.** The other tools never see it, and nobody can tell whether it worked.
- **Nothing measured.** There is no count of how often a mistake recurs, no link from a correction to the change that was supposed to fix it, and no way to see that the fix did not hold.

The result is a rulebook that grows without limit while the same faults recur.

## The loop

1. **Sense.** Capture an occurrence whenever the owner corrects an agent, a review or gate finds a defect, a check fails, or an agent detects its own error. Capture must cost one command.
2. **Remember.** Keep one normalised store. An occurrence may be captured untriaged; triage classifies it into exactly one stable class or closes it as a documented non-fault. A class may start with no control, and its uncontrolled state stays visible.
3. **Recall.** Look the class up before investigating a fault, and before adding or editing any rule, hook or memory lesson. Every tool reaches the same store; no tool keeps a private lesson list.
4. **Respond (escalate).** An occurrence of a class after its newest control was installed means that control failed. The response must move the class at least one rung up the control ladder; repeating prose at the same rung is not a valid response.
5. **Measure.** Derive the numbers from records, never keep them by hand: occurrences before and after each control, time since the last occurrence, how each was detected, owner time where it was recorded.
6. **Prune.** A prose control whose class has not recurred for a set period is reviewed for compression or retirement. Enforced controls that cost no context stay.

## Entities

**Table-1 Entities**

| Entity | Key fields | Relations |
|---|---|---|
| Fault class | stable key, name, plain definition, domain (agent behaviour, agent context, tooling, infrastructure, application), status | 0..n classified occurrences; 0..n controls |
| Occurrence | time, scope, actor (model and tool), symptom, evidence link, detected by, cost estimate | untriaged: no class; classified: exactly one class; 0..1 repair |
| Control | rung, exact location (file and line, hook, check, schema constraint), install date, retire date | n..m classes |
| Repair | the fix record and its narrative | answers 1..n occurrences; installs 0..n controls |

## The control ladder

**Table-2 Control rungs (strongest first)**

| Rung | Control | Example |
|---|---|---|
| 1 | Eliminate: the fault can no longer occur | remove the mechanism or the choice |
| 2 | Enforce: a hook, gate or constraint blocks it | PreToolUse hook, deploy gate, schema CHECK |
| 3 | Detect: an automatic check flags it after the fact | PostToolUse check, link check, drift sweep |
| 4 | Prompt: just-in-time text at the point of action | a hook message shown when the risky action starts |
| 5 | Rule: standing prose in the agent context or a standard | a rule line, a standard clause |
| 6 | Note: a lesson in one tool's memory | a memory file |

Most hooks in this package are rung-2 or rung-4 controls for some class: `shell-rc-guard` and `walk-guard` enforce, `idea-containment` prompts, `task-continue` enforces at the turn-end, `sign-gate-hook` detects on write and enforces at Stop.

The escalation rule makes the ladder do work. When a class recurs after its rung-5 rule, the next response must be rung 4 or stronger, and the fix that answers the recurrence cannot close until it installs one. Rung 1 is often impossible for agent behaviour (an agent must be able to edit rule files at all), so a class can rest at rung 2 with an explicit, owner-accepted exception.

## The loop's own duties are fault classes

Two duties keep the loop alive, and both fail quietly: capturing every owner correction, and recalling before changing a lesson. Each is itself a class in the store, controlled above prose:

- **Capture on correction:** a detector over the owner's prompts creates candidate occurrences, and a just-in-time prompt names the capture command when a prompt reads as a correction. A lexical matcher alone misses most corrections in practice; measure the detector against an independently labelled sample of real prompts before trusting it, and report coverage as unknown when no sample exists, never as an improvement.
- **Recall before change:** a fix record cannot close without a classified occurrence, and an edit of a lesson file needs a recall receipt (below).

A rule line alone was not enough for either: with only the rule in place, corrections kept arriving and nothing was captured.

## Recall receipts

"Look it up first" is easy to claim and hard to check. A class key written into a History line proves nothing: the agent may have remembered it, copied it from a neighbouring line, or guessed. A **recall receipt** is the evidence that the lookup happened, for this file, before this edit.

The recall tool writes a receipt only after the store returned the named class for the query. A receipt binds:

**Table-3 Receipt fields**

| Field | Binds the receipt to |
|---|---|
| `targetPath` | the file to be edited |
| `preEditSha256` | the file's content at recall time (`absent` for a new file) |
| `classKey` | the class the store returned |
| `tool`, `aiSession` | the agent and session that recalled |
| `atUtc` | the time of recall |
| `query` | the words that found the class (a full deployment also keeps a hash of the store's raw answer) |

The check (`fault-edit-check.py`) then accepts a change to a protected file only when the change adds a class-key mention, and a receipt for that path at the pre-change content names that key, was written before the change and not long before it, and came from the editing session and tool. Each valid change moves the file's baseline, so a receipt is spent by the edit it covers. For the files that matter most the check runs before the edit and denies it (rung 2); for the rest it runs after the edit and on a sweep (rung 3), and an intended change made without recall is kept with `accept`, which records the miss as an occurrence of the class "changed without recall" instead of losing it.

## What this package implements

**Table-4 Scope**

| Part | Here | Integration point |
|---|---|---|
| Store, capture, triage, ranked recall | no | any database or work tracker; capture is one append, recall ranks classes by matched words then occurrence count |
| Receipt writing | `fault-edit-check.py receipt` | call it from the recall tool once the store has returned the class |
| Receipt-gated edits (rungs 2 and 3) | `fault-edit-check.py pretool`, `posttool`, `sweep` | register the hook modes; run `sweep` at session start |
| Counting misses | `fault-edit-check.py accept` | `occurrences.jsonl`, importable into the store |
| Escalation and fitness reporting | no | derive from the store: occurrences after each control's install date |

## Trade-offs

- A receipt is evidence of a lookup, not of understanding. It raises the cost of skipping recall from zero to one deliberate command, and makes a skip visible and countable.
- The rung-2 block can stop a legitimate urgent edit; the age limit, the session binding and `accept` keep that cost bounded, and the hook fails open on its own errors so a defect cannot freeze every session.
- Escalation pressure makes prose controls migrate into hooks and checks, which is the point, but each hook is code to maintain. The prune step exists to retire controls that no longer earn their cost.
