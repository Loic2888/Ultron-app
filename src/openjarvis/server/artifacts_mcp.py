"""Tiny MCP server (stdio) that gives a Claude Code window the artifact tools.

``claude`` starts this program itself (see ``claude_routes``) and talks to it in
newline-delimited JSON-RPC 2.0. It works on the local store of ``artifacts``
directly: the limits and the file layout are enforced there, and nothing leaves
the machine. Environment: ``ARTIFACTS_REPO`` and ``ARTIFACTS_WINDOW`` (who is
asking, recorded with the artifact) and ``OPENJARVIS_HOME`` when set.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional

from openjarvis.server import artifacts, journal

SERVER_NAME = "artifacts"
PREFIX = f"mcp__{SERVER_NAME}__"
SERVER_INFO = {"name": SERVER_NAME, "version": "1.0"}
DEFAULT_PROTOCOL = "2024-11-05"

_ID = {"type": "string", "description": "Artifact id, as returned by artifact_create."}
TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "artifact_create": (
        "Create an artifact: a page or a table the owner can open in the app. "
        "type is html (one self-contained page: inline CSS and JS, no external "
        'files), markdown, csv, json or sheets ({"sheets": [{"name", "columns", '
        '"rows"}]}, all cells text). Kept on this machine only.',
        {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "type": {"type": "string", "enum": list(artifacts.TYPES)},
                "content": {"type": "string"},
            },
            "required": ["title", "type", "content"],
        },
    ),
    "artifact_import": (
        "Make an artifact of a spreadsheet: an .xlsx or .csv file INSIDE the repo of "
        "this window (path relative to the repo). Each sheet becomes a table the owner "
        "can sort and filter. Read only: no macro runs.",
        {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "path": {
                    "type": "string",
                    "description": "Path of the file, in the repo.",
                },
            },
            "required": ["title", "path"],
        },
    ),
    "artifact_publish_prepare": (
        "Get an artifact ready to go on the owner's Google Drive, and get the link "
        "back. It checks the artifact (no secret, not too big, Drive connector on), "
        "turns it into what Drive makes a Google Sheet (tables), a Google Doc (pages, "
        "markdown) or a JSON file, and returns the exact calls to make: Drive "
        "create_file with the placeholder it gives (never write the content "
        "yourself: the app fills it in and the owner gets an Accept / Refuse card), "
        "then, only if share is anyone_with_link, Drive share_file. Give the owner "
        "the link Drive returns. A new version is a new file and a new link. The "
        "owner's setting decides who can open it when you leave share out (private "
        "unless they changed it): pass share only when the owner asked for a link "
        "to send to other people (anyone_with_link) or for it to stay private.",
        {
            "type": "object",
            "properties": {
                "id": _ID,
                "version": {"type": "integer", "description": "Default: the newest."},
                "share": {
                    "type": "string",
                    "enum": ["private", "anyone_with_link"],
                },
            },
            "required": ["id"],
        },
    ),
    "artifact_update": (
        "Replace the content of an artifact (a new version is kept; the title "
        "can change too).",
        {
            "type": "object",
            "properties": {
                "id": _ID,
                "content": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["id", "content"],
        },
    ),
    "artifact_list": (
        "List the artifacts, newest first (id, title, type, version).",
        {"type": "object", "properties": {}},
    ),
    "artifact_read": (
        "Read an artifact: its content, and a given version if asked.",
        {
            "type": "object",
            "properties": {"id": _ID, "version": {"type": "integer"}},
            "required": ["id"],
        },
    ),
}


def tool_list() -> list[dict[str, Any]]:
    return [
        {"name": name, "description": desc, "inputSchema": schema}
        for name, (desc, schema) in TOOLS.items()
    ]


def run_tool(name: str, args: dict[str, Any]) -> Any:
    """Do one tool call; raises ``artifacts.ArtifactError`` with a reason."""
    if name == "artifact_create":
        made = artifacts.create(
            args.get("title", ""),
            str(args.get("type", "")),
            args.get("content", ""),
            repo=os.environ.get("ARTIFACTS_REPO"),
            window=os.environ.get("ARTIFACTS_WINDOW"),
        )
        journal.log(
            "artifacts", f"Artefact créé : {made['title']}", repo=made.get("repo")
        )
        return made
    if name == "artifact_import":
        made = artifacts.import_file(
            args.get("title", ""),
            str(args.get("path", "")),
            repo=os.environ.get("ARTIFACTS_REPO"),
            window=os.environ.get("ARTIFACTS_WINDOW"),
        )
        journal.log(
            "artifacts", f"Artefact importé : {made['title']}", repo=made.get("repo")
        )
        return made
    if name == "artifact_publish_prepare":
        from openjarvis.server import artifact_drive

        version = args.get("version")
        try:
            made = artifact_drive.prepare(
                str(args.get("id", "")),
                int(version) if isinstance(version, int) and version > 0 else None,
                str(args.get("share") or "") or None,
            )
        except artifact_drive.PublishError as exc:
            raise artifacts.ArtifactError(str(exc)) from None
        journal.log(
            "artifacts",
            f"Publication Drive préparée : {args.get('id')} ({made['who_can_open']})",
        )
        return made
    if name == "artifact_update":
        made = artifacts.update(
            str(args.get("id", "")), args.get("content", ""), args.get("title")
        )
        journal.log(
            "artifacts", f"Artefact mis à jour : {made['title']}", repo=made.get("repo")
        )
        return made
    if name == "artifact_list":
        return artifacts.list_all()
    if name == "artifact_read":
        version = args.get("version")
        return artifacts.read(
            str(args.get("id", "")),
            int(version) if isinstance(version, int) and version > 0 else None,
        )
    raise artifacts.ArtifactError(f"Unknown tool: {name}")


def handle(message: dict[str, Any]) -> Optional[dict[str, Any]]:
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
        try:
            text = json.dumps(run_tool(name, args), ensure_ascii=False)
            return ok({"content": [{"type": "text", "text": text}], "isError": False})
        except artifacts.ArtifactError as exc:
            return ok(
                {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            )
        except Exception as exc:  # never let a bug close the window's connection
            return ok(
                {
                    "content": [
                        {"type": "text", "text": f"Artifact tool failed: {exc}"}
                    ],
                    "isError": True,
                }
            )
    return err(-32601, f"Method not found: {method}")


def mcp_servers(repo: str, window: str) -> dict[str, Any]:
    """The ``mcpServers`` entry that starts this program for one window."""
    env = {"ARTIFACTS_REPO": repo, "ARTIFACTS_WINDOW": window}
    home = os.environ.get("OPENJARVIS_HOME")
    if home:
        env["OPENJARVIS_HOME"] = home
    return {
        SERVER_NAME: {
            "command": sys.executable,
            "args": ["-m", "openjarvis.server.artifacts_mcp"],
            "env": env,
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
