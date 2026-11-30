"""Journal of the workbench: logs, Claude Code memory and last known plan usage.

Everything stays on this machine, in ``<config dir>/journal`` (``~/.openjarvis``
or ``$OPENJARVIS_HOME``):

* ``logs.jsonl``   one line per action ("repo opened", "message sent", ...);
* ``memory.jsonl`` one line per finished Claude Code turn: which repo, what was
  asked, which files were touched, the final answer in short;
* ``usage.json``   the last 5 h / 7 d plan usage seen in a ``rate_limit_event``,
  so the gauges can show it as soon as the page opens.

Retention (by age, checked at the first write after a start and then once a
day): logs are kept 180 days (6 months) and the task history 90 days (3 months);
older lines are deleted. Reads show the last 7 days by default and can go back
up to those limits (``days``) and search (``q``).

Routes (same gates as the other workbench routes): ``GET/POST /v1/journal/logs``,
``DELETE /v1/journal/logs``, ``GET /v1/journal/memory``. Nothing is sent anywhere.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for journal routes")


# Safety cap only: the real limit is the age (see RETENTION_DAYS).
MAX_FILE_BYTES = 20_000_000
KEEP_AFTER_TRIM = 50_000  # lines kept when a file is trimmed
DAY_MS = 86_400_000
LOG_DAYS_KEPT = 180
LOG_DAYS_DEFAULT = 7
TASK_DAYS_KEPT = 90
TASK_DAYS_DEFAULT = 7
AGENT_CHAT_DAYS_KEPT = 90
AGENT_CHAT_DAYS_DEFAULT = 7
MAX_CHAT_TEXT = 6000
RETENTION_DAYS = {
    "logs.jsonl": LOG_DAYS_KEPT,
    "memory.jsonl": TASK_DAYS_KEPT,
    "agent_chat.jsonl": AGENT_CHAT_DAYS_KEPT,
}
PRUNE_EVERY_SECONDS = 86_400.0
SEARCH_KEYS = (
    "message",
    "category",
    "repo",
    "prompt",
    "answer",
    "files",
    "agent",
    "text",
)
MAX_QUERY = 200
LEVELS = ("info", "warn", "error")
MAX_TEXT = 600
_lock = threading.Lock()
_pruned: dict[str, float] = {}  # journal folder -> last check (monotonic)


def journal_dir() -> Path:
    base = os.environ.get("OPENJARVIS_HOME")
    root = Path(base) if base else Path.home() / ".openjarvis"
    return root / "journal"


def _clip(value: Any, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _append(name: str, record: dict[str, Any]) -> None:
    """Add one JSON line; trim the file when it grows too big. Never raises."""
    prune_old()
    try:
        directory = journal_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _lock:
            if path.exists() and path.stat().st_size > MAX_FILE_BYTES:
                lines = path.read_text("utf-8", errors="replace").splitlines()
                path.write_text("\n".join(lines[-KEEP_AFTER_TRIM:]) + "\n", "utf-8")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        pass


def _read(
    name: str,
    limit: int,
    *,
    days: Optional[int] = None,
    query: str = "",
) -> list[dict[str, Any]]:
    """Newest ``limit`` lines, of the last ``days`` days and matching ``query``."""
    path = journal_dir() / name
    try:
        with _lock:
            lines = path.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    since = time.time() * 1000 - days * DAY_MS if days else None
    needle = query.strip().lower()[:MAX_QUERY]
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if since is not None and float(item.get("ts") or 0) < since:
            continue
        if needle:
            text = " ".join(str(item.get(k) or "") for k in SEARCH_KEYS).lower()
            if needle not in text:
                continue
        out.append(item)
    return out[-limit:]


def prune(name: str, days: int, now: Optional[float] = None) -> int:
    """Delete the lines of ``name`` older than ``days`` days; return how many."""
    cutoff = (time.time() if now is None else now) * 1000 - days * DAY_MS
    path = journal_dir() / name
    try:
        with _lock:
            lines = path.read_text("utf-8", errors="replace").splitlines()
            kept: list[str] = []
            for line in lines:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and float(item.get("ts") or 0) >= cutoff:
                    kept.append(line)
            removed = len(lines) - len(kept)
            if removed:
                tmp = path.with_suffix(".tmp")
                tmp.write_text("\n".join(kept) + ("\n" if kept else ""), "utf-8")
                tmp.replace(path)
            return removed
    except (OSError, TypeError, ValueError):
        return 0


def prune_old(now: Optional[float] = None, force: bool = False) -> dict[str, int]:
    """Apply the retention to every journal file, at most once a day."""
    key = str(journal_dir())
    seen = time.monotonic()
    if (
        not force
        and seen - _pruned.get(key, -PRUNE_EVERY_SECONDS) < PRUNE_EVERY_SECONDS
    ):
        return {}
    _pruned[key] = seen  # before logging: log() writes, and writes call us
    removed = {n: prune(n, d, now) for n, d in RETENTION_DAYS.items()}
    if removed["logs.jsonl"]:
        log(
            "journal",
            f"Purge automatique : {removed['logs.jsonl']} ligne(s) de logs de "
            f"plus de {LOG_DAYS_KEPT} jours supprimée(s).",
        )
    if removed["memory.jsonl"]:
        log(
            "journal",
            f"Purge automatique : {removed['memory.jsonl']} tâche(s) de plus de "
            f"{TASK_DAYS_KEPT} jours supprimée(s).",
        )
    return removed


# -- logs ---------------------------------------------------------------------


def log(
    category: str,
    message: str,
    *,
    repo: Optional[str] = None,
    level: str = "info",
) -> None:
    """Record one action. ``repo`` is the folder it concerns, if any."""
    _append(
        "logs.jsonl",
        {
            "ts": int(time.time() * 1000),
            "level": level if level in LEVELS else "info",
            "category": _clip(category, 40),
            "message": _clip(message),
            "repo": _clip(repo, 300) if repo else None,
        },
    )


def read_logs(
    limit: int = 1000, days: Optional[int] = None, query: str = ""
) -> list[dict[str, Any]]:
    return _read("logs.jsonl", limit, days=days, query=query)


def clear_logs() -> None:
    try:
        (journal_dir() / "logs.jsonl").unlink()
    except OSError:
        pass


# -- memory -------------------------------------------------------------------


def remember_turn(
    *,
    repo: str,
    chat: str,
    prompt: str,
    files: list[str],
    tools: dict[str, int],
    answer: str,
    ok: bool,
    started: float,
) -> None:
    """One finished Claude Code turn."""
    _append(
        "memory.jsonl",
        {
            "ts": int(time.time() * 1000),
            "repo": repo,
            "chat": chat,
            "prompt": _clip(prompt, 300),
            "files": files[:30],
            "tools": tools,
            "answer": _clip(answer, 500),
            "ok": ok,
            "seconds": round(max(0.0, time.time() - started), 1),
        },
    )


def read_memory(
    limit: int = 500, days: Optional[int] = None, query: str = ""
) -> list[dict[str, Any]]:
    return _read("memory.jsonl", limit, days=days, query=query)


# -- agent chat ---------------------------------------------------------------


def agent_message(
    *,
    repo: str,
    chat: str,
    agent: str,
    sender: str,
    to: str,
    kind: str,
    text: str,
    task: str = "",
    ok: bool = True,
) -> None:
    """One message between a Claude Code window and one of its sub-agents.

    ``kind``: ``delegate`` (the window briefs the agent), ``action`` (the agent
    uses a tool or a skill) or ``report`` (the agent hands its findings back).
    Line breaks are kept: reports are written in markdown.
    """
    body = str(text or "").strip()
    if len(body) > MAX_CHAT_TEXT:
        body = body[: MAX_CHAT_TEXT - 1] + "…"
    _append(
        "agent_chat.jsonl",
        {
            "ts": int(time.time() * 1000),
            "repo": repo,
            "chat": chat,
            "agent": _clip(agent, 80),
            "from": _clip(sender, 80),
            "to": _clip(to, 80),
            "kind": kind,
            "text": body,
            "task": task,
            "ok": ok,
        },
    )


def read_agent_chat(
    limit: int = 1000, days: Optional[int] = None, query: str = ""
) -> list[dict[str, Any]]:
    return _read("agent_chat.jsonl", limit, days=days, query=query)


# -- last known plan usage ----------------------------------------------------


def save_usage(windows: dict[str, Any]) -> None:
    """Keep the ``unifiedWindows`` of the latest ``rate_limit_event``."""
    try:
        directory = journal_dir()
        directory.mkdir(parents=True, exist_ok=True)
        data = {"seen_at": int(time.time()), "windows": windows}
        with _lock:
            (directory / "usage.json").write_text(json.dumps(data), "utf-8")
    except (OSError, TypeError, ValueError):
        pass


def load_usage() -> Optional[dict[str, Any]]:
    try:
        data = json.loads((journal_dir() / "usage.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("windows"), dict):
        return data
    return None


# -- routes -------------------------------------------------------------------


class LogBody(BaseModel):
    category: str
    message: str
    level: str = "info"
    repo: Optional[str] = None


def create_journal_router() -> APIRouter:
    # Imported here: workspace_routes itself writes to the journal.
    from openjarvis.server.workspace_routes import guard

    router = APIRouter(tags=["journal"])

    @router.get("/v1/journal/logs")
    async def get_logs(
        request: Request,
        limit: int = 1000,
        days: int = LOG_DAYS_DEFAULT,
        q: str = "",
    ) -> dict[str, Any]:
        """Logs of the last ``days`` days (7 by default, 180 at most), by ``q``."""
        guard(request)
        prune_old()
        days = max(1, min(days, LOG_DAYS_KEPT))
        return {
            "entries": read_logs(max(1, min(limit, 5000)), days=days, query=q),
            "days": days,
        }

    @router.post("/v1/journal/logs")
    async def add_log(request: Request, body: LogBody) -> dict[str, Any]:
        guard(request)
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="Empty message")
        log(body.category, body.message, repo=body.repo, level=body.level)
        return {"ok": True}

    @router.delete("/v1/journal/logs")
    async def delete_logs(request: Request) -> dict[str, Any]:
        guard(request)
        clear_logs()
        return {"ok": True}

    @router.get("/v1/journal/memory")
    async def get_memory(
        request: Request,
        limit: int = 500,
        days: int = TASK_DAYS_DEFAULT,
        q: str = "",
    ) -> dict[str, Any]:
        """Tasks of the last ``days`` days (7 by default, 90 at most), by ``q``."""
        guard(request)
        prune_old()
        days = max(1, min(days, TASK_DAYS_KEPT))
        return {
            "entries": read_memory(max(1, min(limit, 2000)), days=days, query=q),
            "days": days,
        }

    @router.get("/v1/journal/agent-chat")
    async def get_agent_chat(
        request: Request,
        limit: int = 1000,
        days: int = AGENT_CHAT_DAYS_DEFAULT,
        q: str = "",
    ) -> dict[str, Any]:
        """What Claude Code windows and their sub-agents said to each other."""
        guard(request)
        prune_old()
        days = max(1, min(days, AGENT_CHAT_DAYS_KEPT))
        return {
            "entries": read_agent_chat(max(1, min(limit, 5000)), days=days, query=q),
            "days": days,
        }

    @router.get("/v1/journal/info")
    async def info(request: Request) -> dict[str, Any]:
        """Where the journal and the repo memory live (paths only)."""
        guard(request)
        directory = journal_dir()
        return {
            "journal_dir": str(directory),
            "memory_dir": str(directory.parent / "memory"),
            "log_entries": len(read_logs(100_000, days=LOG_DAYS_KEPT)),
            "task_entries": len(read_memory(100_000, days=TASK_DAYS_KEPT)),
            "log_days_kept": LOG_DAYS_KEPT,
            "task_days_kept": TASK_DAYS_KEPT,
        }

    return router
