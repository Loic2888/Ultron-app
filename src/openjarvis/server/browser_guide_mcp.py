"""Tiny MCP server (stdio) that lets a linked Claude Code window point at the page.

``claude`` starts this program itself (see ``claude_routes``) when the window shares
the page of a Browser tab, and talks to it in newline-delimited JSON-RPC 2.0. It
holds no power of its own: each ``tools/call`` is forwarded to the local server
(``POST /v1/browser-guide/<op>``) with the secret of this one window, and the server
checks that the window is still linked and that the user has not taken the browser
back. Tools: ``point_at`` (draw a ring and a bubble), ``wait_for_user`` (what did
they do?) and ``clear``.

Environment: ``JARVIS_API`` (``http://127.0.0.1:<port>``) and ``GUIDE_SECRET``.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

SERVER_NAME = "guide"
PREFIX = f"mcp__{SERVER_NAME}__"
SERVER_INFO = {"name": SERVER_NAME, "version": "1.0"}
DEFAULT_PROTOCOL = "2024-11-05"
HTTP_TIMEOUT = 30.0
WAIT_SLACK = 20.0  # the HTTP call waits for the user, plus this

_TARGET = {
    "box": {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 4,
        "maxItems": 4,
        "description": "[x, y, width, height] in page pixels, as browser_snapshot "
        "gives them with boxes=true. The most reliable way to name an element.",
    },
    "selector": {"type": "string", "description": "A CSS selector."},
    "name": {
        "type": "string",
        "description": "Text the element shows (its label, placeholder or title). "
        "The visible button or link that matches best is chosen.",
    },
}
_STEP_PROPS = {
    **_TARGET,
    "text": {
        "type": "string",
        "description": "What to tell the user: plain text, 240 characters at most.",
    },
    "shape": {"type": "string", "enum": ["circle", "box", "arrow"]},
}
TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "point_at": (
        "Show the user where to click: draws a ring and a bubble over an element of "
        "the shared page. You never click yourself in guide mode: the user does. "
        "Give one target per step (box, selector or name) and the text for the bubble. "
        "Up to 5 steps on the same page are shown one after the other as the user "
        "clicks. Then call wait_for_user.",
        {
            "type": "object",
            "properties": {
                **_STEP_PROPS,
                "steps": {
                    "type": "array",
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": _STEP_PROPS,
                        "required": ["text"],
                    },
                    "description": "Several steps; or give one step flat (box/selector/"
                    "name and text) without this field.",
                },
            },
        },
    ),
    "wait_for_user": (
        "Wait until the user acts on the page (clicks, changes the page, closes the "
        "highlight) and tell what they did. Returns at once if something already "
        "happened since your last call. After a page change, take a new "
        "browser_snapshot and point at the next thing.",
        {
            "type": "object",
            "properties": {
                "seconds": {
                    "type": "number",
                    "description": "How long to wait, up to 90 (default 60).",
                }
            },
        },
    ),
    "clear": (
        "Remove the highlight from the page.",
        {"type": "object", "properties": {}},
    ),
}
_OPS = {"point_at": "point_at", "wait_for_user": "wait", "clear": "clear"}

ToolCaller = Callable[[str, dict[str, Any]], dict[str, Any]]


def tool_list() -> list[dict[str, Any]]:
    return [
        {"name": name, "description": desc, "inputSchema": schema}
        for name, (desc, schema) in TOOLS.items()
    ]


def call_api(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Forward one tool call to the local server; always returns a dict."""
    base = os.environ.get("JARVIS_API", "")
    secret = os.environ.get("GUIDE_SECRET", "")
    if not base or not secret:
        return {"ok": False, "error": "The app server address is not configured."}
    timeout = HTTP_TIMEOUT
    if name == "wait_for_user":
        wait = arguments.get("seconds")
        timeout += min(90.0, float(wait) if isinstance(wait, (int, float)) else 60.0)
        timeout += WAIT_SLACK
    req = urllib.request.Request(
        f"{base}/v1/browser-guide/{_OPS[name]}",
        data=json.dumps(arguments).encode(),
        headers={"Content-Type": "application/json", "X-Guide-Secret": secret},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310
            return json.loads(res.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get("detail")
        except (ValueError, AttributeError):
            detail = None
        return {"ok": False, "error": detail or f"The server answered {exc.code}."}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"Cannot reach the app server: {exc}"}


def handle(message: dict[str, Any], caller: ToolCaller = call_api) -> Optional[dict]:
    """Answer one JSON-RPC message (None for notifications)."""
    method = message.get("method")
    mid = message.get("id")
    if mid is None:
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        params = message.get("params") or {}
        return ok(
            {
                "protocolVersion": params.get("protocolVersion") or DEFAULT_PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            }
        )
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_list()})
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in TOOLS or not isinstance(args, dict):
            return err(-32602, f"Unknown tool: {name}")
        outcome = caller(name, args)
        good = bool(outcome.get("ok"))
        payload = outcome.get("result") if good else outcome.get("error")
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return ok({"content": [{"type": "text", "text": text}], "isError": not good})
    return err(-32601, f"Method not found: {method}")


def mcp_servers(api_base: str, secret: str) -> dict[str, Any]:
    """The ``mcpServers`` entry that starts this program for one window."""
    return {
        SERVER_NAME: {
            "command": sys.executable,
            "args": ["-m", "openjarvis.server.browser_guide_mcp"],
            "env": {"JARVIS_API": api_base, "GUIDE_SECRET": secret},
        }
    }


def main() -> None:  # pragma: no cover - exercised through a subprocess test
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        reply = handle(message)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":  # pragma: no cover
    main()
