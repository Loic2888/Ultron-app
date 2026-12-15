"""Routes that let the Ultron assistant act on the app.

Two audiences, two kinds of authentication:

* the **browser** (the screen) uses the same gates as the terminal and the
  file routes: loopback bind and ``Host``, known ``Origin``, per-process token.
  It reads *commands* (open a repo, open a tab...) from a stream, claims one,
  runs it on screen and reports the result;
* the **MCP helper** started by the Ultron ``claude`` session has no browser
  token. It authenticates with the secret of that one Ultron session
  (``X-Jarvis-Secret``) and must come from the loopback address.

Tools that change the disk (``create_repo``, ``delete_path``) are executed here
and refuse to run unless the owner approved exactly that call a moment ago
(see ``jarvis_policy.Grants``).
"""

from __future__ import annotations

import asyncio
import hmac
import itertools
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for jarvis routes")

import json

from openjarvis.server import integration_settings as isettings
from openjarvis.server import integrations, journal, repo_clone, specialist_agents
from openjarvis.server import jarvis_policy as policy
from openjarvis.server.terminal_routes import (
    host_header_is_loopback,
    is_loopback_address,
)
from openjarvis.server.workspace_routes import (
    guard,
    move_to_trash,
    resolve_inside_home,
)

SCREEN_TIMEOUT = 25.0
KEEPALIVE_SECONDS = 15.0
SCREEN_GRACE_SECONDS = 5.0
MAX_COMMANDS = 200
TRASH_DIR = ".jarvis-trash"
FIND_MAX_DEPTH = 3
FIND_MAX_RESULTS = 50
_SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "target"}


# Tools served by ``integrations`` (blocking programs: run in a thread).
INTEGRATION_CALLS: dict[str, Any] = {
    "list_agents": lambda a: specialist_agents.summary(),
    "github_overview": lambda a: integrations.github_overview(),
    "github_list": lambda a: integrations.github_list(
        a.get("repo"), str(a.get("kind") or "pr"), str(a.get("state") or "open")
    ),
    "github_pr": lambda a: integrations.github_pr(a.get("repo"), a.get("number")),
    "github_comment": lambda a: integrations.github_comment(
        a.get("repo"), str(a.get("kind") or ""), a.get("number"), a.get("body")
    ),
    "git_push": lambda a: integrations.git_push(a.get("path"), a.get("branch")),
    "github_create_pr": lambda a: integrations.github_create_pr(
        a.get("path"), a.get("title"), a.get("body") or "", a.get("base") or "main"
    ),
    "mail_send": lambda a: integrations.mail_send(
        a.get("to"), a.get("subject"), a.get("body")
    ),
}


# Tools done by a Claude Code window: the connectors only load in a normal
# session, so the server writes the instruction and a window carries it out
# (the owner already accepted the exact call for the sensitive ones).
WINDOW_JOBS: dict[str, Any] = {
    "ask_connectors": lambda a: integrations.connectors_prompt(a.get("question")),
    "calendar_create_event": lambda a: integrations.calendar_event_prompt(
        a.get("title"),
        a.get("start"),
        a.get("end"),
        a.get("attendees"),
        a.get("location") or "",
        a.get("description") or "",
    ),
    "artifact_share": lambda a: integrations.artifact_share_prompt(
        a.get("id"), a.get("version"), a.get("sheet")
    ),
}
WINDOW_WAIT_SECONDS = 120.0


class EnabledBody(BaseModel):
    key: str
    enabled: bool


class SwitchBody(BaseModel):
    user: str


class MailBody(BaseModel):
    host: str
    port: Any = 587
    user: str
    password: str
    sender: str = ""


class NoScreen(Exception):
    """No browser window is connected to carry out a screen command."""


class Bridge:
    """Commands for the screen: queued for the browser, answered by it."""

    def __init__(self) -> None:
        self.commands: list[dict[str, Any]] = []
        self.first_seq = 0
        self._seq = itertools.count()
        self.cond = asyncio.Condition()
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.claimed: set[str] = set()
        self.clients = 0
        self.last_screen = 0.0  # when a screen last followed the commands

    async def call(
        self, name: str, args: dict[str, Any], timeout: float = SCREEN_TIMEOUT
    ) -> dict[str, Any]:
        # The page re-asks right after each answer: a short gap is not "closed".
        gap = time.monotonic() - self.last_screen
        if self.clients <= 0 and gap > SCREEN_GRACE_SECONDS:
            raise NoScreen(
                "No Ultron screen is open. Open the app in the browser first."
            )
        seq = next(self._seq)
        cid = f"c{seq}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self.pending[cid] = fut
        async with self.cond:
            self.commands.append({"seq": seq, "id": cid, "name": name, "args": args})
            if len(self.commands) > MAX_COMMANDS:
                drop = len(self.commands) - MAX_COMMANDS
                del self.commands[:drop]
                self.first_seq += drop
            self.cond.notify_all()
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise NoScreen("The screen did not answer in time.")
        finally:
            self.pending.pop(cid, None)
            self.claimed.discard(cid)

    def claim(self, cid: str) -> bool:
        """First screen to claim a command runs it (two open tabs must not both)."""
        if cid not in self.pending or cid in self.claimed:
            return False
        self.claimed.add(cid)
        return True

    def resolve(self, cid: str, outcome: dict[str, Any]) -> bool:
        fut = self.pending.get(cid)
        if fut is None or fut.done() or cid not in self.claimed:
            return False
        fut.set_result(outcome)
        return True


async def _window_job(bridge: Bridge, prompt: str) -> dict[str, Any]:
    """Open a Claude Code window with *prompt* and wait for its answer."""
    opened = await bridge.call("new_claude_tab", {"prompt": prompt})
    if not opened.get("ok"):
        return opened
    chat = (opened.get("result") or {}).get("chat")
    if not chat:
        return {"ok": False, "error": "The Claude Code window did not open."}
    done = await bridge.call(
        "read_chat",
        {"chat": chat, "wait_seconds": WINDOW_WAIT_SECONDS, "max_chars": 3000},
        timeout=SCREEN_TIMEOUT + WINDOW_WAIT_SECONDS,
    )
    if done.get("ok") and isinstance(done.get("result"), dict):
        done["result"]["chat"] = chat  # so Ultron can follow it with read_chat
    return done


async def follow_on_phone(app: Any, outcome: dict) -> None:
    """Send the answers of the window a screen command used to the owner's phone.

    Callers check first that the command came from the phone (the Telegram robot's
    Ultron session, or the robot's own "Yes" button), never from the app's panel."""
    phone = getattr(app.state, "phone_bridge", None)
    result = outcome.get("result") if outcome.get("ok") else None
    if phone is None:
        return
    if not isinstance(result, dict) or not result.get("session"):
        return
    mgr = getattr(app.state, "claude_manager", None)
    window = mgr.sessions.get(str(result["session"])) if mgr else None
    if window is None or window.kind != "code" or window.closed:
        return
    if result.get("prompt_sent") is False:
        return  # a window opened without a message: nothing to follow yet
    await phone.follow_window(
        window,
        str(result.get("repo") or window.cwd),
        str(result.get("title") or ""),
        chat=str(result.get("chat") or ""),
    )
    result["relay"] = (
        "Its answers are sent to the owner's phone automatically: do not copy "
        "them, just say the window is working."
    )


async def screen_call(
    app: Any, name: str, args: dict[str, Any], timeout: float = SCREEN_TIMEOUT
) -> dict[str, Any]:
    """Run one screen tool through the browser bridge (raises ``NoScreen``).

    The single path of ``send_prompt`` & co: Ultron's tool calls and the phone's
    "Yes" button both go through here, so the screen applies the same checks
    (chat ready, not busy, no approval waiting)."""
    bridge = getattr(app.state, "jarvis_bridge", None)
    if bridge is None:
        bridge = Bridge()
        app.state.jarvis_bridge = bridge
    return await bridge.call(name, args, timeout=timeout)


def _bridge(request: Request) -> Bridge:
    bridge = getattr(request.app.state, "jarvis_bridge", None)
    if bridge is None:
        bridge = Bridge()
        request.app.state.jarvis_bridge = bridge
    return bridge


# --------------------------------------------------------------------------
# Server-side tools
# --------------------------------------------------------------------------


def find_repos(query: str, home: Optional[Path] = None) -> list[dict[str, str]]:
    """Git repositories under $HOME whose folder name contains *query*."""
    root = (home or Path.home()).resolve()
    needle = query.strip().lower()
    found: list[dict[str, str]] = []

    def walk(folder: Path, depth: int) -> None:
        if len(found) >= FIND_MAX_RESULTS or depth > FIND_MAX_DEPTH:
            return
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return
        if (folder / ".git").exists() and (not needle or needle in folder.name.lower()):
            found.append({"path": str(folder), "name": folder.name})
        for entry in entries:
            if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    walk(Path(entry.path), depth + 1)
            except OSError:
                continue

    walk(root, 0)
    return found


def find_folders(name: str, home: Optional[Path] = None) -> list[dict[str, str]]:
    """Folders under $HOME named exactly *name* (case, spaces, dashes ignored), git
    repository or not: a project often lives in a sub-folder of a repository."""

    def squash(text: str) -> str:
        return re.sub(r"[\s_-]+", "", text.lower())

    wanted = squash(name)
    root = (home or Path.home()).resolve()
    found: list[dict[str, str]] = []
    if not wanted:
        return found

    def walk(folder: Path, depth: int) -> None:
        if len(found) >= FIND_MAX_RESULTS or depth > FIND_MAX_DEPTH:
            return
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return
        for entry in entries:
            if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if squash(entry.name) == wanted:
                found.append({"path": entry.path, "name": entry.name})
            else:
                walk(Path(entry.path), depth + 1)

    walk(root, 1)
    return found


def create_repo(path: str, home: Optional[Path] = None) -> dict[str, str]:
    target = resolve_inside_home(path, home, must_exist=False)
    root = (home or Path.home()).resolve()
    if target == root:
        raise ValueError("Choose a folder inside the home folder, not the home itself")
    if (target / ".git").exists():
        raise ValueError("This folder is already a git repository")
    if target.exists() and not target.is_dir():
        raise ValueError("A file with this name already exists")
    target.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["git", "init", "-q"],
        cwd=target,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"git init failed: {result.stderr.strip()[:200]}")
    return {"path": str(target), "name": target.name}


def delete_path(path: str, home: Optional[Path] = None) -> dict[str, str]:
    """Move a file or folder to ~/.jarvis-trash (recoverable), never rm."""
    return move_to_trash(path, home)


# --------------------------------------------------------------------------
# Authentication of the MCP helper
# --------------------------------------------------------------------------


def _deny(detail: str, status: int = 403) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _jarvis_session(request: Request):
    """The live Ultron session whose secret was sent, else a 403."""
    client = request.client.host if request.client else None
    if not is_loopback_address(client):
        raise _deny("Only the local machine may call this")
    if not host_header_is_loopback(request.headers.get("host")):
        raise _deny("Unexpected Host header")
    sent = request.headers.get("x-jarvis-secret", "")
    mgr = getattr(request.app.state, "claude_manager", None)
    if not sent or mgr is None:
        raise _deny("Missing or wrong secret")
    match = None
    for session in mgr.sessions.values():  # compare all: no early exit on a match
        if (
            session.kind == "jarvis"
            and not session.closed
            and hmac.compare_digest(sent.encode(), session.secret.encode())
        ):
            match = session
    if match is None:
        raise _deny("Missing or wrong secret")
    return match


class ToolBody(BaseModel):
    name: str
    input: dict[str, Any] = {}


class ResultBody(BaseModel):
    ok: bool
    result: Any = None
    error: Optional[str] = None


def create_jarvis_router() -> APIRouter:
    router = APIRouter(tags=["jarvis"])

    # ---- the screen -------------------------------------------------------

    @router.get("/v1/jarvis/commands")
    async def commands(
        request: Request, after: int = -1, follow: bool = True
    ) -> StreamingResponse:
        guard(request)
        bridge = _bridge(request)

        async def stream():
            bridge.clients += 1
            cursor = after + 1
            try:
                while True:
                    async with bridge.cond:
                        start = max(cursor, bridge.first_seq)
                        batch = bridge.commands[start - bridge.first_seq :]
                        if not batch:
                            if not follow:
                                return
                            try:
                                await asyncio.wait_for(
                                    bridge.cond.wait(), KEEPALIVE_SECONDS
                                )
                            except asyncio.TimeoutError:
                                pass
                            batch = bridge.commands[
                                max(cursor, bridge.first_seq) - bridge.first_seq :
                            ]
                    if await request.is_disconnected():
                        return
                    if not batch:
                        yield b'{"keepalive":true}\n'
                        continue
                    cursor = batch[-1]["seq"] + 1
                    yield b"".join(
                        json.dumps(c, separators=(",", ":")).encode() + b"\n"
                        for c in batch
                    )
            finally:
                bridge.clients -= 1

        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/v1/jarvis/commands/{cid}/claim")
    async def claim(request: Request, cid: str) -> dict[str, Any]:
        guard(request)
        return {"claimed": _bridge(request).claim(cid)}

    @router.post("/v1/jarvis/commands/{cid}/result")
    async def result(request: Request, cid: str, body: ResultBody) -> dict[str, Any]:
        guard(request)
        outcome = {"ok": body.ok, "result": body.result, "error": body.error}
        if not _bridge(request).resolve(cid, outcome):
            raise HTTPException(status_code=404, detail="No such pending command")
        return {"ok": True}

    @router.get("/v1/integrations/status")
    async def integrations_status(
        request: Request, refresh: bool = False
    ) -> dict[str, Any]:
        """Which outside services are ready (GitHub, connectors, mail); no secret."""
        guard(request)
        return await asyncio.to_thread(integrations.status, refresh)

    @router.post("/v1/integrations/enabled")
    async def integrations_enabled(
        request: Request, body: EnabledBody
    ) -> dict[str, Any]:
        """Turn one integration on or off for Ultron (not for Claude Code windows)."""
        guard(request)
        try:
            isettings.set_enabled(body.key, body.enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True}

    @router.post("/v1/integrations/github/switch")
    async def integrations_github_switch(
        request: Request, body: SwitchBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            return await asyncio.to_thread(integrations.github_switch, body.user)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @router.put("/v1/integrations/mail")
    async def integrations_mail_save(
        request: Request, body: MailBody
    ) -> dict[str, Any]:
        """Store the account Ultron sends mail from (password kept in a 0600 file)."""
        guard(request)
        try:
            isettings.save_mail(
                body.host, body.port, body.user, body.password, body.sender
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return isettings.mail_public()

    @router.delete("/v1/integrations/mail")
    async def integrations_mail_clear(request: Request) -> dict[str, Any]:
        guard(request)
        isettings.clear_mail()
        return isettings.mail_public()

    @router.post("/v1/integrations/mail/test")
    async def integrations_mail_test(request: Request) -> dict[str, Any]:
        """Log in to the mail server; nothing is sent."""
        guard(request)
        try:
            return await asyncio.to_thread(integrations.mail_test)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---- the assistant (MCP helper) ----------------------------------------

    @router.post("/v1/jarvis/tool")
    async def tool(request: Request, body: ToolBody) -> dict[str, Any]:
        session = _jarvis_session(request)
        name = body.name
        entry = policy.TOOLS.get(name)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
        risk, where, _desc, _schema = entry
        args = body.input
        if risk == "sensitive" and not session.grants.consume(name, args):
            # Second line of defence: the owner's Accept for this exact call.
            return {
                "ok": False,
                "error": "The owner has not approved this action. Ask them to accept "
                "it when the approval card appears.",
            }
        if name not in ("read_chat", "list_workspace"):
            target = args.get("path") or args.get("repo") or args.get("query") or ""
            journal.log("jarvis", f"Ultron : {name} {target}".strip())
        try:
            if where == "screen":
                wait = 0.0
                if name == "read_chat":
                    wait = min(120.0, max(0.0, float(args.get("wait_seconds") or 0)))
                outcome = await screen_call(
                    request.app, name, args, timeout=SCREEN_TIMEOUT + wait
                )
                phone = getattr(request.app.state, "phone_bridge", None)
                from_phone = phone is not None and phone.session is session
                if from_phone and name in ("new_claude_tab", "send_prompt"):
                    await follow_on_phone(request.app, outcome)
                return outcome
            if name == "find_repos":
                return {"ok": True, "result": find_repos(str(args.get("query", "")))}
            if name == "create_repo":
                return {"ok": True, "result": create_repo(str(args.get("path", "")))}
            if name == "clone_repo":
                parent = resolve_inside_home(str(args.get("path", "")))
                target = await asyncio.to_thread(
                    repo_clone.clone_repo,
                    str(args.get("url", "")),
                    parent,
                    str(args.get("name", "")),
                )
                return {
                    "ok": True,
                    "result": {"path": str(target), "name": target.name},
                }
            if name == "delete_path":
                return {"ok": True, "result": delete_path(str(args.get("path", "")))}
            if name in WINDOW_JOBS:
                prompt = await asyncio.to_thread(WINDOW_JOBS[name], args)
                return await _window_job(_bridge(request), prompt)
            if name in INTEGRATION_CALLS:
                result = await asyncio.to_thread(INTEGRATION_CALLS[name], args)
                return {"ok": True, "result": result}
        except NoScreen as exc:
            return {"ok": False, "error": str(exc)}
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc)}
        raise HTTPException(status_code=500, detail="Tool is not wired")

    return router
