"""The kept profile of the Browser tab: off by default, private, never deleted by us."""

from __future__ import annotations

import asyncio
import functools
import http.server
import os
import stat
import sys
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import browser_cdp, browser_host, browser_mcp
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr
from openjarvis.server.browser_routes import create_browser_router

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX only")
REAL = browser_mcp.find_chromium()  # looked up before the tests change HOME
real_chromium = pytest.mark.skipif(
    os.name != "posix" or not REAL, reason="needs the Playwright Chromium"
)

# A stand-in for Chromium: serves /json/version, writes DevToolsActivePort, waits.
FAKE = """#!{python}
import http.server, os, sys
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
open(os.path.join(profile, "SingletonLock"), "w").write("held")
open(os.path.join(profile, "Cookies"), "w").write("kept sign-ins")
srv.serve_forever()
"""


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    return tmp_path


@pytest.fixture()
def fake(home, monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(home / "pw"))
    exe = home / "pw" / "chromium-1234" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text(FAKE.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(browser_mcp.shutil, "which", lambda name: "/usr/bin/npx")
    monkeypatch.setattr(browser_host, "START_TIMEOUT", 10.0)
    browser_mcp.set_enabled(True)
    mgr = browser_host.BrowserManager()
    yield mgr
    mgr.close_all()


# -- the switch --------------------------------------------------------------


def test_the_profile_is_throwaway_unless_the_owner_says_otherwise(home):
    assert browser_mcp.profile_persistent() is False
    browser_mcp.set_profile_persistent(True)
    assert browser_mcp.profile_persistent() is True
    # the two switches do not erase each other
    browser_mcp.set_enabled(True)
    assert browser_mcp.profile_persistent() is True and browser_mcp.is_enabled()
    browser_mcp.set_enabled(False)
    assert browser_mcp.profile_persistent() is True and not browser_mcp.is_enabled()
    browser_mcp.set_profile_persistent(False)
    assert browser_mcp.profile_persistent() is False and not browser_mcp.is_enabled()


@pytest.mark.parametrize(
    "raw", ["", "nope", "[]", '{"persistent_profile": "yes"}', "null"]
)
def test_an_unreadable_or_odd_file_means_throwaway(home, raw):
    path = browser_mcp.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw)
    assert browser_mcp.profile_persistent() is False


# -- the kept profile --------------------------------------------------------


@posix_only
def test_a_throwaway_browser_still_leaves_nothing(fake):
    b = fake.open()
    assert b.persistent is False and b.public()["persistent"] is False
    assert browser_host.run_dir() in b.profile.parents
    fake.close(b.id)
    assert not b.profile.exists() and not browser_host.persistent_dir().exists()


@posix_only
def test_a_kept_profile_is_private_dedicated_and_survives_the_browser(fake, home):
    browser_mcp.set_profile_persistent(True)
    b = fake.open()
    prof = browser_host.persistent_dir()
    assert b.persistent and b.public()["persistent"] is True
    assert b.profile == prof and prof.parent == home / "oj"  # never the user's Chrome
    assert stat.S_IMODE(os.stat(prof).st_mode) == 0o700
    assert (prof / "Cookies").read_text() == "kept sign-ins"
    # the control file does not live in the profile: it must vanish with the browser
    assert prof not in b.control_file.parents and b.control_file.exists()
    assert stat.S_IMODE(os.stat(b.control_file).st_mode) == 0o600
    control = b.control_file
    fake.close(b.id)
    assert prof.is_dir() and (prof / "Cookies").read_text() == "kept sign-ins"
    assert (
        not control.exists()
    )  # no file = the window is paused, even for a kept profile
    for leftover in ("pid", "DevToolsActivePort", "SingletonLock"):
        assert not (prof / leftover).exists()
    again = fake.open()  # and the next browser finds its sign-ins
    assert again.profile == prof and (prof / "Cookies").exists()


@posix_only
def test_one_browser_at_a_time_while_the_sign_ins_are_kept(fake):
    browser_mcp.set_profile_persistent(True)
    first = fake.open()
    with pytest.raises(browser_host.BrowserError) as exc:
        fake.open()
    assert exc.value.status == 409 and "One browser at a time" in str(exc.value)
    fake.close(first.id)
    assert fake.open().persistent  # free again


@posix_only
@pytest.mark.parametrize("how", ["close", "reap", "close_all"])
def test_a_kept_browser_that_is_still_quitting_still_holds_the_profile(
    fake, monkeypatch, how
):
    """While it saves the sign-ins nothing may start on, or clear, the folder."""
    import threading
    import time

    started, release = threading.Event(), threading.Event()

    def slow(browser):
        started.set()
        release.wait(10)

    monkeypatch.setattr(browser_host, "_close_gently", slow)
    browser_mcp.set_profile_persistent(True)
    b = fake.open()
    stop = {
        "close": lambda: fake.close(b.id),
        "reap": lambda: fake.reap(idle_seconds=-1),
        "close_all": fake.close_all,
    }[how]
    closer = threading.Thread(target=stop)
    closer.start()
    try:
        assert started.wait(5)
        with pytest.raises(browser_host.BrowserError) as again:
            fake.open()
        assert again.value.status == 409
        with pytest.raises(browser_host.BrowserError) as wipe:
            fake.clear_profile()
        assert wipe.value.status == 409 and "Close the browser" in str(wipe.value)
        assert browser_host.persistent_dir().is_dir()  # nothing moved, nothing killed
        assert b.alive  # the first one was not shot by a second start
    finally:
        release.set()
        closer.join(10)
    assert not b.alive
    time.sleep(0.1)
    assert fake._closing == set()
    assert fake.open().persistent  # and now the next one may start


@posix_only
def test_a_throwaway_browser_that_is_quitting_blocks_nothing(fake, monkeypatch):
    import threading

    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(
        browser_host, "_close_gently", lambda b: (started.set(), release.wait(5))
    )
    b = fake.open()  # throwaway: no gentle quit, no lock on a shared folder
    fake.close(b.id)
    assert not started.is_set() and fake._closing == set()
    assert fake.open().alive
    release.set()


@posix_only
def test_a_browser_left_by_a_crash_is_released_before_the_next_start(fake):
    prof = browser_host.persistent_dir()
    prof.mkdir(parents=True)
    (prof / "pid").write_text(str(os.getpid()))  # a pid that is not a browser of ours
    for name in browser_host.SINGLETONS:
        (prof / name).write_text("stale")
    browser_mcp.set_profile_persistent(True)
    b = fake.open()  # must neither kill this test nor trip on the stale locks
    assert b.alive
    assert (prof / "pid").read_text() == str(b.proc.pid)


@posix_only
def test_stale_control_files_of_a_dead_server_are_swept(fake):
    run = browser_host.run_dir()
    run.mkdir(parents=True)
    (run / "b-0123456789ab.control.json").write_text("{}")
    (run / "notes.txt").write_text("not ours")
    browser_host.clean_stale_profiles()
    assert not (run / "b-0123456789ab.control.json").exists()
    assert (run / "notes.txt").exists()


# -- clearing it -------------------------------------------------------------


@posix_only
def test_clearing_moves_the_profile_to_the_trash_and_never_deletes(fake, home):
    browser_mcp.set_profile_persistent(True)
    b = fake.open()
    with pytest.raises(browser_host.BrowserError) as exc:
        fake.clear_profile()  # a browser uses it
    assert exc.value.status == 409
    fake.close(b.id)
    moved = fake.clear_profile()
    assert moved.startswith(str(home / ".jarvis-trash")) and moved.endswith(
        "browser-profile"
    )
    assert moved and os.path.isfile(os.path.join(moved, "Cookies"))  # recoverable
    assert not browser_host.persistent_dir().exists()
    with pytest.raises(browser_host.BrowserError) as gone:
        fake.clear_profile()
    assert gone.value.status == 404


@posix_only
def test_two_clearings_in_one_second_do_not_overwrite_each_other(fake, home):
    first = browser_host.persistent_dir()
    first.mkdir(parents=True)
    (first / "a").write_text("1")
    one = fake.clear_profile()
    first.mkdir(parents=True)
    (first / "b").write_text("2")
    two = fake.clear_profile()
    assert one != two and os.path.exists(os.path.join(one, "a"))
    assert os.path.exists(os.path.join(two, "b"))


def test_the_profile_report_for_settings(home):
    assert browser_host.profile_info() == {"exists": False, "files": 0, "mb": 0.0}
    prof = browser_host.persistent_dir()
    (prof / "Default").mkdir(parents=True)
    (prof / "Default" / "Cookies").write_bytes(b"x" * 2_500_000)
    (prof / "Local State").write_bytes(b"y" * 500_000)
    info = browser_host.profile_info()
    assert info["exists"] and info["files"] == 2 and info["mb"] == 3.0


# -- the routes --------------------------------------------------------------


def _client():
    app = FastAPI()
    app.include_router(create_browser_router())
    app.state.allowed_origins = ["http://localhost:5173"]
    app.state.bind_host = "127.0.0.1"
    client = TestClient(app, base_url="http://localhost:8010")
    headers = {
        "origin": "http://localhost:5173",
        "host": "localhost:8010",
        wr.TOKEN_HEADER: tr.get_terminal_token(app),
    }
    return app, client, headers


def test_settings_route_changes_each_switch_alone(home):
    app, c, h = _client()
    first = c.get("/v1/browser/settings", headers=h).json()
    assert first["persistent_profile"] is False and first["profile"]["exists"] is False
    assert c.put("/v1/browser/settings", headers=h, json={}).status_code == 400
    res = c.put(
        "/v1/browser/settings", headers=h, json={"persistent_profile": True}
    ).json()
    assert res["persistent_profile"] is True and res["enabled"] is False
    res = c.put("/v1/browser/settings", headers=h, json={"enabled": True}).json()
    assert res["persistent_profile"] is True and res["enabled"] is True  # kept
    res = c.put(
        "/v1/browser/settings", headers=h, json={"persistent_profile": False}
    ).json()
    assert res["persistent_profile"] is False and res["enabled"] is True


def test_clearing_needs_a_prepared_one_shot_token(home):
    app, c, h = _client()
    prof = browser_host.persistent_dir()
    prof.mkdir(parents=True)
    (prof / "Cookies").write_text("sign-ins")
    assert (
        c.post("/v1/browser/profile/clear", headers=h, json={"token": ""}).status_code
        == 403
    )
    assert (
        c.post(
            "/v1/browser/profile/clear", headers=h, json={"token": "guess"}
        ).status_code
        == 403
    )
    assert prof.exists()  # nothing happened
    prepared = c.post("/v1/browser/profile/prepare-clear", headers=h).json()
    assert prepared["summary"]["files"] == 1 and prepared["expires_in"] > 0
    res = c.post(
        "/v1/browser/profile/clear", headers=h, json={"token": prepared["token"]}
    )
    assert res.status_code == 200 and not prof.exists()
    moved = os.path.expanduser(res.json()["moved_to"])
    assert res.json()["moved_to"].startswith("~/.jarvis-trash/")
    assert str(home) not in res.json()["moved_to"]  # no path of the home folder
    assert os.path.isfile(os.path.join(moved, "Cookies"))
    # the token was for one clearing
    prof.mkdir(parents=True)
    again = c.post(
        "/v1/browser/profile/clear", headers=h, json={"token": prepared["token"]}
    )
    assert again.status_code == 403 and prof.exists()


def test_nothing_to_clear_is_said_plainly(home):
    app, c, h = _client()
    assert c.post("/v1/browser/profile/prepare-clear", headers=h).status_code == 404


@posix_only
def test_clearing_is_refused_while_a_browser_uses_the_profile(fake):
    app, c, h = _client()
    browser_mcp.set_profile_persistent(True)
    bid = c.post("/v1/browser/open", headers=h).json()["id"]
    try:
        token = c.post("/v1/browser/profile/prepare-clear", headers=h).json()["token"]
        res = c.post("/v1/browser/profile/clear", headers=h, json={"token": token})
        assert res.status_code == 409 and "Close the browser" in res.json()["detail"]
        assert browser_host.persistent_dir().exists()
    finally:
        c.post("/v1/browser/close", headers=h, json={"id": bid})
        browser_host.manager(app).close_all()


def test_the_profile_routes_need_the_gates(home):
    app, c, h = _client()
    bare = {k: v for k, v in h.items() if k != wr.TOKEN_HEADER}
    assert c.post("/v1/browser/profile/prepare-clear", headers=bare).status_code == 403
    assert (
        c.post(
            "/v1/browser/profile/clear", headers=bare, json={"token": "x"}
        ).status_code
        == 403
    )
    assert (
        c.put("/v1/browser/settings", headers=bare, json={"enabled": True}).status_code
        == 403
    )


# -- what a kept profile really keeps (real Chromium) ------------------------


def _serve(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text("<!doctype html><title>t</title><p>x</p>")
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(root)
    )
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def _cookie_after(mgr, base, write):
    browser = mgr.open()
    try:
        page = await browser_cdp.page_for(browser)
        await page.navigate(f"{base}/index.html")
        for _ in range(100):
            if page.title == "t" and not page.loading:
                break
            await asyncio.sleep(0.05)
        if write:
            await page.evaluate(
                "() => { document.cookie = 'k=v; max-age=3600'; return 1 }"
            )
        return await page.evaluate("() => document.cookie")
    finally:
        mgr.close(browser.id)


@real_chromium
@pytest.mark.parametrize("keep", [True, False])
def test_a_kept_profile_keeps_a_cookie_and_a_throwaway_one_does_not(
    home, monkeypatch, keep
):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", REAL.split("/chromium-")[0])
    server = _serve(home)
    base = f"http://127.0.0.1:{server.server_port}"
    browser_mcp.set_enabled(True)
    browser_mcp.set_profile_persistent(keep)
    mgr = browser_host.BrowserManager()
    try:
        assert asyncio.run(_cookie_after(mgr, base, write=True)) == "k=v"
        again = asyncio.run(_cookie_after(mgr, base, write=False))
        assert again == ("k=v" if keep else "")
    finally:
        mgr.close_all()
        server.shutdown()
    assert browser_host.persistent_dir().is_dir() is keep
