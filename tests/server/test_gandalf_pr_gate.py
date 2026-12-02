"""The hook that only lets the gandalf agent open pull requests."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from openjarvis.server import claude_routes
from openjarvis.server.hooks import gandalf_pr_gate as gate


def bash(command, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": command}, **extra}


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --title x --body y",
        "cd repo && gh pr create -f",
        "git push -u origin b;gh  pr   create",
    ],
)
def test_main_chat_cannot_open_a_pr(command):
    answer = gate.decide(bash(command))
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "gandalf" in answer["hookSpecificOutput"]["permissionDecisionReason"]


def test_another_agent_cannot_either():
    assert gate.decide(bash("gh pr create", agent_type="jason-bourne"))


@pytest.mark.parametrize("agent", ["gandalf", "Gandalf", "ultron:gandalf"])
def test_gandalf_can(agent):
    assert gate.decide(bash("gh pr create --fill", agent_type=agent)) is None


@pytest.mark.parametrize(
    "command", ["gh pr view 3", "gh pr list", "git status", "gh issue create"]
)
def test_other_commands_pass(command):
    assert gate.decide(bash(command)) is None


def test_other_tools_pass():
    assert (
        gate.decide({"tool_name": "Read", "tool_input": {"file_path": "gh pr create"}})
        is None
    )


def test_script_reads_stdin_and_denies():
    run = subprocess.run(
        [sys.executable, gate.__file__],
        input=json.dumps(bash("gh pr create")),
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0
    assert json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_script_never_blocks_on_garbage():
    run = subprocess.run(
        [sys.executable, gate.__file__], input="nope", capture_output=True, text=True
    )
    assert run.returncode == 0 and run.stdout == ""


def test_code_windows_get_the_hook_and_jarvis_does_not():
    settings = claude_routes.pr_gate_settings()
    entry = settings["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == "Bash"
    assert "gandalf_pr_gate.py" in entry["hooks"][0]["command"]
