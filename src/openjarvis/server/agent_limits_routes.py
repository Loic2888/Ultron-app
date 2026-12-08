"""Sub-agent limits and the live list of running sub-agents (Agents page).

The limits are enforced by the hook ``hooks/subagent_limits.py``; these routes
only show its state and edit ``agent_limits.json`` (same gates as the files).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for agent limit routes")

from openjarvis.server import journal
from openjarvis.server.hooks import subagent_limits as hook
from openjarvis.server.workspace_routes import guard

MAX_TOTAL = 20
MAX_TYPES = 50


class LimitsBody(BaseModel):
    total: int
    per_type: dict[str, int] = {}


def running_agents(now: float | None = None) -> list[dict[str, Any]]:
    """Running sub-agents with their age, oldest first."""
    now = time.time() if now is None else now
    rows = []
    for entry in hook.read_running(now=now):
        started = float(entry.get("started", now))
        rows.append(
            {
                "id": entry.get("id", ""),
                "session": entry.get("session", ""),
                "type": entry.get("type", ""),
                "description": entry.get("description", ""),
                "cwd": entry.get("cwd", ""),
                "worktree": "worktrees" in str(entry.get("cwd", ""))
                or bool(entry.get("isolation")),
                "last_tool": entry.get("last_tool", ""),
                "seconds": max(0, int(now - started)),
                "idle_seconds": max(0, int(now - float(entry.get("seen", started)))),
            }
        )
    return sorted(rows, key=lambda r: -r["seconds"])


def save_limits(body: LimitsBody) -> dict[str, Any]:
    if not 0 <= body.total <= MAX_TOTAL:
        raise ValueError(f"The total must be between 0 and {MAX_TOTAL}.")
    if len(body.per_type) > MAX_TYPES:
        raise ValueError("Too many per-agent limits.")
    per_type: dict[str, int] = {}
    for name, value in body.per_type.items():
        key = hook.short_type(name)
        if not key or not 0 <= value <= MAX_TOTAL:
            raise ValueError(f"Invalid limit for `{name}`.")
        per_type[key] = value
    path = hook.limits_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"total": body.total, "per_type": per_type}), encoding="utf-8"
    )
    os.replace(tmp, path)
    return hook.load_limits()


def create_agent_limits_router() -> APIRouter:
    router = APIRouter(tags=["agent-limits"])

    @router.get("/v1/agents/running")
    async def running(request: Request) -> dict[str, Any]:
        guard(request)
        return {"agents": running_agents(), "limits": hook.load_limits()}

    @router.get("/v1/agents/limits")
    async def get_limits(request: Request) -> dict[str, Any]:
        guard(request)
        return {"limits": hook.load_limits(), "defaults": hook.DEFAULT_LIMITS}

    @router.put("/v1/agents/limits")
    async def put_limits(request: Request, body: LimitsBody) -> dict[str, Any]:
        guard(request)
        try:
            limits = save_limits(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        journal.log("agents", f"Limites des sous-agents : {limits}")
        return {"limits": limits}

    return router
