"""The page of one server-owned Chromium, seen and driven through CDP.

``browser_host`` starts Chromium ; this module talks to it over the DevTools
protocol so the Browser tab can show the page and drive it:

* a **stream of JPEG frames** (``Page.startScreencast``) : only the newest frame
  is kept, so a slow screen never builds a queue ;
* **mouse, keyboard and pasted text** sent as real input events ;
* **navigation** (address, back, forward, reload, stop) and the **view size**.

The view has a fixed size (``view``, 1280x800 at first) set with a device
metrics override : the picture and the page have the same pixel grid, so the
coordinates the screen sends are the coordinates of the page. They are checked
and clamped here.

Never logged and never journaled : what is typed (it can be a password), the
addresses, the page contents. Navigation is free (decision of 2026-12-14).
There is one tab: a popup is folded into it, so a linked Claude Code window
(``@playwright/mcp`` takes the first tab) always sees what the user sees.
The CDP address must be a loopback one: nothing else is ever contacted.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import struct
import time
import urllib.request
from typing import Any, Optional
from urllib.parse import urlparse

try:
    import websockets
except ImportError:  # pragma: no cover - websockets is a server dependency
    raise ImportError("websockets is required for the browser view")

from openjarvis.server import browser_guide
from openjarvis.server.browser_host import Browser, BrowserError

DEFAULT_VIEW = (1280, 800)
MIN_VIEW = (320, 240)
MAX_VIEW = (3840, 2160)
MAX_FPS = 20.0
JPEG_QUALITY = 60
KEEPALIVE_SECONDS = 15.0
TITLE_POLL_SECONDS = 2.0
GUIDE_POLL_SECONDS = 0.3
SECRET_POLL_SECONDS = 1.0
CDP_TIMEOUT = 15.0
MAX_URL = 4096
MAX_TEXT = 20_000
MAX_WHEEL = 5000
MAX_SIZE_RETRIES = 3  # restarts of the stream when the pictures have the wrong size
MAX_MESSAGE = 32 * 1024 * 1024  # one CDP message (a frame is ~10-100 KB)

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_HOST_PORT = re.compile(r"^[A-Za-z0-9.\-\[\]:]+:\d+(?:[/?#].*)?$")
KNOWN_SCHEMES = {
    "http", "https", "about", "data", "file", "javascript", "blob", "view-source",
    "chrome", "ftp",
}  # fmt: skip
_LOCAL = re.compile(r"^(localhost|127\.\d+\.\d+\.\d+|\[::1\])(?::\d+)?(?:[/?#].*)?$")

# keys that need a virtual key code to work (printable characters do not)
VK = {
    "Backspace": 8, "Tab": 9, "Enter": 13, "Escape": 27, "PageUp": 33,
    "PageDown": 34, "End": 35, "Home": 36, "ArrowLeft": 37, "ArrowUp": 38,
    "ArrowRight": 39, "ArrowDown": 40, "Insert": 45, "Delete": 46, " ": 32,
    **{f"F{i}": 111 + i for i in range(1, 13)},
}  # fmt: skip
BUTTONS = {"left", "middle", "right", "none"}
# editing shortcuts a headless page does not run by itself: Chromium editing commands
SHORTCUTS = {
    "a": "selectAll", "c": "copy", "x": "cut", "v": "paste",
    "z": "undo", "y": "redo",
}  # fmt: skip
CTRL, META = 2, 4  # CDP modifier bits: Alt=1 Ctrl=2 Meta=4 Shift=8


def normalize_url(raw: str) -> str:
    """What the address bar typed becomes a URL ; anything with a scheme is kept."""
    text = (raw or "").strip()
    if not text:
        raise BrowserError("Type an address.")
    if len(text) > MAX_URL:
        raise BrowserError("That address is too long.")
    if any(ord(c) < 32 for c in text):
        raise BrowserError("That is not an address.")
    scheme = text.split(":", 1)[0].lower()
    if scheme in KNOWN_SCHEMES:
        return text  # "javascript:1" is a scheme, not host:port
    if _SCHEME.match(text) and not _HOST_PORT.match(text):
        return text
    if " " in text:
        raise BrowserError("That is not an address.")
    return ("http://" if _LOCAL.match(text) else "https://") + text


def jpeg_size(data_b64: str) -> Optional[tuple[int, int]]:
    """Real (width, height) of a base64 JPEG, from its header (None if unreadable)."""
    try:
        raw = base64.b64decode(data_b64[:4096] + "=" * (-len(data_b64[:4096]) % 4))
    except ValueError:
        return None
    i = 2
    while i + 9 < len(raw):
        if raw[i] != 0xFF:
            i += 1
            continue
        marker = raw[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):  # start of frame
            height, width = struct.unpack(">HH", raw[i + 5 : i + 9])
            return width, height
        if marker == 0xD8 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            i += 2
            continue
        i += 2 + struct.unpack(">H", raw[i + 2 : i + 4])[0]
    return None


def loopback_endpoint(endpoint: str) -> str:
    """The CDP endpoint, only if it really is on this machine."""
    parsed = urlparse(endpoint)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1"):
        raise BrowserError("The browser address is not local.", status=500)
    return endpoint


def _num(value: Any, low: float, high: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BrowserError(f"{name} must be a number.")
    if value != value:  # NaN
        raise BrowserError(f"{name} must be a number.")
    return max(low, min(high, float(value)))


class CdpPage:
    """One page, one CDP connection, one stream of frames."""

    def __init__(self, browser: Browser, loop: asyncio.AbstractEventLoop) -> None:
        self.browser = browser
        self.loop = loop
        self.view = DEFAULT_VIEW
        self.closed = False
        self.cond = asyncio.Condition()
        self.frame: Optional[str] = None  # newest JPEG, base64
        self.frame_size = DEFAULT_VIEW  # real size of ``frame`` (read from the JPEG)
        self.frame_seq = 0
        self._size_retries = 0
        self._restarting = False
        self.state_seq = 0
        self.viewer: object = None
        self.url = "about:blank"
        self.title = ""
        self.loading = False
        self.can_back = False
        self.can_forward = False
        self.dialog = ""
        self._ws: Any = None
        self._reader: Optional[asyncio.Task[None]] = None
        self._poller: Optional[asyncio.Task[None]] = None
        self._guide_task: Optional[asyncio.Task[None]] = None
        self._secret_task: Optional[asyncio.Task[None]] = None
        self._binding = browser_guide.binding_name(secrets.token_hex(8))
        self.guide = browser_guide.Guide(self)
        self._next_id = 0
        self._waiters: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._session = ""
        self._target = ""
        self._extra: set[str] = set()

    # -- connection -----------------------------------------------------------

    async def start(self) -> None:
        endpoint = loopback_endpoint(self.browser.endpoint)
        try:
            version = await asyncio.to_thread(self._read_version, endpoint)
            ws_url = version["webSocketDebuggerUrl"]
            if urlparse(ws_url).hostname not in ("127.0.0.1", "::1", "localhost"):
                raise BrowserError("The browser address is not local.", status=500)
            self._ws = await websockets.connect(
                ws_url, max_size=MAX_MESSAGE, ping_interval=None, open_timeout=10
            )
        except (OSError, ValueError, KeyError, websockets.WebSocketException) as exc:
            raise BrowserError("Could not reach the browser.", status=502) from exc
        self._reader = self.loop.create_task(self._read())
        self.browser.closers.append(
            lambda: self.loop.call_soon_threadsafe(self.shutdown)
        )
        try:
            await self._attach()
            # after attaching: the existing targets must not look like popups
            await self._send("Target.setDiscoverTargets", {"discover": True})
            await self._start_view()
            await self._watch_secret_fields()
            self.browser.on_control = lambda: self.loop.call_soon_threadsafe(
                self._control_changed
            )
            self._poller = self.loop.create_task(self._poll_title())
            self._guide_task = self.loop.create_task(self._guide_loop())
            self._secret_task = self.loop.create_task(self._secret_loop())
        except BaseException:
            self.shutdown()
            raise

    @staticmethod
    def _read_version(endpoint: str) -> dict[str, Any]:
        with urllib.request.urlopen(endpoint + "/json/version", timeout=5) as res:
            data = json.load(res)
        if not isinstance(data, dict):
            raise ValueError("bad answer")
        return data

    async def _attach(self) -> None:
        targets = (await self._send("Target.getTargets"))["targetInfos"]
        pages = [t for t in targets if t.get("type") == "page"]
        if not pages:
            created = await self._send("Target.createTarget", {"url": "about:blank"})
            self._target = created["targetId"]
        else:
            self._target = pages[0]["targetId"]
            self.url, self.title = pages[0].get("url", ""), pages[0].get("title", "")
            for extra in pages[1:]:  # keep one tab only
                await self._send("Target.closeTarget", {"targetId": extra["targetId"]})
        attached = await self._send(
            "Target.attachToTarget", {"targetId": self._target, "flatten": True}
        )
        self._session = attached["sessionId"]
        await self._page("Page.enable")
        # Nothing is saved on this machine behind the user's back: a file the browser
        # cannot show (a .docx, a .zip) would otherwise land in ~/Downloads unseen.
        await self._send("Browser.setDownloadBehavior", {"behavior": "deny"})
        await self._page("Page.bringToFront")

    async def _start_view(self) -> None:
        width, height = self.view
        await self._page(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )
        await self._page(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": JPEG_QUALITY,
                "maxWidth": width,
                "maxHeight": height,
                "everyNthFrame": 1,
            },
        )
        await self._refresh_history()

    def shutdown(self) -> None:
        """Called when Chromium stops (or the connection is lost)."""
        if self.closed:
            return
        self.closed = True
        if self._reader is not None:
            self._reader.cancel()
        for task in (self._poller, self._guide_task, self._secret_task):
            if task is not None:
                task.cancel()
        if self.browser.on_control is not None:
            self.browser.on_control = None
        if self._ws is not None:
            self.loop.create_task(self._close_ws())
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_exception(BrowserError("The browser closed.", status=410))
        self._waiters.clear()
        self.loop.create_task(self._wake())

    async def _close_ws(self) -> None:
        try:
            await self._ws.close()
        except Exception:
            pass

    async def _wake(self) -> None:
        async with self.cond:
            self.cond.notify_all()

    # -- CDP plumbing ---------------------------------------------------------

    async def _send(
        self, method: str, params: Optional[dict[str, Any]] = None, session: str = ""
    ) -> dict[str, Any]:
        if self.closed:
            raise BrowserError("The browser closed.", status=410)
        self._next_id += 1
        mid = self._next_id
        fut: asyncio.Future[dict[str, Any]] = self.loop.create_future()
        self._waiters[mid] = fut
        message: dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            await self._ws.send(json.dumps(message))
            reply = await asyncio.wait_for(fut, CDP_TIMEOUT)
        except (asyncio.TimeoutError, websockets.WebSocketException) as exc:
            self._waiters.pop(mid, None)
            raise BrowserError("The browser did not answer.", status=504) from exc
        if "error" in reply:
            # the text of a CDP error can echo what was sent: never pass it on
            raise BrowserError("The browser refused that.", status=502)
        return reply.get("result", {})

    async def _page(
        self, method: str, params: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        return await self._send(method, params, self._session)

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if "id" in message:
                    fut = self._waiters.pop(message["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(message)
                else:
                    await self._on_event(message)
        except (websockets.WebSocketException, OSError, asyncio.CancelledError):
            pass
        finally:
            self.shutdown()

    # -- events ---------------------------------------------------------------

    async def _on_event(self, message: dict[str, Any]) -> None:
        method, params = message.get("method", ""), message.get("params", {})
        if method == "Page.screencastFrame" and message.get("sessionId") == (
            self._session
        ):
            # acknowledge at once (Chromium waits for it), keep only the newest
            self.loop.create_task(self._ack(params["sessionId"]))
            await self._on_frame(params["data"])
        elif method == "Page.frameNavigated" and not params["frame"].get("parentId"):
            self.url = params["frame"].get("url", self.url)
            await self.guide.on_navigated(self.url)
            await self._changed(history=True)
        elif method == "Runtime.bindingCalled" and params.get("name") == self._binding:
            self.secret_on_screen()
        elif method == "Page.navigatedWithinDocument":
            self.url = params.get("url", self.url)
            await self._changed(history=True)
        elif method == "Page.frameStartedLoading":
            self.loading = True
            await self._changed()
        elif method == "Page.frameStoppedLoading":
            self.loading = False
            await self._changed(history=True)
        elif method == "Page.javascriptDialogOpening":
            # a dialog freezes the page and the stream: dismiss it and say so
            self.dialog = str(params.get("type", "dialog"))
            self.loop.create_task(
                self._page("Page.handleJavaScriptDialog", {"accept": False})
            )
            await self._changed()
        elif method == "Target.targetInfoChanged":
            await self._on_target(params["targetInfo"])
        elif method == "Target.targetCreated":
            await self._on_target(params["targetInfo"])

    def _control_changed(self) -> None:
        """The browser changed hands (pause, give back, mode): redraw, and forget what
        the user did meanwhile: the AI must not learn it afterwards."""
        self.guide.forget_events()
        self.loop.create_task(self._changed())

    async def evaluate(self, js: str, *args: Any) -> Any:
        """Run a function of ours in the page and return its (JSON) value."""
        call = f"({js})(" + ", ".join(json.dumps(a) for a in args) + ")"
        result = await self._page(
            "Runtime.evaluate", {"expression": call, "returnByValue": True}
        )
        if result.get("exceptionDetails"):
            raise BrowserError("The page did not allow that.", status=502)
        return result.get("result", {}).get("value")

    async def _watch_secret_fields(self) -> None:
        """A password or payment field with the focus closes the browser to the AI."""
        await self._page("Runtime.enable")  # bindingCalled needs the domain on
        await self._page("Runtime.addBinding", {"name": self._binding})
        source = browser_guide.secret_focus_script(self._binding)
        await self._page("Page.addScriptToEvaluateOnNewDocument", {"source": source})
        try:
            await self._page("Runtime.evaluate", {"expression": source})
        except BrowserError:
            pass

    def secret_on_screen(self) -> None:
        """Close the browser to the AI (a secret may show); the screen hears of it."""
        if self.browser.auto_pause("secret"):
            self.loop.create_task(self.guide.record({"kind": "secret"}))
            self.loop.create_task(self.guide.clear())

    async def _guide_loop(self) -> None:
        """Keep the ring on its element while the page scrolls or changes."""
        while not self.closed:
            await asyncio.sleep(GUIDE_POLL_SECONDS)
            if self.guide.steps:
                if time.monotonic() - self.guide.started > browser_guide.GUIDE_TTL:
                    await self.guide.clear("expired")
                    continue
                try:
                    await self.guide.refresh()
                except BrowserError:
                    pass

    async def _secret_loop(self) -> None:
        """A key shown in the page text closes the browser to the AI at once."""
        while not self.closed:
            await asyncio.sleep(SECRET_POLL_SECONDS)
            b = self.browser
            if not b.linked or b.paused or time.monotonic() < b.secret_grace_until:
                continue
            try:
                text = await self.evaluate(browser_guide.PAGE_TEXT_JS_FN)
            except BrowserError:
                continue
            if isinstance(text, str) and await asyncio.to_thread(
                browser_guide.has_secret, text
            ):
                self.secret_on_screen()

    async def _poll_title(self) -> None:
        """Chromium sends no event when a script changes the title: look every 2 s.

        Only while somebody watches (``viewer`` set), so an unwatched page costs
        nothing.
        """
        while not self.closed:
            await asyncio.sleep(TITLE_POLL_SECONDS)
            if self.viewer is None:
                continue
            try:
                info = (
                    await self._send("Target.getTargetInfo", {"targetId": self._target})
                )["targetInfo"]
            except BrowserError:
                continue
            title = info.get("title", "")
            if title != self.title:
                self.title = title
                await self._changed()

    async def _on_frame(self, data: str) -> None:
        """Keep the newest frame, but only if its pixels match the view.

        Chromium can start the stream before the view size is applied: the
        pictures then have another size than the page (1280x657 for a 1280x800
        view), and every click below the picture would miss. The real size is
        read from the JPEG itself ; on a mismatch the stream is restarted (a
        few times), and the size sent to the screen is always the real one.
        """
        size = jpeg_size(data) or self.view
        if size != self.view and self._size_retries < MAX_SIZE_RETRIES:
            if not self._restarting:
                self._size_retries += 1
                self._restarting = True
                self.loop.create_task(self._restart_view())
            return
        async with self.cond:
            self.frame, self.frame_size = data, size
            self.frame_seq += 1
            self.cond.notify_all()

    async def _restart_view(self) -> None:
        try:
            await self._page("Page.stopScreencast")
            await self._start_view()
        except BrowserError:
            pass
        finally:
            self._restarting = False

    async def _ack(self, session_id: int) -> None:
        try:
            await self._page("Page.screencastFrameAck", {"sessionId": session_id})
        except BrowserError:
            pass

    async def _on_target(self, info: dict[str, Any]) -> None:
        if info.get("type") != "page":
            return
        tid = info.get("targetId")
        if tid == self._target:
            self.title = info.get("title", self.title)
            await self._changed()
            return
        # a popup or a target=_blank link: fold it into the single tab
        self._extra.add(tid)
        url = info.get("url", "")
        if url and url != "about:blank":
            self._extra.discard(tid)
            self.loop.create_task(self._fold(tid, url))

    async def _fold(self, tid: str, url: str) -> None:
        try:
            await self._send("Target.closeTarget", {"targetId": tid})
            await self._page("Page.navigate", {"url": url})
        except BrowserError:
            pass

    async def _changed(self, history: bool = False) -> None:
        if history:
            self.loop.create_task(self._refresh_history())
        async with self.cond:
            self.state_seq += 1
            self.cond.notify_all()

    async def _refresh_history(self) -> None:
        try:
            hist = await self._page("Page.getNavigationHistory")
        except BrowserError:
            return
        index, entries = hist.get("currentIndex", 0), hist.get("entries", [])
        self.can_back = index > 0
        self.can_forward = index < len(entries) - 1
        if 0 <= index < len(entries):
            self.url = entries[index].get("url", self.url)
            self.title = entries[index].get("title", self.title)
        async with self.cond:
            self.state_seq += 1
            self.cond.notify_all()

    # -- what the screen reads ------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "loading": self.loading,
            "can_back": self.can_back,
            "can_forward": self.can_forward,
            "width": self.view[0],
            "height": self.view[1],
            "dialog": self.dialog,
            "mode": self.browser.mode,
            "paused": self.browser.paused,
            "pause_reason": self.browser.pause_reason,
        }

    # -- input ----------------------------------------------------------------

    async def mouse(self, body: dict[str, Any]) -> None:
        action = body.get("action")
        if action not in ("move", "down", "up", "wheel"):
            raise BrowserError("Unknown mouse action.")
        x = _num(body.get("x"), 0, self.view[0] - 1, "x")
        y = _num(body.get("y"), 0, self.view[1] - 1, "y")
        button = body.get("button", "none" if action == "move" else "left")
        if button not in BUTTONS:
            raise BrowserError("Unknown mouse button.")
        mods = int(_num(body.get("modifiers", 0), 0, 15, "modifiers"))
        params: dict[str, Any] = {"x": x, "y": y, "modifiers": mods}
        if action == "wheel":
            params.update(
                type="mouseWheel",
                deltaX=_num(body.get("dx", 0), -MAX_WHEEL, MAX_WHEEL, "dx"),
                deltaY=_num(body.get("dy", 0), -MAX_WHEEL, MAX_WHEEL, "dy"),
            )
        else:
            params.update(
                type={"move": "mouseMoved", "down": "mousePressed"}.get(
                    action, "mouseReleased"
                ),
                button=button,
                clickCount=int(_num(body.get("clicks", 1), 1, 3, "clicks"))
                if action != "move"
                else 0,
            )
        if action == "down":
            try:  # who is under the pointer, and is it what the guide points at
                await self.guide.on_mouse_down(x, y)
            except BrowserError:
                pass
        await self._page("Input.dispatchMouseEvent", params)

    async def key(self, body: dict[str, Any]) -> None:
        action = body.get("action")
        if action not in ("down", "up"):
            raise BrowserError("Unknown key action.")
        key = body.get("key")
        if not isinstance(key, str) or not key or len(key) > 32:
            raise BrowserError("Unknown key.")
        mods = int(_num(body.get("modifiers", 0), 0, 15, "modifiers"))
        printable = len(key) == 1 and not mods & (CTRL | META)
        params: dict[str, Any] = {"key": key, "modifiers": mods}
        code = body.get("code")
        if isinstance(code, str) and len(code) <= 32:
            params["code"] = code
        vk = VK.get(key)
        if vk is None and len(key) == 1:
            vk = ord(key.upper()) if key.isalnum() else None
        if vk is not None:
            params["windowsVirtualKeyCode"] = vk
        if action == "up":
            params["type"] = "keyUp"
        elif printable or key == "Enter":
            params["type"] = "keyDown"
            params["text"] = "\r" if key == "Enter" else key
        else:
            params["type"] = "rawKeyDown"
            if mods & (CTRL | META) and key.lower() in SHORTCUTS:
                params["commands"] = [SHORTCUTS[key.lower()]]
        await self._page("Input.dispatchKeyEvent", params)

    async def text(self, body: dict[str, Any]) -> None:
        text = body.get("text")
        if not isinstance(text, str) or not text:
            raise BrowserError("Nothing to type.")
        if len(text) > MAX_TEXT:
            raise BrowserError("That text is too long.")
        await self._page("Input.insertText", {"text": text})

    # -- navigation and size --------------------------------------------------

    async def navigate(self, url: str) -> None:
        result = await self._page("Page.navigate", {"url": normalize_url(url)})
        if result.get("isDownload"):
            # ERR_ABORTED alone can also mean "replaced by another navigation".
            raise BrowserError("The browser cannot show this kind of file.")
        if result.get("errorText"):
            self.dialog = ""
            await self._changed()

    async def history(self, action: str) -> None:
        if action == "reload":
            await self._page("Page.reload")
        elif action == "stop":
            await self._page("Page.stopLoading")
        elif action in ("back", "forward"):
            hist = await self._page("Page.getNavigationHistory")
            index = hist["currentIndex"] + (-1 if action == "back" else 1)
            entries = hist["entries"]
            if 0 <= index < len(entries):
                await self._page(
                    "Page.navigateToHistoryEntry", {"entryId": entries[index]["id"]}
                )
        else:
            raise BrowserError("Unknown navigation action.")

    async def resize(self, width: Any, height: Any) -> None:
        w = int(_num(width, MIN_VIEW[0], MAX_VIEW[0], "width"))
        h = int(_num(height, MIN_VIEW[1], MAX_VIEW[1], "height"))
        if (w, h) == self.view:
            return
        self.view = (w, h)
        self.frame = None  # the old picture has the old size
        self._size_retries = 0
        await self._page("Page.stopScreencast")
        await self._start_view()
        await self._changed()

    # -- viewer ---------------------------------------------------------------

    def attach_viewer(self) -> object:
        """One viewer at a time: a new one replaces the old (their sizes fight)."""
        self.viewer = object()
        return self.viewer

    async def frames(self, token: object, is_gone: Any):
        """NDJSON lines for one viewer: frames (newest only), state, keepalives."""
        try:
            async for chunk in self._frames(token, is_gone):
                yield chunk
        finally:
            if self.viewer is token:  # nobody watches: the title poll can rest
                self.viewer = None

    async def _frames(self, token: object, is_gone: Any):
        sent_frame = sent_state = sent_guide = -1
        last = 0.0
        yield _line({"type": "state", **self.state()})
        sent_state = self.state_seq
        while True:
            if self.closed:
                yield _line({"type": "closed"})
                return
            if token is not self.viewer:
                yield _line({"type": "replaced"})
                return
            self.browser.touch()  # watching keeps the browser alive
            out: list[bytes] = []
            wait = 0.0
            async with self.cond:
                if self.state_seq != sent_state:
                    sent_state = self.state_seq
                    out.append(_line({"type": "state", **self.state()}))
                if self.guide.version != sent_guide:
                    sent_guide = self.guide.version
                    out.append(_line({"type": "guide", "guide": self.guide.view()}))
                if self.frame is not None and self.frame_seq != sent_frame:
                    wait = last + 1.0 / MAX_FPS - time.monotonic()
                    if wait <= 0:
                        sent_frame = self.frame_seq
                        last = time.monotonic()
                        out.append(
                            _line(
                                {
                                    "type": "frame",
                                    "seq": sent_frame,
                                    "width": self.frame_size[0],
                                    "height": self.frame_size[1],
                                    "data": self.frame,
                                }
                            )
                        )
                elif not out:
                    try:
                        await asyncio.wait_for(self.cond.wait(), KEEPALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        out.append(_line({"type": "keepalive"}))
            if await is_gone():
                return
            if out:
                yield b"".join(out)
            elif wait > 0:
                await asyncio.sleep(wait)


def _line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode() + b"\n"


async def page_for(browser: Browser) -> CdpPage:
    """The page of a browser, connected on first use (one connection per browser)."""
    if browser.page_lock is None:
        browser.page_lock = asyncio.Lock()
    async with browser.page_lock:
        page = browser.page
        if page is None or page.closed:
            page = CdpPage(browser, asyncio.get_running_loop())
            await page.start()
            browser.page = page
        return page
