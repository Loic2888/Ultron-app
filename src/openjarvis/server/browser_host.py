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

from openjarvis.server import browser_mcp
from openjarvis.server.terminal_routes import terminal_env

MAX_BROWSERS = 3
IDLE_SECONDS = 30 * 60
START_TIMEOUT = 15.0
WINDOW = "1280,800"
PID_FILE = "pid"
CONTROL_FILE = "jarvis-control.json"  # read by hooks/browser_gate.py
MODES = ("guide", "act")


class BrowserError(Exception):
    """A browser cannot be started or found (message safe to show)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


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


def _cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace")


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

    def __init__(self, proc: subprocess.Popen[bytes], profile: Path, port: int) -> None:
        self.id = "b-" + uuid.uuid4().hex[:12]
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
        self.control_file = profile / CONTROL_FILE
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
        }

    def stop(self) -> None:
        for closer in self.closers:
            try:
                closer()
            except Exception:  # a failing closer must not keep Chromium alive
                pass
        self.closers.clear()
        _kill_group(self.proc)
        shutil.rmtree(self.profile, ignore_errors=True)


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

    # -- starting -------------------------------------------------------------

    def open(self) -> Browser:
        if not browser_mcp.is_enabled():
            raise BrowserError(
                "The browser is off. Turn it on in Settings first.", status=409
            )
        status = browser_mcp.status()
        chromium = status["chromium"]
        if not chromium:
            raise BrowserError(status["problem"], status=409)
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
            browser = self._start(chromium)
            self._browsers[browser.id] = browser
            return browser

    def _start(self, chromium: str) -> Browser:
        profile = Path(tempfile.mkdtemp(prefix="p-", dir=_private_dir(run_dir())))
        os.chmod(profile, 0o700)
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
            shutil.rmtree(profile, ignore_errors=True)
            raise BrowserError(f"Chromium could not start: {exc}", status=500) from exc
        (profile / PID_FILE).write_text(str(proc.pid))
        try:
            port = self._wait_for_port(proc, profile)
        except BrowserError:
            _kill_group(proc)
            shutil.rmtree(profile, ignore_errors=True)
            raise
        return Browser(proc, profile, port)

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

    def close(self, bid: str) -> bool:
        with self._lock:
            browser = self._browsers.pop(bid, None)
        if browser is None:
            return False
        browser.stop()
        return True

    def _drop_dead(self) -> None:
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
            victims = [self._browsers.pop(k) for k in old]
        for browser in victims:
            browser.stop()
        return old

    def close_all(self) -> None:
        with self._lock:
            victims = list(self._browsers.values())
            self._browsers.clear()
        for browser in victims:
            browser.stop()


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
