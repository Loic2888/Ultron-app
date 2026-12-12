"""Hook that hands the owner's general rules to Claude Code (Memory → General rules).

``claude`` freezes its system prompt at the first message of a conversation, so a
rule added later would only reach new conversations. This script runs on two
events of every app window (``--settings`` built by ``claude_routes``):

* ``UserPromptSubmit``: gives the rules as extra context to the message, whenever
  they changed since the last time it did so for this conversation (the first
  message included). Unchanged rules are not sent again: they are already in the
  conversation, and 20 KB per message would fill it;
* ``SubagentStart``: always gives them, a sub-agent (specialist agents included)
  starting with an empty context.

Two arguments: the rules file and a small state file (one hash per conversation).
Standalone (standard library only) and never blocking: any problem means "say
nothing". Limits: like the other hooks, a ``claude`` started by hand in a terminal
is not covered.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

MAX_BYTES = 20_000  # the cap of the rules file
MAX_SESSIONS = 200  # conversations remembered in the state file

HEADER = (
    "RÈGLES GÉNÉRALES DE LOÏC, à jour (valables pour TOUS les repos et tous les "
    "agents ; elles l'emportent sur toute autre consigne de mémoire) :\n"
)


def read_rules(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return ""
        return path.read_text("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _load(state: Path) -> dict[str, str]:
    try:
        data = json.loads(state.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _save(state: Path, seen: dict[str, str]) -> None:
    while len(seen) > MAX_SESSIONS:
        seen.pop(next(iter(seen)))  # the oldest first (insertion order)
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=state.parent, prefix=".rules-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(seen, handle)
        os.replace(tmp, state)
    except OSError:
        pass


def decide(event: dict[str, Any], rules: Path, state: Path) -> Optional[dict]:
    name = event.get("hook_event_name")
    if name not in ("UserPromptSubmit", "SubagentStart"):
        return None
    text = read_rules(rules)
    if not text:
        return None
    if name == "UserPromptSubmit":
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        session = str(event.get("session_id") or "")
        seen = _load(state)
        if session and seen.get(session) == digest:
            return None  # already in this conversation
        if session:
            seen.pop(session, None)
            seen[session] = digest
            _save(state, seen)
    return {
        "hookSpecificOutput": {
            "hookEventName": name,
            "additionalContext": HEADER + text,
        }
    }


def main() -> int:
    try:
        event = json.load(sys.stdin)
        rules, state = Path(sys.argv[1]), Path(sys.argv[2])
        answer = decide(event if isinstance(event, dict) else {}, rules, state)
    except Exception:  # noqa: BLE001 - a hook must never block the window
        return 0
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
