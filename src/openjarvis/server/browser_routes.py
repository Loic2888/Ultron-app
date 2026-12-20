"""Settings of the headless browser and the browsers of the Browser tab.

Same gates as the files and the terminal (loopback bind and Host, known Origin,
per-process token). The Chromium itself lives in ``browser_host``.
"""

from __future__ import annotations

import asyncio
import atexit
from typing import Any

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for browser routes")

from openjarvis.server import browser_host, browser_mcp, journal
from openjarvis.server.workspace_routes import guard


class BrowserBody(BaseModel):
    enabled: bool


class CloseBody(BaseModel):
    id: str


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

    @router.get("/v1/browser/settings")
    async def get_settings(request: Request) -> dict[str, Any]:
        guard(request)
        return browser_mcp.status()

    @router.put("/v1/browser/settings")
    async def put_settings(request: Request, body: BrowserBody) -> dict[str, Any]:
        guard(request)
        browser_mcp.set_enabled(body.enabled)
        journal.log(
            "agents",
            f"Navigateur headless : {'activé' if body.enabled else 'désactivé'}",
        )
        return browser_mcp.status()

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

    @router.get("/v1/browser/list")
    async def list_browsers(request: Request) -> dict[str, Any]:
        guard(request)
        mgr = browser_host.manager(request.app)
        return {
            "browsers": await asyncio.to_thread(mgr.list),
            "max": mgr.max_browsers,
        }

    return router
