"""Routes of the Specialists section of the Agents page (same gates as the files)."""

from __future__ import annotations

from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for specialist routes")

from openjarvis.server import journal, specialist_agents
from openjarvis.server.workspace_routes import guard


class AgentBody(BaseModel):
    name: Optional[str] = None
    description: str = ""
    tools: list[str] = []
    model: str = "inherit"
    prompt: str = ""


def create_specialist_router() -> APIRouter:
    router = APIRouter(tags=["specialists"])

    @router.get("/v1/specialists")
    async def list_specialists(request: Request) -> dict[str, Any]:
        guard(request)
        return {
            "agents": specialist_agents.list_agents(),
            "templates": specialist_agents.TEMPLATES,
            "tools": list(specialist_agents.TOOLS),
            "models": list(specialist_agents.MODELS),
            "dir": str(specialist_agents.agents_dir()),
        }

    @router.post("/v1/specialists")
    async def create_specialist(request: Request, body: AgentBody) -> dict[str, Any]:
        guard(request)
        try:
            agent = specialist_agents.create(body.name or "", body.model_dump())
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        journal.log("agents", f"Agent spécialisé créé : {agent['name']}")
        return agent

    @router.put("/v1/specialists/{name}")
    async def update_specialist(
        request: Request, name: str, body: AgentBody
    ) -> dict[str, Any]:
        guard(request)
        try:
            agent = specialist_agents.update(name, body.model_dump())
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        journal.log("agents", f"Agent spécialisé modifié : {name}")
        return agent

    @router.delete("/v1/specialists/{name}")
    async def delete_specialist(request: Request, name: str) -> dict[str, Any]:
        guard(request)
        try:
            specialist_agents.delete(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        journal.log("agents", f"Agent spécialisé supprimé (corbeille) : {name}")
        return {"ok": True}

    return router
