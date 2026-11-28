"""What the Integrations page controls: switches, the mail account, connector list.

Everything is local (``<config dir>`` = ``~/.openjarvis`` or ``$OPENJARVIS_HOME``):

* ``integrations.json`` the keys the owner turned **off** for Ultron (the
  assistant). Windows of Claude Code are not affected: they see every connector
  of the Claude account, as before;
* ``mail.json`` the SMTP account used by Ultron to send mail (mode 0600). A
  password typed here is stored in that file only, never returned, never logged;
  without it the ``OPENULTRON_MAIL_*`` variables are used;
* the list of connectors comes from ``claude mcp list`` (the official program,
  subscription login). It takes about ten seconds, so it is read in the
  background and cached for five minutes.

Keys: ``github``, ``mail``, ``connector:<name>`` (name as Claude shows it, for
example ``connector:Gmail``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

from openjarvis.server import journal

CONNECTOR_CACHE_SECONDS = 300.0
CONNECTOR_TIMEOUT = 90
_KEY = re.compile(r"^(github|mail|connector:[A-Za-z0-9 ._()&+-]{1,60})$")
_LINE = re.compile(r"^(?P<name>.+?): (?P<url>.+?) - (?P<mark>\S+)\s*(?P<text>.*)$")
_lock = threading.Lock()


def _dir() -> Path:
    return journal.journal_dir().parent


# -- switches ---------------------------------------------------------------


def valid_key(key: str) -> bool:
    return bool(_KEY.match(key or ""))


def load_disabled() -> set[str]:
    try:
        data = json.loads((_dir() / "integrations.json").read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    items = data.get("disabled") if isinstance(data, dict) else None
    return {k for k in items or [] if isinstance(k, str) and valid_key(k)}


def is_enabled(key: str) -> bool:
    return key not in load_disabled()


def set_enabled(key: str, enabled: bool) -> set[str]:
    if not valid_key(key):
        raise ValueError("Unknown integration.")
    with _lock:
        disabled = load_disabled()
        (disabled.discard if enabled else disabled.add)(key)
        _dir().mkdir(parents=True, exist_ok=True)
        (_dir() / "integrations.json").write_text(
            json.dumps({"disabled": sorted(disabled)}), "utf-8"
        )
    journal.log(
        "integrations",
        f"Intégration {'activée' if enabled else 'désactivée'} pour Ultron : {key}",
    )
    return disabled


def connector_key(display_name: str) -> str:
    return f"connector:{display_name}"


def tool_connector(tool: str) -> Optional[str]:
    """``mcp__claude_ai_Google_Calendar__list_events`` -> ``Google Calendar``."""
    match = re.match(r"^mcp__claude_ai_(.+?)__[^_].*$", tool)
    return match.group(1).replace("_", " ") if match else None


# -- mail account -----------------------------------------------------------

_MAIL_FIELDS = ("SMTP_HOST", "SMTP_PORT", "USER", "PASSWORD", "FROM")
_STORE_KEYS = {
    "SMTP_HOST": "host",
    "SMTP_PORT": "port",
    "USER": "user",
    "PASSWORD": "password",
    "FROM": "from",
}


def _mail_file() -> dict[str, str]:
    try:
        data = json.loads((_dir() / "mail.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def mail_setting(name: str) -> str:
    """The value from ``mail.json``, else from ``OPENULTRON_MAIL_<name>``."""
    stored = _mail_file().get(_STORE_KEYS.get(name, ""), "").strip()
    return stored or os.environ.get(f"OPENULTRON_MAIL_{name}", "").strip()


def mail_source() -> Optional[str]:
    if all(
        _mail_file().get(_STORE_KEYS[n], "").strip()
        for n in ("SMTP_HOST", "USER", "PASSWORD")
    ):
        return "app"
    if all(
        os.environ.get(f"OPENULTRON_MAIL_{n}", "").strip()
        for n in ("SMTP_HOST", "USER", "PASSWORD")
    ):
        return "env"
    return None


def save_mail(host: str, port: Any, user: str, password: str, sender: str = "") -> None:
    host, user, sender = host.strip(), user.strip(), sender.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{1,252}", host):
        raise ValueError("The mail server name is not valid.")
    try:
        number = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("The port must be a number.") from exc
    if not 1 <= number <= 65535:
        raise ValueError("The port must be between 1 and 65535.")
    if not re.fullmatch(
        r"[^\s@<>,;\"']{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,}", user
    ):
        raise ValueError("The account must be a mail address.")
    password = password.replace(" ", "").strip()  # Google shows it in groups of 4
    if not password or len(password) > 200 or "\n" in password:
        raise ValueError("The password is empty or not valid.")
    data = {"host": host, "port": str(number), "user": user, "password": password}
    if sender:
        data["from"] = sender
    with _lock:
        _dir().mkdir(parents=True, exist_ok=True)
        path = _dir() / "mail.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data))
        os.chmod(path, 0o600)
    journal.log("integrations", f"Compte d'envoi de mail enregistré : {user}")


def clear_mail() -> None:
    try:
        (_dir() / "mail.json").unlink()
    except OSError:
        pass
    journal.log("integrations", "Compte d'envoi de mail retiré de l'application")


def mail_public() -> dict[str, Any]:
    """What the page may show: no password."""
    return {
        "configured": mail_source() is not None,
        "source": mail_source(),
        "user": mail_setting("USER") or None,
        "host": mail_setting("SMTP_HOST") or None,
        "port": mail_setting("SMTP_PORT") or None,
    }


# -- connectors (claude mcp list) -------------------------------------------

_cache: dict[str, Any] = {"items": [], "checked_at": None, "refreshing": False}


def parse_mcp_list(text: str) -> list[dict[str, Any]]:
    items = []
    for line in text.splitlines():
        match = _LINE.match(line.strip())
        if not match:
            continue
        name = match.group("name")
        text_state = match.group("text").lower()
        if "connected" in text_state and "needs" not in text_state:
            state = "connected"
        elif "authentication" in text_state or "needs" in text_state:
            state = "needs_auth"
        else:
            state = "failed"
        source = "claude.ai" if name.startswith("claude.ai ") else "local"
        display = name.removeprefix("claude.ai ").strip()
        items.append({"name": display, "source": source, "state": state})
    return items


def _claude_path() -> Optional[str]:
    from openjarvis.server.integrations import _env  # same cleaned environment

    return shutil.which("claude", path=_env().get("PATH"))


def _refresh_connectors() -> None:
    try:
        binary = _claude_path()
        if binary is None:
            return
        from openjarvis.server.integrations import _env

        res = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [binary, "mcp", "list"],
            cwd=Path.home(),
            capture_output=True,
            text=True,
            timeout=CONNECTOR_TIMEOUT,
            env=_env(),
            check=False,
        )
        items = parse_mcp_list(res.stdout)
        if items:
            with _lock:
                _cache["items"] = items
                _cache["checked_at"] = int(time.time())
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        with _lock:
            _cache["refreshing"] = False


def connectors(refresh: bool = False, background: bool = True) -> dict[str, Any]:
    """The cached list; starts a background read when it is old or ``refresh``."""
    with _lock:
        checked = _cache["checked_at"]
        stale = checked is None or time.time() - checked > CONNECTOR_CACHE_SECONDS
        start = (refresh or stale) and not _cache["refreshing"]
        if start:
            _cache["refreshing"] = True
    if start:
        if background:
            threading.Thread(target=_refresh_connectors, daemon=True).start()
        else:
            _refresh_connectors()
    disabled = load_disabled()
    with _lock:
        items = [
            {**i, "enabled": connector_key(i["name"]) not in disabled}
            for i in _cache["items"]
        ]
        return {
            "items": items,
            "checked_at": _cache["checked_at"],
            "refreshing": _cache["refreshing"],
        }
