"""PreToolUse hook: only the gandalf agent may open a pull request.

Claude Code runs this script before every Bash call of an app window (it is
passed with ``--settings`` by ``claude_routes``). A command that opens a PR
(``gh pr create``) is refused unless it comes from inside the gandalf
sub-agent, so the main chat has to delegate to it: Gandalf checks the work and
opens the PR with its test evidence.

Standalone on purpose (standard library only): it starts for every Bash call.
"""

from __future__ import annotations

import json
import re
import sys

PR_CREATE = re.compile(r"\bgh\s+pr\s+create\b")
ALLOWED_AGENT = "gandalf"

REASON = (
    "Pull requests are opened by the gandalf agent in this workbench. "
    "Use the gandalf agent (JOB A: check the finished issue, then open the PR "
    "with its test evidence) instead of running `gh pr create` yourself."
)


def decide(event: dict) -> dict | None:
    """The hook answer that refuses the call, or None to let it through."""
    if event.get("tool_name") != "Bash":
        return None
    command = (event.get("tool_input") or {}).get("command")
    if not isinstance(command, str) or not PR_CREATE.search(command):
        return None
    agent = str(event.get("agent_type") or "").lower()
    if agent == ALLOWED_AGENT or agent.endswith(":" + ALLOWED_AGENT):
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": REASON,
        }
    }


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0  # not for us; never block on a malformed event
    answer = decide(event if isinstance(event, dict) else {})
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
