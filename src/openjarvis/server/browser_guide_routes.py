"""Routes of the visual guide (see ``browser_guide``).

Two callers, two kinds of gate:

* the MCP helper of a linked window (``/v1/browser-guide/{point_at,wait,clear}``)
  proves itself with the secret of that window (``X-Guide-Secret``), loopback only,
  like the helper of the Ultron chat. It reaches only the browser its window is
  linked to, and nothing while the user has paused it ;
* the screen (``/v1/browser/{id}/guide/{clear,next}``) uses the usual gates (loopback,
  Origin, token): the user closes the bubble or skips a step.
"""

from __future__ import annotations

import hmac
from typing import Any

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for browser routes")

from openjarvis.server import browser_cdp, browser_guide, browser_host, journal
from openjarvis.server.terminal_routes import (
    host_header_is_loopback,
    is_loopback_address,
)
from openjarvis.server.workspace_routes import guard


class WaitBody(BaseModel):
    seconds: float | None = None


def _deny(detail: str) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def _session(request: Request):
    """The live Claude Code window whose secret was sent, linked to a live browser."""
    client = request.client.host if request.client else None
    if not is_loopback_address(client):
        raise _deny("Only the local machine may call this")
    if not host_header_is_loopback(request.headers.get("host")):
        raise _deny("Unexpected Host header")
    sent = request.headers.get("x-guide-secret", "")
    mgr = getattr(request.app.state, "claude_manager", None)
    if not sent or mgr is None:
        raise _deny("Missing or wrong secret")
    match = None
    for session in mgr.sessions.values():  # compare all: no early exit on a match
        if (
            session.kind == "code"
            and not session.closed
            and session.guide_secret
            and hmac.compare_digest(sent.encode(), session.guide_secret.encode())
        ):
            match = session
    if match is None:
        raise _deny("Missing or wrong secret")
    return match


async def _page(request: Request) -> tuple[Any, browser_cdp.CdpPage]:
    session = _session(request)
    browser = (
        browser_host.manager(request.app).lookup(session.browser)
        if session.browser
        else None
    )
    if browser is None:
        raise HTTPException(
            status_code=409,
            detail="No browser is linked to this window any more: tell the user.",
        )
    if browser.paused:
        raise HTTPException(
            status_code=409,
            detail=(
                "A secret may be showing in this browser, so it is closed to you "
                "until the user gives it back."
                if browser.pause_reason == "secret"
                else "The user took the browser back: wait until they give it back."
            ),
        )
    try:
        return browser, await browser_cdp.page_for(browser)
    except browser_host.BrowserError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


def create_browser_guide_router() -> APIRouter:
    router = APIRouter(tags=["browser-guide"])

    @router.post("/v1/browser-guide/point_at")
    async def point_at(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        browser, page = await _page(request)
        try:
            steps = browser_guide.parse_steps(body)
            result = await page.guide.start(steps)
        except browser_host.BrowserError as exc:
            return {"ok": False, "error": str(exc)}
        browser.touch()
        journal.log("agents", f"Guidage : {len(steps)} étape(s) sur {browser.id}")
        return {"ok": True, "result": result}

    @router.post("/v1/browser-guide/wait")
    async def wait(request: Request, body: WaitBody) -> dict[str, Any]:
        browser, page = await _page(request)
        seconds = 60.0 if body.seconds is None else body.seconds
        browser.touch()
        events = await page.guide.wait(seconds)
        browser.touch()
        if browser.paused:  # the user took the browser while we waited
            kind = "secret" if browser.pause_reason == "secret" else "paused"
            events = [*events, {"kind": kind}]
            return {"ok": True, "result": browser_guide.describe_events(events)}
        return {
            "ok": True,
            "result": browser_guide.describe_events(events, page.url, page.title),
        }

    @router.post("/v1/browser-guide/clear")
    async def clear(request: Request) -> dict[str, Any]:
        _browser, page = await _page(request)
        await page.guide.clear()
        return {"ok": True, "result": "The highlight was removed."}

    # ---- the screen --------------------------------------------------------------

    @router.post("/v1/browser/{bid}/guide/clear")
    async def user_clear(request: Request, bid: str) -> dict[str, Any]:
        guard(request)
        page = await _user_page(request, bid)
        await page.guide.dismiss()
        return {"ok": True}

    @router.post("/v1/browser/{bid}/guide/next")
    async def user_next(request: Request, bid: str) -> dict[str, Any]:
        guard(request)
        page = await _user_page(request, bid)
        await page.guide.skip()
        return {"ok": True}

    return router


async def _user_page(request: Request, bid: str) -> browser_cdp.CdpPage:
    try:
        return await browser_cdp.page_for(browser_host.manager(request.app).get(bid))
    except browser_host.BrowserError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
