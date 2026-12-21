"""Chromium owned by the server, for the Browser tab of the app.

One headless Chromium per Browser tab, started and stopped by the server (the
screen only holds an id). It listens for DevTools (CDP) on ``127.0.0.1`` with a
random port and runs on a private, throw-away profile: never the profile of the
user's own browser. The CDP address stays inside the server (``endpoint``) ;
it is given to a linked Claude Code window later (``--cdp-endpoint``) and is
never sent to the page.

The CDP port can be reached by any local process, so the browsers are kept few
(``MAX_BROWSERS``), short-lived (stopped after ``IDLE_SECONDS`` without use),
and their profile folder is private (0700) and deleted on close.

Settings and Chromium lookup are the ones of ``browser_mcp`` (off by default).
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from openjarvis.server import browser_mcp
from openjarvis.server.terminal_routes import terminal_env

MAX_BROWSERS = 3
IDLE_SECONDS = 30 * 60
START_TIMEOUT = 15.0
WINDOW = "1280,800"
PID_FILE = "pid"
PERSISTENT_NAME = "browser-profile"
TRASH_DIR = ".jarvis-trash"
SINGLETONS = ("SingletonLock", "SingletonCookie", "SingletonSocket")
INFO_FILES_CAP = 50_000
CONTROL_FILE = "jarvis-control.json"  # read by hooks/browser_gate.py
MODES = ("guide", "act")


class BrowserError(Exception):
    """A browser cannot be started or found (message safe to show)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def persistent_dir() -> Path:
    """The one profile that keeps sign-ins (only when the owner turned it on)."""
    return browser_mcp.config_dir() / PERSISTENT_NAME


def profile_info() -> dict[str, Any]:
    """What the kept profile holds, for Settings (the walk is capped)."""
    root = persistent_dir()
    if not root.is_dir():
        return {"exists": False, "files": 0, "mb": 0.0}
    files = size = 0
    for _dir, _subdirs, names in os.walk(root):
        for name in names:
            files += 1
            try:
                size += os.lstat(os.path.join(_dir, name)).st_size
            except OSError:
                pass
        if files >= INFO_FILES_CAP:
            break
    return {"exists": True, "files": files, "mb": round(size / 1_000_000, 1)}


def run_dir() -> Path:
    """Parent of the throw-away profiles (private, inside the config folder)."""
    return browser_mcp.config_dir() / "browser-run"


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """Stop Chromium and its helper processes (they share a session)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:
            break
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            proc.wait(3 if sig == signal.SIGTERM else 5)
        except subprocess.TimeoutExpired:
            continue


def _close_gently(browser: "Browser") -> None:
    """Ask Chromium to quit by itself so it saves the kept profile (cookies...).

    A signal can stop it before it saved the sign-ins. Best effort: on any problem
    the caller still stops the process the hard way.
    """
    try:
        from websockets.sync.client import connect

        with urllib.request.urlopen(browser.endpoint + "/json/version", timeout=2) as r:
            url = json.load(r)["webSocketDebuggerUrl"]
        if urlparse(url).hostname not in ("127.0.0.1", "::1", "localhost"):
            return
        with connect(url, open_timeout=2, close_timeout=1, max_size=1_000_000) as ws:
            ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
    except Exception:
        return
    try:
        browser.proc.wait(8)
    except subprocess.TimeoutExpired:
        pass


def _cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace")


def _release_persistent(profile: Path) -> None:
    """After a crash: stop the Chromium still holding the kept profile, free it."""
    try:
        pid = int((profile / PID_FILE).read_text().strip())
    except (OSError, ValueError):
        pid = 0
    if pid > 1 and f"--user-data-dir={profile}" in _cmdline(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for name in (PID_FILE, "DevToolsActivePort", *SINGLETONS):
        try:
            (profile / name).unlink()
        except OSError:
            pass


def clean_stale_profiles() -> int:
    """After a crash: stop browsers left by an earlier server, drop their folders.

    A folder is only trusted when its process is really a Chromium started on
    that very profile (the pid may have been reused by something else).
    """
    root = run_dir()
    if not root.is_dir():
        return 0
    removed = 0
    for entry in root.iterdir():
        if entry.is_file() and entry.name.endswith(".control.json"):
            entry.unlink(missing_ok=True)  # its browser died with the old server
            continue
        if not entry.is_dir() or entry.is_symlink() or not entry.name.startswith("p-"):
            continue
        try:
            pid = int((entry / PID_FILE).read_text().strip())
        except (OSError, ValueError):
            pid = 0
        if pid > 1 and f"--user-data-dir={entry}" in _cmdline(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        shutil.rmtree(entry, ignore_errors=True)
        removed += 1
    return removed


class Browser:
    """One running Chromium."""

    def __init__(
        self,
        proc: subprocess.Popen[bytes],
        profile: Path,
        port: int,
        persistent: bool = False,
    ) -> None:
        self.id = "b-" + uuid.uuid4().hex[:12]
        self.persistent = persistent
        self.proc = proc
        self.profile = profile
        self.port = port
        self.started = time.time()
        self.last_used = time.monotonic()
        # the CDP view of the page (see ``browser_cdp``), created on first use
        self.page: Any = None
        self.page_lock: Any = None
        self.closers: list[Callable[[], None]] = []
        # What a linked Claude Code window may do (see ``hooks/browser_gate.py``):
        # "guide" = read the page only, "act" = click and type too ; ``paused`` =
        # the user took the hand back, every browser tool is refused.
        self.mode = "guide"
        self.paused = False
        self.pause_reason = (
            ""  # "" = the user took it ; "secret" = closed automatically
        )
        self.secret_grace_until = 0.0  # the secret watch rests until then
        self.linked: set[str] = set()  # ids of the windows sharing this page
        self.on_control: Optional[Callable[[], None]] = None  # the page redraws
        # A kept profile outlives the browser: its control file lives apart, so that
        # stopping the browser still removes it (no file = the window is paused).
        self.control_file = (
            _private_dir(run_dir()) / f"{self.id}.control.json"
            if persistent
            else profile / CONTROL_FILE
        )
        self._write_control()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def touch(self) -> None:
        self.last_used = time.monotonic()

    def _write_control(self) -> None:
        """The state the hook reads at every browser call (private file, atomic)."""
        tmp = self.control_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(
                {
                    "mode": self.mode,
                    "paused": self.paused,
                    "reason": self.pause_reason,
                },
                handle,
            )
        os.replace(tmp, self.control_file)

    def set_control(
        self, mode: Optional[str] = None, paused: Optional[bool] = None
    ) -> None:
        if mode is not None:
            if mode not in MODES:
                raise BrowserError("Unknown mode.")
            self.mode = mode
        if paused is not None:
            was = self.paused
            self.paused = bool(paused)
            self.pause_reason = ""
            if was and not self.paused:
                # The user handed it back on purpose: do not close it again at once
                # for the same key still on the screen.
                self.secret_grace_until = time.monotonic() + 60.0
        self._write_control()
        self._notify()

    def auto_pause(self, reason: str = "secret") -> bool:
        """Close the browser to the windows because a secret may be showing.

        Only when a window shares the page, it is not already paused, and the user
        did not just hand it back. True when it was paused now.
        """
        if not self.linked or self.paused or time.monotonic() < self.secret_grace_until:
            return False
        self.paused = True
        self.pause_reason = reason
        self._write_control()
        self._notify()
        return True

    def _notify(self) -> None:
        if self.on_control is not None:
            try:
                self.on_control()
            except Exception:  # the page may be gone: the control file is written
                pass

    def public(self) -> dict[str, Any]:
        """What the screen may know: never the address or the profile folder."""
        return {
            "id": self.id,
            "started": int(self.started * 1000),
            "idle_seconds": int(time.monotonic() - self.last_used),
            "alive": self.alive,
            "mode": self.mode,
            "paused": self.paused,
            "pause_reason": self.pause_reason,
            "persistent": self.persistent,
        }

    def stop(self) -> None:
        for closer in self.closers:
            try:
                closer()
            except Exception:  # a failing closer must not keep Chromium alive
                pass
        self.closers.clear()
        if self.persistent and self.alive:
            _close_gently(self)
        _kill_group(self.proc)  # whatever is left (helpers, or a refusal to quit)
        if not self.persistent:
            shutil.rmtree(self.profile, ignore_errors=True)
            return
        # The sign-ins stay; what only belongs to this run goes.
        try:
            self.control_file.unlink()
        except OSError:
            pass
        for name in (PID_FILE, "DevToolsActivePort", *SINGLETONS):
            try:
                (self.profile / name).unlink()
            except OSError:
                pass


def _probe(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/json/version", timeout=2
        ) as res:
            return isinstance(json.load(res), dict)
    except (OSError, ValueError):
        return False


def _args(chromium: str, profile: Path) -> list[str]:
    return [
        chromium,
        "--headless=new",
        "--remote-debugging-port=0",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        f"--window-size={WINDOW}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        "about:blank",
    ]


class BrowserManager:
    """The browsers of this server, with their limits."""

    def __init__(self, max_browsers: int = MAX_BROWSERS) -> None:
        self.max_browsers = max_browsers
        self._lock = threading.RLock()
        self._browsers: dict[str, Browser] = {}
        self._swept = False
        # Kept-profile browsers that are shutting down: they still hold the folder, so
        # no new one may start on it and it may not be cleared until they are gone.
        self._closing: set[str] = set()

    # -- starting -------------------------------------------------------------

    def open(self) -> Browser:
        if not browser_mcp.is_enabled():
            raise BrowserError(
                "The browser is off. Turn it on in Settings first.", status=409
            )
        chromium, problem = browser_mcp.chromium_status()
        if not chromium:
            raise BrowserError(problem, status=409)
        persistent = browser_mcp.profile_persistent()
        with self._lock:
            self._drop_dead()
            if not self._swept:
                self._swept = True
                clean_stale_profiles()
            if len(self._browsers) >= self.max_browsers:
                raise BrowserError(
                    f"At most {self.max_browsers} browsers at once. Close one first.",
                    status=409,
                )
            if persistent and (
                self._closing or any(b.persistent for b in self._browsers.values())
            ):
                # One Chromium per profile folder: a second one could not start (and
                # one that is still quitting must be left to save its sign-ins).
                raise BrowserError(
                    "One browser at a time while your sign-ins are kept. "
                    "Close the other one first.",
                    status=409,
                )
            browser = self._start(chromium, persistent)
            self._browsers[browser.id] = browser
            return browser

    def _start(self, chromium: str, persistent: bool = False) -> Browser:
        if persistent:
            profile = _private_dir(persistent_dir())
            _release_persistent(profile)
        else:
            profile = Path(tempfile.mkdtemp(prefix="p-", dir=_private_dir(run_dir())))
            os.chmod(profile, 0o700)

        def drop() -> None:
            if not persistent:  # a kept profile is never deleted by a failed start
                shutil.rmtree(profile, ignore_errors=True)

        try:
            proc = subprocess.Popen(
                _args(chromium, profile),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=terminal_env(os.environ),
                start_new_session=True,
            )
        except OSError as exc:
            drop()
            raise BrowserError(f"Chromium could not start: {exc}", status=500) from exc
        (profile / PID_FILE).write_text(str(proc.pid))
        try:
            port = self._wait_for_port(proc, profile)
        except BrowserError:
            _kill_group(proc)
            drop()
            raise
        return Browser(proc, profile, port, persistent)

    def clear_profile(self) -> str:
        """Move the kept profile to ``~/.jarvis-trash`` (recoverable, never deleted)."""
        with self._lock:
            self._drop_dead()
            if self._closing or any(b.persistent for b in self._browsers.values()):
                raise BrowserError(
                    "Close the browser that uses the profile first.", status=409
                )
            source = persistent_dir()
            if not source.is_dir():
                raise BrowserError("There is no profile to clear.", status=404)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            target = Path.home() / TRASH_DIR / f"{stamp}-browser-profile"
            n = 1
            while target.exists():
                n += 1
                target = target.with_name(f"{stamp}-{n}-browser-profile")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            return str(target)

    @staticmethod
    def _wait_for_port(proc: subprocess.Popen[bytes], profile: Path) -> int:
        end = time.monotonic() + START_TIMEOUT
        port_file = profile / "DevToolsActivePort"
        while time.monotonic() < end:
            if proc.poll() is not None:
                raise BrowserError("Chromium stopped right after starting.", 500)
            try:
                port = int(port_file.read_text().split()[0])
            except (OSError, ValueError, IndexError):
                port = 0
            if port and _probe(port):
                return port
            time.sleep(0.1)
        raise BrowserError("Chromium did not answer in time.", status=504)

    # -- using ----------------------------------------------------------------

    def get(self, bid: str) -> Browser:
        with self._lock:
            browser = self._browsers.get(bid)
        if browser is None or not browser.alive:
            raise BrowserError("Unknown browser.", status=404)
        browser.touch()
        return browser

    def lookup(self, bid: str) -> Optional[Browser]:
        """The live browser with this id, or None (does not count as use)."""
        with self._lock:
            browser = self._browsers.get(bid)
        return browser if browser is not None and browser.alive else None

    def endpoint(self, bid: str) -> str:
        """CDP address, for the server only (never put it in a response)."""
        return self.get(bid).endpoint

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            self._drop_dead()
            return [b.public() for b in self._browsers.values()]

    # -- ending ---------------------------------------------------------------

    def _stop_all(self, victims: list[Browser]) -> None:
        """Stop browsers that are already out of ``_browsers`` (call without the lock).

        The ones that keep a profile stay in ``_closing`` until they are really gone:
        stopping can take seconds (a gentle quit writes the sign-ins first).
        """
        for browser in victims:
            try:
                browser.stop()
            finally:
                with self._lock:
                    self._closing.discard(browser.id)

    def _take(self, bids: list[str]) -> list[Browser]:
        """Take browsers out of the list (with the lock held) and mark kept ones."""
        victims = [self._browsers.pop(b) for b in bids if b in self._browsers]
        self._closing.update(b.id for b in victims if b.persistent)
        return victims

    def close(self, bid: str) -> bool:
        with self._lock:
            victims = self._take([bid])
        self._stop_all(victims)
        return bool(victims)

    def _drop_dead(self) -> None:
        # Already dead: stopping only removes what is left, with no waiting.
        for bid in [k for k, b in self._browsers.items() if not b.alive]:
            self._browsers.pop(bid).stop()

    def reap(self, idle_seconds: float = IDLE_SECONDS) -> list[str]:
        """Stop the browsers nobody used for ``idle_seconds``; return their ids."""
        now = time.monotonic()
        with self._lock:
            self._drop_dead()
            old = [
                k for k, b in self._browsers.items() if now - b.last_used > idle_seconds
            ]
            victims = self._take(old)
        self._stop_all(victims)
        return old

    def close_all(self) -> None:
        with self._lock:
            victims = self._take(list(self._browsers))
        self._stop_all(victims)


def manager(app: Optional[Any] = None) -> BrowserManager:
    """The server's manager (kept on ``app.state``), or a process-wide one."""
    holder = app.state if app is not None else _fallback
    mgr = getattr(holder, "browser_manager", None)
    if mgr is None:
        mgr = BrowserManager()
        holder.browser_manager = mgr
    return mgr


class _Fallback:
    pass


_fallback = _Fallback()
