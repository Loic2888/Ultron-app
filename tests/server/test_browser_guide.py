"""The visual guide: pointing at the page, what the user does, the secret watch."""

from __future__ import annotations

import asyncio
import functools
import http.server
import inspect
import json
import os
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import (
    browser_cdp,
    browser_guide,
    browser_guide_mcp,
    browser_host,
    browser_mcp,
)
from openjarvis.server import claude_routes as cr
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr
from openjarvis.server.browser_guide_routes import create_browser_guide_router
from openjarvis.server.browser_routes import create_browser_router

REAL = browser_mcp.find_chromium()  # looked up before the tests change HOME
real_chromium = pytest.mark.skipif(
    os.name != "posix" or not REAL, reason="needs the Playwright Chromium"
)

PAGE = """<!doctype html><meta charset="utf-8"><title>Essai</title>
<style>body{margin:0;font:20px sans-serif}
#b{position:absolute;left:100px;top:200px;width:200px;height:60px}
#c{position:absolute;left:100px;top:300px;width:200px;height:60px}
#i{position:absolute;left:400px;top:200px;width:200px}
#far{position:absolute;left:100px;top:2500px;width:200px;height:60px}</style>
<button id="b" onclick="document.title='b'">Create key</button>
<button id="c" onclick="document.title='c'">Confirm</button>
<input id="i" placeholder="Name"><button id="far">Way down</button>
<div style="height:3200px"></div>"""
SECRET_PAGE = """<!doctype html><meta charset="utf-8"><title>Login</title>
<input id="user" style="position:absolute;left:100px;top:100px;width:200px">
<input id="pw" type="password"
  style="position:absolute;left:100px;top:200px;width:200px">"""
KEY = "sk-" + "ant-api03-" + "Zq8" * 14  # looks like an API key, is not one
KEY_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Key</title>'
    f"<p>Your new key:</p><code>{KEY}</code>"
)
DOC_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Docs</title>'
    "<p>Set your api key: &lt;your key&gt; and your token=changeme in the file.</p>"
)
INPUT_KEY_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Save it</title>'
    f'<input readonly value="{KEY}">'
)
TEXTAREA_KEY_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Save it</title>'
    f"<textarea readonly>{KEY}</textarea>"
)
SHADOW_KEY_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Save it</title><div id="h"></div>'
    f"<script>document.getElementById('h').attachShadow({{mode:'open'}}).innerHTML="
    f"'<code>{KEY}</code>'</script>"
)
EDITABLE_PAGE = (
    '<!doctype html><meta charset="utf-8"><title>Notes</title>'
    '<div id="e" contenteditable role="textbox" '
    'style="position:absolute;left:100px;top:100px;width:300px;height:60px">'
    "my private note typed</div>"
)
TWO = '<!doctype html><meta charset="utf-8"><title>Deux</title><h1>Deux</h1>'


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("HOME", str(tmp_path))
    if REAL:
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", REAL.split("/chromium-")[0])
    return tmp_path


@pytest.fixture()
def site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    for name, html in {
        "index.html": PAGE,
        "secret.html": SECRET_PAGE,
        "key.html": KEY_PAGE,
        "docs.html": DOC_PAGE,
        "inputkey.html": INPUT_KEY_PAGE,
        "textareakey.html": TEXTAREA_KEY_PAGE,
        "shadowkey.html": SHADOW_KEY_PAGE,
        "editable.html": EDITABLE_PAGE,
        "two.html": TWO,
    }.items():
        (root / name).write_text(html, encoding="utf-8")
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(root)
    )
    handler.log_message = lambda *a, **k: None  # type: ignore[attr-defined]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def drive(coro_fn):
    """Run ``coro_fn(page, base, browser)`` against a fresh real browser."""

    async def run(base, body):
        browser_mcp.set_enabled(True)
        mgr = browser_host.BrowserManager()
        browser = mgr.open()
        try:
            page = await browser_cdp.page_for(browser)
            await body(page, base, browser)
        finally:
            mgr.close_all()

    wants_patch = "monkeypatch" in inspect.signature(coro_fn).parameters

    def test(site, monkeypatch):
        async def go(base):
            if wants_patch:
                coro_fn_bound = functools.partial(coro_fn, monkeypatch=monkeypatch)
            else:
                coro_fn_bound = coro_fn
            await run(base, coro_fn_bound)

        asyncio.run(go(site))

    test.__name__ = coro_fn.__name__
    test.__qualname__ = coro_fn.__qualname__
    return test


async def until(cond, secs=8.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if await cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition never became true")


async def load(page, base, name="index.html"):
    await page.navigate(f"{base}/{name}")
    await until(lambda: _loaded(page, name))
    await page.guide.wait(0)  # forget the events of the load


async def _loaded(page, name):
    return page.url.endswith(name) and not page.loading and bool(page.title)


async def click(page, x, y):
    for action in ("down", "up"):
        await page.mouse({"action": action, "x": x, "y": y})


def near(rect, x, y, w, h, tol=2):
    return all(abs(rect[k] - v) <= tol for k, v in zip("xywh", (x, y, w, h)))


async def js(page, expr):
    r = await page._page(
        "Runtime.evaluate", {"expression": expr, "returnByValue": True}
    )
    return r["result"].get("value")


# -- steps and reports (no browser) ----------------------------------------


def test_when_several_targets_are_given_the_most_exact_one_wins():
    both = browser_guide.parse_steps(
        {"box": [1, 2, 3, 4], "selector": "#a", "name": "Go", "text": "x"}
    )
    assert both == [{"text": "x", "shape": "circle", "box": [1.0, 2.0, 3.0, 4.0]}]
    sel = browser_guide.parse_steps({"selector": "#a", "name": "Go", "text": "x"})
    assert sel[0]["selector"] == "#a" and "name" not in sel[0]
    assert "box, a selector or a name" in str(
        pytest.raises(
            browser_host.BrowserError, browser_guide.parse_steps, {"text": "t"}
        ).value
    )


def test_a_flat_call_is_one_step_and_a_list_is_many():
    flat = browser_guide.parse_steps({"box": [1, 2, 30, 40], "text": " Click   here "})
    assert flat == [
        {"text": "Click here", "shape": "circle", "box": [1.0, 2.0, 30.0, 40.0]}
    ]
    many = browser_guide.parse_steps(
        {
            "steps": [
                {"selector": "#a", "text": "one", "shape": "arrow"},
                {"name": "Save", "text": "two"},
            ]
        }
    )
    assert [s["text"] for s in many] == ["one", "two"]
    assert many[0]["shape"] == "arrow" and many[1]["name"] == "Save"


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"steps": []},
        {"steps": "nope"},
        {"steps": [{"text": "x", "box": [1, 2, 3, 4]}] * 6},  # too many
        {"text": "no target"},
        {"box": [1, 2, 3, 4]},  # no text
        {"box": [1, 2, 3], "text": "x"},
        {"box": [1, 2, 0, 4], "text": "x"},
        {"box": [1, 2, True, 4], "text": "x"},
        {"box": [1, 2, "3", 4], "text": "x"},
        {"box": [1, 2, float("nan"), 4], "text": "x"},
        {"box": [1, 2, 10**9, 4], "text": "x"},
        {"selector": "", "text": "x"},
        {"selector": "a" * 301, "text": "x"},
        {"name": "n" * 121, "text": "x"},
        {"name": "ok", "text": "t" * 241},
        {"name": "ok", "text": "x", "shape": "star"},
        {"steps": [1]},
    ],
)
def test_bad_steps_are_refused(args):
    with pytest.raises(browser_host.BrowserError):
        browser_guide.parse_steps(args)


def test_the_report_for_the_ai_is_short_and_has_no_values():
    d = browser_guide.describe_events
    assert "has not clicked" in d([])
    text = d(
        [{"kind": "clicked_target", "step": 1, "of": 2, "element": 'button "Create"'}],
        "https://x.test/a",
        "A",
    )
    assert 'button "Create"' in text and "step 1 of 2" in text
    assert 'The page is now: https://x.test/a ("A").' in text
    assert "something else" in d([{"kind": "clicked_elsewhere", "element": "a link"}])
    assert "closed the highlight" in d([{"kind": "dismissed"}])
    assert "All the steps are done" in d([{"kind": "done"}])
    # nothing about the page when the browser is closed to the AI
    for kind in ("secret", "paused"):
        report = d([{"kind": kind}], "https://x.test/key", "Your key")
        assert "x.test" not in report and "Your key" not in report


@pytest.mark.parametrize(
    "text",
    [
        "sk_" + "live_" + "Ab1Cd2Ef3Gh4Ij5Kl6",  # Stripe
        "hf_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0",  # Hugging Face
        "sk-ant-api03-" + "Ab1" * 12,
        "key AKIA" + "ABCDEFGH12345678",
        "ghp_" + "a1B2" * 9,
        "xoxb-1234-abcdef",
        "Authorization: Bearer " + "abcdefghij" * 3,
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij1234567890",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----",
        "https://user:hunter2@host.example/repo.git",
    ],
)
def test_keys_are_recognised_by_their_shape(text):
    assert browser_guide.has_secret(f"Here it is: {text} keep it safe")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Create a new API key to use the API.",
        "Set your api key: <your key> and token=changeme in the file.",
        "The sky-high prices of sk-8 shoes",
        "ghp_short",
    ],
)
def test_talking_about_keys_is_not_showing_one(text):
    assert not browser_guide.has_secret(text)


# -- the guide on a real page ----------------------------------------------


@real_chromium
@drive
async def test_point_at_a_box_and_follow_the_element_while_the_page_scrolls(
    page, base, browser
):
    await load(page, base)
    await page.guide.start(
        browser_guide.parse_steps({"box": [100, 200, 200, 60], "text": "Create it"})
    )
    view = page.guide.view()
    assert view["total"] == 1 and view["index"] == 0 and view["text"] == "Create it"
    assert near(view["rect"], 100, 200, 200, 60) and not view["offscreen"]
    version = page.guide.version
    await page.mouse({"action": "wheel", "x": 700, "y": 700, "dy": 120})
    await until(lambda: _scrolled(page, 120))
    await page.guide.refresh()
    assert near(page.guide.view()["rect"], 100, 80, 200, 60)  # it moved with the page
    assert page.guide.version > version  # the screen is told


async def _scrolled(page, y):
    return await js(page, "scrollY") == y


@real_chromium
@drive
async def test_point_at_a_name_a_selector_and_scroll_it_into_view(page, base, browser):
    await load(page, base)
    await page.guide.start(browser_guide.parse_steps({"name": "confirm", "text": "t"}))
    assert near(page.guide.view()["rect"], 100, 300, 200, 60)  # case does not matter
    await page.guide.start(browser_guide.parse_steps({"selector": "#i", "text": "t"}))
    assert near(
        page.guide.view()["rect"], 400, 200, 208, page.guide.view()["rect"]["h"]
    )
    # far down the page: it is scrolled into view, not reported as off screen
    await page.guide.start(browser_guide.parse_steps({"name": "Way down", "text": "t"}))
    assert await js(page, "scrollY") > 1000
    assert not page.guide.view()["offscreen"]
    assert 0 <= page.guide.view()["rect"]["y"] < 800


@real_chromium
@drive
async def test_nothing_found_and_bad_selectors_say_which_step(page, base, browser):
    await load(page, base)
    steps = browser_guide.parse_steps(
        {
            "steps": [
                {"name": "Create key", "text": "a"},
                {"name": "No such thing", "text": "b"},
            ]
        }
    )
    with pytest.raises(browser_host.BrowserError, match="Step 2"):
        await page.guide.start(steps)
    assert page.guide.view() is None  # nothing was half shown
    with pytest.raises(browser_host.BrowserError, match="selector is not valid"):
        await page.guide.start(
            browser_guide.parse_steps({"selector": "##", "text": "a"})
        )
    # a box over nothing in particular still works (it stays where it is)
    await page.guide.start(
        browser_guide.parse_steps({"box": [700, 600, 50, 50], "text": "a"})
    )
    assert near(page.guide.view()["rect"], 700, 600, 50, 50)


@real_chromium
@drive
async def test_clicking_the_target_goes_to_the_next_step_then_ends(page, base, browser):
    await load(page, base)
    steps = browser_guide.parse_steps(
        {
            "steps": [
                {"name": "Create key", "text": "first"},
                {"name": "Confirm", "text": "second"},
            ]
        }
    )
    await page.guide.start(steps)
    await click(page, 150, 230)  # on the first button
    assert await js(page, "document.title") == "b"  # the click reached the page too
    assert page.guide.view()["index"] == 1 and page.guide.view()["text"] == "second"
    await click(page, 150, 330)
    assert page.guide.view() is None  # done
    events = await page.guide.wait(0)
    assert [e["kind"] for e in events] == ["clicked_target", "clicked_target", "done"]
    assert events[0]["element"] == 'button "Create key"' and events[1]["step"] == 2


@real_chromium
@drive
async def test_clicks_elsewhere_are_reported_without_values(page, base, browser):
    await load(page, base)
    await page.guide.start(
        browser_guide.parse_steps({"name": "Create key", "text": "x"})
    )
    await click(page, 450, 210)  # the text field
    await click(page, 900, 700)  # nothing in particular
    events = await page.guide.wait(0)
    assert [e["kind"] for e in events] == ["clicked_elsewhere"] * 2
    assert events[0]["element"] == "a text field"
    assert page.guide.view() is not None  # the guide stays


@real_chromium
@drive
async def test_a_password_field_is_never_described_by_its_value(page, base, browser):
    await load(page, base, "secret.html")
    await click(page, 150, 210)
    events = await page.guide.wait(0)
    assert events[0]["element"] == "a password field"


@real_chromium
@drive
async def test_wait_returns_at_once_when_something_happened_and_times_out_otherwise(
    page, base, browser
):
    await load(page, base)
    start = time.monotonic()
    assert await page.guide.wait(0.3) == []
    assert 0.25 <= time.monotonic() - start < 2
    await click(page, 900, 700)
    start = time.monotonic()
    assert len(await page.guide.wait(30)) == 1
    assert time.monotonic() - start < 2
    assert await page.guide.wait(0) == []  # events are handed over once
    # the wait is capped
    waiter = asyncio.ensure_future(page.guide.wait(10_000))
    await asyncio.sleep(0.2)
    assert not waiter.done()
    await click(page, 900, 700)
    assert len(await asyncio.wait_for(waiter, 5)) == 1


@real_chromium
@drive
async def test_a_page_change_removes_the_ring_and_is_reported(page, base, browser):
    await load(page, base)
    await page.guide.start(
        browser_guide.parse_steps({"name": "Create key", "text": "x"})
    )
    await page.navigate(f"{base}/two.html")
    await until(lambda: _loaded(page, "two.html"))
    assert page.guide.view() is None
    kinds = [e["kind"] for e in await page.guide.wait(0)]
    assert "navigated" in kinds


@real_chromium
@drive
async def test_the_user_can_close_the_bubble_or_skip_a_step(page, base, browser):
    await load(page, base)
    two = browser_guide.parse_steps(
        {
            "steps": [
                {"name": "Create key", "text": "a"},
                {"name": "Confirm", "text": "b"},
            ]
        }
    )
    await page.guide.start(two)
    await page.guide.skip()
    assert page.guide.view()["index"] == 1
    await page.guide.skip()  # past the last step: done
    assert page.guide.view() is None
    assert [e["kind"] for e in await page.guide.wait(0)] == ["skipped", "done"]
    await page.guide.start(two)
    await page.guide.dismiss()
    assert page.guide.view() is None
    assert [e["kind"] for e in await page.guide.wait(0)] == ["dismissed"]


@real_chromium
@drive
async def test_an_element_that_vanishes_ends_the_guide(page, base, browser):
    await load(page, base)
    await page.guide.start(
        browser_guide.parse_steps({"name": "Create key", "text": "x"})
    )
    await js(page, "document.getElementById('b').remove()")
    await page.guide.refresh()
    assert page.guide.view() is None
    assert [e["kind"] for e in await page.guide.wait(0)] == ["target_gone"]


@real_chromium
@drive
async def test_a_guide_line_goes_to_the_screen_when_it_changes(page, base, browser):
    await load(page, base)
    token = page.attach_viewer()
    seen: list[dict] = []

    async def gone():
        return False

    async def read():
        async for chunk in page.frames(token, gone):
            seen.extend(json.loads(x) for x in chunk.splitlines())
            if any(m["type"] == "guide" and m["guide"] for m in seen):
                return

    task = asyncio.ensure_future(read())
    await asyncio.sleep(0.5)
    await page.guide.start(
        browser_guide.parse_steps({"name": "Create key", "text": "hi"})
    )
    await asyncio.wait_for(task, 10)
    guides = [m for m in seen if m["type"] == "guide"]
    assert guides[0]["guide"] is None  # at connection: nothing shown
    shown = guides[-1]["guide"]
    assert shown["text"] == "hi" and shown["total"] == 1 and "rect" in shown
    assert not any("html" in json.dumps(m).lower() for m in guides)  # text only


# -- the secret watch ------------------------------------------------------


@real_chromium
@drive
async def test_a_password_field_closes_the_browser_to_a_linked_window(
    page, base, browser
):
    browser.linked.add("window-1")
    await load(page, base, "secret.html")
    assert not browser.paused
    await click(page, 150, 110)  # the user name: fine
    await asyncio.sleep(0.3)
    assert not browser.paused
    await click(page, 150, 210)  # the password
    await until(lambda: _paused(browser))
    assert browser.pause_reason == "secret"
    control = json.loads(browser.control_file.read_text())
    assert control["paused"] is True and control["reason"] == "secret"
    assert "secret" in [e["kind"] for e in await page.guide.wait(0)]
    assert page.state()["paused"] is True and page.state()["pause_reason"] == "secret"


async def _paused(browser):
    return browser.paused


@real_chromium
@drive
async def test_without_a_linked_window_nothing_is_paused(page, base, browser):
    await load(page, base, "secret.html")
    await click(page, 150, 210)
    await asyncio.sleep(0.6)
    assert not browser.paused


@real_chromium
@drive
async def test_a_key_shown_in_the_page_text_closes_the_browser(
    page, base, browser, monkeypatch
):
    monkeypatch.setattr(browser_cdp, "SECRET_POLL_SECONDS", 0.1)
    browser.linked.add("window-1")
    await page.navigate(f"{base}/key.html")
    await until(lambda: _paused(browser))
    assert browser.pause_reason == "secret"


@real_chromium
@drive
async def test_a_page_that_only_talks_about_keys_is_left_alone(
    page, base, browser, monkeypatch
):
    monkeypatch.setattr(browser_cdp, "SECRET_POLL_SECONDS", 0.1)
    browser.linked.add("window-1")
    await load(page, base, "docs.html")
    await asyncio.sleep(0.8)
    assert not browser.paused


@real_chromium
@drive
async def test_giving_the_browser_back_is_respected_for_a_while(
    page, base, browser, monkeypatch
):
    monkeypatch.setattr(browser_cdp, "SECRET_POLL_SECONDS", 0.1)
    browser.linked.add("window-1")
    await page.navigate(f"{base}/key.html")
    await until(lambda: _paused(browser))
    browser.set_control(paused=False)  # the user decided
    assert browser.pause_reason == "" and not browser.paused
    await asyncio.sleep(0.8)
    assert not browser.paused  # the same key is still on screen: no new pause
    browser.secret_grace_until = 0  # the grace is over
    await until(lambda: _paused(browser))


@real_chromium
@drive
async def test_the_user_taking_over_is_not_a_secret(page, base, browser):
    browser.linked.add("window-1")
    browser.set_control(paused=True)
    assert browser.pause_reason == ""
    control = json.loads(browser.control_file.read_text())
    assert control == {"mode": "guide", "paused": True, "reason": ""}


# -- the helper of the window ----------------------------------------------


def test_the_helper_lists_three_tools_and_forwards_calls():
    sent = []

    def caller(name, args):
        sent.append((name, args))
        return {"ok": True, "result": "done"}

    listing = browser_guide_mcp.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, caller
    )
    assert [t["name"] for t in listing["result"]["tools"]] == [
        "point_at",
        "wait_for_user",
        "clear",
    ]
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call"}
    out = browser_guide_mcp.handle(
        {
            **call,
            "params": {"name": "point_at", "arguments": {"name": "Go", "text": "x"}},
        },
        caller,
    )
    assert out["result"] == {
        "content": [{"type": "text", "text": "done"}],
        "isError": False,
    }
    assert sent == [("point_at", {"name": "Go", "text": "x"})]
    bad = browser_guide_mcp.handle(
        {**call, "params": {"name": "click", "arguments": {}}}, caller
    )
    assert bad["error"]["code"] == -32602 and len(sent) == 1
    failed = browser_guide_mcp.handle(
        {**call, "params": {"name": "clear", "arguments": {}}},
        lambda n, a: {"ok": False, "error": "paused"},
    )
    assert failed["result"]["isError"] is True


def test_the_helper_needs_its_address_and_secret(monkeypatch):
    monkeypatch.delenv("JARVIS_API", raising=False)
    monkeypatch.delenv("GUIDE_SECRET", raising=False)
    out = browser_guide_mcp.call_api("clear", {})
    assert out["ok"] is False and "not configured" in out["error"]
    entry = browser_guide_mcp.mcp_servers("http://127.0.0.1:1", "s3cret")
    assert entry["guide"]["env"] == {
        "JARVIS_API": "http://127.0.0.1:1",
        "GUIDE_SECRET": "s3cret",
    }
    assert "s3cret" not in json.dumps(entry["guide"]["args"])  # never on a command line


# -- the routes ------------------------------------------------------------


def _app():
    app = FastAPI()
    app.include_router(cr.create_claude_router())
    app.include_router(create_browser_router())
    app.include_router(create_browser_guide_router())
    app.state.allowed_origins = ["http://localhost:5173"]
    app.state.bind_host = "127.0.0.1"
    return app


@pytest.fixture()
def world(tmp_path):
    app = _app()
    with TestClient(
        app, base_url="http://localhost:8010", client=("127.0.0.1", 50000)
    ) as c:
        user = {
            "origin": "http://localhost:5173",
            "host": "localhost:8010",
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        yield app, c, user
    browser_host.manager(app).close_all()


def _linked_window(app, c, user, tmp_path):
    browser_mcp.set_enabled(True)
    bid = c.post("/v1/browser/open", headers=user).json()["id"]
    (tmp_path / "repo").mkdir(exist_ok=True)
    sid = c.post(
        "/v1/claude/sessions",
        headers=user,
        json={"cwd": str(tmp_path / "repo"), "browser": bid},
    ).json()["id"]
    session = app.state.claude_manager.sessions[sid]
    return (
        bid,
        session,
        {"host": "localhost:8010", "x-guide-secret": session.guide_secret},
    )


@real_chromium
def test_the_routes_guide_the_page_and_report_what_the_user_did(world, site, tmp_path):
    app, c, user = world
    bid, session, helper = _linked_window(app, c, user, tmp_path)
    c.post(
        f"/v1/browser/{bid}/navigate", headers=user, json={"url": f"{site}/index.html"}
    )
    for _ in range(100):
        if c.get(f"/v1/browser/{bid}/state", headers=user).json()["title"] == "Essai":
            break
        time.sleep(0.1)
    res = c.post(
        "/v1/browser-guide/point_at",
        headers=helper,
        json={"name": "Create key", "text": "here"},
    )
    assert res.json()["ok"] is True, res.text
    # the user clicks the highlighted button (rect near 100,200,200,60)
    for action in ("down", "up"):
        c.post(
            f"/v1/browser/{bid}/input",
            headers=user,
            json={"kind": "mouse", "action": action, "x": 150, "y": 230},
        )
    out = c.post("/v1/browser-guide/wait", headers=helper, json={"seconds": 5}).json()
    assert (
        out["ok"]
        and 'button "Create key"' in out["result"]
        and "step 1 of 1" in out["result"]
    )
    # the screen can close the bubble, and a bad target is an error the AI can read
    c.post(
        "/v1/browser-guide/point_at",
        headers=helper,
        json={"name": "Confirm", "text": "t"},
    )
    assert c.post(f"/v1/browser/{bid}/guide/clear", headers=user).json() == {"ok": True}
    assert (
        "closed the highlight"
        in c.post("/v1/browser-guide/wait", headers=helper, json={"seconds": 2}).json()[
            "result"
        ]
    )
    bad = c.post(
        "/v1/browser-guide/point_at", headers=helper, json={"name": "Nope", "text": "t"}
    ).json()
    assert bad["ok"] is False and "Step 1" in bad["error"]
    assert c.post("/v1/browser-guide/clear", headers=helper).json()["ok"] is True


@real_chromium
def test_the_helper_routes_refuse_strangers(world, site, tmp_path):
    app, c, user = world
    bid, session, helper = _linked_window(app, c, user, tmp_path)
    body = {"name": "x", "text": "t"}
    for op in ("point_at", "wait", "clear"):
        url = f"/v1/browser-guide/{op}"
        assert (
            c.post(url, headers={"host": "localhost:8010"}, json=body).status_code
            == 403
        )
        wrong = {"host": "localhost:8010", "x-guide-secret": "nope"}
        assert c.post(url, headers=wrong, json=body).status_code == 403
        assert (
            c.post(
                url, headers={**helper, "host": "evil.example"}, json=body
            ).status_code
            == 403
        )
        # the token of the screen is not the secret of a window
        assert c.post(url, headers=user, json=body).status_code == 403
    # another machine, even with the secret
    with TestClient(
        app, base_url="http://localhost:8010", client=("203.0.113.9", 4000)
    ) as far:
        assert far.post("/v1/browser-guide/clear", headers=helper).status_code == 403
    # a Jarvis (Ultron) chat has no guide secret: an empty one never matches
    assert (
        c.post(
            "/v1/browser-guide/clear",
            headers={"host": "localhost:8010", "x-guide-secret": ""},
        ).status_code
        == 403
    )


@real_chromium
def test_the_screen_routes_need_the_usual_gates(world):
    app, c, user = world
    for op in ("clear", "next"):
        url = f"/v1/browser/b-0123456789ab/guide/{op}"
        no_token = {k: v for k, v in user.items() if k != wr.TOKEN_HEADER}
        assert c.post(url, headers=no_token).status_code == 403
        assert (
            c.post(url, headers={**user, "origin": "http://evil.test"}).status_code
            == 403
        )
        assert (
            c.post(url, headers=user).status_code == 404
        )  # gates passed: no such browser


@real_chromium
def test_no_guiding_while_the_user_has_the_browser_or_a_secret_shows(
    world, site, tmp_path
):
    app, c, user = world
    bid, session, helper = _linked_window(app, c, user, tmp_path)
    body = {"name": "Go", "text": "t"}
    assert (
        c.post(
            f"/v1/browser/{bid}/control", headers=user, json={"paused": True}
        ).status_code
        == 200
    )
    for op in ("point_at", "wait", "clear"):
        res = c.post(f"/v1/browser-guide/{op}", headers=helper, json=body)
        assert (
            res.status_code == 409 and "took the browser back" in res.json()["detail"]
        )
    c.post(f"/v1/browser/{bid}/control", headers=user, json={"paused": False})
    browser = browser_host.manager(app).lookup(bid)
    browser.pause_reason, browser.paused = "secret", True
    res = c.post("/v1/browser-guide/clear", headers=helper)
    assert res.status_code == 409 and "secret" in res.json()["detail"]


@real_chromium
def test_a_window_without_a_browser_gets_a_clear_answer(world, site, tmp_path):
    app, c, user = world
    bid, session, helper = _linked_window(app, c, user, tmp_path)
    c.post("/v1/browser/close", headers=user, json={"id": bid})
    res = c.post("/v1/browser-guide/clear", headers=helper)
    assert res.status_code == 409 and "No browser is linked" in res.json()["detail"]


# -- what the user did must never carry a secret to the AI ---------------------


async def _click_the_key(page, base, browser, monkeypatch):
    monkeypatch.setattr(browser_cdp, "SECRET_POLL_SECONDS", 0.1)
    browser.linked.add("window-1")
    await page.navigate(f"{base}/key.html")
    await until(lambda: _paused(browser))
    rect = json.loads(
        await js(
            page,
            "JSON.stringify(document.querySelector('code').getBoundingClientRect())",
        )
    )
    await click(page, rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2)


@real_chromium
@drive
async def test_a_click_on_the_key_during_the_pause_never_reaches_the_ai(
    page, base, browser, monkeypatch
):
    await _click_the_key(page, base, browser, monkeypatch)
    browser.set_control(paused=False)  # the user gives it back
    events = await page.guide.wait(0)
    report = browser_guide.describe_events(events, page.url, page.title)
    assert KEY not in repr(events) and KEY not in report
    assert "Zq8" not in report


@real_chromium
@drive
async def test_a_click_on_a_key_without_a_pause_is_described_without_it(
    page, base, browser
):
    await load(
        page, base, "key.html"
    )  # no linked window: no pause, the click is recorded
    rect = json.loads(
        await js(
            page,
            "JSON.stringify(document.querySelector('code').getBoundingClientRect())",
        )
    )
    await click(page, rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2)
    events = await page.guide.wait(0)
    assert events and KEY not in repr(events)
    assert events[0]["element"] == "something that shows a secret"


@real_chromium
@drive
async def test_what_the_user_did_before_a_pause_is_forgotten_by_it(page, base, browser):
    await load(page, base)
    await click(page, 900, 700)
    assert browser_guide.describe_events(list(page.guide.pending)).startswith(
        "The user clicked"
    )
    browser.set_control(paused=True)
    await asyncio.sleep(0.2)
    assert page.guide.pending == []
    await click(page, 900, 700)  # while the user has it: not kept either
    browser.set_control(paused=False)
    await asyncio.sleep(0.2)
    assert await page.guide.wait(0) == []


def test_the_last_net_stops_a_key_in_any_report():
    report = browser_guide.describe_events(
        [{"kind": "clicked_elsewhere", "element": f'div "{KEY}"'}], "http://x.test", "t"
    )
    assert KEY not in report and "may show a secret" in report


@pytest.mark.parametrize(
    "name", ["inputkey.html", "textareakey.html", "shadowkey.html"]
)
@real_chromium
def test_a_key_in_a_field_a_text_area_or_a_shadow_root_closes_the_browser(
    site, name, monkeypatch
):
    async def body(page, base, browser):
        monkeypatch.setattr(browser_cdp, "SECRET_POLL_SECONDS", 0.1)
        browser.linked.add("window-1")
        await page.navigate(f"{base}/{name}")
        await until(lambda: _paused(browser))
        assert browser.pause_reason == "secret"

    async def run():
        browser_mcp.set_enabled(True)
        mgr = browser_host.BrowserManager()
        browser = mgr.open()
        try:
            await body(await browser_cdp.page_for(browser), site, browser)
        finally:
            mgr.close_all()

    asyncio.run(run())


@real_chromium
@drive
async def test_what_is_typed_in_a_rich_editor_is_never_described(page, base, browser):
    await load(page, base, "editable.html")
    await click(page, 200, 120)
    events = await page.guide.wait(0)
    assert events[0]["element"] == "a text area"
    assert "private" not in repr(events)


@real_chromium
@drive
async def test_a_forgotten_highlight_goes_away_by_itself(
    page, base, browser, monkeypatch
):
    monkeypatch.setattr(browser_guide, "GUIDE_TTL", 0.2)
    await load(page, base)
    await page.guide.start(
        browser_guide.parse_steps({"name": "Create key", "text": "x"})
    )
    await until(lambda: _gone(page), 5)
    kinds = [e["kind"] for e in await page.guide.wait(0)]
    assert kinds == ["expired"]
    assert "expired" in browser_guide.describe_events([{"kind": "expired"}])


async def _gone(page):
    return page.guide.view() is None
