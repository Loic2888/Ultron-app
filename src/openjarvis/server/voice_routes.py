"""Dictation for the chat windows: speech to text, on this machine.

The microphone button of a Claude Code window records a few seconds in the browser and
sends the sound here ; it comes back as text that is put in the message box (nothing is
sent to Claude before the user presses Send). The model is the same local
faster-whisper that reads the Telegram voice messages: no audio and no text ever
leaves the machine, nothing is kept (the sound lives in a temporary file while it is
transcribed), and neither the sound nor the text is logged or journaled.

Same gates as the files and the terminal (loopback bind and Host, known Origin, per
process token). One transcription at a time, a size cap, and a short list of formats.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import threading
from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for voice routes")

from openjarvis.server import journal
from openjarvis.server.workspace_routes import guard

MAX_BYTES = 8 * 1024 * 1024  # a couple of minutes of compressed speech
MAX_CHARS = 20_000
FORMATS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


def model_size() -> str:
    return (
        os.environ.get("OPENULTRON_VOICE_MODEL")
        or os.environ.get("OPENULTRON_PHONE_VOICE_MODEL")
        or "small"
    )


def language() -> str | None:
    """Spoken language given to the model (French by default).

    Auto-detection is unreliable on a short clip (a 4-word sentence came back
    in Greek). ``OPENULTRON_VOICE_LANGUAGE`` changes it ("en"...); "auto" gives
    detection back to the model.
    """
    value = (os.environ.get("OPENULTRON_VOICE_LANGUAGE") or "fr").strip().lower()
    return None if value in ("", "auto") else value


def available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def _backend(app: Any) -> Any:
    """The speech model of this server (built once, on first use)."""
    stt = getattr(app.state, "voice_stt", None)
    if stt is None:
        from openjarvis.speech.faster_whisper import FasterWhisperBackend

        stt = FasterWhisperBackend(
            model_size=model_size(), device="cpu", compute_type="int8"
        )
        app.state.voice_stt = stt
    return stt


async def _read_body(request: Request) -> bytes:
    """The sound sent, never more than ``MAX_BYTES`` (checked while it arrives)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="That recording is too long.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(status_code=413, detail="That recording is too long.")
        chunks.append(chunk)
    return b"".join(chunks)


def create_voice_router() -> APIRouter:
    router = APIRouter(tags=["voice"])
    lock = threading.Lock()  # one transcription at a time (memory, and the model)

    @router.get("/v1/voice/status")
    async def status(request: Request) -> dict[str, Any]:
        guard(request)
        return {"available": available(), "model": model_size(), "max_bytes": MAX_BYTES}

    @router.post("/v1/voice/transcribe")
    async def transcribe(request: Request) -> dict[str, Any]:
        guard(request)
        kind = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        suffix: Optional[str] = FORMATS.get(kind)
        if suffix is None:
            raise HTTPException(
                status_code=415, detail="That sound format is not supported."
            )
        if not available():
            raise HTTPException(
                status_code=501,
                detail="Voice input needs faster-whisper (uv sync --extra desktop).",
            )
        audio = await _read_body(request)
        if len(audio) < 200:  # not even a header: nothing was recorded
            raise HTTPException(status_code=400, detail="The recording is empty.")
        if not lock.acquire(blocking=False):
            raise HTTPException(
                status_code=429, detail="Already transcribing: wait a moment."
            )

        def work() -> Any:
            try:
                return _backend(request.app).transcribe(
                    audio, format=suffix, language=language(), vad_filter=True
                )
            finally:
                lock.release()

        try:
            result = await asyncio.to_thread(work)
        except (
            Exception
        ) as exc:  # never echo what the decoder says (it may quote paths)
            raise HTTPException(
                status_code=500,
                detail=f"Could not transcribe that recording ({type(exc).__name__}).",
            ) from exc
        text = (result.text or "").strip()[:MAX_CHARS]
        seconds = float(getattr(result, "duration_seconds", 0.0) or 0.0)
        # The length only: what was said stays between the user and the message box.
        journal.log("claude", f"Dictée vocale ({seconds:.0f} s)")
        return {
            "text": text,
            "language": getattr(result, "language", None),
            "duration_seconds": round(seconds, 1),
        }

    return router
