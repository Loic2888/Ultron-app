"""The repos followed from the phone, and which one is active (#53).

One conversation on Telegram, one **active repo**: plain messages go to the
Claude Code window of that repo, and only its answers are relayed in full. A
window of another repo keeps working; when it finishes, the owner gets one line.

The registry is kept in a small local file (``~/.openjarvis/phone_repos.json``,
mode 0600) so the active repo survives a restart of the server. It holds paths,
repo names, the screen's chat keys and a state word: never a secret, never the
text of an answer.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

MAX_ENTRIES = 50
MAX_NAME_CHARS = 60

# What a state word means on the phone (``/repos``).
STATE_LABELS = {
    "working": "en cours",
    "waiting": "en attente (approbation)",
    "done": "terminé",
    "error": "en erreur",
    "stopped": "arrêté",
    "open": "ouvert",
}

# "passe sur X", "repasse sur X", "va sur le repo X", "switch to X"...
# The name is short (a folder name, at most four words): a longer sentence is an
# instruction for the window, not a switch.
_SWITCH = re.compile(
    r"(?i)^\s*(?:ultron\s*[,:]?\s*)?"
    r"(?:(?:re)?pass(?:e|ons|ez)\s+(?:sur|à|a|au)|"
    r"(?:re)?va\s+(?:sur|dans)|allons\s+sur|bascule\s+sur|"
    r"switch\s+to|go\s+to|move\s+to)\s+"
    r"(?:(?:le|la|l'|the)\s*)?(?:(?:repo|dépôt|depot|projet|project|repository)\s+)?"
    r"(?P<name>[\w.\- ]{1,60}?)\s*[.!?…]*\s*$"
)
_TO_ULTRON = re.compile(r"(?i)^\s*ultron\b\s*[,:!]?")


def repos_file() -> Path:
    """Where the registry lives (replaced in tests)."""
    return Path.home() / ".openjarvis" / "phone_repos.json"


def parse_switch(text: str) -> Optional[str]:
    """The repo name in "passe sur X" (or similar), else None."""
    match = _SWITCH.match(text or "")
    if not match:
        return None
    name = match.group("name").strip(" .-")
    if not name or len(name.split()) > 4:
        return None
    return name


def to_ultron(text: str) -> bool:
    """A message that starts with "Ultron" is for Ultron, not for the window."""
    return bool(_TO_ULTRON.match(text or ""))


@dataclass
class RepoEntry:
    path: str
    name: str
    chat: str = ""  # the screen's key of the followed chat
    window: str = ""  # server session id of that chat (not kept across restarts)
    title: str = ""
    state: str = "open"
    at: float = 0.0  # when the state last changed (epoch seconds)


class RepoRegistry:
    """Followed repos and the active one, saved to a local file."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path
        self.active: Optional[str] = None
        self.entries: dict[str, RepoEntry] = {}
        self._load()

    # ---- file ----------------------------------------------------------------

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for path, raw in (data.get("repos") or {}).items():
            if not isinstance(raw, dict) or not isinstance(path, str):
                continue
            self.entries[path] = RepoEntry(
                path=path,
                name=str(raw.get("name") or Path(path).name),
                chat=str(raw.get("chat") or ""),
                title=str(raw.get("title") or ""),
                state=str(raw.get("state") or "open"),
                at=float(raw.get("at") or 0.0),
            )  # the window id is not reloaded: server sessions do not survive
        active = data.get("active")
        if isinstance(active, str) and active in self.entries:
            self.active = active

    def save(self) -> None:
        if self.path is None:
            return
        repos = {}
        for path, entry in self.entries.items():
            item = asdict(entry)
            del item["path"], item["window"]
            repos[path] = item
        data = {"version": 1, "active": self.active, "repos": repos}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".phone_repos.")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError:
            pass  # losing the active repo on a restart is not worth a crash

    # ---- entries ---------------------------------------------------------------

    @staticmethod
    def key(path: str) -> str:
        try:
            return str(Path(path).resolve())
        except OSError:
            return str(path)

    def get(self, path: str) -> Optional[RepoEntry]:
        return self.entries.get(self.key(path))

    def note(
        self,
        path: str,
        *,
        chat: str = "",
        window: str = "",
        title: str = "",
        state: Optional[str] = None,
    ) -> RepoEntry:
        """Remember (or update) the followed window of a repo."""
        key = self.key(path)
        entry = self.entries.get(key)
        if entry is None:
            entry = self.entries[key] = RepoEntry(path=key, name=Path(key).name)
        if chat:
            entry.chat = chat
        if window:
            entry.window = window
        if title:
            entry.title = title
        if state:
            entry.state = state
        entry.at = time.time()
        self._trim()
        self.save()
        return entry

    def path_of(self, window: str, default: str) -> str:
        """The repo a followed window belongs to (its cwd when unknown)."""
        for entry in self.entries.values():
            if window and entry.window == window:
                return entry.path
        return default

    def set_state(self, path: str, state: str) -> None:
        entry = self.get(path)
        if entry is not None and entry.state != state:
            entry.state = state
            entry.at = time.time()
            self.save()

    def activate(self, path: str) -> RepoEntry:
        entry = self.note(path)
        self.active = entry.path
        self.save()
        return entry

    def active_entry(self) -> Optional[RepoEntry]:
        return self.entries.get(self.active) if self.active else None

    def is_active(self, path: str) -> bool:
        """No active repo yet means every window is relayed in full (as before)."""
        return self.active is None or self.key(path) == self.active

    def _trim(self) -> None:
        if len(self.entries) <= MAX_ENTRIES:
            return
        old = sorted(
            (e for e in self.entries.values() if e.path != self.active),
            key=lambda e: e.at,
        )
        for entry in old[: len(self.entries) - MAX_ENTRIES]:
            del self.entries[entry.path]
