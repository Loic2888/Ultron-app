"""Hook that keeps existing skills safe from silent changes (Memory → Skills).

``decide()`` already refuses to approve a change to an existing skill on its own, but
`claude` does not always ask: in ``acceptEdits`` mode and for what ``auto`` accepts by
itself, an edit never reaches ``decide()``. This ``PreToolUse`` hook closes that gap
in every mode: for a file-writing tool aimed at the skills folder, it answers "ask"
(the usual Accept / Refuse card) unless the call is one a window may make alone:

* writing a ``SKILL.md`` (or another ``.md`` of the skill) that does not exist yet, in a
  category that exists, as ``<category>/<skill>/<file>.md``;
* keeping the ``INDEX.md`` lists up to date (the root one, or a category's).

The rule is the same as ``memory_skills.allows`` (a test keeps the two equal); this
script is standalone (standard library only) because it starts for every edit.
The skills folder is the one argument. Any doubt means "ask".
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,58}[a-z0-9]|[a-z0-9]")


def _inside(path: str, root: Path) -> Optional[tuple[str, ...]]:
    try:
        rel = Path(os.path.realpath(path)).relative_to(Path(os.path.realpath(root)))
    except (ValueError, OSError):
        return None
    return rel.parts or None


def may_write_alone(tool: str, path: str, root: Path) -> bool:
    parts = _inside(path, root)
    if parts is None or not path.endswith(".md"):
        return False
    name = parts[-1]
    if name == "INDEX.md" and len(parts) <= 2:
        return len(parts) == 1 or (root / parts[0]).is_dir()
    if len(parts) == 3 and NAME.fullmatch(parts[0]) and NAME.fullmatch(parts[1]):
        category = root / parts[0]
        if not category.is_dir() or category.is_symlink():
            return False
        skill_file = root / parts[0] / parts[1] / "SKILL.md"
        return (
            tool == "Write"
            and not os.path.lexists(skill_file)
            and not os.path.lexists(path)
        )
    return False


def _ask(why: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": why,
        }
    }


def decide(event: dict[str, Any], root: Path) -> Optional[dict]:
    tool = event.get("tool_name")
    if tool not in WRITE_TOOLS:
        return None
    args = event.get("tool_input")
    args = args if isinstance(args, dict) else {}
    path = str(args.get("file_path") or args.get("notebook_path") or "")
    if not path or not os.path.isabs(path):
        return None  # not a file we can place; the usual rules apply
    if _inside(path, root) is None:
        return None  # not in the skills folder: not our business
    if may_write_alone(tool, path, root):
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": (
                "This changes an existing skill (or something that is not a plain new "
                "skill): the owner has to accept it."
            ),
        }
    }


def main() -> int:
    raw = ""
    try:
        raw = sys.stdin.read()
        event = json.loads(raw)
        answer = decide(event if isinstance(event, dict) else {}, Path(sys.argv[1]))
    except Exception:  # noqa: BLE001 - a hook failure must not stop a window, but...
        # ...an unreadable call that names the skills folder asks rather than passes.
        try:
            if "memory/skills" in raw.replace("\\/", "/"):
                print(json.dumps(_ask("The skills guard could not check this call.")))
        except Exception:  # noqa: BLE001
            pass
        return 0
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
