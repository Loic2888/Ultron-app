"""Chromium owned by the server: limits, privacy, cleanup and the gated routes."""

from __future__ import annotations

import os
import stat
import sys
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import browser_host, browser_mcp
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr
from openjarvis.server.browser_routes import create_browser_router

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX only")
pytestmark = posix_only

FRONTEND = "http://localhost:5173"
LOCAL_HOST = "localhost:8010"

# A stand-in for Chromium: serves /json/version on a free port, writes the
# DevToolsActivePort file, stays alive. Env vars are dumped for the privacy test.
FAKE = """#!{python}
import http.server, json, os, sys, threading
profile = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir=")][0]
open(os.path.join(profile, "args.json"), "w").write(json.dumps(sys.argv[1:]))
open(os.path.join(profile, "env.json"), "w").write(json.dumps(dict(os.environ)))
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


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "pw"))
    monkeypatch.setenv("HOME", str(tmp_path))
    exe = tmp_path / "pw" / "chromium-1234" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text(FAKE.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(browser_host, "START_TIMEOUT", 10.0)
    return tmp_path


@pytest.fixture()
def mgr():
    m = browser_host.BrowserManager()
    yield m
    m.close_all()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie is not running
        return "Z" not in open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1][:3]
    except OSError:
        return False


def test_refuses_when_the_browser_is_off(mgr):
    with pytest.raises(browser_host.BrowserError) as exc:
        mgr.open()
    assert exc.value.status == 409 and "off" in str(exc.value)


def test_refuses_without_chromium(mgr, tmp_path):
    browser_mcp.set_enabled(True)
    (tmp_path / "pw" / "chromium-1234" / "chrome-linux64" / "chrome").unlink()
    with pytest.raises(browser_host.BrowserError) as exc:
        mgr.open()
    assert exc.value.status == 409 and "Chromium" in str(exc.value)


def test_open_is_private_and_loopback(mgr):
    browser_mcp.set_enabled(True)
    b = mgr.open()
    assert b.alive and b.endpoint.startswith("http://127.0.0.1:")
    assert stat.S_IMODE(os.stat(b.profile).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(browser_host.run_dir()).st_mode) == 0o700
    args = __import__("json").loads((b.profile / "args.json").read_text())
    assert "--remote-debugging-address=127.0.0.1" in args
    assert "--remote-debugging-port=0" in args
    assert f"--user-data-dir={b.profile}" in args
    assert not any("0.0.0.0" in a for a in args)
    # nothing of the user's own browser: the profile is ours, under the config dir
    assert str(browser_host.run_dir()) in str(b.profile)


def test_child_environment_has_no_secrets(mgr, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("OPENULTRON_PHONE_BOT_TOKEN", "x")
    monkeypatch.setenv("OPENJARVIS_X", "x")
    browser_mcp.set_enabled(True)
    b = mgr.open()
    env = __import__("json").loads((b.profile / "env.json").read_text())
    assert not [
        k for k in env if k.startswith(("ANTHROPIC_", "OPENULTRON_", "OPENJARVIS_"))
    ]


def test_public_view_never_shows_the_address_or_folder(mgr):
    browser_mcp.set_enabled(True)
    b = mgr.open()
    view = mgr.list()[0]
    text = repr(view)
    assert str(b.port) not in text and str(b.profile) not in text
    assert set(view) == {
        "id",
        "started",
        "idle_seconds",
        "alive",
        "mode",
        "paused",
        "pause_reason",
        "persistent",
    }


def test_limit_of_browsers(tmp_path):
    browser_mcp.set_enabled(True)
    m = browser_host.BrowserManager(max_browsers=2)
    try:
        m.open()
        m.open()
        with pytest.raises(browser_host.BrowserError) as exc:
            m.open()
        assert exc.value.status == 409
    finally:
        m.close_all()


def test_close_stops_the_process_and_deletes_the_profile(mgr):
    browser_mcp.set_enabled(True)
    b = mgr.open()
    pid, profile = b.proc.pid, b.profile
    assert mgr.close(b.id) is True
    assert not _pid_alive(pid)
    assert not profile.exists()
    assert mgr.close(b.id) is False
    with pytest.raises(browser_host.BrowserError):
        mgr.get(b.id)


def test_idle_browsers_are_stopped_and_used_ones_are_kept(mgr):
    browser_mcp.set_enabled(True)
    old, fresh = mgr.open(), mgr.open()
    old.last_used -= 100
    assert mgr.reap(idle_seconds=50) == [old.id]
    assert not old.alive and fresh.alive
    mgr.get(fresh.id)  # using it keeps it alive
    assert mgr.reap(idle_seconds=50) == []


def test_a_crashed_browser_is_forgotten_and_its_folder_removed(mgr):
    browser_mcp.set_enabled(True)
    b = mgr.open()
    b.proc.kill()
    b.proc.wait()
    assert mgr.list() == []
    assert not b.profile.exists()


def test_close_all_leaves_no_process(mgr):
    browser_mcp.set_enabled(True)
    pids = [mgr.open().proc.pid for _ in range(2)]
    mgr.close_all()
    time.sleep(0.2)
    assert not any(_pid_alive(p) for p in pids)
    assert list(browser_host.run_dir().iterdir()) == []


def test_stale_profile_of_a_dead_server_is_cleaned(mgr):
    root = browser_host.run_dir()
    root.mkdir(parents=True)
    old = root / "p-stale"
    old.mkdir()
    (old / "pid").write_text("999999")
    other = root / "keepme.txt"
    other.write_text("not ours")
    assert browser_host.clean_stale_profiles() == 1
    assert not old.exists() and other.exists()


def test_a_reused_pid_is_not_killed(tmp_path):
    root = browser_host.run_dir()
    root.mkdir(parents=True)
    old = root / "p-stale"
    old.mkdir()
    (old / "pid").write_text(str(os.getpid()))  # this very test process
    browser_host.clean_stale_profiles()  # must not kill us
    assert not old.exists()


def test_start_that_never_answers_is_cleaned(tmp_path, monkeypatch):
    browser_mcp.set_enabled(True)
    exe = next((tmp_path / "pw").glob("chromium-*/chrome-linux*/chrome"))
    exe.write_text("#!/bin/sh\nsleep 30\n")
    monkeypatch.setattr(browser_host, "START_TIMEOUT", 0.5)
    m = browser_host.BrowserManager()
    with pytest.raises(browser_host.BrowserError) as exc:
        m.open()
    assert exc.value.status == 504
    assert list(browser_host.run_dir().iterdir()) == []


def test_start_that_exits_at_once_is_reported(tmp_path):
    browser_mcp.set_enabled(True)
    exe = next((tmp_path / "pw").glob("chromium-*/chrome-linux*/chrome"))
    exe.write_text("#!/bin/sh\nexit 3\n")
    with pytest.raises(browser_host.BrowserError):
        browser_host.BrowserManager().open()
    assert list(browser_host.run_dir().iterdir()) == []


# -- routes -------------------------------------------------------------------


def _app(bind_host="127.0.0.1"):
    app = FastAPI()
    app.include_router(create_browser_router())
    from openjarvis.server.browser_routes import install_browser_cleanup

    install_browser_cleanup(app)
    app.state.allowed_origins = [FRONTEND]
    if bind_host is not None:
        app.state.bind_host = bind_host
    return app


@pytest.fixture()
def api():
    app = _app()
    with TestClient(app, base_url="http://localhost:8010") as client:
        headers = {
            "origin": FRONTEND,
            "host": LOCAL_HOST,
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        yield app, client, headers
    browser_host.manager(app).close_all()


def test_routes_open_list_close(api):
    app, c, h = api
    browser_mcp.set_enabled(True)
    r = c.post("/v1/browser/open", headers=h)
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    assert "port" not in r.json() and "profile" not in r.json()
    assert c.get("/v1/browser/list", headers=h).json()["browsers"][0]["id"] == bid
    assert c.post("/v1/browser/close", headers=h, json={"id": bid}).json() == {
        "closed": True
    }
    assert c.get("/v1/browser/list", headers=h).json()["browsers"] == []


def test_routes_report_off_and_limit(api):
    app, c, h = api
    assert c.post("/v1/browser/open", headers=h).status_code == 409
    browser_mcp.set_enabled(True)
    for _ in range(browser_host.MAX_BROWSERS):
        assert c.post("/v1/browser/open", headers=h).status_code == 200
    assert c.post("/v1/browser/open", headers=h).status_code == 409


@pytest.mark.parametrize("path", ["/v1/browser/list"])
def test_routes_refuse_without_token_or_with_bad_origin(api, path):
    app, c, h = api
    no_token = {k: v for k, v in h.items() if k != wr.TOKEN_HEADER}
    assert c.get(path, headers=no_token).status_code == 403
    assert (
        c.get(path, headers={**h, "origin": "http://evil.example"}).status_code == 403
    )
    assert c.get(path, headers={**h, "host": "evil.example"}).status_code == 403
    assert c.get(path, headers={**h, wr.TOKEN_HEADER: "wrong"}).status_code == 403
    assert c.post("/v1/browser/open", headers=no_token).status_code == 403
    assert (
        c.post("/v1/browser/close", headers=no_token, json={"id": "x"}).status_code
        == 403
    )


def test_routes_refuse_a_server_open_to_the_network():
    app = _app(bind_host="0.0.0.0")
    with TestClient(app, base_url="http://localhost:8010") as c:
        h = {
            "origin": FRONTEND,
            "host": LOCAL_HOST,
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        assert c.post("/v1/browser/open", headers=h).status_code == 403


def test_server_shutdown_stops_every_browser():
    app = _app()
    browser_mcp.set_enabled(True)
    with TestClient(app, base_url="http://localhost:8010") as c:
        h = {
            "origin": FRONTEND,
            "host": LOCAL_HOST,
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        assert c.post("/v1/browser/open", headers=h).status_code == 200
        pid = next(iter(browser_host.manager(app)._browsers.values())).proc.pid
    time.sleep(0.2)
    assert not _pid_alive(pid)
