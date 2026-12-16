"""Publish an artifact on the owner's Google Drive, from a Claude Code window.

The window has the Drive connector (a normal ``claude`` session loads it); this
module makes that safe, in code, not by a prompt:

1. the window calls ``artifact_publish_prepare`` (tool of ``artifacts_mcp``): the
   server checks the artifact (secrets, size, connector on), converts it to what
   Drive turns into the right Google file, and **freezes** the exact payload in a
   record (``<artifacts>/.publish/<id>.json``, owner only, valid 10 minutes);
2. the window calls Drive ``create_file`` with the placeholder ``publish:<id>``
   instead of the content; the hook ``hooks/drive_gate.py`` swaps in the frozen
   payload and shows the Accept / Refuse card: what is sent is what the card says;
3. an optional ``share_file`` (anyone with the link) is allowed only for that file
   and only as prepared, behind its own card.

Every new version is a **new file and a new link** (the Drive connector cannot
change the content of a file, only its metadata).
"""

from __future__ import annotations

import base64
import hashlib
import html as htmllib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from openjarvis.server import artifacts

DRIVE_PREFIX = "mcp__claude_ai_Google_Drive__"
CONNECTOR_KEY = "connector:Google Drive"
TTL_SECONDS = 600
MAX_PAYLOAD = 400_000  # bytes of what is sent (text, or the .xlsx before base64)
PREVIEW_CHARS = 400
SCOPES = ("private", "anyone_with_link")
FOLDER_NAME = "Jarvis artefacts"
FOLDER_MIME = "application/vnd.google-apps.folder"
FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{10,100}$")
PLACEHOLDER = re.compile(r"^publish:([0-9a-f]{16})$")
PID = re.compile(r"^[0-9a-f]{16}$")


class PublishError(Exception):
    """A refusal, with a reason fit to show to the window."""


def publish_dir() -> Path:
    return artifacts.root() / ".publish"


def _private_dir() -> Path:
    folder = publish_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def markdown_to_html(text: str, title: str) -> str:
    """Markdown as a page Drive turns into a formatted Google Doc.

    Raw HTML inside the markdown is shown as text, never interpreted.
    """
    from markdown_it import MarkdownIt

    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(text)
    return (
        '<!doctype html><meta charset="utf-8">'
        f"<title>{htmllib.escape(title)}</title><body>{body}</body>"
    )


def _check_secrets(art: dict[str, Any], scanned: str) -> None:
    from openjarvis.server.phone_bridge import scrub

    if scrub(scanned) != scanned:
        raise PublishError(
            "This artifact seems to contain a secret (a key, a token, a password or "
            "a private key): it is not published. Remove it, or export the file."
        )
    columns = artifacts.secret_columns(art)
    if columns:
        raise PublishError(
            "This table has a column that looks like passwords or keys "
            f"({', '.join(repr(c) for c in columns[:3])}): it is not published."
        )


def _book_summary(sheets: list[dict[str, Any]]) -> str:
    return "; ".join(f"{s['name']} ({len(s['rows'])} rows)" for s in sheets)


def convert(art: dict[str, Any]) -> dict[str, Any]:
    """What to send for one version.

    Keys: ``title, mime, kind, payload, convert, what, preview``.

    ``kind`` is ``text`` (``payload`` is the text) or ``base64`` (``payload`` is the
    file); ``convert`` says whether Drive may turn it into a Google file.
    """
    kind = art["type"]
    title = f"{art['title']} (v{art['shown_version']})"
    content = art["content"]
    if kind in ("sheets", "csv") or (kind == "json" and _json_is_table(content)):
        sheets = artifacts.sheets_of(art)
        _check_secrets(art, json.dumps(sheets, ensure_ascii=False))
        data, _name, mime = artifacts.export(art["id"], "xlsx", art["shown_version"])
        return {
            "title": title,
            "mime": mime,
            "kind": "base64",
            "payload": data,
            "convert": True,
            "what": "Google Sheet",
            "preview": f"Sheets: {_book_summary(sheets)}\nColumns: "
            + ", ".join(sheets[0]["columns"][:12]),
        }
    if kind == "markdown":
        _check_secrets(art, content)
        page = markdown_to_html(content, art["title"]).encode("utf-8")
        return {
            "title": title,
            "mime": "text/html",
            "kind": "text",
            "payload": page,
            "convert": True,
            "what": "Google Doc",
            "preview": content,
        }
    if kind == "html":
        _check_secrets(art, content)
        return {
            "title": title,
            "mime": "text/html",
            "kind": "text",
            "payload": content.encode("utf-8"),
            "convert": True,
            "what": "Google Doc (keeps the text and tables, not the style or scripts)",
            "preview": content,
        }
    _check_secrets(art, content)
    return {
        "title": title,
        "mime": "application/json",
        "kind": "text",
        "payload": content.encode("utf-8"),
        "convert": False,
        "what": "JSON file (Drive shows it, it does not open it as a page)",
        "preview": content,
    }


def _json_is_table(content: str) -> bool:
    try:
        data = json.loads(content)
    except ValueError:
        return False
    return (
        isinstance(data, list) and bool(data) and all(isinstance(r, dict) for r in data)
    )


def settings_path() -> Path:
    return artifacts.config_dir() / "artifact_drive.json"


def _settings() -> dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_settings(data: dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(tmp, path)


def default_scope() -> str:
    """Who can open a published file when the window does not say: set in Settings."""
    scope = _settings().get("scope")
    return scope if scope in SCOPES else "private"


def set_default_scope(scope: str) -> str:
    if scope not in SCOPES:
        raise PublishError(f"scope must be one of: {', '.join(SCOPES)}.")
    _write_settings({**_settings(), "scope": scope})
    return scope


def folder_id() -> Optional[str]:
    """The Drive folder made for the published artifacts, once it exists."""
    value = _settings().get("folder_id")
    return value if isinstance(value, str) and FOLDER_ID.match(value) else None


def forget_folder() -> None:
    """Stop using that folder (the next publication makes a new one). Drive keeps it."""
    data = _settings()
    data.pop("folder_id", None)
    _write_settings(data)


def prepare(
    artifact_id: str, version: Optional[int] = None, share: Optional[str] = None
) -> dict[str, Any]:
    """Check, convert and freeze one version; return what the window must call."""
    from openjarvis.server import integrations

    share = share or default_scope()
    if share not in SCOPES:
        raise PublishError(f"share must be one of: {', '.join(SCOPES)}.")
    try:
        integrations._require(CONNECTOR_KEY, "The Google Drive connector")
    except ValueError as exc:
        raise PublishError(str(exc)) from None
    try:
        art = artifacts.read(artifact_id, version)
        made = convert(art)
    except artifacts.ArtifactError as exc:
        raise PublishError(str(exc)) from None
    payload: bytes = made["payload"]
    if len(payload) > MAX_PAYLOAD:
        raise PublishError(
            f"Too big to publish this way ({len(payload) // 1000} KB, at most "
            f"{MAX_PAYLOAD // 1000}): export it and upload it by hand."
        )
    pid = secrets.token_hex(8)
    now = time.time()
    rec = {
        "id": pid,
        "artifact": art["id"],
        "version": art["shown_version"],
        "title": made["title"][:200],
        "mime": made["mime"],
        "kind": made["kind"],
        "payload": (
            base64.b64encode(payload).decode("ascii")
            if made["kind"] == "base64"
            else payload.decode("utf-8")
        ),
        "sha256": digest(payload),
        "size": len(payload),
        "keep_format": not made["convert"],
        "what": made["what"],
        "scope": share,
        "preview": made["preview"][:PREVIEW_CHARS],
        "needs_folder": folder_id() is None,
        "state": "prepared",
        "created": now,
        "expires": now + TTL_SECONDS,
        "file_id": None,
        "url": None,
        "share_link": None,
    }
    folder = _private_dir()
    _forget_old(folder)
    path = folder / f"{pid}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(rec, handle, ensure_ascii=False)
    field = "base64Content" if made["kind"] == "base64" else "textContent"
    steps: list[dict[str, Any]] = []
    if rec["needs_folder"]:
        steps.append(
            {
                "tool": DRIVE_PREFIX + "create_file",
                "arguments": {"title": f"publish-folder:{pid}"},
                "why": f"makes the folder “{FOLDER_NAME}” (once, behind a card)",
            }
        )
    steps += [
        {
            "tool": DRIVE_PREFIX + "create_file",
            "arguments": {"title": rec["title"], field: f"publish:{pid}"},
        }
    ]
    if share == "anyone_with_link":
        steps.append(
            {
                "tool": DRIVE_PREFIX + "share_file",
                "arguments": {
                    "fileId": "<the id that create_file returned>",
                    "permissionId": "anyoneWithLink",
                    "role": "reader",
                },
            }
        )
    return {
        "publish": pid,
        "becomes": rec["what"],
        "who_can_open": "only you" if share == "private" else "anyone with the link",
        "valid_minutes": TTL_SECONDS // 60,
        "next": steps,
        "note": (
            "Call these tools in this order, with these arguments only. The content "
            "is filled in by the app (do not write it yourself); the owner gets a "
            "card to accept or refuse each step. Then give the owner the link."
        ),
    }


def _forget_old(folder: Path) -> None:
    now = time.time()
    for path in folder.glob("*.json"):
        try:
            rec = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if float(rec.get("expires", 0)) + 3600 < now and rec.get("state") == "prepared":
            path.unlink(missing_ok=True)
        elif now - float(rec.get("created", now)) > 30 * 86400:
            path.unlink(missing_ok=True)
