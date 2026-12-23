#!/usr/bin/env python3
"""text-sign-gate — a small reference gate for sign-gate-hook: blank signature and date fields in text documents.

It implements the gate contract documented in hooks/sign-gate-hook.md so the hook can be run and tested without a
production gate. It reads .md, .txt, .html and .htm files; any other file is reported as `unreadable` (it cannot
be checked here). It is a field-completeness check, not a signature verifier: a "Signature:" label followed by
any text counts as filled. A production gate should prove the signature itself (for example by matching an
authorised image), which is out of scope for this package.

Findings:
  underscore   a run of five or more underscores (a line to sign or date on)
  unsigned     "Signature:" or "Signed:" followed by nothing, underscores, dots or "[ ]"
  date-blank   "Date:" followed by nothing, underscores, dots, "[ ]" or "[DATE]"
  placeholder  [DATE], [NAME], TBD, {{...}}
Each finding carries the party its surrounding block (three lines either side) identifies: `owner` when it
names --owner, `third` when it carries a third-party role followed by a person or organisation name, `mixed`
when both, `unknown` otherwise.

  text-sign-gate.py [--owner NAME] [--json OUT] FILE...
Exit 0 when there is no finding, 1 when there is one, 2 on usage error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys

TEXT_EXT = (".md", ".txt", ".html", ".htm")
ROLES = ("Applicant", "Client", "Witness", "Reviewer", "Contractor", "Surveyor", "Certifier", "Accepted by",
         "Received by", "Approved by")
UNDERSCORE = re.compile(r"_{5,}")
UNSIGNED = re.compile(r"(?i)\b(?:signature|signed)\s*:\s*(?:_{3,}|\.{4,}|\[\s*\])?\s*$")
DATE_BLANK = re.compile(r"(?i)\bdate\s*:\s*(?:_{2,}|\.{4,}|\[\s*\]|\[DATE\])?\s*$")
PLACEHOLDERS = [r"\[DATE\]", r"\[NAME\]", r"\bTBD\b", r"\{\{[^}]*\}\}"]
ROLE_NAME = re.compile(r"(?:" + "|".join(re.escape(r) for r in ROLES) + r")\s*[:-]\s*([A-Z][\w&'.-]+\s+[A-Z][\w&'.-]+)")


def party(block: str, owner: str) -> str:
    is_owner = bool(owner) and owner.lower() in block.lower()
    named = ROLE_NAME.search(block)
    third = bool(named) and (not owner or named.group(1).lower() != owner.lower())
    if is_owner and third:
        return "mixed"
    return "owner" if is_owner else "third" if third else "unknown"


def hit(path: str, where: str, kind: str, text: str, who: str) -> dict:
    key = "|".join([os.path.abspath(path), where, kind, text])
    record = {"file": path, "kind": kind, "id": hashlib.sha1(key.encode()).hexdigest()[:10], "where": where,
              "text": (text.strip() or "-")[:140], "party": who}
    if who == "owner":
        record["owner"] = True
    return record


def scan(path: str, owner: str) -> list[dict]:
    if not path.lower().endswith(TEXT_EXT):
        return [hit(path, "-", "unreadable", "not a text document; this reference gate cannot check it", "unknown")]
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            raw = handle.read()
    except OSError as error:
        return [hit(path, "-", "unreadable", f"cannot open: {error.strerror}", "unknown")]
    if path.lower().endswith((".html", ".htm")):
        raw = re.sub(r"(?i)<\s*(br|/p|/div|/td|/th|/tr|/li|/h[1-6])\s*/?>", "\n", raw)
        raw = re.sub(r"<[^>]+>", " ", raw)
    lines = raw.splitlines()
    found = []
    for n, line in enumerate(lines, 1):
        who = party(" ".join(lines[max(0, n - 4):n + 3]), owner)
        if UNDERSCORE.search(line):
            found.append(hit(path, f"l{n}", "underscore", line, who))
        if UNSIGNED.search(line) and not UNDERSCORE.search(line):
            found.append(hit(path, f"l{n}", "unsigned", line, who))
        if DATE_BLANK.search(line) and not UNDERSCORE.search(line):
            found.append(hit(path, f"l{n}", "date-blank", line, who))
        for pattern in PLACEHOLDERS:
            if re.search(pattern, line):
                found.append(hit(path, f"l{n}", "placeholder", line, who))
    return found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="text-sign-gate.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--owner", default="", help="name that marks a field as the owner's own")
    parser.add_argument("--json", metavar="OUT")
    args = parser.parse_args(argv)
    hits = [x for p in args.paths for x in scan(p, args.owner)]
    code = 1 if hits else 0
    result = {"checked": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "paths": args.paths,
              "files_scanned": len(args.paths), "hits": hits, "exempt": [], "exit": code}
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=1)
    for x in hits:
        print(f"  FAIL {x['kind']:<12} id:{x['id']} {x['file']} [{x['where']}] {x['text']}")
    print(f"text-sign-gate: {len(args.paths)} file(s), {len(hits)} finding(s): {'PASS' if code == 0 else 'FAIL'}")
    return code


if __name__ == "__main__":
    sys.exit(main())
