"""The hook that hands the general rules to every message and sub-agent."""

from __future__ import annotations

import json
import subprocess
import sys

from openjarvis.server import claude_routes
from openjarvis.server.hooks import general_rules as hook


def prompt(session="s1"):
    return {"hook_event_name": "UserPromptSubmit", "session_id": session}


def text(answer):
    return answer["hookSpecificOutput"]["additionalContext"]


def make(tmp_path, rules="Réponds en français."):
    path = tmp_path / "rules.md"
    if rules is not None:
        path.write_text(rules)
    return path, tmp_path / "state" / "seen.json"


def test_the_rules_come_with_the_first_message(tmp_path):
    path, state = make(tmp_path)
    answer = hook.decide(prompt(), path, state)
    assert answer["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "Réponds en français." in text(answer)


def test_unchanged_rules_are_not_sent_again_but_a_change_reaches_the_next_message(
    tmp_path,
):
    path, state = make(tmp_path)
    assert hook.decide(prompt(), path, state) is not None
    assert hook.decide(prompt(), path, state) is None  # same rules, same conversation
    path.write_text("Réponds en français.\nPas d'emoji.")
    again = hook.decide(prompt(), path, state)
    assert "Pas d'emoji." in text(again)  # no /compact needed
    assert hook.decide(prompt(), path, state) is None


def test_each_conversation_has_its_own_memory(tmp_path):
    path, state = make(tmp_path)
    assert hook.decide(prompt("a"), path, state) is not None
    assert hook.decide(prompt("b"), path, state) is not None
    assert hook.decide(prompt("a"), path, state) is None


def test_a_sub_agent_always_gets_the_rules(tmp_path):
    path, state = make(tmp_path)
    start = {"hook_event_name": "SubagentStart", "session_id": "s1"}
    for _ in range(2):
        answer = hook.decide(start, path, state)
        assert answer["hookSpecificOutput"]["hookEventName"] == "SubagentStart"
        assert "Réponds en français." in text(answer)
    assert not state.exists()  # it does not use the per-conversation memory


def test_nothing_to_say_is_silence(tmp_path):
    path, state = make(tmp_path, rules=None)  # no file
    assert hook.decide(prompt(), path, state) is None
    path.write_text("   \n")
    assert hook.decide(prompt(), path, state) is None
    path.write_text("x" * (hook.MAX_BYTES + 1))
    assert hook.decide(prompt(), path, state) is None
    path.write_text("ok")
    assert hook.decide({"hook_event_name": "Stop"}, path, state) is None


def test_a_broken_state_file_is_just_ignored(tmp_path):
    path, state = make(tmp_path)
    state.parent.mkdir()
    state.write_text("{not json")
    assert hook.decide(prompt(), path, state) is not None
    assert json.loads(state.read_text())  # rewritten


def test_the_state_file_stays_small(tmp_path):
    path, state = make(tmp_path)
    for n in range(hook.MAX_SESSIONS + 20):
        hook.decide(prompt(f"s{n}"), path, state)
    assert len(json.loads(state.read_text())) == hook.MAX_SESSIONS


def test_as_a_script_it_prints_the_json_and_never_fails(tmp_path):
    path, state = make(tmp_path)
    script = hook.__file__
    run = subprocess.run(
        [sys.executable, script, str(path), str(state)],
        input=json.dumps(prompt()),
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        "Réponds en français."
        in json.loads(run.stdout)["hookSpecificOutput"]["additionalContext"]
    )
    broken = subprocess.run(
        [sys.executable, script, str(path), str(state)],
        input="not json",
        capture_output=True,
        text=True,
    )
    assert broken.returncode == 0 and broken.stdout == ""
    missing = subprocess.run(
        [sys.executable, script], input="{}", capture_output=True, text=True
    )
    assert missing.returncode == 0 and missing.stdout == ""


def test_windows_carry_the_hook_for_messages_and_sub_agents():
    hooks = claude_routes.pr_gate_settings()["hooks"]
    on_prompt = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert "general_rules.py" in on_prompt and "rules.md" in on_prompt
    assert any(
        "general_rules.py" in h["hooks"][0]["command"] for h in hooks["SubagentStart"]
    )
    assert "subagent_limits.py" in hooks["SubagentStart"][0]["hooks"][0]["command"]


def test_a_missing_rules_script_never_blocks_the_message(tmp_path):
    """The repo on a branch without the script must not refuse every message."""
    hooks = claude_routes.pr_gate_settings()["hooks"]
    command = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
    present = subprocess.run(
        ["sh", "-c", command], input="{}", capture_output=True, text=True
    )
    assert present.returncode == 0

    real = claude_routes.Path(claude_routes.__file__).resolve().parent / "hooks"
    gone = command.replace(str(real), str(tmp_path / "nowhere"))
    missing = subprocess.run(
        ["sh", "-c", gone], input="{}", capture_output=True, text=True
    )
    assert missing.returncode not in (0, 2)  # an error claude ignores, not a block


def test_guards_stay_strict_when_their_script_is_missing():
    hooks = claude_routes.pr_gate_settings()["hooks"]
    for entry in hooks["PreToolUse"]:
        assert not entry["hooks"][0]["command"].startswith("test -f")
