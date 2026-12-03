"""Headless browser (Playwright MCP) for the Claude Code windows of the app.

Off by default; turned on from Settings (``<config dir>/browser.json``). When on,
each new window gets its own ``@playwright/mcp`` server: headless, profile kept
in memory (nothing of your own browser or sign-ins), the Chromium that is
already on this machine, screenshots in a private temp folder (never in your
repos), browser closed after 5 minutes without use. The rules on what it may
open live in ``hooks/browser_gate.py`` (imposed in code, not by a prompt).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
from pathlib import Path
from typing import Any, Optional

PACKAGE = "@playwright/mcp@0.0.86"  # pinned: a new release is reviewed, then bumped
IDLE_MS = 5 * 60 * 1000
SERVER_NAME = "playwright"
INSTALL_HINT = "npx playwright install chromium"


def config_dir() -> Path:
    home = os.environ.get("OPENJARVIS_HOME")
    return Path(home) if home else Path.home() / ".openjarvis"


def settings_path() -> Path:
    return config_dir() / "browser.json"


def is_enabled() -> bool:
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and raw.get("enabled") is True


def set_enabled(enabled: bool) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"enabled": bool(enabled)}), encoding="utf-8")
    os.replace(tmp, path)


def find_chromium() -> Optional[str]:
    """The newest Playwright Chromium already installed on this machine."""
    roots = [
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
        str(Path.home() / ".cache" / "ms-playwright"),
    ]
    found: list[tuple[int, str]] = []
    for root in filter(None, roots):
        for path in glob.glob(
            os.path.join(root, "chromium-*", "chrome-linux*", "chrome")
        ):
            tag = Path(path).parts[-3].split("-")[-1]
            if os.access(path, os.X_OK) and tag.isdigit():
                found.append((int(tag), path))
    return max(found)[1] if found else None


def status() -> dict[str, Any]:
    chromium = find_chromium()
    npx = shutil.which("npx")
    problem = ""
    if not npx:
        problem = "Node.js (npx) was not found."
    elif not chromium:
        problem = f"No Chromium found. Install one with: {INSTALL_HINT}"
    return {
        "enabled": is_enabled(),
        "available": not problem,
        "problem": problem,
        "chromium": chromium,
        "package": PACKAGE,
    }


def mcp_servers(output_dir: str) -> Optional[dict[str, Any]]:
    """The ``mcpServers`` entry for one window, or None (off, or not installed)."""
    if not is_enabled():
        return None
    chromium, npx = find_chromium(), shutil.which("npx")
    if not chromium or not npx:
        return None
    return {
        SERVER_NAME: {
            "command": npx,
            "args": [
                "-y",
                PACKAGE,
                "--headless",
                "--isolated",
                "--executable-path",
                chromium,
                "--idle-timeout",
                str(IDLE_MS),
                "--output-dir",
                output_dir,
            ],
        }
    }
