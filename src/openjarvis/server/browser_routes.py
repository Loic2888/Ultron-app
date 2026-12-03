"""Settings of the headless browser (same gates as the files)."""

from __future__ import annotations

from typing import Any

try:
    from fastapi import APIRouter, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for browser routes")

from openjarvis.server import browser_mcp, journal
from openjarvis.server.workspace_routes import guard


class BrowserBody(BaseModel):
    enabled: bool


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

    return router
