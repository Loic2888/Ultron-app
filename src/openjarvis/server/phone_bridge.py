"""Talk to Ultron from a phone, through a private Telegram bot.

Safety design (the phone is the riskiest door into the app):

* **No port is opened.** The server only *calls out* to Telegram (long polling),
  so nothing on the network can reach the app because of this feature.
* **One person only.** An update is handled only when the sender, the chat and
  the chat type all match the owner's numeric Telegram id and the chat is a
  private one. Everyone else is ignored without any answer (the bot does not
  even confirm that it exists).
* **Off unless configured.** It needs ``OPENULTRON_PHONE_BOT_TOKEN`` and
  ``OPENULTRON_PHONE_OWNER_ID`` (the older ``OPENJARVIS_PHONE_*`` names still
  work). These ``OPENULTRON_*`` / ``OPENJARVIS_*`` variables are removed
  from the environment of every terminal and ``claude`` child.
* **Same rules as the screen.** The phone talks to an Ultron session: it has no
  shell and every sensitive action (create / delete) shows up as a message with
  Accept / Refuse buttons that only the owner can press.
* **Approvals of the Claude Code windows it follows** come as cards too, with
  the repo, the tool and the exact file change or command. The code decides
  first (``phone_approvals``): what the app's rules would never let through on
  their own (``.git``, ``git push`` to main or forced, unlisted deletions…)
  never gets a card and is refused for a task started from the phone; a
  destructive or outgoing action needs a typed confirmation, not a button.
  Each card has a short single-use token, is answered through the same
  ``decide`` as the app's button, says "already handled" when the app answered
  first, and is refused after a few minutes without an answer (``/stop`` stops
  the window too).
* **Caps** on what can be launched remotely: messages per hour, message size,
  a stop when the subscription windows are nearly used up, and a time limit per
  task.
* **No stale orders.** Messages that arrived while the server was off are
  discarded at start: a deletion typed yesterday must not run today.
* The bot token is part of Telegram's URLs, so request logging is silenced and
  errors never contain the URL.

* **Voice messages are transcribed on this machine** (faster-whisper, local
  model). The audio is downloaded from Telegram, turned into text in memory and
  never sent anywhere else; the text then goes through the same caps as a typed
  message. A voice message is never read as a ``/command``.

What goes through Telegram's servers is the text of your messages, your voice
messages and Ultron's answers. Nothing else leaves the machine because of this
feature.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx
from fastapi import APIRouter, Request

from openjarvis.security.credential_stripper import CredentialStripper
from openjarvis.server import integrations, jarvis_policy, journal, phone_approvals
from openjarvis.server.claude_routes import (
    EDIT_TOOLS,
    SessionLimit,
    make_session,
    manager_of,
)

logger = logging.getLogger("openjarvis.phone")

TELEGRAM_API = "https://api.telegram.org"
POLL_SECONDS = 25
MAX_REPLY_CHARS = 3800  # Telegram refuses more than 4096 per message
MAX_VOICE_SECONDS = 180
MAX_VOICE_BYTES = 8 * 1024 * 1024
# A Claude Code window followed for the owner: say it is still working after this
# long, and never send more than this many characters of one answer (the rest is
# in the app).
WINDOW_SLOW_SECONDS = 120.0
MAX_RELAY_CHARS = 2 * MAX_REPLY_CHARS
# The model that answers on the phone (``OPENULTRON_PHONE_MODEL`` changes it).
DEFAULT_MODEL = "claude-sonnet-5-5"

HELP = (
    "Ultron on your phone.\n\n"
    "Write what you want done (open a project, start a Claude Code chat, "
    "send it instructions...). Creating or deleting anything asks you first, "
    "with buttons.\n\n"
    "You can also send a voice message: it is turned into text on the PC.\n\n"
    "/status  usage and state\n"
    "/stop    interrupt the current task and the window of the active repo\n"
    "/new     start a fresh conversation\n"
    "/help    this text\n\n"
    "A window that needs your approval sends a card: Accept / Refuse, or for "
    "a destructive or outgoing action, reply with the confirmation text shown."
)
# Typed answer that accepts a card needing an explicit confirmation.
CONFIRM_TEXT = re.compile(r"(?i)^confirm\s+([0-9a-f]{8})$")


# What an answer must never carry to the phone: the stripper's patterns (API keys,
# AWS, GitHub, Slack, Bearer) plus the formats it misses.
_MORE_SECRETS = [
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"), "telegram_token"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "github_token"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "github_token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "slack_token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "google_key"),
    (re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"), "jwt"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "private_key",
    ),
]
_ASSIGNED_SECRET = re.compile(
    r"(?i)\b([\w-]*(?:api[_-]?key|secret|token|passw(?:or)?d)[\w-]*)(\s*[=:]\s*)"
    r"[\"']?([^\s\"']{8,})"
)


def scrub(text: str, known: tuple[str, ...] = ()) -> str:
    """Hide secrets in a text before it goes to Telegram."""
    for value in known:
        if value:
            text = text.replace(value, "[REDACTED]")
    text = CredentialStripper().strip(text)
    for pattern, label in _MORE_SECRETS:
        text = pattern.sub(f"[REDACTED:{label}]", text)
    return _ASSIGNED_SECRET.sub(r"\1\2[REDACTED]", text)


@dataclass
class _Turn:
    """What one Claude Code window did since the owner's last message to it."""

    texts: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    slow: Optional[asyncio.Task] = None
    limit: Optional[asyncio.Task] = None  # stops a phone turn that runs too long
    seq: int = -1  # seq of the user message that started the turn being followed
    remote: set[int] = field(default_factory=set)  # user messages sent from the phone


@dataclass(frozen=True)
class PhoneConfig:
    token: str = field(repr=False)  # never printed
    owner_id: int
    max_per_hour: int = 40
    max_text: int = 2000
    five_hour_stop: float = 0.85  # refuse new tasks above this share of the 5 h window
    week_stop: float = 0.95
    turn_timeout: float = 900.0
    window_timeout: float = 1800.0  # longest turn of a window started from the phone
    approval_timeout: float = 600.0  # an unanswered window approval is then refused
    model: str = DEFAULT_MODEL
    api_base: str = TELEGRAM_API

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Optional["PhoneConfig"]:
        def lookup(suffix: str) -> str:
            # The OPENULTRON_ name wins; the old OPENJARVIS_ name is a fallback.
            for prefix in ("OPENULTRON_PHONE_", "OPENJARVIS_PHONE_"):
                value = environ.get(prefix + suffix, "").strip()
                if value:
                    return value
            return ""

        token = lookup("BOT_TOKEN")
        raw_owner = lookup("OWNER_ID")
        if not token or not raw_owner.lstrip("-").isdigit():
            return None
        owner = int(raw_owner)
        if owner <= 0:  # a negative id is a group, never a person
            return None

        def number(name: str, default: float) -> float:
            try:
                value = float(lookup(name) or default)
            except ValueError:
                return default
            return value if value > 0 else default

        return cls(
            token=token,
            owner_id=owner,
            max_per_hour=int(number("MAX_PER_HOUR", 40)),
            max_text=int(number("MAX_TEXT", 2000)),
            turn_timeout=number("TURN_SECONDS", 900.0),
            window_timeout=number("WINDOW_SECONDS", 1800.0),
            approval_timeout=number("APPROVAL_SECONDS", 600.0),
            model=lookup("MODEL") or DEFAULT_MODEL,
        )


class TelegramError(Exception):
    """A Telegram call failed. The message never contains the bot token."""


class TelegramApi:
    def __init__(
        self,
        token: str,
        base: str = TELEGRAM_API,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._url = f"{base}/bot{token}/"
        self._client = client or httpx.AsyncClient(timeout=POLL_SECONDS + 15)

    async def call(self, method: str, **params: Any) -> Any:
        try:
            res = await self._client.post(self._url + method, json=params)
            data = res.json()
        except httpx.HTTPError as exc:
            # str(exc) can contain the URL, which holds the token.
            raise TelegramError(f"network error ({type(exc).__name__})") from None
        except ValueError:
            raise TelegramError(f"bad answer (HTTP {res.status_code})") from None
        if not data.get("ok"):
            raise TelegramError(str(data.get("description") or "Telegram refused"))
        return data.get("result")

    async def get_updates(self, offset: Optional[int], timeout: int) -> list[dict]:
        params: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        return await self.call("getUpdates", **params)

    async def send(
        self, chat_id: int, text: str, buttons: Optional[list[list[dict]]] = None
    ) -> dict:
        params: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        return await self.call("sendMessage", **params)

    async def download(self, file_id: str, max_bytes: int) -> tuple[bytes, str]:
        """Bytes and file name of a Telegram file (the token stays in this class)."""
        info = await self.call("getFile", file_id=file_id)
        path = str((info or {}).get("file_path") or "")
        if not path:
            raise TelegramError("Telegram gave no file path")
        try:
            res = await self._client.get(
                self._url.replace("/bot", "/file/bot", 1) + path
            )
        except httpx.HTTPError as exc:
            raise TelegramError(f"network error ({type(exc).__name__})") from None
        if res.status_code != 200:
            raise TelegramError(f"download failed (HTTP {res.status_code})")
        if len(res.content) > max_bytes:
            raise TelegramError("file too large")
        return res.content, path.rsplit("/", 1)[-1]

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    async def clear_buttons(self, chat_id: int, message_id: int) -> None:
        await self.call(
            "editMessageReplyMarkup",
            chat_id=chat_id,
            message_id=message_id,
            reply_markup={"inline_keyboard": []},
        )

    async def edit_text(self, chat_id: int, message_id: int, text: str) -> None:
        """Replace a card's text and remove its buttons."""
        await self.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup={"inline_keyboard": []},
        )

    async def close(self) -> None:
        await self._client.aclose()


def chunks(text: str, size: int = MAX_REPLY_CHARS) -> list[str]:
    text = text.strip() or "(empty)"
    return [text[i : i + size] for i in range(0, len(text), size)]


class PhoneBridge:
    def __init__(
        self,
        app: Any,
        cfg: PhoneConfig,
        api: Any,
        *,
        home: Optional[Path] = None,
        clock=time.monotonic,
    ) -> None:
        self.app = app
        self.cfg = cfg
        self.api = api
        self.home = (home or Path.home()).resolve()
        self.clock = clock
        self.session = None
        self.pump: Optional[asyncio.Task] = None
        self.timer: Optional[asyncio.Task] = None
        self.sent_at: deque[float] = deque()
        self.usage: dict[str, Optional[float]] = {"five_hour": None, "seven_day": None}
        self.watchers: dict[str, asyncio.Task] = {}  # window id -> relay task
        self.turns: dict[str, _Turn] = {}  # window id -> what its relay is following
        self.relay_at: deque[float] = deque()  # when each relay message was sent
        self.relay_notice_at: Optional[float] = None
        self.model_in_use: Optional[str] = None  # what `claude` says it runs
        self.cards: dict[str, dict[str, Any]] = {}  # short token -> approval card
        # (window id, request id) -> the task that refuses it when unanswered
        self.expiries: dict[tuple[str, str], asyncio.Task] = {}
        self.active_window: Any = None  # the window the phone used last
        self.rejected = 0
        self.stt: Any = None  # local speech-to-text, loaded on the first voice message

    # ---- who may talk ------------------------------------------------------

    def _is_owner(self, user: Any, chat: Any) -> bool:
        owner = self.cfg.owner_id
        return (
            isinstance(user, dict)
            and isinstance(chat, dict)
            and user.get("id") == owner
            and chat.get("id") == owner
            and chat.get("type") == "private"
            and user.get("is_bot") is not True
        )

    # ---- main loop -----------------------------------------------------------

    async def run(self) -> None:
        offset: Optional[int] = None
        pause = 2.0
        # Discard what piled up while the server was off.
        while True:
            try:
                stale = await self.api.get_updates(-1, 0)
                if stale:
                    offset = stale[-1]["update_id"] + 1
                await self.api.send(
                    self.cfg.owner_id,
                    "Ultron is online. Messages sent while it was off were ignored.",
                )
                break
            except TelegramError as exc:
                logger.warning("phone bridge cannot start yet: %s", exc)
                await asyncio.sleep(pause)
                pause = min(60.0, pause * 2)
        pause = 2.0
        while True:
            try:
                updates = await self.api.get_updates(offset, POLL_SECONDS)
                pause = 2.0
                await asyncio.sleep(0.05)  # never spin if Telegram answers at once
                for update in updates:
                    offset = update["update_id"] + 1
                    try:
                        await self.handle_update(update)
                    except Exception:  # noqa: BLE001 - one bad update must not stop the bridge
                        logger.exception("phone bridge: update failed")
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                logger.warning("phone bridge: %s", exc)
                await asyncio.sleep(pause)
                pause = min(60.0, pause * 2)

    async def handle_update(self, update: dict) -> None:
        msg = update.get("message")
        if isinstance(msg, dict):
            if not self._is_owner(msg.get("from"), msg.get("chat")):
                self.rejected += 1
                return
            text = msg.get("text")
            if isinstance(text, str) and text.strip():
                await self._on_text(text.strip())
                return
            voice = msg.get("voice") or msg.get("audio")
            if isinstance(voice, dict):
                await self._on_voice(voice)
            return
        cb = update.get("callback_query")
        if isinstance(cb, dict):
            holder = cb.get("message") if isinstance(cb.get("message"), dict) else {}
            if not self._is_owner(cb.get("from"), holder.get("chat")):
                self.rejected += 1
                return
            await self._on_button(cb)

    # ---- owner text ----------------------------------------------------------

    async def say(self, text: str) -> None:
        for part in chunks(text):
            await self.api.send(self.cfg.owner_id, part)

    async def _on_voice(self, voice: dict) -> None:
        """Transcribe a voice message on this machine, then handle it as a task."""
        duration = voice.get("duration")
        size = voice.get("file_size")
        file_id = voice.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return
        if isinstance(duration, int) and duration > MAX_VOICE_SECONDS:
            return await self.say(
                f"Voice message too long ({duration} s, "
                f"the limit is {MAX_VOICE_SECONDS} s)."
            )
        if isinstance(size, int) and size > MAX_VOICE_BYTES:
            return await self.say("Voice message too big.")
        if self._recent() >= self.cfg.max_per_hour:
            return await self.say(
                f"Hourly limit reached ({self.cfg.max_per_hour} messages). Try later."
            )
        try:
            audio, name = await self.api.download(file_id, MAX_VOICE_BYTES)
        except TelegramError as exc:
            return await self.say(f"Could not download the voice message: {exc}")
        suffix = name.rsplit(".", 1)[-1] if "." in name else "ogg"
        try:
            text = await asyncio.to_thread(self.transcribe, audio, suffix)
        except Exception as exc:  # noqa: BLE001 - tell the owner, whatever it is
            logger.warning(
                "phone bridge: transcription failed (%s)", type(exc).__name__
            )
            return await self.say(
                f"Could not transcribe the voice message ({type(exc).__name__})."
            )
        if not text:
            return await self.say("I heard nothing in that voice message.")
        await self.say(f"Heard: {text}")
        await self._task(text)

    def transcribe(self, audio: bytes, suffix: str) -> str:
        """Speech to text with the local faster-whisper model (blocking)."""
        if self.stt is None:
            from openjarvis.speech.faster_whisper import FasterWhisperBackend

            self.stt = FasterWhisperBackend(
                model_size=os.environ.get("OPENULTRON_PHONE_VOICE_MODEL", "base"),
                device="cpu",
                compute_type="int8",
            )
        return self.stt.transcribe(audio, format=suffix).text.strip()

    async def _on_text(self, text: str) -> None:
        typed = CONFIRM_TEXT.match(text)
        if typed:
            return await self._on_confirm(typed.group(1).lower())
        command = text.split()[0].lower().split("@")[0] if text.startswith("/") else ""
        if command in ("/start", "/help"):
            return await self.say(HELP)
        if command == "/status":
            return await self.say(self._status())
        if command == "/stop":
            return await self._stop()
        if command == "/new":
            await self._drop_session()
            return await self.say("Fresh conversation. What now?")
        if command:
            return await self.say("Unknown command.\n\n" + HELP)
        await self._task(text)

    def _status(self) -> str:
        def pct(v: Optional[float]) -> str:
            return "unknown yet" if v is None else f"{round(v * 100)}%"

        bridge = getattr(self.app.state, "jarvis_bridge", None)
        screen = bridge is not None and bridge.clients > 0
        busy = self.session is not None and self.session.busy
        screen_text = "open" if screen else "closed (open the app for screen actions)"
        left = max(0, self.cfg.max_per_hour - self._recent())
        return (
            f"{'Working' if busy else 'Idle'}.\n"
            f"Model: {self.model_in_use or self.cfg.model}.\n"
            f"Subscription: 5 h window {pct(self.usage['five_hour'])}, "
            f"7 days {pct(self.usage['seven_day'])}.\n"
            f"Screen on the PC: {screen_text}.\n"
            f"Messages left this hour: {left}."
        )

    def _recent(self) -> int:
        now = self.clock()
        while self.sent_at and now - self.sent_at[0] > 3600:
            self.sent_at.popleft()
        return len(self.sent_at)

    async def _task(self, text: str) -> None:
        if len(text) > self.cfg.max_text:
            return await self.say(
                f"Too long ({len(text)} characters, the limit is {self.cfg.max_text})."
            )
        if self._recent() >= self.cfg.max_per_hour:
            return await self.say(
                f"Hourly limit reached ({self.cfg.max_per_hour} messages). Try later."
            )
        five, week = self.usage["five_hour"], self.usage["seven_day"]
        if five is not None and five >= self.cfg.five_hour_stop:
            return await self.say(
                "Remote tasks are paused: the 5 h subscription window is at "
                f"{round(five * 100)}%."
            )
        if week is not None and week >= self.cfg.week_stop:
            return await self.say(
                "Remote tasks are paused: the weekly window is at "
                f"{round(week * 100)}%."
            )
        session = await self._ensure_session()
        if session is None:
            return
        if session.pending:
            return await self.say("Answer the approval above first (Accept or Refuse).")
        if session.busy:
            return await self.say("Still working. Send /stop to interrupt.")
        try:
            await session.send(text)
        except Exception as exc:  # noqa: BLE001 - tell the owner, whatever it is
            detail = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
            return await self.say(f"Could not start: {detail}")
        self.sent_at.append(self.clock())
        self._arm_timer(session)

    # ---- the Ultron session ----------------------------------------------------

    async def _ensure_session(self):
        if self.session is not None and not self.session.closed:
            return self.session
        port = getattr(self.app.state, "bind_port", None)
        if not port:
            await self.say(
                "The server does not know its own port; cannot start Ultron."
            )
            return None
        try:
            self.session = await make_session(
                manager_of(self.app),
                cwd=self.home,
                mode="auto",
                model=self.cfg.model,
                resume=None,
                kind="jarvis",
                api_port=int(port),
            )
        except SessionLimit as exc:
            await self.say(str(exc))
            return None
        self.pump = asyncio.create_task(self._pump(self.session))
        return self.session

    async def _stop(self) -> None:
        """``/stop``: interrupt Ultron and the window of the active repo."""
        stopped: list[str] = []
        if self.session is not None and self.session.busy:
            await self.session.interrupt()
            stopped.append("Ultron")
        win = self.active_window
        if win is not None and not win.closed and win.busy:
            # A pending question would keep the turn waiting: refuse it first.
            for rid in list(getattr(win, "pending", {}) or {}):
                try:
                    await win.decide(rid, False, "Stopped from the phone.")
                except Exception:  # noqa: BLE001 - already answered
                    pass
            try:
                await win.interrupt()
            except Exception:  # noqa: BLE001
                pass
            stopped.append(Path(win.cwd).name)
            journal.log(
                "phone", f"Fenêtre {Path(win.cwd).name} arrêtée depuis le téléphone"
            )
        if not stopped:
            return await self.say("Nothing is running.")
        await self.say("Stopping " + " and ".join(stopped) + "…")

    async def stop_relays(self) -> None:
        for task in list(self.watchers.values()):
            task.cancel()
        self.watchers.clear()
        for task in list(self.expiries.values()):
            task.cancel()
        self.expiries.clear()

    async def _drop_session(self) -> None:
        if self.timer:
            self.timer.cancel()
        if self.pump:
            self.pump.cancel()
        session, self.session = self.session, None
        if session is not None:
            await session.close()
            manager_of(self.app).sessions.pop(session.id, None)
        # Ultron's own cards only: the windows' cards live with their relay.
        for token in [t for t, c in self.cards.items() if not c.get("window")]:
            del self.cards[token]

    def _arm_timer(self, session) -> None:
        if self.timer:
            self.timer.cancel()

        async def limit() -> None:
            await asyncio.sleep(self.cfg.turn_timeout)
            if session.busy:
                try:
                    await session.interrupt()
                except Exception:  # noqa: BLE001
                    pass
                await self.say(
                    "Stopped: the task ran longer than "
                    f"{round(self.cfg.turn_timeout / 60)} minutes."
                )

        self.timer = asyncio.create_task(limit())

    # ---- the Claude Code windows started from the phone ---------------------------

    async def follow_window(self, window, repo: str, title: str = "") -> None:
        """Send the owner every answer of *window* (a Claude Code chat), from now on.

        Called when Ultron opens a window or sends it a prompt. One relay per window,
        independent of Ultron's own turn: it goes on if Ultron's session is stopped."""
        self.active_window = window
        cursor = window.next_seq
        sent_seq = None
        for event in reversed(window.events):  # the message just sent
            if event.get("type") == "jarvis" and event.get("kind") == "user_message":
                cursor = sent_seq = event["seq"]
                break
        task = self.watchers.get(window.id)
        if task is not None and not task.done():
            if sent_seq is not None:
                self._mark_remote(window, self.turns[window.id], sent_seq)
            return
        name = Path(repo or window.cwd).name or str(repo)
        turn = self.turns[window.id] = _Turn()
        if sent_seq is not None:
            turn.remote.add(sent_seq)
        self.watchers[window.id] = asyncio.create_task(
            self._relay(window, name, cursor, turn)
        )
        journal.log("phone", f"Relais Telegram : fenêtre {name} suivie", repo=repo)

    def _mark_remote(self, window, turn: _Turn, seq: int) -> None:
        """This user message came from the phone: its turn gets the time limit."""
        turn.remote.add(seq)
        if turn.seq == seq and turn.limit is None:  # the relay already saw it
            turn.limit = asyncio.create_task(self._window_limit(window, turn))

    async def _window_limit(self, window, turn: _Turn) -> None:
        try:
            await asyncio.sleep(self.cfg.window_timeout)
            if window.busy:
                try:
                    await window.interrupt()
                except Exception:  # noqa: BLE001
                    pass
                name = Path(window.cwd).name
                await self._say_safe(
                    f"Stopped: {name} ran longer than "
                    f"{round(self.cfg.window_timeout / 60)} minutes."
                )
        except asyncio.CancelledError:
            pass

    async def _relay(self, window, name: str, cursor: int, turn: _Turn) -> None:
        try:
            while not window.closed:
                async with window.cond:
                    start = max(cursor, window.first_seq)
                    batch = window.events[start - window.first_seq :]
                    if not batch:
                        try:
                            await asyncio.wait_for(window.cond.wait(), 5.0)
                        except asyncio.TimeoutError:
                            pass
                        continue
                for event in batch:
                    cursor = event["seq"] + 1
                    await self._on_window_event(window, name, event, turn)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("phone bridge: window relay failed")
        finally:
            for task in (turn.slow, turn.limit):
                if task:
                    task.cancel()
            self.watchers.pop(window.id, None)
            self.turns.pop(window.id, None)
            await self._close_window_cards(window.id, "the window was closed")

    async def _say_safe(self, text: str) -> None:
        """Send a relay message to the owner, within the hourly limit.

        A Telegram failure is logged and never ends a relay. Past the limit
        (the same number as the owner's own messages per hour) the owner is told
        once, then nothing is sent until the hour has passed: the answers stay in
        the app."""
        now = self.clock()
        while self.relay_at and now - self.relay_at[0] > 3600:
            self.relay_at.popleft()
        if len(self.relay_at) >= self.cfg.max_per_hour:
            if self.relay_notice_at is None or now - self.relay_notice_at > 3600:
                self.relay_notice_at = now
                text = (
                    f"Relay paused: {self.cfg.max_per_hour} messages from your "
                    "windows in the last hour. Their answers stay in the app."
                )
            else:
                journal.log(
                    "phone", "Relais Telegram : message retenu (limite horaire)"
                )
                return
        else:
            self.relay_at.append(now)
        try:
            await self.say(text)
        except TelegramError as exc:
            logger.warning("phone bridge: could not send a relay message: %s", exc)
            journal.log(
                "phone", f"Relais Telegram : envoi échoué ({exc})", level="warn"
            )

    async def _on_window_event(self, window, name: str, event: dict, turn: _Turn):
        kind = event.get("type")
        if kind == "jarvis":
            what = event.get("kind")
            if what == "user_message":
                turn.texts.clear()
                turn.files.clear()
                turn.seq = event["seq"]
                for task in (turn.slow, turn.limit):
                    if task:
                        task.cancel()
                turn.slow = asyncio.create_task(self._still_working(name))
                turn.limit = None
                if turn.seq in turn.remote:
                    turn.limit = asyncio.create_task(self._window_limit(window, turn))
            elif what == "approval":
                await self._window_approval(window, name, event, turn)
            elif what == "approval_resolved":
                await self._window_resolved(window, event)
            elif what == "process_exit":
                await self._close_window_cards(window.id, "the window stopped")
                if event.get("during_turn"):
                    await self._say_safe(f"📂 {name}: the window stopped unexpectedly.")
        elif kind == "assistant" and not event.get("replayed"):
            for block in (event.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and str(block.get("text", "")).strip():
                    turn.texts.append(str(block["text"]).strip())
                elif (
                    block.get("type") == "tool_use" and block.get("name") in EDIT_TOOLS
                ):
                    args = (
                        block.get("input")
                        if isinstance(block.get("input"), dict)
                        else {}
                    )
                    path = args.get("file_path") or args.get("notebook_path")
                    if isinstance(path, str) and path:
                        rel = self._relative(path, window.cwd)
                        if rel not in turn.files:
                            turn.files.append(rel)
        elif kind == "result":
            for task in (turn.slow, turn.limit):
                if task:
                    task.cancel()
            turn.slow = turn.limit = None
            await self._send_window_answer(name, event, turn)
            turn.texts.clear()
            turn.files.clear()

    @staticmethod
    def _relative(path: str, cwd: str) -> str:
        try:
            return str(Path(path).resolve().relative_to(Path(cwd).resolve()))
        except (ValueError, OSError):
            return Path(path).name

    async def _still_working(self, name: str) -> None:
        try:
            await asyncio.sleep(WINDOW_SLOW_SECONDS)
            await self._say_safe(f"⏳ {name} is still working…")
        except asyncio.CancelledError:
            pass

    async def _send_window_answer(self, name: str, event: dict, turn: _Turn) -> None:
        failed = event.get("is_error") is True
        answer = event.get("result") if isinstance(event.get("result"), str) else ""
        answer = answer.strip() or "\n\n".join(turn.texts)
        if failed and event.get("subtype") == "error_during_execution" and not answer:
            head, answer = "stopped", "Interrupted."
        elif failed:
            head = "error"
            answer = answer or str(event.get("subtype") or "unknown error")
        else:
            head, answer = "done", answer or "(no text)"
        if len(answer) > MAX_RELAY_CHARS:
            answer = (
                answer[:MAX_RELAY_CHARS].rstrip()
                + "\n… (shortened, the rest is in the app)"
            )
        body = f"📂 {name} — {head}\n\n{scrub(answer, (self.cfg.token,))}"
        if turn.files:
            shown = ", ".join(turn.files[:8])
            more = f" (+{len(turn.files) - 8})" if len(turn.files) > 8 else ""
            body += f"\n\nFiles changed ({len(turn.files)}): {shown}{more}"
        journal.log("phone", f"Relais Telegram : réponse de {name} ({head})")
        await self._say_safe(body)

    # ---- approvals of the followed windows ------------------------------------

    @staticmethod
    def _is_remote(turn: Optional[_Turn]) -> bool:
        """The turn being answered was started from the phone."""
        return turn is not None and turn.seq in turn.remote

    async def _window_approval(
        self, window, name: str, event: dict, turn: _Turn
    ) -> None:
        """A followed window asks for a permission: a card, or nothing at all."""
        rid = event.get("request_id")
        tool = str(event.get("tool_name") or "?")
        short = jarvis_policy.short_name(tool)
        if not isinstance(rid, str) or not rid:
            await self._say_safe(
                f"📂 {name} waits for your approval in the app ({short}). "
                "Answer it on the PC."
            )
            return
        level, why = phone_approvals.risk(
            tool, event.get("input"), window.cwd, getattr(window, "rules", None)
        )
        minutes = max(1, round(self.cfg.approval_timeout / 60))
        if level == phone_approvals.BLOCKED:
            journal.log(
                "phone",
                f"Approbation non relayée sur Telegram ({short}, {name}) : {why}",
                repo=window.cwd,
            )
            if self._is_remote(turn):
                try:
                    await window.decide(
                        rid, False, f"Not allowed from the phone: {why}."
                    )
                except Exception:  # noqa: BLE001 - answered in the app meanwhile
                    return
                await self._say_safe(
                    f"📂 {name}: refused {short} ({why}). "
                    "This is never allowed from the phone."
                )
                return
            self._arm_expiry(window, name, rid, short)
            await self._say_safe(
                f"📂 {name} waits for your approval in the app ({short}): {why}, "
                "so it cannot be answered from the phone."
            )
            return
        detail = scrub(
            phone_approvals.describe(tool, event.get("input"), window.cwd),
            (self.cfg.token,),
        )
        token = secrets.token_hex(4)
        head = f"🔐 📂 {name} asks your approval ({short}):\n{detail}"
        if level == phone_approvals.CONFIRM:
            foot = (
                f"⚠️ {why[:1].upper() + why[1:]}. To accept, reply exactly:\n"
                f"confirm {token}"
            )
            buttons = [[{"text": "Refuse", "callback_data": f"n:{token}"}]]
        else:
            foot = ""
            buttons = [
                [
                    {"text": "Accept", "callback_data": f"y:{token}"},
                    {"text": "Refuse", "callback_data": f"n:{token}"},
                ]
            ]
        if self._is_remote(turn):
            foot += f"\nRefused automatically after {minutes} min without an answer."
        text = head[: MAX_REPLY_CHARS - len(foot) - 4].rstrip() + "\n\n" + foot.strip()
        try:
            card = await self.api.send(self.cfg.owner_id, text, buttons)
        except TelegramError as exc:
            logger.warning("phone bridge: could not send an approval card: %s", exc)
            return
        self.cards[token] = {
            "request_id": rid,
            "session": window,
            "window": window.id,
            "name": name,
            "tool": short,
            "confirm": level == phone_approvals.CONFIRM,
            "text": text,
            "message_id": (card or {}).get("message_id"),
        }
        self._arm_expiry(window, name, rid, short)
        journal.log(
            "phone",
            f"Approbation envoyée sur Telegram ({short}, {name})",
            repo=window.cwd,
        )

    def _arm_expiry(self, window, name: str, rid: str, tool: str) -> None:
        key = (window.id, rid)
        old = self.expiries.pop(key, None)
        if old:
            old.cancel()
        self.expiries[key] = asyncio.create_task(self._expire(window, name, rid, tool))

    async def _expire(self, window, name: str, rid: str, tool: str) -> None:
        """Refuse an approval left unanswered, for a turn started from the phone."""
        try:
            await asyncio.sleep(self.cfg.approval_timeout)
        except asyncio.CancelledError:
            return
        self.expiries.pop((window.id, rid), None)
        if not self._is_remote(self.turns.get(window.id)):
            return  # typed in the app: the screen is where it is answered
        minutes = max(1, round(self.cfg.approval_timeout / 60))
        token = self._card_of(window.id, rid)
        card = self.cards.pop(token) if token else None  # nobody may use it now
        try:
            await window.decide(
                rid, False, f"No answer within {minutes} minutes: refused."
            )
        except Exception:  # noqa: BLE001 - answered in the app meanwhile
            await self._edit_card(card, "☑️ Already handled in the app.")
            return
        journal.log("phone", f"Approbation expirée, refusée ({tool}, {name})")
        await self._edit_card(card, "⌛ Expired: refused.")
        await self._say_safe(
            f"⌛ 📂 {name}: no answer to the {tool} approval within {minutes} min, "
            "so it was refused."
        )

    def _card_of(self, wid: str, rid: Any) -> Optional[str]:
        for token, card in self.cards.items():
            if card.get("window") == wid and card.get("request_id") == rid:
                return token
        return None

    async def _close_card(self, rid: Any, wid: str, note: str) -> None:
        """The card can no longer be used: drop its token, say why on it."""
        token = self._card_of(wid, rid)
        if token is not None:
            await self._edit_card(self.cards.pop(token, None), note)

    async def _edit_card(self, card: Optional[dict], note: str) -> None:
        """Add the outcome under a card's text and remove its buttons."""
        if not card or not card.get("message_id"):
            return
        try:
            await self.api.edit_text(
                self.cfg.owner_id, card["message_id"], f"{card['text']}\n\n{note}"
            )
        except TelegramError:
            pass

    async def _window_resolved(self, window, event: dict) -> None:
        """Answered (in the app or here): the card is spent."""
        rid = event.get("request_id")
        task = self.expiries.pop((window.id, str(rid)), None)
        if task:
            task.cancel()
        answer = "accepted" if event.get("allow") else "refused"
        await self._close_card(
            rid, window.id, f"☑️ Already handled in the app ({answer})."
        )

    async def _close_window_cards(self, wid: str, why: str) -> None:
        for key in [k for k in self.expiries if k[0] == wid]:
            self.expiries.pop(key).cancel()
        for token in [t for t, c in self.cards.items() if c.get("window") == wid]:
            await self._edit_card(self.cards.pop(token, None), f"✖️ Closed: {why}.")

    async def _answer_window_card(self, token: str, allow: bool) -> str:
        """Answer a window card once, through the app's own ``decide``."""
        card = self.cards.pop(token, None)  # single use, whatever happens next
        if card is None:
            return "This request is no longer open."
        task = self.expiries.pop((card["window"], str(card["request_id"])), None)
        if task:
            task.cancel()
        try:
            await card["session"].decide(str(card["request_id"]), allow)
        except Exception:  # noqa: BLE001 - answered in the app first
            note = "☑️ Already handled in the app."
            reply = "Already answered."
        else:
            note = (
                "✅ Accepted from the phone." if allow else "❌ Refused from the phone."
            )
            reply = "Accepted." if allow else "Refused."
            journal.log(
                "phone",
                f"{'Accepté' if allow else 'Refusé'} depuis le téléphone : "
                f"{card['tool']} ({card['name']})",
            )
        await self._edit_card(card, note)
        return reply

    async def _on_confirm(self, token: str) -> None:
        card = self.cards.get(token)
        if card is None or not card.get("window"):
            return await self.say("This confirmation is no longer open.")
        if not card.get("confirm"):
            return await self.say("Use the Accept button of that card.")
        await self.say(await self._answer_window_card(token, True))

    # ---- what Ultron says ---------------------------------------------------------

    async def _pump(self, session) -> None:
        cursor = session.next_seq
        texts: list[str] = []
        try:
            while not session.closed:
                async with session.cond:
                    start = max(cursor, session.first_seq)
                    batch = session.events[start - session.first_seq :]
                    if not batch:
                        try:
                            await asyncio.wait_for(session.cond.wait(), 5.0)
                        except asyncio.TimeoutError:
                            pass
                        continue
                for event in batch:
                    cursor = event["seq"] + 1
                    await self._on_event(session, event, texts)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.exception("phone bridge: event pump failed")

    async def _on_event(self, session, event: dict, texts: list[str]) -> None:
        kind = event.get("type")
        if kind == "assistant" and not event.get("replayed"):
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    if str(block.get("text", "")).strip():
                        texts.append(str(block["text"]).strip())
        elif kind == "system" and event.get("subtype") == "init":
            model = event.get("model")
            if isinstance(model, str) and model:
                self.model_in_use = model
        elif kind == "rate_limit_event":
            windows = ((event.get("rate_limit_info") or {}).get("unifiedWindows")) or {}
            for name in ("five_hour", "seven_day"):
                value = (windows.get(name) or {}).get("utilization")
                if isinstance(value, (int, float)):
                    self.usage[name] = float(value)
        elif kind == "result":
            if self.timer:
                self.timer.cancel()
            failed = event.get("is_error") is True
            if (
                failed
                and event.get("subtype") == "error_during_execution"
                and not event.get("result")
            ):
                body = "Stopped."
            elif texts:
                body = "\n\n".join(texts)
            elif failed:
                why = event.get("result") or event.get("subtype") or "unknown error"
                body = f"Failed: {why}"
            else:
                body = "Done."
            texts.clear()
            await self.say(body)
        elif kind == "jarvis":
            await self._on_jarvis_event(session, event)

    async def _on_jarvis_event(self, session, event: dict) -> None:
        what = event.get("kind")
        if what == "approval":
            tool = str(event.get("tool_name") or "")
            ask = jarvis_policy.ASKS.get(
                jarvis_policy.short_name(tool), jarvis_policy.short_name(tool)
            )
            detail = integrations.describe(
                jarvis_policy.short_name(tool), event.get("input") or {}
            )
            token = secrets.token_hex(4)
            card = await self.api.send(
                self.cfg.owner_id,
                f"Ultron asks your permission to {ask}:\n{detail}".rstrip(),
                [
                    [
                        {"text": "Accept", "callback_data": f"y:{token}"},
                        {"text": "Refuse", "callback_data": f"n:{token}"},
                    ]
                ],
            )
            self.cards[token] = {
                "request_id": event.get("request_id"),
                "session": session,
                "message_id": (card or {}).get("message_id"),
            }
        elif what == "approval_resolved":
            for token, card in list(self.cards.items()):
                if card.get("window"):
                    continue
                if card["request_id"] == event.get("request_id"):
                    del self.cards[token]
                    if card["message_id"]:
                        try:
                            await self.api.clear_buttons(
                                self.cfg.owner_id, card["message_id"]
                            )
                        except TelegramError:
                            pass
        elif what == "process_exit" and event.get("during_turn"):
            detail = str(event.get("stderr") or "").strip()
            await self.say(f"Ultron stopped unexpectedly. {detail}".strip())

    async def _on_button(self, cb: dict) -> None:
        data = str(cb.get("data") or "")
        verb, _, token = data.partition(":")
        card = self.cards.get(token)
        if verb not in ("y", "n") or card is None:
            return await self.api.answer_callback(
                cb.get("id", ""), "This request is no longer open."
            )
        if card.get("window"):
            if verb == "y" and card.get("confirm"):
                return await self.api.answer_callback(
                    cb.get("id", ""), "Reply with the confirmation text instead."
                )
            reply = await self._answer_window_card(token, verb == "y")
            return await self.api.answer_callback(cb.get("id", ""), reply)
        try:
            await card["session"].decide(str(card["request_id"]), verb == "y")
        except Exception:  # noqa: BLE001 - e.g. the request was answered on the PC
            self.cards.pop(token, None)
            return await self.api.answer_callback(cb.get("id", ""), "Already answered.")
        await self.api.answer_callback(
            cb.get("id", ""), "Accepted." if verb == "y" else "Refused."
        )


def install_phone_bridge(app: Any, environ: Optional[Mapping[str, str]] = None) -> None:
    """Start the bridge with the server, when (and only when) it is configured."""
    env = os.environ if environ is None else environ
    state: dict[str, Any] = {}

    @app.on_event("startup")
    async def _start_phone() -> None:
        cfg = PhoneConfig.from_env(env)
        if cfg is None:
            return
        # The bot token is inside Telegram's URLs: never let a library log them.
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        api = TelegramApi(cfg.token, cfg.api_base)
        bridge = PhoneBridge(app, cfg, api)
        state.update(api=api, bridge=bridge, task=asyncio.create_task(bridge.run()))
        app.state.phone_bridge = bridge
        logger.info("phone bridge enabled (Telegram, one owner)")

    @app.on_event("shutdown")
    async def _stop_phone() -> None:
        task = state.get("task")
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        bridge = state.get("bridge")
        if bridge is not None:
            await bridge.stop_relays()
            await bridge._drop_session()
        api = state.get("api")
        if api is not None:
            await api.close()


def create_phone_router() -> Any:
    """``GET /v1/phone/status``: is the phone bot on? (never returns a secret)."""
    from openjarvis.server.workspace_routes import guard

    router = APIRouter(tags=["phone"])

    @router.get("/v1/phone/status")
    async def phone_status(request: Request) -> dict[str, Any]:
        guard(request)
        cfg = PhoneConfig.from_env(os.environ)
        return {
            "configured": cfg is not None,
            "running": getattr(request.app.state, "phone_bridge", None) is not None,
            "max_per_hour": cfg.max_per_hour if cfg else None,
            "max_text": cfg.max_text if cfg else None,
            "turn_seconds": cfg.turn_timeout if cfg else None,
            "approval_seconds": cfg.approval_timeout if cfg else None,
            "model": cfg.model if cfg else None,
            "five_hour_stop": cfg.five_hour_stop if cfg else None,
            "week_stop": cfg.week_stop if cfg else None,
        }

    return router
