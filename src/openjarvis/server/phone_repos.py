"""Which repo the phone talks to: recognising "go to X", finding X, remembering it.

No model is involved: a short sentence is matched by pattern and the repo is found by
name among the git repositories of the home folder.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

# « passe sur X », « va sur le repo X », « travaille sur le projet X », « switch to X »…
_SWITCH = re.compile(
    r"(?is)^\s*(?:passe|passer|va|vas|aller|bascule|basculer|change|changer|"
    r"travaille|travailler|switch|go|work)\s+(?:sur|vers|on|to|in)\s+"
    r"(?:(?:(?:le|la|les|the)\s+|l['’])\s*)?(?:(?:repo|repository|d[ée]p[ôo]t|projet|project)\s+)?"
    r"(?P<name>[^\n,;:?]+?)[\s.!]*$"
)
_CONJUNCTIONS = re.compile(r"(?i)\b(?:et|puis|and|then|pour|to|afin|because|car)\b")
MAX_NAME_WORDS = 4
STATE_VERSION = 1


_QUOTED_NAME = re.compile(r"""(?s)^\s*(?:"([^"]+)"|'([^']+)'|«([^»]+)»)\s*(.*)$""")
_QUOTES = "\"'`«»“”"


def split_repo_command(rest: str) -> tuple[str, str]:
    """``/repo`` arguments: the repo name (quoted if it has spaces), then an optional
    prompt for its Claude Code window. Quotes around the prompt are dropped."""
    quoted = _QUOTED_NAME.match(rest)
    if quoted:
        name = next(g for g in quoted.groups()[:3] if g)
        prompt = quoted.group(4)
    else:
        parts = rest.strip().split(None, 1)
        name = parts[0] if parts else ""
        prompt = parts[1] if len(parts) > 1 else ""
    return name.strip(), prompt.strip().strip(_QUOTES).strip()


def norm(name: str) -> str:
    """A repo name compared without case, spaces, dashes or underscores."""
    return re.sub(r"[\s_-]+", "", name.lower())


def parse_switch(text: str) -> Optional[str]:
    """The repo name in a short "go to X" sentence, else None (an ordinary prompt)."""
    match = _SWITCH.match(text)
    if match is None:
        return None
    name = match.group("name").strip().strip("\"'`«»")
    words = name.split()
    if not name or len(words) > MAX_NAME_WORDS or _CONJUNCTIONS.search(name):
        return None
    return name


def pick(
    query: str, found: list[dict[str, str]], exact_only: bool
) -> list[dict[str, str]]:
    """The repos *query* means: those named exactly so, else (``/repo``) those
    whose name contains it."""
    wanted = norm(query)
    exact = [r for r in found if norm(r["name"]) == wanted]
    if exact:
        return exact
    return [] if exact_only else [r for r in found if wanted in norm(r["name"])]


def load_active(path: Optional[Path]) -> Optional[str]:
    """The repo that was active before the server stopped, if it is still there."""
    if path is None:
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    repo = data.get("active_repo") if isinstance(data, dict) else None
    return repo if isinstance(repo, str) and Path(repo).is_dir() else None


def save_active(path: Optional[Path], repo: Optional[str]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        state: dict[str, Any] = {"version": STATE_VERSION, "active_repo": repo}
        tmp.write_text(json.dumps(state), "utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # the active repo is a convenience, never a failure
