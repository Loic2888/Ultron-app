"""Hook on the Google Drive tools of a window: what is published is what was frozen.

Rules, imposed in code whatever the permission mode:

* ``create_file`` whose content is the placeholder ``publish:<id>`` (see
  ``artifact_drive``): the content, name, type and conversion are **replaced** by
  what the server froze when it checked the artifact, and the owner gets the
  Accept / Refuse card built from that record. Whatever the model wrote is dropped.
  An unknown, expired, tampered or already used id is refused;
* ``share_file`` on a file made that way: only "anyone with the link, reader", only
  if it was prepared so, and behind its own card; any other sharing of that file
  (a person, a writer role, a file prepared as private) is refused;
* after ``create_file`` / ``share_file`` (PostToolUse) the record learns the file id
  and the links, so the app can show them;
* any other use of the Drive tools is left to the normal rules of the window.

Standalone on purpose (standard library only): it starts for every Drive call.
Argument 1: the folder of the records (``<artifacts>/.publish``).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

PREFIX = "mcp__claude_ai_Google_Drive__"
PLACEHOLDER = re.compile(r"^publish:([0-9a-f]{16})$")
PID = re.compile(r"^[0-9a-f]{16}$")
CONTENT_FIELDS = ("textContent", "base64Content", "content")


def _answer(decision: str, reason: str, updated: Optional[dict] = None) -> dict:
    out: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }
    if updated is not None:
        out["updatedInput"] = updated
    return {"hookSpecificOutput": out}


def _path(folder: Path, pid: str) -> Path:
    return folder / f"{pid}.json"


def load(folder: Path, pid: str) -> Optional[dict]:
    if not PID.match(pid):
        return None
    try:
        rec = json.loads(_path(folder, pid).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def save(folder: Path, rec: dict) -> None:
    path = _path(folder, rec["id"])
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(rec, handle, ensure_ascii=False)
    os.replace(tmp, path)


def by_file_id(folder: Path, file_id: str) -> Optional[dict]:
    if not file_id:
        return None
    for path in folder.glob("*.json"):
        try:
            rec = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("file_id") == file_id:
            return rec
    return None


def _payload_bytes(rec: dict) -> bytes:
    import base64

    if rec.get("kind") == "base64":
        return base64.b64decode(rec["payload"])
    return str(rec["payload"]).encode("utf-8")


def _card(rec: dict) -> str:
    who = (
        "only you (private, not shared)"
        if rec["scope"] == "private"
        else "NOBODY yet: a second card will ask to open it to anyone who has the link"
    )
    return (
        f"Publish on your Google Drive: {rec['title']}\n"
        f"Becomes: {rec['what']}\n"
        f"Artifact {rec['artifact']} version {rec['version']}, {rec['size']} bytes, "
        f"sha256 {rec['sha256'][:16]}\n"
        f"Who can open it after this step: {who}\n\n{rec['preview']}"
    )


def pre_create(folder: Path, args: dict) -> Optional[dict]:
    placeholder = None
    for field in CONTENT_FIELDS:
        value = args.get(field)
        if isinstance(value, str) and value.startswith("publish:"):
            placeholder = value.strip()
            break
    if placeholder is None:
        return None  # not a publication of an artifact
    found = PLACEHOLDER.match(placeholder)
    rec = load(folder, found.group(1)) if found else None
    if rec is None:
        return _answer(
            "deny",
            "Unknown or expired publication: call artifact_publish_prepare again.",
        )
    if rec.get("state") != "prepared":
        return _answer("deny", "This publication was already used: prepare a new one.")
    if time.time() > float(rec.get("expires", 0)):
        return _answer(
            "deny", "This publication expired: call artifact_publish_prepare again."
        )
    try:
        frozen = _payload_bytes(rec)
    except (KeyError, ValueError):
        frozen = b""
    if hashlib.sha256(frozen).hexdigest() != rec.get("sha256"):
        return _answer("deny", "The frozen content does not match its hash: refused.")
    new = {
        k: v
        for k, v in args.items()
        if k not in CONTENT_FIELDS + ("title", "contentMimeType", "parentId")
    }
    new["title"] = rec["title"]
    new["contentMimeType"] = rec["mime"]
    new["base64Content" if rec["kind"] == "base64" else "textContent"] = rec["payload"]
    new["disableConversionToGoogleType"] = bool(rec.get("keep_format"))
    new["addAppProperties"] = [{"name": "jarvis_publish", "value": rec["id"]}]
    return _answer("ask", _card(rec), new)


def pre_share(folder: Path, args: dict) -> Optional[dict]:
    rec = by_file_id(folder, str(args.get("fileId") or ""))
    if rec is None:
        if _unknown_recent(folder):
            return _answer(
                "deny",
                "A file was just published from an artifact but its id could not be "
                "read, so this sharing cannot be checked: share it by hand in "
                "Google Drive.",
            )
        return None  # a file that is not one of ours
    only_link = (
        args.get("permissionId") == "anyoneWithLink"
        and args.get("role") == "reader"
        and not args.get("emailAddress")
        and not args.get("chatSpaceId")
    )
    if rec.get("scope") != "anyone_with_link" or not only_link:
        return _answer(
            "deny",
            f"“{rec['title']}” was published as {rec['scope']}: the only sharing "
            "allowed is “anyone with the link, reader”, and only if it was prepared "
            "that way.",
        )
    return _answer(
        "ask",
        f"Open “{rec['title']}” (Google Drive) to ANYONE who has the link, as a "
        f"reader.\nsha256 {rec['sha256'][:16]}, {rec['size']} bytes. Once shared "
        "this cannot be undone from the app.",
    )


UNKNOWN_WINDOW = 3600  # seconds a publication with no readable file id blocks sharing


def _unknown_recent(folder: Path) -> bool:
    now = time.time()
    for path in folder.glob("*.json"):
        try:
            rec = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(rec, dict)
            and rec.get("file_id_unknown")
            and now - float(rec.get("created_at", 0)) < UNKNOWN_WINDOW
        ):
            return True
    return False


def _json_in(response: Any) -> dict:
    """The first JSON object found in a tool response (text, or content blocks)."""
    texts: list[str] = []
    if isinstance(response, str):
        texts.append(response)
    elif isinstance(response, dict):
        texts.append(json.dumps(response))
    elif isinstance(response, list):
        for block in response:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                texts.append(block["text"])
    decoder = json.JSONDecoder()
    for text in texts:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        # text around the JSON, e.g. "Created file: {...}": try each "{"
        for start, char in enumerate(text):
            if char != "{":
                continue
            try:
                data, _ = decoder.raw_decode(text, start)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return {}


ART_ID = re.compile(r"^a-[0-9a-f]{12}$")
MAX_REMEMBERED = 20


def remember(folder: Path, rec: dict) -> None:
    """Keep the link with the artifact (meta.json, field "drive"), under its lock."""
    artifact = str(rec.get("artifact") or "")
    if not ART_ID.match(artifact) or not (rec.get("url") or rec.get("share_link")):
        return
    root = folder.parent
    meta_path = root / artifact / "meta.json"
    entry = {
        "id": rec["id"],
        "version": rec.get("version"),
        "title": rec.get("title"),
        "what": rec.get("what"),
        "scope": rec.get("scope"),
        "url": rec.get("url"),
        "share_link": rec.get("share_link"),
        "at": rec.get("created_at") or time.time(),
    }
    with open(root / ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
            if not isinstance(meta, dict):
                return
            kept = [
                e
                for e in meta.get("drive") or []
                if isinstance(e, dict) and e.get("id") != entry["id"]
            ]
            meta["drive"] = (kept + [entry])[-MAX_REMEMBERED:]
            tmp = meta_path.with_name(f"meta.json.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(meta, out)
            os.replace(tmp, meta_path)
        except (OSError, ValueError):
            return
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def post(folder: Path, name: str, args: dict, response: Any) -> None:
    data = _json_in(response)
    if name.endswith("create_file"):
        for prop in args.get("addAppProperties") or []:
            if isinstance(prop, dict) and prop.get("name") == "jarvis_publish":
                rec = load(folder, str(prop.get("value")))
                if rec:
                    rec["state"] = "created"
                    rec["created_at"] = time.time()
                    if data.get("id"):
                        rec["file_id"] = str(data["id"])
                        rec["url"] = data.get("viewUrl")
                    else:
                        rec["file_id_unknown"] = True  # see pre_share
                    save(folder, rec)
                    remember(folder, rec)
    elif name.endswith("share_file"):
        rec = by_file_id(folder, str(args.get("fileId") or ""))
        if rec and data.get("shareableLink"):
            rec["state"] = "shared"
            rec["share_link"] = data["shareableLink"]
            save(folder, rec)
            remember(folder, rec)


def main() -> int:
    if len(sys.argv) < 2:
        return 0
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(event, dict):
        return 0
    name = str(event.get("tool_name") or "")
    if not name.startswith(PREFIX):
        return 0
    short = name[len(PREFIX) :]
    if short not in ("create_file", "share_file"):
        return 0
    folder = Path(sys.argv[1])
    args = event.get("tool_input")
    args = args if isinstance(args, dict) else {}
    if event.get("hook_event_name") == "PostToolUse":
        try:
            post(folder, name, args, event.get("tool_response"))
        except OSError:
            pass
        return 0
    answer = (
        pre_create(folder, args) if short == "create_file" else pre_share(folder, args)
    )
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
