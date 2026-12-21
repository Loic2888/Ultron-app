"""Settings of the headless browser and the browsers of the Browser tab.

Same gates as the files and the terminal (loopback bind and Host, known Origin,
per-process token). The Chromium itself lives in ``browser_host``.
"""

from __future__ import annotations

import asyncio
import atexit
from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for browser routes")

from openjarvis.server import browser_cdp, browser_host, browser_mcp, journal
from openjarvis.server.workspace_routes import CONFIRM_TTL, Confirmations, guard


class BrowserBody(BaseModel):
    enabled: Optional[bool] = None
    persistent_profile: Optional[bool] = None  # keep the sign-ins of the Browser tab


class ClearBody(BaseModel):
    token: str


class CloseBody(BaseModel):
    id: str


class ControlBody(BaseModel):
    mode: Optional[str] = None  # "guide" | "act"
    paused: Optional[bool] = None


class InputBody(BaseModel):
    kind: str  # "mouse" | "key" | "text"
    action: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    dx: Optional[float] = None
    dy: Optional[float] = None
    button: Optional[str] = None
    clicks: Optional[int] = None
    key: Optional[str] = None
    code: Optional[str] = None
    text: Optional[str] = None
    modifiers: Optional[int] = None


class NavigateBody(BaseModel):
    url: Optional[str] = None
    action: Optional[str] = None  # back | forward | reload | stop


class ResizeBody(BaseModel):
    width: float
    height: float


REAP_EVERY_SECONDS = 60.0


def install_browser_cleanup(app: Any) -> None:
    """Stop idle browsers every minute, and every browser when the server stops."""

    mgr = browser_host.manager(app)
    atexit.register(mgr.close_all)  # last resort if the server dies abruptly

    async def reaper() -> None:
        while True:
            await asyncio.sleep(REAP_EVERY_SECONDS)
            try:
                gone = await asyncio.to_thread(mgr.reap)
            except Exception:  # never let the loop die
                continue
            for bid in gone:
                journal.log("agents", f"Navigateur {bid} fermé (inactif)")

    @app.on_event("startup")
    async def _start_reaper() -> None:
        app.state.browser_reaper = asyncio.get_running_loop().create_task(reaper())

    @app.on_event("shutdown")
    async def _stop_browsers() -> None:
        task = getattr(app.state, "browser_reaper", None)
        if task is not None:
            task.cancel()
        await asyncio.to_thread(mgr.close_all)


def create_browser_router() -> APIRouter:
    router = APIRouter(tags=["browser"])
    confirmations = Confirmations()

    @router.get("/v1/browser/settings")
    async def get_settings(request: Request) -> dict[str, Any]:
        guard(request)
        return browser_mcp.status()

    @router.put("/v1/browser/settings")
    async def put_settings(request: Request, body: BrowserBody) -> dict[str, Any]:
        guard(request)
        if body.enabled is None and body.persistent_profile is None:
            raise HTTPException(status_code=400, detail="Nothing to change.")
        if body.enabled is not None:
            browser_mcp.set_enabled(body.enabled)
            journal.log(
                "agents",
                f"Navigateur headless : {'activé' if body.enabled else 'désactivé'}",
            )
        if body.persistent_profile is not None:
            browser_mcp.set_profile_persistent(body.persistent_profile)
            journal.log(
                "agents",
                "Profil du navigateur : "
                + ("connexions gardées" if body.persistent_profile else "jetable"),
            )
        return browser_mcp.status()

    # Clearing the kept profile: two steps like deleting a file (what will happen and
    # a one-shot token, then the move to ~/.jarvis-trash, which is recoverable).

    @router.post("/v1/browser/profile/prepare-clear")
    async def prepare_clear(request: Request) -> dict[str, Any]:
        guard(request)
        info = browser_host.profile_info()
        if not info["exists"]:
            raise HTTPException(status_code=404, detail="There is no profile to clear.")
        return {
            "token": confirmations.issue("browser-profile-clear", "profile"),
            "expires_in": int(CONFIRM_TTL),
            "summary": info,
        }

    @router.post("/v1/browser/profile/clear")
    async def clear_profile(request: Request, body: ClearBody) -> dict[str, Any]:
        guard(request)
        if not confirmations.consume(body.token, "browser-profile-clear", "profile"):
            raise HTTPException(
                status_code=403, detail="This needs the confirmation of the owner."
            )
        mgr = browser_host.manager(request.app)
        try:
            moved = await asyncio.to_thread(mgr.clear_profile)
        except browser_host.BrowserError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        journal.log("agents", "Profil du navigateur déplacé vers la corbeille")
        # say where it went, without the path of the home folder
        name = moved.rsplit("/", 1)[-1]
        return {"moved_to": f"~/.jarvis-trash/{name}", "settings": browser_mcp.status()}

    @router.post("/v1/browser/open")
    async def open_browser(request: Request) -> dict[str, Any]:
        guard(request)
        mgr = browser_host.manager(request.app)
        try:
            browser = await asyncio.to_thread(mgr.open)
        except browser_host.BrowserError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        journal.log("agents", f"Navigateur {browser.id} ouvert")
        return browser.public()

    @router.post("/v1/browser/close")
    async def close_browser(request: Request, body: CloseBody) -> dict[str, Any]:
        guard(request)
        mgr = browser_host.manager(request.app)
        closed = await asyncio.to_thread(mgr.close, body.id)
        if closed:
            journal.log("agents", f"Navigateur {body.id} fermé")
        return {"closed": closed}

    @router.post("/v1/browser/{bid}/control")
    async def control_browser(
        request: Request, bid: str, body: ControlBody
    ) -> dict[str, Any]:
        """What a linked Claude Code window may do: guide / act, and the pause."""
        guard(request)
        mgr = browser_host.manager(request.app)
        try:
            browser = mgr.get(bid)
            browser.set_control(body.mode, body.paused)
        except browser_host.BrowserError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        if body.paused is not None:
            state = "repris par toi" if body.paused else "rendu à Claude"
            journal.log("agents", f"Navigateur {bid} {state}")
        return browser.public()

    @router.get("/v1/browser/list")
    async def list_browsers(request: Request) -> dict[str, Any]:
        guard(request)
        mgr = browser_host.manager(request.app)
        return {
            "browsers": await asyncio.to_thread(mgr.list),
            "max": mgr.max_browsers,
        }

    async def page_of(request: Request, bid: str) -> browser_cdp.CdpPage:
        mgr = browser_host.manager(request.app)
        try:
            return await browser_cdp.page_for(mgr.get(bid))
        except browser_host.BrowserError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    async def run(call: Any) -> dict[str, Any]:
        try:
            await call
        except browser_host.BrowserError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/v1/browser/{bid}/state")
    async def view_state(request: Request, bid: str) -> dict[str, Any]:
        guard(request)
        return (await page_of(request, bid)).state()

    @router.get("/v1/browser/{bid}/frames")
    async def view_frames(request: Request, bid: str) -> StreamingResponse:
        guard(request)
        page = await page_of(request, bid)
        token = page.attach_viewer()
        return StreamingResponse(
            page.frames(token, request.is_disconnected),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/v1/browser/{bid}/input")
    async def view_input(request: Request, bid: str, body: InputBody) -> dict[str, Any]:
        # never logged, never journaled: it can be a password
        guard(request)
        page = await page_of(request, bid)
        data = body.model_dump(exclude_none=True)
        handler = {"mouse": page.mouse, "key": page.key, "text": page.text}.get(
            body.kind
        )
        if handler is None:
            raise HTTPException(status_code=400, detail="Unknown input kind.")
        return await run(handler(data))

    @router.post("/v1/browser/{bid}/navigate")
    async def view_navigate(
        request: Request, bid: str, body: NavigateBody
    ) -> dict[str, Any]:
        guard(request)
        page = await page_of(request, bid)
        if body.url is not None:
            return await run(page.navigate(body.url))
        if body.action is not None:
            return await run(page.history(body.action))
        raise HTTPException(status_code=400, detail="Give an address or an action.")

    @router.post("/v1/browser/{bid}/resize")
    async def view_resize(
        request: Request, bid: str, body: ResizeBody
    ) -> dict[str, Any]:
        guard(request)
        page = await page_of(request, bid)
        return await run(page.resize(body.width, body.height))

    return router
