"""PreToolUse hook for the headless browser (Playwright MCP) of app windows.

Rules imposed in code, whatever the permission mode:

* the owner chose that the window browses freely: any address (this machine or
  not, ``file:`` included, in ``browser_navigate`` or a new tab) and
  ``browser_run_code_unsafe`` are answered "allow", so no card appears, even in
  ``auto`` mode. Risk accepted by the owner: a web page may hold instructions
  meant for the AI, and these tools can read this machine;
* ``browser_file_upload`` and ``browser_drop`` with file paths (they send files
  of this machine to a page) stay refused.

A window linked to a Browser tab (it shares the page with the user) gets the path
of the tab's control file as argument, and three more rules, read at every call:

* ``paused`` (the user took the browser back): every browser tool is refused,
  readings included, so the AI sees nothing while the user acts (a password, a key
  on screen) ;
* ``guide`` (the default): only reading tools pass (snapshot, screenshot, console,
  network, wait, list/select the tab). Clicking, typing, navigating, running code
  and the like are refused: the AI shows, the user acts ;
* ``act``: the rules above apply as for any window.

A missing or unreadable control file (the browser is gone, or someone altered the
file) is treated as paused: fail closed.

Standalone on purpose (standard library only): it starts for every browser call.
"""

from __future__ import annotations

import json
import sys

ALWAYS_DENIED = {
    "browser_file_upload": "it sends files of this machine to a page",
}
PREFIX = "mcp__playwright__"
# What a window may do in guide mode: look at the page, never touch it.
READ_TOOLS = {
    "browser_snapshot",
    "browser_take_screenshot",
    "browser_console_messages",
    "browser_network_requests",
    "browser_network_request",
    "browser_find",
    "browser_wait_for",
}
READ_TAB_ACTIONS = {"list", "select"}


def _answer(decision: str, reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def read_control(path: str) -> dict:
    """The control state of the linked browser; unreadable means paused."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:  # the browser was stopped: its folder is gone
        return {"mode": "guide", "paused": True, "gone": True}
    except (OSError, ValueError):
        return {"mode": "guide", "paused": True}
    if not isinstance(raw, dict):
        return {"mode": "guide", "paused": True}
    mode = raw.get("mode") if raw.get("mode") in ("guide", "act") else "guide"
    return {
        "mode": mode,
        "paused": raw.get("paused") is not False,
        "reason": raw.get("reason") if raw.get("reason") == "secret" else "",
    }


def _linked(name: str, args: dict, control: dict) -> dict | None:
    """The refusal a linked window gets, or None when the tool may go on."""
    if control.get("gone"):
        return _answer(
            "deny",
            "The browser of this tab was closed. Tell the user to open a new one in "
            "the Browser tab. Do not retry.",
        )
    if control["paused"] and control.get("reason") == "secret":
        return _answer(
            "deny",
            "A secret may be showing in this browser (a password or payment field, or "
            "a key on the page), so it is closed to you until the user gives it back. "
            "Do not retry; tell the user you are waiting.",
        )
    if control["paused"]:
        return _answer(
            "deny",
            "The user took the browser back: wait for them to hand it over. "
            "Do not retry, and tell them you are waiting.",
        )
    if control["mode"] == "act":
        return None
    if name in READ_TOOLS:
        return None
    if name == "browser_tabs" and (args.get("action") or "list") in READ_TAB_ACTIONS:
        return None
    return _answer(
        "deny",
        "This browser tab is in guide mode: you may read the page but not touch it. "
        "Tell the user which element to click or what to type, and let them do it.",
    )


def decide(event: dict, control_file: str | None = None) -> dict | None:
    """The hook answer, or None to leave the call to the normal rules."""
    tool = str(event.get("tool_name") or "")
    if not tool.startswith(PREFIX):
        return None
    name = tool[len(PREFIX) :]
    args = event.get("tool_input") or {}
    if not isinstance(args, dict):
        args = {}
    if control_file:
        refusal = _linked(name, args, read_control(control_file))
        if refusal is not None:
            return refusal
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
    control_file = sys.argv[1] if len(sys.argv) > 1 else None
    answer = decide(event if isinstance(event, dict) else {}, control_file)
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
