"""Clone a git repository into a folder of the home directory.

Used by the "Clone repository" button and by the assistant (``clone_repo``).
Cloning only copies a remote repository to the disk; it creates nothing on the
remote side. Rules, all checked here:

* the address is ``https://host/path``, ``owner/name`` (GitHub) or
  ``git@github.com:owner/name``; anything else (``file:``, ``ext::``, ``ssh://``
  with options, a local path, a leading ``-``) is refused;
* the target is ``<parent>/<name>``, ``parent`` being an existing folder the
  caller already confined to ``$HOME``; an existing target is never touched;
* the program is started without a shell, never asks a question
  (``GIT_TERMINAL_PROMPT=0``) and uses ``gh`` for GitHub when it is logged in,
  so private repositories work without handing a token to this code.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from openjarvis.server.terminal_routes import terminal_env

CLONE_TIMEOUT = 300
_SHORT = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}$"
)
_HTTPS = re.compile(
    r"^https://[A-Za-z0-9][A-Za-z0-9.-]{0,252}(:\d{1,5})?/[^\s\x00-\x1f]{1,300}$"
)
_SCP = re.compile(
    r"^git@github\.com:([A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99})$"
)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


def parse_address(raw: str) -> tuple[str, Optional[str]]:
    """Return ``(address for git, "owner/name" when it is on GitHub else None)``."""
    text = str(raw or "").strip()
    if not text or text.startswith("-"):
        raise ValueError("Give the repository address (https://… or owner/name).")
    if _SHORT.match(text):
        slug = text.removesuffix(".git")
        return f"https://github.com/{slug}", slug
    match = _SCP.match(text)
    if match:
        slug = match.group(1).removesuffix(".git")
        return f"https://github.com/{slug}", slug
    if _HTTPS.match(text) and "@" not in text.split("/")[2]:
        parts = text.removesuffix("/").removesuffix(".git").split("/")
        if parts[2].lower() in ("github.com", "www.github.com") and len(parts) >= 5:
            return text, f"{parts[3]}/{parts[4]}"
        return text, None
    raise ValueError(
        "Use an https:// address, owner/name, or git@github.com:owner/name."
    )


def default_name(address: str) -> str:
    last = address.removesuffix("/").removesuffix(".git").rsplit("/", 1)[-1]
    return last


def clone_repo(address: str, parent: Path, name: str = "") -> Path:
    """Clone into ``parent/name`` and return the new folder."""
    url, slug = parse_address(address)
    if not parent.is_dir():
        raise ValueError("The destination is not a folder.")
    folder_name = (name or default_name(url)).strip()
    if not _NAME.match(folder_name):
        raise ValueError("Folder name: letters, digits, dot, dash or underscore only.")
    target = parent / folder_name
    if target.exists() or target.is_symlink():
        raise ValueError("A file or folder with this name already exists.")

    env = terminal_env(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = "https"
    env["PATH"] = os.environ.get("PATH", "")
    gh = shutil.which("gh") if slug else None
    if gh:
        cmd = [gh, "repo", "clone", slug or "", str(target), "--", "--quiet"]
    else:
        cmd = ["git", "clone", "--quiet", "--", url, str(target)]
    try:
        res = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            cmd,
            cwd=parent,
            capture_output=True,
            text=True,
            timeout=CLONE_TIMEOUT,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ValueError("git is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("The clone took too long and was stopped.") from exc
    if res.returncode != 0 or not (target / ".git").exists():
        why = (res.stderr or res.stdout or "").strip().splitlines()
        raise ValueError(
            " ".join(why[-2:])[:300]
            or "The clone failed (check the address and your access)."
        )
    return target
