"""The hook that caps sub-agents (all windows together) and its state file."""

from __future__ import annotations

import subprocess
import sys

import pytest

from openjarvis.server import agent_limits_routes, claude_routes
from openjarvis.server.hooks import subagent_limits as hook


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return tmp_path


def spawn(kind, n=0, session="s1"):
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Agent",
        "tool_use_id": f"t{n}",
        "session_id": session,
        "cwd": "/repo",
        "tool_input": {"subagent_type": kind, "description": "review PR"},
    }


def start(kind, agent_id, session="s1"):
    return {
        "hook_event_name": "SubagentStart",
        "agent_type": kind,
        "agent_id": agent_id,
        "session_id": session,
    }


def denied(answer):
    return (
        answer is not None
        and answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    )


def test_ten_gandalf_at_once_only_one_gets_through():
    answers = [hook.handle(spawn("gandalf", i)) for i in range(10)]
    assert answers[0] is None
    assert all(denied(a) for a in answers[1:])
    assert "gandalf" in answers[1]["hookSpecificOutput"]["permissionDecisionReason"]


def test_a_running_agent_keeps_its_slot_until_it_stops():
    assert hook.handle(spawn("gandalf", 1)) is None
    hook.handle(start("ultron-gandalf", "a1"))
    assert denied(hook.handle(spawn("gandalf", 2)))
    hook.handle({"hook_event_name": "SubagentStop", "agent_id": "a1"})
    assert hook.handle(spawn("gandalf", 3)) is None


def test_total_limit_is_five_by_default_and_editable():
    for i in range(5):
        assert hook.handle(spawn("general-purpose", i)) is None
    assert denied(hook.handle(spawn("Explore", 9)))
    agent_limits_routes.save_limits(
        agent_limits_routes.LimitsBody(total=6, per_type={})
    )
    assert hook.handle(spawn("Explore", 10)) is None


def test_other_tools_and_garbage_pass():
    assert (
        hook.handle(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {}}
        )
        is None
    )
    run = subprocess.run(
        [sys.executable, hook.__file__], input="nope", capture_output=True, text=True
    )
    assert run.returncode == 0 and run.stdout == ""


def test_stale_entries_do_not_block():
    hook.handle(spawn("gandalf", 1), now=1000.0)
    assert denied(hook.handle(spawn("gandalf", 2), now=1010.0))
    assert (
        hook.handle(spawn("gandalf", 3), now=1000.0 + hook.RESERVATION_TTL + 1) is None
    )
    hook.handle(start("gandalf", "a1"), now=2000.0)
    assert hook.handle(spawn("gandalf", 4), now=2000.0 + hook.RUNNING_TTL + 1) is None


def test_live_view_shows_last_tool_and_age():
    hook.handle(spawn("gandalf", 1), now=100.0)
    hook.handle(start("gandalf", "a1"), now=101.0)
    hook.handle(
        {
            "hook_event_name": "PostToolUse",
            "agent_id": "a1",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest -q"},
            "cwd": "/home/u/repo/.claude/worktrees/x",
        },
        now=130.0,
    )
    [row] = agent_limits_routes.running_agents(now=160.0)
    assert row["type"] == "gandalf" and row["seconds"] == 59
    assert row["worktree"] and row["last_tool"] == "Bash pytest -q"
    assert row["description"] == "review PR"


def test_windows_carry_all_four_hooks():
    hooks = claude_routes.pr_gate_settings()["hooks"]
    assert hooks["PreToolUse"][1]["matcher"] == "Task|Agent"
    for name in ("PostToolUse", "SubagentStart", "SubagentStop"):
        assert "subagent_limits.py" in hooks[name][0]["hooks"][0]["command"]
