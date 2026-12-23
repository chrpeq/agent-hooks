#!/usr/bin/env python3
"""idea-containment — PreToolUse: remind the model before it creates a NEW file under a watched tree.

Some trees attract files that belong elsewhere (a shared notes folder that collects material about one
application, or about an idea that is not built yet). The hook runs before the write, because only then can it
see that the target does not exist yet. It never blocks: it adds the configured text as context and the write
proceeds. Overwrites and edits of existing files are silent. Fails open on any internal error.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import hooklib as h
except Exception:  # noqa: BLE001 — fail open
    sys.exit(0)


def main(payload: dict) -> None:
    call = h.normalise(payload)
    h.probe("idea-containment", call)
    settings = h.config()["idea_containment"]
    if not settings["watched_prefix"] or (call.event and call.event != "PreToolUse"):
        return h.no_opinion(call)
    watched = h.absolute(settings["watched_prefix"], "/").rstrip("/")
    prefixes = (watched + "/", os.path.realpath(watched) + "/")
    new = []
    for write in call.writes:
        if not (write.full or write.created):
            continue
        real = os.path.realpath(write.path)
        if (real.startswith(prefixes) or write.path.startswith(prefixes)) and not os.path.lexists(write.path):
            new.append(write.path)
    if new:
        return h.pre_context(call, f"New file {', '.join(new)}. {settings['text']}")
    h.no_opinion(call)


if __name__ == "__main__":
    h.run(main, "idea-containment")
