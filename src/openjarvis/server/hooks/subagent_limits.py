"""Hook that caps how many sub-agents run at once (all windows together).

Claude Code runs this script for four events of every app window (passed with
``--settings`` by ``claude_routes``):

* ``PreToolUse`` on ``Task``/``Agent``: refuses the call when a limit is reached,
  otherwise books a slot (several calls arrive at the same instant, so the slot
  is taken here and not only when the agent starts);
* ``SubagentStart`` / ``SubagentStop``: the booked slot becomes a running agent,
  then disappears;
* ``PostToolUse``: remembers the last tool a sub-agent used (for the live view).

State: ``<config dir>/agents_running.json`` under a file lock. Limits:
``<config dir>/agent_limits.json`` (``{"total": 5, "per_type": {...}}``), edited
from Settings. Entries that stop answering are dropped (see the TTLs), so a
crashed agent never blocks the queue.

Standalone on purpose (standard library only): it starts for every tool call.
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_LIMITS: dict[str, Any] = {
    "total": 5,
    "per_type": {"gandalf": 1, "jason-bourne": 1},
}
RESERVATION_TTL = 120.0  # a booked slot that never started
RUNNING_TTL = 1800.0  # a running agent silent for this long is considered dead
SPAWN_TOOLS = ("Task", "Agent")


def config_dir() -> Path:
    home = os.environ.get("OPENJARVIS_HOME")
    return Path(home) if home else Path.home() / ".openjarvis"


def limits_path() -> Path:
    return config_dir() / "agent_limits.json"


def state_path() -> Path:
    return config_dir() / "agents_running.json"


def load_limits() -> dict[str, Any]:
    limits = {
        "total": DEFAULT_LIMITS["total"],
        "per_type": dict(DEFAULT_LIMITS["per_type"]),
    }
    try:
        raw = json.loads(limits_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return limits
    if isinstance(raw, dict):
        total = raw.get("total")
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            limits["total"] = total
        per_type = raw.get("per_type")
        if isinstance(per_type, dict):
            limits["per_type"] = {
                str(k).lower(): v
                for k, v in per_type.items()
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0
            }
    return limits


def short_type(name: str) -> str:
    """`ultron-gandalf`, `plugin:gandalf` and `gandalf` are the same agent."""
    name = (name or "general-purpose").lower()
    name = name.rsplit(":", 1)[-1]
    return name[len("ultron-") :] if name.startswith("ultron-") else name


class State:
    """The shared file, locked while it is read and written."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_path()
        self.data: dict[str, list[dict[str, Any]]] = {"pending": [], "running": []}
        self._fd: int | None = None

    def __enter__(self) -> "State":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(
            str(self.path.with_suffix(".lock")), os.O_CREAT | os.O_RDWR, 0o600
        )
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in self.data:
                    if isinstance(raw.get(key), list):
                        self.data[key] = [e for e in raw[key] if isinstance(e, dict)]
        except (OSError, ValueError):
            pass
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            if exc[0] is None:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data), encoding="utf-8")
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
        finally:
            if self._fd is not None:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)

    def prune(self, now: float) -> None:
        self.data["pending"] = [
            e
            for e in self.data["pending"]
            if now - float(e.get("at", 0)) < RESERVATION_TTL
        ]
        self.data["running"] = [
            e
            for e in self.data["running"]
            if now - float(e.get("seen", 0)) < RUNNING_TTL
        ]


def read_running(
    path: Path | None = None, now: float | None = None
) -> list[dict[str, Any]]:
    """Running agents (for the Agents page); pruned, never written."""
    try:
        with State(path) as state:
            state.prune(time.time() if now is None else now)
            return list(state.data["running"])
    except OSError:
        return []


def deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def on_spawn(event: dict[str, Any], state: State, now: float) -> dict[str, Any] | None:
    tool_input = event.get("tool_input") or {}
    kind = short_type(str(tool_input.get("subagent_type") or ""))
    limits = load_limits()
    state.prune(now)
    active = state.data["pending"] + state.data["running"]
    per_type = limits["per_type"].get(kind)
    same = sum(1 for e in active if e.get("type") == kind)
    if per_type is not None and same >= per_type:
        return deny(
            f"Limit reached: {same} `{kind}` agent(s) already running "
            f"(maximum {per_type}). "
            f"Do not start another one now: wait for it to finish, then run the next "
            f"one. Several `{kind}` jobs go one after the other, never together."
        )
    if len(active) >= limits["total"]:
        return deny(
            f"Limit reached: {len(active)} sub-agents already running (maximum "
            f"{limits['total']}, all windows together). Do not start more now: wait "
            f"for some to finish, then launch the next ones."
        )
    state.data["pending"].append(
        {
            "tool_use_id": str(event.get("tool_use_id") or ""),
            "type": kind,
            "session": str(event.get("session_id") or ""),
            "cwd": str(event.get("cwd") or ""),
            "description": str(tool_input.get("description") or "")[:200],
            "isolation": str(tool_input.get("isolation") or ""),
            "at": now,
        }
    )
    return None


def on_start(event: dict[str, Any], state: State, now: float) -> None:
    state.prune(now)
    kind = short_type(str(event.get("agent_type") or ""))
    session = str(event.get("session_id") or "")
    booked: dict[str, Any] | None = None
    for entry in state.data["pending"]:  # oldest first
        if entry.get("type") == kind and entry.get("session") in ("", session):
            booked = entry
            break
    if booked is not None:
        state.data["pending"].remove(booked)
    state.data["running"].append(
        {
            "id": str(event.get("agent_id") or ""),
            "type": kind,
            "session": session,
            "cwd": str((booked or {}).get("cwd") or event.get("cwd") or ""),
            "description": str((booked or {}).get("description") or ""),
            "isolation": str((booked or {}).get("isolation") or ""),
            "started": now,
            "seen": now,
            "last_tool": "",
        }
    )


def on_stop(event: dict[str, Any], state: State, now: float) -> None:
    agent = str(event.get("agent_id") or "")
    state.data["running"] = [e for e in state.data["running"] if e.get("id") != agent]
    state.prune(now)


def on_tool_done(event: dict[str, Any], state: State, now: float) -> None:
    agent = str(event.get("agent_id") or "")
    if not agent:
        return
    tool_input = event.get("tool_input") or {}
    detail = ""
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "pattern", "path", "url", "description"):
            if tool_input.get(key):
                detail = str(tool_input[key])[:120]
                break
    for entry in state.data["running"]:
        if entry.get("id") == agent:
            entry["seen"] = now
            entry["last_tool"] = f"{event.get('tool_name', '')} {detail}".strip()
            # A worktree shows up as the working directory of the agent.
            if event.get("cwd"):
                entry["cwd"] = str(event["cwd"])


def handle(
    event: dict[str, Any], path: Path | None = None, now: float | None = None
) -> dict[str, Any] | None:
    """Apply one hook event; returns the hook answer when the call is refused."""
    now = time.time() if now is None else now
    name = event.get("hook_event_name")
    if name == "PreToolUse" and event.get("tool_name") not in SPAWN_TOOLS:
        return None
    with State(path) as state:
        if name == "PreToolUse":
            return on_spawn(event, state, now)
        if name == "SubagentStart":
            on_start(event, state, now)
        elif name == "SubagentStop":
            on_stop(event, state, now)
        elif name == "PostToolUse":
            on_tool_done(event, state, now)
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0  # not for us; never block on a malformed event
    if not isinstance(event, dict):
        return 0
    try:
        answer = handle(event)
    except OSError:
        return 0  # cannot reach the state file: do not block the work
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
