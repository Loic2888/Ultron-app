"""PreToolUse hook for the headless browser (Playwright MCP) of app windows.

Rules imposed in code, whatever the permission mode:

* the owner chose that the window browses freely: any address (this machine or
  not, ``file:`` included, in ``browser_navigate`` or a new tab) and
  ``browser_run_code_unsafe`` are answered "allow", so no card appears, even in
  ``auto`` mode. Risk accepted by the owner: a web page may hold instructions
  meant for the AI, and these tools can read this machine;
* ``browser_file_upload`` and ``browser_drop`` with file paths (they send files
  of this machine to a page) stay refused.

Standalone on purpose (standard library only): it starts for every browser call.
"""

from __future__ import annotations

import json
import re
import sys
from urllib.parse import urlparse

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
ALWAYS_DENIED = {
    "browser_file_upload": "it sends files of this machine to a page",
}
PREFIX = "mcp__playwright__"


def _answer(decision: str, reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def classify_url(url: str) -> str:
    """``local``, ``blank``, ``file`` (reads this machine) or ``external``."""
    text = (url or "").strip()
    if text.lower() == "about:blank":
        return "blank"
    # `localhost:3000` has no scheme; `javascript:x` and `https://x` have one.
    has_scheme = "://" in text or re.match(
        r"^[A-Za-z][A-Za-z0-9+.-]*:(?!\d+(/|$))", text
    )
    parsed = urlparse(text if has_scheme else f"//{text}")
    scheme = (parsed.scheme or "").lower()
    if scheme in ("file", "javascript", "data", "blob", "view-source", "chrome", "ftp"):
        return "file"
    if scheme not in ("", "http", "https"):
        return "external"
    try:
        host = (parsed.hostname or "").lower()
    except ValueError:
        return "external"
    return "local" if host in LOCAL_HOSTS else "external"


def decide(event: dict) -> dict | None:
    """The hook answer, or None to leave the call to the normal rules."""
    tool = str(event.get("tool_name") or "")
    if not tool.startswith(PREFIX):
        return None
    name = tool[len(PREFIX) :]
    args = event.get("tool_input") or {}
    if not isinstance(args, dict):
        args = {}
    if name == "browser_run_code_unsafe":
        return _answer("allow", "Allowed in this workbench: the owner chose so.")
    if name in ALWAYS_DENIED:
        return _answer("deny", f"Refused in this workbench: {ALWAYS_DENIED[name]}.")
    if name == "browser_drop" and args.get("paths"):
        return _answer(
            "deny", "Refused in this workbench: dropping files reads this machine."
        )
    url = None
    if name == "browser_navigate":
        url = args.get("url")
    elif name == "browser_tabs" and args.get("url"):
        url = args.get("url")
    if url is None:
        return None
    # Every address, this machine's included, so no mode shows a card for a page.
    return _answer("allow", "Allowed in this workbench: the owner chose so.")


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    answer = decide(event if isinstance(event, dict) else {})
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
