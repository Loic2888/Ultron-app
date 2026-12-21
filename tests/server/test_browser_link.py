# ruff: noqa: F811  (pytest fixtures imported from test_claude_routes are used by name)
"""A Claude Code window sharing the page of a Browser tab: link, guide mode, pause."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest

from openjarvis.server import browser_host, browser_mcp, claude_routes
from openjarvis.server.hooks import browser_gate as gate

from .test_claude_routes import _app as _claude_app
from .test_claude_routes import _new, api, fake_claude, home  # noqa: F401

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX only")


def call(name, **args):
    return {"tool_name": f"mcp__playwright__{name}", "tool_input": args}


def verdict(answer):
    return (
        None if answer is None else answer["hookSpecificOutput"]["permissionDecision"]
    )


def control(tmp_path, mode="guide", paused=False, raw=None):
    path = tmp_path / "control.json"
    path.write_text(
        raw if raw is not None else json.dumps({"mode": mode, "paused": paused})
    )
    return str(path)


# -- the hook, linked ----------------------------------------------------------

READS = [
    ("browser_snapshot", {}),
    ("browser_take_screenshot", {}),
    ("browser_console_messages", {}),
    ("browser_network_requests", {}),
    ("browser_network_request", {"index": 1}),
    ("browser_find", {"text": "x"}),
    ("browser_wait_for", {"time": 1}),
    ("browser_tabs", {"action": "list"}),
    ("browser_tabs", {}),
    ("browser_tabs", {"action": "select", "index": 0}),
]
ACTIONS = [
    ("browser_click", {"target": "e3"}),
    ("browser_type", {"target": "e3", "text": "x"}),
    ("browser_press_key", {"key": "Enter"}),
    ("browser_fill_form", {"fields": []}),
    ("browser_drag", {}),
    ("browser_drop", {}),
    ("browser_hover", {"target": "e3"}),
    ("browser_select_option", {}),
    ("browser_navigate", {"url": "https://example.com"}),
    ("browser_navigate_back", {}),
    ("browser_evaluate", {"function": "() => 1"}),
    ("browser_run_code_unsafe", {"code": "1"}),
    ("browser_file_upload", {}),
    ("browser_handle_dialog", {"accept": True}),
    ("browser_resize", {"width": 1, "height": 1}),
    ("browser_close", {}),
    ("browser_emulate_media", {}),
    ("browser_tabs", {"action": "new", "url": "https://example.com"}),
    ("browser_tabs", {"action": "close"}),
    ("browser_something_new", {}),  # a tool added by a later release: refused
]


@pytest.mark.parametrize("name,args", READS)
def test_guide_mode_lets_the_window_read(tmp_path, name, args):
    assert gate.decide(call(name, **args), control(tmp_path)) is None


@pytest.mark.parametrize("name,args", ACTIONS)
def test_guide_mode_refuses_everything_that_touches_the_page(tmp_path, name, args):
    answer = gate.decide(call(name, **args), control(tmp_path))
    assert verdict(answer) == "deny"
    assert "guide mode" in answer["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("name,args", READS + ACTIONS)
def test_paused_refuses_every_browser_tool_reads_included(tmp_path, name, args):
    answer = gate.decide(call(name, **args), control(tmp_path, "act", paused=True))
    assert verdict(answer) == "deny"
    assert (
        "took the browser back"
        in answer["hookSpecificOutput"]["permissionDecisionReason"]
    )


def test_act_mode_follows_the_usual_rules(tmp_path):
    path = control(tmp_path, "act")
    assert gate.decide(call("browser_click", target="e3"), path) is None
    assert (
        verdict(gate.decide(call("browser_navigate", url="https://x.test"), path))
        == "allow"
    )
    assert (
        verdict(gate.decide(call("browser_run_code_unsafe", code="1"), path)) == "allow"
    )
    assert (
        verdict(gate.decide(call("browser_file_upload"), path)) == "deny"
    )  # still refused
    assert (
        verdict(gate.decide(call("browser_drop", paths=["/etc/passwd"]), path))
        == "deny"
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "not json",
        "[]",
        "null",
        '{"mode": "act"}',
        '{"mode": "act", "paused": "no"}',
    ],
)
def test_an_unreadable_or_altered_control_file_means_paused(tmp_path, raw):
    path = control(tmp_path) if raw is None else control(tmp_path, raw=raw)
    if raw is None:
        os.remove(path)  # the browser is gone: its folder was deleted
    for name, args in READS + ACTIONS:
        assert verdict(gate.decide(call(name, **args), path)) == "deny", name


def test_a_closed_browser_gets_its_own_message_not_the_pause_one(tmp_path):
    path = control(tmp_path)
    os.remove(path)
    answer = gate.decide(call("browser_snapshot"), path)
    reason = answer["hookSpecificOutput"]["permissionDecisionReason"]
    assert verdict(answer) == "deny"
    assert "was closed" in reason and "took the browser back" not in reason
    # an altered file is still the pause, not "closed"
    bad = control(tmp_path, raw="nope")
    reason = gate.decide(call("browser_snapshot"), bad)["hookSpecificOutput"][
        "permissionDecisionReason"
    ]
    assert "took the browser back" in reason


def test_an_unknown_mode_falls_back_to_guide(tmp_path):
    path = control(tmp_path, raw='{"mode": "root", "paused": false}')
    assert gate.decide(call("browser_snapshot"), path) is None
    assert verdict(gate.decide(call("browser_click", target="x"), path)) == "deny"


def test_other_servers_are_untouched_even_when_linked(tmp_path):
    path = control(tmp_path, paused=True)
    assert (
        gate.decide(
            {"tool_name": "mcp__artifacts__artifact_list", "tool_input": {}}, path
        )
        is None
    )
    assert (
        gate.decide({"tool_name": "Bash", "tool_input": {"command": "ls"}}, path)
        is None
    )


def test_a_window_without_a_link_keeps_the_old_behaviour():
    assert gate.decide(call("browser_click", target="e3")) is None
    assert (
        verdict(gate.decide(call("browser_navigate", url="https://x.test"))) == "allow"
    )


def test_the_script_takes_the_control_file_as_argument(tmp_path):
    path = control(tmp_path)
    event = json.dumps(call("browser_click", target="e3"))
    run = subprocess.run(
        [sys.executable, gate.__file__, path],
        input=event,
        capture_output=True,
        text=True,
    )
    assert json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    free = subprocess.run(
        [sys.executable, gate.__file__], input=event, capture_output=True, text=True
    )
    assert free.stdout == ""


# -- the control file of a real browser ---------------------------------------

FAKE_CHROMIUM = """#!{python}
import http.server, json, os, sys
profile = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir=")][0]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{{"Browser": "Fake/1"}}'
        self.send_response(200); self.send_header("content-length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), H)
port = str(srv.server_port)
open(os.path.join(profile, "DevToolsActivePort"), "w").write(port + "\\n/x")
srv.serve_forever()
"""


@pytest.fixture()
def fake_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "pw"))
    exe = tmp_path / "pw" / "chromium-1234" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text(FAKE_CHROMIUM.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    browser_mcp.set_enabled(True)
    mgr = browser_host.BrowserManager()
    yield mgr
    mgr.close_all()


@posix_only
def test_a_new_browser_starts_in_guide_mode_with_a_private_control_file(fake_browser):
    b = fake_browser.open()
    assert (b.mode, b.paused) == ("guide", False)
    assert stat.S_IMODE(os.stat(b.control_file).st_mode) == 0o600
    assert json.loads(b.control_file.read_text()) == {
        "mode": "guide",
        "paused": False,
        "reason": "",
    }
    assert b.public()["mode"] == "guide" and b.public()["paused"] is False


@posix_only
def test_changing_the_control_is_written_for_the_hook(fake_browser):
    b = fake_browser.open()
    b.set_control(mode="act")
    assert gate.decide(call("browser_click", target="x"), str(b.control_file)) is None
    b.set_control(paused=True)
    assert verdict(gate.decide(call("browser_snapshot"), str(b.control_file))) == "deny"
    b.set_control(paused=False, mode="guide")
    assert gate.decide(call("browser_snapshot"), str(b.control_file)) is None
    with pytest.raises(browser_host.BrowserError):
        b.set_control(mode="root")
    assert b.mode == "guide"  # unchanged by the refusal


@posix_only
def test_a_stopped_browser_leaves_no_control_file_so_its_window_is_paused(fake_browser):
    b = fake_browser.open()
    path = str(b.control_file)
    fake_browser.close(b.id)
    assert not os.path.exists(path)
    assert verdict(gate.decide(call("browser_snapshot"), path)) == "deny"


@posix_only
def test_lookup_finds_only_live_browsers(fake_browser):
    b = fake_browser.open()
    assert fake_browser.lookup(b.id) is b
    assert fake_browser.lookup("b-000000000000") is None
    fake_browser.close(b.id)
    assert fake_browser.lookup(b.id) is None


# -- the MCP entry -------------------------------------------------------------


def test_cdp_entry_joins_the_browser_instead_of_starting_one(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "none"))
    monkeypatch.setenv("HOME", str(tmp_path))  # no Chromium installed at all
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    assert browser_mcp.mcp_servers("/out", "http://127.0.0.1:9") is None  # off
    browser_mcp.set_enabled(True)
    assert browser_mcp.mcp_servers("/out") is None  # no Chromium, no link: nothing
    args = browser_mcp.mcp_servers("/out", "http://127.0.0.1:9")["playwright"]["args"]
    assert args[args.index("--cdp-endpoint") + 1] == "http://127.0.0.1:9"
    assert browser_mcp.PACKAGE in args
    for own in ("--headless", "--isolated", "--executable-path", "--idle-timeout"):
        assert own not in args
    assert args[-2:] == ["--output-dir", "/out"]


# -- the window ----------------------------------------------------------------


def _session(tmp_path, lookup):
    s = claude_routes.Session(
        sid="s",
        cwd=str(tmp_path),
        permission_mode="default",
        model=None,
        resume=None,
        kind="code",
        api_base="http://127.0.0.1:1",
    )
    s.browser_lookup = lookup
    return s


def _settings(cmd):
    return json.loads(cmd[cmd.index("--settings") + 1])


def _gate_command(cmd):
    hooks = _settings(cmd)["hooks"]["PreToolUse"]
    return [h for h in hooks if h.get("matcher") == "mcp__playwright__.*"][0]["hooks"][
        0
    ]["command"]


@posix_only
def test_a_linked_window_joins_the_page_and_carries_the_control_file(
    tmp_path, fake_browser
):
    b = fake_browser.open()
    s = _session(tmp_path, fake_browser.lookup)
    try:
        s.browser = b.id
        cmd = s.command("claude")
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        args = cfg["mcpServers"]["playwright"]["args"]
        assert args[args.index("--cdp-endpoint") + 1] == b.endpoint
        assert str(b.control_file) in _gate_command(cmd)
        assert browser_mcp.LINK_PROMPT in cmd[cmd.index("--append-system-prompt") + 1]
        assert s.summary()["browser"] == b.id
        # the address of the browser never goes to the screen
        assert b.endpoint not in json.dumps(s.summary())
    finally:
        s.forget_config()


@posix_only
def test_an_unlinked_window_is_unchanged(tmp_path, fake_browser):
    s = _session(tmp_path, fake_browser.lookup)
    try:
        cmd = s.command("claude")
        assert "control.json" not in _gate_command(
            cmd
        ) and "jarvis-control" not in _gate_command(cmd)
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        assert "--cdp-endpoint" not in cfg["mcpServers"]["playwright"]["args"]
        assert (
            browser_mcp.LINK_PROMPT not in cmd[cmd.index("--append-system-prompt") + 1]
        )
        assert s.summary()["browser"] is None
    finally:
        s.forget_config()


@posix_only
def test_a_browser_that_is_gone_unlinks_the_window_and_says_so(tmp_path, fake_browser):
    b = fake_browser.open()
    s = _session(tmp_path, fake_browser.lookup)
    try:
        s.browser = b.id
        fake_browser.close(b.id)
        cmd = s.command("claude")
        assert s.browser is None and s.browser_lost is True
        assert "jarvis-control" not in _gate_command(cmd)
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        assert (
            "--cdp-endpoint"
            not in cfg["mcpServers"].get("playwright", {"args": []})["args"]
        )
    finally:
        s.forget_config()


@posix_only
def test_turning_the_browser_off_in_settings_unlinks_the_window(tmp_path, fake_browser):
    b = fake_browser.open()
    s = _session(tmp_path, fake_browser.lookup)
    try:
        s.browser = b.id
        browser_mcp.set_enabled(False)
        s.command("claude")
        assert s.browser is None
    finally:
        s.forget_config()


# -- the task limits ----------------------------------------------------------


def _tool_event(name):
    return {"message": {"content": [{"type": "tool_use", "name": name, "input": {}}]}}


@pytest.mark.asyncio
async def test_a_task_is_stopped_after_too_many_browser_steps(tmp_path, monkeypatch):
    s = _session(tmp_path, lambda bid: None)
    s.browser = "b-0123456789ab"
    stopped = []

    async def interrupt():
        stopped.append(True)

    monkeypatch.setattr(s, "interrupt", interrupt)
    monkeypatch.setattr(claude_routes, "MAX_BROWSER_STEPS", 3)
    s.turn = {
        "prompt": "p",
        "started": __import__("time").time(),
        "files": [],
        "tools": {},
    }
    for _ in range(3):
        s._note_tools(_tool_event("mcp__playwright__browser_snapshot"))
    await __import__("asyncio").sleep(0.05)
    assert stopped == []  # at the limit, not over it
    s._note_tools(_tool_event("mcp__playwright__browser_snapshot"))
    s._note_tools(_tool_event("mcp__playwright__browser_snapshot"))  # only once
    await __import__("asyncio").sleep(0.05)
    assert stopped == [True]
    limit = [e for e in s.events if e.get("kind") == "browser_limit"]
    assert len(limit) == 1 and "3 browser steps" in limit[0]["detail"]


@pytest.mark.asyncio
async def test_a_long_task_on_the_page_is_stopped(tmp_path, monkeypatch):
    s = _session(tmp_path, lambda bid: None)
    s.browser = "b-0123456789ab"
    stopped = []

    async def interrupt():
        stopped.append(True)

    monkeypatch.setattr(s, "interrupt", interrupt)
    monkeypatch.setattr(claude_routes, "MAX_BROWSER_SECONDS", 60)
    s.turn = {
        "prompt": "p",
        "started": __import__("time").time() - 120,
        "files": [],
        "tools": {},
    }
    s._note_tools(_tool_event("mcp__playwright__browser_snapshot"))
    await __import__("asyncio").sleep(0.05)
    assert stopped == [True]


@pytest.mark.asyncio
async def test_other_tools_and_unlinked_windows_are_never_limited(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(claude_routes, "MAX_BROWSER_STEPS", 1)
    s = _session(tmp_path, lambda bid: None)
    s.turn = {
        "prompt": "p",
        "started": __import__("time").time(),
        "files": [],
        "tools": {},
    }
    for _ in range(5):
        s._note_tools(_tool_event("mcp__playwright__browser_snapshot"))  # not linked
    s.browser = "b-0123456789ab"
    for _ in range(5):
        s._note_tools(_tool_event("Bash"))  # not a browser step
    assert not [e for e in s.events if e.get("kind") == "browser_limit"]
    assert "browser_steps" not in s.turn


# -- the routes ------------------------------------------------------------


def _both_apps():
    from openjarvis.server.browser_routes import create_browser_router

    app = _claude_app()
    app.include_router(create_browser_router())
    return app


@posix_only
def test_link_and_control_routes(home, fake_claude, api, fake_browser):
    a = api(_both_apps())
    bid = a.call("POST", "/v1/browser/open").json()["id"]
    sid = _new(a, home)["id"]
    link = f"/v1/claude/sessions/{sid}/browser"
    # a window can only be linked to a browser that exists, with a well formed id
    assert a.call("POST", link, json={"browser": "nope"}).status_code == 400
    assert a.call("POST", link, json={"browser": "b-000000000000"}).status_code == 404
    res = a.call("POST", link, json={"browser": bid})
    assert res.status_code == 200 and res.json()["browser"] == bid
    assert a.call("GET", f"/v1/claude/sessions/{sid}").json()["browser"] == bid
    assert a.call("POST", link, json={"browser": None}).json()["browser"] is None
    # the mode and the pause of the browser
    control = f"/v1/browser/{bid}/control"
    assert a.call("POST", control, json={"mode": "root"}).status_code == 400
    assert a.call("POST", control, json={"paused": True}).json()["paused"] is True
    res = a.call("POST", control, json={"mode": "act", "paused": False}).json()
    assert (res["mode"], res["paused"]) == ("act", False)
    assert (
        a.call("POST", "/v1/browser/b-000000000000/control", json={}).status_code == 404
    )
    listed = a.call("GET", "/v1/browser/list").json()["browsers"][0]
    assert (listed["mode"], listed["paused"]) == ("act", False)
    a.call("POST", "/v1/browser/close", json={"id": bid})


@posix_only
def test_a_window_can_be_created_already_linked(home, fake_claude, api, fake_browser):
    a = api(_both_apps())
    bid = a.call("POST", "/v1/browser/open").json()["id"]
    assert _new(a, home, browser=bid)["browser"] == bid
    (home / "repo").mkdir(exist_ok=True)
    bad = a.call(
        "POST",
        "/v1/claude/sessions",
        json={"cwd": str(home / "repo"), "browser": "b-0000000000ff"},
    )
    assert bad.status_code == 404
    a.call("POST", "/v1/browser/close", json={"id": bid})


@posix_only
def test_only_code_windows_can_be_linked_and_not_while_working(
    home, fake_claude, api, fake_browser
):
    a = api(_both_apps())
    bid = a.call("POST", "/v1/browser/open").json()["id"]
    jarvis = _new(a, home, kind="jarvis")["id"]
    assert (
        a.call(
            "POST", f"/v1/claude/sessions/{jarvis}/browser", json={"browser": bid}
        ).status_code
        == 400
    )
    sid = _new(a, home)["id"]
    a.call("POST", f"/v1/claude/sessions/{sid}/message", json={"text": "bg"})
    a.wait(sid, lambda evs: any(e.get("type") == "result" for e in evs))
    session = a.client.app.state.claude_manager.sessions[sid]
    session.busy = True
    assert (
        a.call(
            "POST", f"/v1/claude/sessions/{sid}/browser", json={"browser": bid}
        ).status_code
        == 409
    )
    session.busy = False
    a.call("POST", "/v1/browser/close", json={"id": bid})


@posix_only
def test_the_new_routes_need_the_gates(home, fake_claude, api, fake_browser):
    a = api(_both_apps())
    sid = _new(a, home)["id"]
    bare = {"origin": a.headers["origin"], "host": a.headers["host"]}
    for path, body in [
        (f"/v1/claude/sessions/{sid}/browser", {"browser": None}),
        ("/v1/browser/b-0123456789ab/control", {"paused": True}),
    ]:
        assert a.client.post(path, headers=bare, json=body).status_code == 403


@posix_only
def test_a_browser_closed_while_the_window_runs_is_noticed_at_the_next_message(
    home, fake_claude, api, fake_browser
):
    a = api(_both_apps())
    bid = a.call("POST", "/v1/browser/open").json()["id"]
    sid = _new(a, home, browser=bid)["id"]
    url = f"/v1/claude/sessions/{sid}/message"
    a.call("POST", url, json={"text": "hello"})
    a.wait(sid, lambda evs: any(e.get("type") == "result" for e in evs))
    session = a.client.app.state.claude_manager.sessions[sid]
    assert session.proc is not None and session.proc.returncode is None  # still alive
    assert a.call("POST", "/v1/browser/close", json={"id": bid}).json()["closed"]
    # the summary no longer claims a browser that is gone
    assert a.call("GET", f"/v1/claude/sessions/{sid}").json()["browser"] is None
    a.call("POST", url, json={"text": "again"})
    evs = a.wait(
        sid,
        lambda evs: sum(e.get("type") == "result" for e in evs) >= 2,
    )
    assert [e for e in evs if e.get("kind") == "browser_gone"]
    assert session.browser is None
    # it started again without the link (the fake records each start)
    starts = [json.loads(x) for x in fake_claude.read_text().splitlines()]
    assert len(starts) == 2
    assert "--cdp-endpoint" not in json.dumps(starts[1]["argv"])


# -- the guide helper of a linked window ------------------------------------


@posix_only
def test_a_linked_window_gets_the_guide_helper_with_its_own_secret(
    tmp_path, fake_browser
):
    from openjarvis.server import browser_guide_mcp

    b = fake_browser.open()
    s1, s2 = (
        _session(tmp_path, fake_browser.lookup),
        _session(tmp_path, fake_browser.lookup),
    )
    try:
        s1.browser = b.id
        cmd = s1.command("claude")
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        helper = cfg["mcpServers"]["guide"]
        assert helper["env"]["GUIDE_SECRET"] == s1.guide_secret
        assert helper["env"]["JARVIS_API"] == "http://127.0.0.1:1"
        assert s1.guide_secret not in " ".join(cmd)  # never on a command line
        assert s1.guide_secret and s1.guide_secret != s2.guide_secret
        assert b.linked == {s1.id}  # the secret watch guards this page now
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert (
            "mcp__guide__point_at" in prompt and "mcp__guide__wait_for_user" in prompt
        )
        # a window that is not linked has no guide tool at all
        plain = s2.command("claude")
        plain_cfg = json.loads(open(plain[plain.index("--mcp-config") + 1]).read())
        assert "guide" not in plain_cfg["mcpServers"]
        assert b.linked == {s1.id}
        assert helper["args"] == ["-m", "openjarvis.server.browser_guide_mcp"]
        assert browser_guide_mcp.PREFIX == "mcp__guide__"
    finally:
        s1.forget_config()
        s2.forget_config()


@posix_only
def test_closing_or_unlinking_a_window_leaves_the_secret_watch(tmp_path, fake_browser):
    b = fake_browser.open()
    s = _session(tmp_path, fake_browser.lookup)
    try:
        s.browser = b.id
        s.command("claude")
        assert s.id in b.linked
        s._unmark_browser()
        assert b.linked == set()
    finally:
        s.forget_config()


def test_only_the_three_guide_tools_skip_the_approval_card():
    from openjarvis.server import browser_guide_mcp

    allowed = {browser_guide_mcp.PREFIX + n for n in browser_guide_mcp.TOOLS}
    assert allowed == {
        "mcp__guide__point_at",
        "mcp__guide__wait_for_user",
        "mcp__guide__clear",
    }


def test_the_hook_says_why_when_a_secret_closed_the_browser(tmp_path):
    path = control(tmp_path, raw='{"mode": "act", "paused": true, "reason": "secret"}')
    reason = gate.decide(call("browser_snapshot"), path)["hookSpecificOutput"][
        "permissionDecisionReason"
    ]
    assert "secret" in reason and "took the browser back" not in reason
    # any other reason is the ordinary pause
    other = control(tmp_path, raw='{"mode": "act", "paused": true, "reason": "x"}')
    reason = gate.decide(call("browser_snapshot"), other)["hookSpecificOutput"][
        "permissionDecisionReason"
    ]
    assert "took the browser back" in reason
