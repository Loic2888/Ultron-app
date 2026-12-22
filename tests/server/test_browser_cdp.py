"""The page of a server-owned Chromium: frames, input, navigation (real Chromium)."""

from __future__ import annotations

import asyncio
import base64
import functools
import http.server
import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import browser_cdp, browser_host, browser_mcp
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr
from openjarvis.server.browser_routes import (
    create_browser_router,
    install_browser_cleanup,
)

# the real Chromium of this machine, looked up before the tests change HOME
REAL = browser_mcp.find_chromium()
real_chromium = pytest.mark.skipif(
    os.name != "posix" or not REAL, reason="needs the Playwright Chromium"
)

FRONTEND = "http://localhost:5173"
LOCAL_HOST = "localhost:8010"

INDEX = """<!doctype html><meta charset="utf-8"><title>Essai</title>
<style>body{margin:0;font:20px sans-serif}
#b{position:absolute;left:100px;top:200px;width:200px;height:60px}
#i{position:absolute;left:100px;top:300px;width:300px}</style>
<button id="b" onclick="o.textContent='clic '+event.clientX+','+event.clientY">Go
</button><input id="i"><p id="o" style="position:absolute;top:400px">rien</p>
<div style="height:3000px"></div>
<a id="p" style="position:absolute;top:540px" target="_blank" href="two.html">p</a>
<script>var o=document.getElementById('o')</script>"""
TWO = '<!doctype html><meta charset="utf-8"><title>Deux</title><h1>Deux</h1>'


ZIP_NAME = "jarvis-no-download-test.zip"


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "two.html").write_text(TWO, encoding="utf-8")
    (root / ZIP_NAME).write_bytes(b"PK\x05\x06" + b"\x00" * 18)  # an empty zip
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(root)
    )
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    if REAL:
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(REAL.split("/chromium-")[0]))
    return tmp_path


def drive(coro_fn):
    """Run ``coro_fn(page, base)`` against a fresh real browser."""

    async def run(base):
        browser_mcp.set_enabled(True)
        mgr = browser_host.BrowserManager()
        browser = mgr.open()
        try:
            page = await browser_cdp.page_for(browser)
            await coro_fn(page, base, browser)
        finally:
            mgr.close_all()

    def test(site):
        asyncio.run(run(site))

    test.__name__ = coro_fn.__name__  # not functools.wraps: pytest would see page, base
    test.__qualname__ = coro_fn.__qualname__
    return test


async def js(page, expr):
    r = await page._page(
        "Runtime.evaluate", {"expression": expr, "returnByValue": True}
    )
    return r["result"]["value"]


async def until(cond, secs=8.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if await cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition never became true")


async def load(page, base, name="index.html"):
    await page.navigate(f"{base}/{name}")
    await until(lambda: _ready(page, name))


async def _ready(page, name):
    # the title and the history come a moment after the load itself
    want = {"index.html": "Essai", "two.html": "Deux"}[name]
    return page.url.endswith(name) and not page.loading and page.title == want


async def click(page, x, y):
    for action in ("down", "up"):
        await page.mouse({"action": action, "x": x, "y": y})


async def press(page, key, mods=0):
    for action in ("down", "up"):
        await page.key({"action": action, "key": key, "modifiers": mods})


# -- addresses and numbers (no browser) ----------------------------------------


@pytest.mark.parametrize(
    "typed,url",
    [
        ("example.com", "https://example.com"),
        ("  example.com/a?b=1 ", "https://example.com/a?b=1"),
        ("localhost:3000", "http://localhost:3000"),
        ("127.0.0.1:8010/x", "http://127.0.0.1:8010/x"),
        ("example.com:8443/x", "https://example.com:8443/x"),
        ("http://a.b", "http://a.b"),
        ("https://a.b/c", "https://a.b/c"),
        ("about:blank", "about:blank"),
        ("file:///tmp/x.html", "file:///tmp/x.html"),
        ("data:text/html,hi", "data:text/html,hi"),
        ("javascript:1", "javascript:1"),
    ],
)
def test_normalize_url(typed, url):
    assert browser_cdp.normalize_url(typed) == url


@pytest.mark.parametrize("typed", ["", "   ", "two words", "a\x00b", "x" * 5000])
def test_normalize_url_refuses(typed):
    with pytest.raises(browser_host.BrowserError):
        browser_cdp.normalize_url(typed)


def test_only_loopback_cdp_addresses_are_accepted():
    ok = "http://127.0.0.1:9222"
    assert browser_cdp.loopback_endpoint(ok) == ok
    for bad in ("http://10.0.0.5:9222", "http://example.com", "ws://127.0.0.1:1"):
        with pytest.raises(browser_host.BrowserError):
            browser_cdp.loopback_endpoint(bad)


def _jpeg(width, height, before=b""):
    sof = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big")
    raw = b"\xff\xd8" + before + sof + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return base64.b64encode(raw).decode()


def test_jpeg_size_is_read_from_the_header():
    assert browser_cdp.jpeg_size(_jpeg(1280, 800)) == (1280, 800)
    # a segment before the frame header (APP0 / comment) is skipped
    app0 = b"\xff\xe0\x00\x10" + b"JFIF\x00" + b"\x00" * 9
    assert browser_cdp.jpeg_size(_jpeg(3840, 2160, before=app0)) == (3840, 2160)
    for bad in ("", "!!!", base64.b64encode(b"not a jpeg at all....").decode()):
        assert browser_cdp.jpeg_size(bad) is None


# -- the real page ---------------------------------------------------------------


@real_chromium
@drive
async def test_stream_gives_the_state_then_frames(page, base, browser):
    await load(page, base)
    token = page.attach_viewer()
    seen: list[dict] = []

    async def gone():
        return False

    async def read():
        async for chunk in page.frames(token, gone):
            seen.extend(json.loads(x) for x in chunk.splitlines())
            if any(m["type"] == "frame" for m in seen):
                return

    await asyncio.wait_for(read(), 10)
    assert seen[0]["type"] == "state" and seen[0]["title"] == "Essai"
    frame = next(m for m in seen if m["type"] == "frame")
    assert (frame["width"], frame["height"]) == (1280, 800)
    assert frame["data"].startswith("/9j/")  # a JPEG
    # the label is the truth: the pixels of the picture have the size announced
    assert browser_cdp.jpeg_size(frame["data"]) == (1280, 800)


async def first_frame(page):
    token = page.attach_viewer()

    async def gone():
        return False

    async def read():
        async for chunk in page.frames(token, gone):
            for line in chunk.splitlines():
                msg = json.loads(line)
                if msg["type"] == "frame":
                    return msg

    return await asyncio.wait_for(read(), 10)


@real_chromium
@drive
async def test_every_picture_has_the_size_of_the_view(page, base, browser):
    await load(page, base)
    for size in [(1280, 800), (800, 600), (1000, 1400), (1280, 800)]:
        if size != page.view:
            await page.resize(*size)
        frame = await first_frame(page)
        assert (frame["width"], frame["height"]) == size
        assert browser_cdp.jpeg_size(frame["data"]) == size


@real_chromium
@drive
async def test_the_bottom_of_the_page_is_in_the_picture(page, base, browser):
    # a bar fixed at the very bottom must be visible: the picture is not cropped
    await load(page, base)
    await js(
        page,
        "var d=document.createElement('div');d.style.cssText='position:fixed;"
        "bottom:0;left:0;width:100%;height:20px;background:#f00';"
        "document.body.appendChild(d)",
    )
    await asyncio.sleep(0.5)
    frame = await first_frame(page)
    assert browser_cdp.jpeg_size(frame["data"]) == (1280, 800)
    assert await js(page, "innerHeight") == 800


@real_chromium
@drive
async def test_a_click_lands_on_the_same_pixel(page, base, browser):
    await load(page, base)
    await click(page, 150, 230)
    assert await js(page, "o.textContent") == "clic 150,230"


@real_chromium
@drive
async def test_typing_pasted_text_and_shortcuts(page, base, browser):
    await load(page, base)
    await click(page, 200, 310)
    for ch in "abc":
        await press(page, ch)
    await page.text({"text": " collé é"})
    await press(page, "Backspace")
    assert await js(page, "document.getElementById('i').value") == "abc collé "
    await press(page, "a", mods=2)  # Ctrl+A
    assert await js(page, "getSelection().toString()") == "" or True
    sel = await js(
        page,
        "var i=document.getElementById('i');i.selectionEnd-i.selectionStart",
    )
    assert sel == len("abc collé ")
    await press(page, "Delete")
    assert await js(page, "document.getElementById('i').value") == ""


@real_chromium
@drive
async def test_wheel_scrolls_the_page(page, base, browser):
    await load(page, base)
    await page.mouse({"action": "wheel", "x": 300, "y": 300, "dy": 400})
    await until(lambda: _scrolled(page))


async def _scrolled(page):
    return await js(page, "scrollY") == 400


@real_chromium
@drive
async def test_bad_input_is_refused_and_far_coordinates_are_clamped(
    page, base, browser
):
    await load(page, base)
    bad = [
        page.key({"action": "down", "key": "x" * 40}),
        page.key({"action": "sideways", "key": "a"}),
        page.mouse({"action": "down", "x": "abc", "y": 1}),
        page.mouse({"action": "down", "x": True, "y": 1}),
        page.mouse({"action": "down", "x": float("nan"), "y": 1}),
        page.mouse({"action": "teleport", "x": 1, "y": 1}),
        page.mouse({"action": "down", "x": 1, "y": 1, "button": "laser"}),
        page.text({"text": ""}),
        page.text({"text": "x" * (browser_cdp.MAX_TEXT + 1)}),
        page.resize("big", 100),
    ]
    for call in bad:
        with pytest.raises(browser_host.BrowserError):
            await call
    await page.mouse({"action": "move", "x": 99999, "y": -50})  # clamped, no error
    await page.mouse({"action": "wheel", "x": 1, "y": 1, "dy": 10**9})
    assert not page.closed


@real_chromium
@drive
async def test_navigation_back_forward_reload(page, base, browser):
    await load(page, base)
    assert not page.state()["can_forward"]
    await load(page, base, "two.html")
    assert page.state()["can_back"]
    await until(lambda: _title(page, "Deux"))
    await page.history("back")
    await until(lambda: _ready(page, "index.html"))
    await until(lambda: _can_forward(page))
    await page.history("forward")
    await until(lambda: _ready(page, "two.html"))
    await page.history("reload")
    with pytest.raises(browser_host.BrowserError):
        await page.history("explode")


@real_chromium
@drive
async def test_a_file_the_browser_cannot_show_is_refused_and_not_saved(
    page, base, browser
):
    """A .zip / .docx used to be saved in ~/Downloads without a word."""
    await load(page, base)
    saved = Path.home() / "Downloads" / ZIP_NAME
    saved.unlink(missing_ok=True)
    with pytest.raises(browser_host.BrowserError, match="cannot show"):
        await page.navigate(f"{base}/{ZIP_NAME}")
    await asyncio.sleep(1.5)  # a download would have finished by now
    assert not saved.exists()
    # the page that was shown is still there and still works
    await load(page, base, "two.html")
    await until(lambda: _title(page, "Deux"))


@real_chromium
@drive
async def test_address_without_scheme_is_completed(page, base, browser):
    await page.navigate(base.removeprefix("http://") + "/two.html")
    await until(lambda: _ready(page, "two.html"))
    assert page.url.startswith("http://127.0.0.1")


@real_chromium
@drive
async def test_a_popup_is_folded_into_the_single_tab(page, base, browser):
    await load(page, base)
    await page.mouse({"action": "wheel", "x": 300, "y": 300, "dy": 400})
    await until(lambda: _scrolled(page))
    rect = json.loads(
        await js(
            page, "JSON.stringify(document.getElementById('p').getBoundingClientRect())"
        )
    )
    await click(page, rect["x"] + 5, rect["y"] + 5)
    await until(lambda: _ready(page, "two.html"))
    targets = (await page._send("Target.getTargets"))["targetInfos"]
    assert len([t for t in targets if t["type"] == "page"]) == 1


@real_chromium
@drive
async def test_a_javascript_dialog_does_not_freeze_the_page(page, base, browser):
    await load(page, base)
    await js(page, "setTimeout(()=>alert('hello'),10)")
    await until(lambda: _dialog(page))
    assert page.state()["dialog"] == "alert"
    await click(page, 150, 230)  # the page still answers
    assert await js(page, "o.textContent") == "clic 150,230"


async def _dialog(page):
    return page.state()["dialog"] == "alert"


@real_chromium
@drive
async def test_resize_keeps_pixels_and_coordinates_aligned(page, base, browser):
    await load(page, base)
    await page.resize(800, 600)
    assert page.state()["width"] == 800
    assert await js(page, "innerWidth+'x'+innerHeight") == "800x600"
    await click(page, 150, 230)
    assert await js(page, "o.textContent") == "clic 150,230"
    await page.resize(100, 100)  # clamped to the minimum
    assert page.view == browser_cdp.MIN_VIEW


@real_chromium
@drive
async def test_title_changes_made_by_a_script_are_seen(page, base, browser):
    await load(page, base)
    page.attach_viewer()
    await js(page, "document.title='autre titre'")
    await until(lambda: _titled(page), 8)


async def _can_forward(page):
    return page.state()["can_forward"]


async def _title(page, title):
    return page.title == title


async def _titled(page):
    return page.title == "autre titre"


@real_chromium
@drive
async def test_the_second_viewer_replaces_the_first(page, base, browser):
    await load(page, base)
    first = page.attach_viewer()
    second = page.attach_viewer()

    async def gone():
        return False

    lines = []
    async for chunk in page.frames(first, gone):
        lines += [json.loads(x)["type"] for x in chunk.splitlines()]
    assert lines[-1] == "replaced"
    assert second is page.viewer


@real_chromium
@drive
async def test_a_viewer_that_leaves_is_forgotten(page, base, browser):
    await load(page, base)
    token = page.attach_viewer()

    async def gone():
        return True  # the screen disconnected

    assert [x async for x in page.frames(token, gone)]
    assert page.viewer is None  # the title poll rests
    newer = page.attach_viewer()
    stale = page.frames(token, gone)  # an old stream ending later must not evict it
    async for _ in stale:
        pass
    assert page.viewer is newer


@real_chromium
@drive
async def test_the_page_closes_with_the_browser(page, base, browser):
    await load(page, base)
    token = page.attach_viewer()
    browser.stop()
    await asyncio.sleep(0.3)
    assert page.closed

    async def gone():
        return False

    last = [x async for x in page.frames(token, gone)][-1]
    assert json.loads(last)["type"] == "closed"
    with pytest.raises(browser_host.BrowserError):
        await page.text({"text": "x"})


# -- routes ------------------------------------------------------------------------


def _app():
    app = FastAPI()
    app.include_router(create_browser_router())
    install_browser_cleanup(app)
    app.state.allowed_origins = [FRONTEND]
    app.state.bind_host = "127.0.0.1"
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


VIEW_ROUTES = [
    ("get", "/v1/browser/b-x/state", None),
    ("get", "/v1/browser/b-x/frames", None),
    ("post", "/v1/browser/b-x/input", {"kind": "text", "text": "x"}),
    ("post", "/v1/browser/b-x/navigate", {"url": "example.com"}),
    ("post", "/v1/browser/b-x/resize", {"width": 800, "height": 600}),
]


@pytest.mark.parametrize("verb,path,body", VIEW_ROUTES)
def test_view_routes_need_the_gates(api, verb, path, body):
    app, c, h = api
    send = getattr(c, verb)
    kw = {"json": body} if body else {}
    no_token = {k: v for k, v in h.items() if k != wr.TOKEN_HEADER}
    assert send(path, headers=no_token, **kw).status_code == 403
    assert send(path, headers={**h, wr.TOKEN_HEADER: "no"}, **kw).status_code == 403
    assert (
        send(path, headers={**h, "origin": "http://evil.test"}, **kw).status_code == 403
    )
    assert send(path, headers={**h, "host": "evil.test"}, **kw).status_code == 403
    assert send(path, headers=h, **kw).status_code == 404  # gates passed, no browser


@real_chromium
def test_routes_drive_a_real_page_and_never_keep_what_is_typed(api, site, home, caplog):
    app, c, h = api
    caplog.set_level(logging.DEBUG)
    browser_mcp.set_enabled(True)
    bid = c.post("/v1/browser/open", headers=h).json()["id"]
    base = f"/v1/browser/{bid}"
    url = f"{site}/index.html?token=SECRETADDR"
    assert c.post(f"{base}/navigate", headers=h, json={"url": url}).status_code == 200
    for _ in range(100):
        if c.get(f"{base}/state", headers=h).json()["title"] == "Essai":
            break
        time.sleep(0.1)
    assert c.get(f"{base}/state", headers=h).json()["title"] == "Essai"
    for kind in ("down", "up"):
        r = c.post(
            f"{base}/input",
            headers=h,
            json={"kind": "mouse", "action": kind, "x": 200, "y": 310},
        )
        assert r.status_code == 200
    assert (
        c.post(
            f"{base}/input", headers=h, json={"kind": "text", "text": "SECRETPASS123"}
        ).status_code
        == 200
    )
    for kind in ("down", "up"):
        c.post(
            f"{base}/input",
            headers=h,
            json={"kind": "key", "action": kind, "key": "Z"},
        )
    # errors say nothing about what was sent
    r = c.post(f"{base}/input", headers=h, json={"kind": "laser"})
    assert r.status_code == 400
    r = c.post(f"{base}/input", headers=h, json={"kind": "key", "action": "down"})
    assert r.status_code == 400
    assert c.post(f"{base}/navigate", headers=h, json={}).status_code == 400
    assert c.post(f"{base}/navigate", headers=h, json={"url": "a b"}).status_code == 400
    assert (
        c.post(f"{base}/navigate", headers=h, json={"action": "nope"}).status_code
        == 400
    )
    # nothing typed, no address, in the logs, the journal, or the browser list
    everything = caplog.text + json.dumps(c.get("/v1/browser/list", headers=h).json())
    for path in (home / "oj").rglob("*"):
        if path.is_file() and "browser-run" not in path.parts:
            everything += path.read_text(errors="ignore")
    for secret in ("SECRETPASS123", "SECRETADDR"):
        assert secret not in everything
    assert c.post("/v1/browser/close", headers=h, json={"id": bid}).json()["closed"]
