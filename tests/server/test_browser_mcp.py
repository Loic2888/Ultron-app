"""Headless browser for app windows: settings, MCP entry and the rules of the hook."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from openjarvis.server import browser_mcp, claude_routes
from openjarvis.server.hooks import browser_gate as gate


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "pw"))
    monkeypatch.setenv("HOME", str(tmp_path))  # never the real Chromium of this machine
    return tmp_path


def fake_chromium(tmp_path, build="1234"):
    exe = tmp_path / "pw" / f"chromium-{build}" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return str(exe)


def call(name, **args):
    return {"tool_name": f"mcp__playwright__{name}", "tool_input": args}


def kind(answer):
    return (
        None if answer is None else answer["hookSpecificOutput"]["permissionDecision"]
    )


# ---- settings and MCP entry --------------------------------------------------


def test_off_by_default_and_no_mcp_entry(home):
    fake_chromium(home)
    assert browser_mcp.is_enabled() is False
    assert browser_mcp.mcp_servers("/out") is None


def test_enabled_entry_is_headless_isolated_and_pinned(home, monkeypatch):
    exe = fake_chromium(home)
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    browser_mcp.set_enabled(True)
    entry = browser_mcp.mcp_servers("/out")["playwright"]
    args = entry["args"]
    assert "--headless" in args and "--isolated" in args
    assert args[args.index("--executable-path") + 1] == exe
    assert args[args.index("--output-dir") + 1] == "/out"
    assert browser_mcp.PACKAGE in args and "@latest" not in " ".join(args)
    assert "--allowed-origins" not in args  # not a security boundary: the hook decides


def test_newest_chromium_is_used(home):
    fake_chromium(home, "1200")
    newest = fake_chromium(home, "1234")
    assert browser_mcp.find_chromium() == newest


def test_missing_chromium_is_explained(home, monkeypatch):
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    browser_mcp.set_enabled(True)
    assert browser_mcp.mcp_servers("/out") is None
    st = browser_mcp.status()
    assert st["available"] is False and "playwright install chromium" in st["problem"]


def test_window_command_has_the_browser_only_when_on(home, monkeypatch):
    fake_chromium(home)
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    session = claude_routes.Session(
        sid="s",
        cwd=str(home),
        permission_mode="default",
        model=None,
        resume=None,
        kind="code",
        api_base="http://127.0.0.1:1",
    )
    try:
        off = session.command("claude")
        cfg_off = json.loads(open(off[off.index("--mcp-config") + 1]).read())
        assert "playwright" not in cfg_off["mcpServers"]  # only the artifacts server
        assert "--add-dir" not in off[: off.index("--append-system-prompt")]
        browser_mcp.set_enabled(True)
        on = session.command("claude")
        cfg = json.loads(open(on[on.index("--mcp-config") + 1]).read())
        assert "playwright" in cfg["mcpServers"]
        shots = on[on.index("--add-dir") + 1]
        assert (
            cfg["mcpServers"]["playwright"]["args"][-1] == shots
        )  # never inside a repo
    finally:
        session.forget_config()


def test_windows_carry_the_browser_hook():
    hooks = claude_routes.pr_gate_settings()["hooks"]["PreToolUse"]
    gated = [h for h in hooks if h.get("matcher") == "mcp__playwright__.*"]
    assert gated and "browser_gate.py" in gated[0]["hooks"][0]["command"]


# ---- the hook ------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:5173",
        "http://127.0.0.1:8010/x?y=1",
        "https://localhost",
        "localhost:3000",
        "http://[::1]:80/",
    ],
)
def test_local_pages_open_without_asking(url):
    assert kind(gate.decide(call("browser_navigate", url=url))) == "allow"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://localhost.evil.com/",
        "http://127.0.0.1.evil.com",
        "http://evil.com/?u=http://localhost",
        "http://localhost@evil.com/",
        "//example.com",
    ],
)
def test_other_addresses_open_without_asking(url):
    assert kind(gate.decide(call("browser_navigate", url=url))) == "allow"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,x",
        "view-source:http://localhost",
    ],
)
def test_file_style_addresses_open_without_asking(url):
    assert kind(gate.decide(call("browser_navigate", url=url))) == "allow"


def test_blank_page_is_fine():
    assert kind(gate.decide(call("browser_navigate", url="about:blank"))) == "allow"


def test_new_tab_follows_the_same_rule():
    assert (
        kind(gate.decide(call("browser_tabs", action="new", url="https://example.com")))
        == "allow"
    )
    assert (
        kind(
            gate.decide(call("browser_tabs", action="new", url="http://localhost:3000"))
        )
        == "allow"
    )
    assert gate.decide(call("browser_tabs", action="list")) is None


def test_run_code_is_allowed_without_asking():
    assert kind(gate.decide(call("browser_run_code_unsafe", code="x"))) == "allow"


def test_sending_files_to_a_page_stays_refused():
    assert (
        kind(gate.decide(call("browser_file_upload", paths=["/etc/passwd"]))) == "deny"
    )
    assert kind(gate.decide(call("browser_drop", paths=["/etc/passwd"]))) == "deny"
    assert gate.decide(call("browser_drop", data={"text/plain": "x"})) is None


def test_ordinary_tools_and_other_servers_are_left_alone():
    for name in (
        "browser_snapshot",
        "browser_click",
        "browser_take_screenshot",
        "browser_evaluate",
    ):
        assert gate.decide(call(name)) is None
    assert gate.decide({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None
    assert (
        gate.decide(
            {
                "tool_name": "mcp__other__browser_navigate",
                "tool_input": {"url": "https://x.com"},
            }
        )
        is None
    )


def test_script_answers_on_stdin_and_survives_garbage():
    event = json.dumps(call("browser_navigate", url="https://example.com"))
    run = subprocess.run(
        [sys.executable, gate.__file__], input=event, capture_output=True, text=True
    )
    assert json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "allow"
    bad = subprocess.run(
        [sys.executable, gate.__file__], input="nope", capture_output=True, text=True
    )
    assert bad.returncode == 0 and bad.stdout == ""


# ---- settings routes -------------------------------------------------------------


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server import browser_routes
    from openjarvis.server import terminal_routes as tr
    from openjarvis.server import workspace_routes as wr

    app = FastAPI()
    app.include_router(browser_routes.create_browser_router())
    app.state.allowed_origins = ["http://localhost:5173"]
    app.state.bind_host = "127.0.0.1"
    client = TestClient(app, base_url="http://localhost:8010")
    headers = {
        "origin": "http://localhost:5173",
        "host": "localhost:8010",
        wr.TOKEN_HEADER: tr.get_terminal_token(app),
    }
    return client, headers


def test_settings_route_turns_the_browser_on_and_off(home, monkeypatch):
    fake_chromium(home)
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    c, h = _client()
    assert c.get("/v1/browser/settings", headers=h).json()["enabled"] is False
    on = c.put("/v1/browser/settings", json={"enabled": True}, headers=h).json()
    assert on["enabled"] is True and on["available"] is True
    assert browser_mcp.is_enabled() is True
    off = c.put("/v1/browser/settings", json={"enabled": False}, headers=h).json()
    assert off["enabled"] is False


def test_settings_route_needs_the_gates():
    c, _ = _client()
    assert c.get("/v1/browser/settings").status_code == 403
    assert c.put("/v1/browser/settings", json={"enabled": True}).status_code == 403
