"""Dictation: sound in, text out, on this machine, behind the usual gates."""

from __future__ import annotations

import logging
import math
import os
import shutil
import struct
import subprocess
import threading
import time
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import terminal_routes as tr
from openjarvis.server import voice_routes as vr
from openjarvis.server import workspace_routes as wr

FRONTEND = "http://localhost:5173"
LOCAL_HOST = "localhost:8010"
SOUND = b"RIFF-not-a-real-sound-but-long-enough-for-the-header-check" * 8


class Result:
    def __init__(self, text="hello there", language="en", seconds=2.4):
        self.text, self.language, self.duration_seconds = text, language, seconds


class Fake:
    """Stands in for faster-whisper: records what it was given."""

    def __init__(self, result=None, error=None, gate=None):
        self.calls: list[tuple[bytes, str]] = []
        self.languages: list = []
        self.vad: list = []
        self.result, self.error, self.gate = result or Result(), error, gate

    def transcribe(self, audio, *, format="wav", language=None, vad_filter=False):
        self.calls.append((audio, format))
        self.languages.append(language)
        self.vad.append(vad_filter)
        if self.gate is not None:
            self.gate.wait(10)
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(vr, "available", lambda: True)
    return tmp_path


def _app(fake=None, bind_host="127.0.0.1"):
    app = FastAPI()
    app.include_router(vr.create_voice_router())
    app.state.allowed_origins = [FRONTEND]
    app.state.bind_host = bind_host
    if fake is not None:
        app.state.voice_stt = fake
    return app


@pytest.fixture()
def api():
    made = []

    def make(fake=None, bind_host="127.0.0.1"):
        app = _app(fake, bind_host)
        client = TestClient(app, base_url="http://localhost:8010")
        client.__enter__()
        made.append(client)
        headers = {
            "origin": FRONTEND,
            "host": LOCAL_HOST,
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        return app, client, headers

    yield make
    for c in made:
        c.__exit__(None, None, None)


def post(client, headers, body=SOUND, kind="audio/webm"):
    return client.post(
        "/v1/voice/transcribe", headers={**headers, "content-type": kind}, content=body
    )


# -- the gates -------------------------------------------------------------


def test_every_voice_route_needs_the_gates(api):
    app, c, h = api(Fake())
    calls = [
        lambda hh: c.get("/v1/voice/status", headers=hh),
        lambda hh: post(c, hh),
    ]
    bare = {k: v for k, v in h.items() if k != wr.TOKEN_HEADER}
    for call in calls:
        assert call(bare).status_code == 403
        assert call({**h, wr.TOKEN_HEADER: "wrong"}).status_code == 403
        assert call({**h, "origin": "http://evil.example"}).status_code == 403
        assert call({**h, "host": "evil.example"}).status_code == 403
    _app2, c2, h2 = api(Fake(), bind_host="0.0.0.0")
    assert post(c2, h2).status_code == 403  # a server open to the network


def test_the_gate_is_checked_before_the_sound_is_read(api):
    fake = Fake()
    app, c, h = api(fake)
    res = post(c, {k: v for k, v in h.items() if k != wr.TOKEN_HEADER})
    assert res.status_code == 403 and fake.calls == []


def test_status_says_what_is_available(api):
    app, c, h = api(Fake())
    res = c.get("/v1/voice/status", headers=h).json()
    assert res["available"] is True and res["model"] == "small"
    assert res["max_bytes"] == vr.MAX_BYTES


# -- the sound -------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,suffix",
    [
        ("audio/webm", "webm"),
        ("audio/webm;codecs=opus", "webm"),
        ("Audio/WEBM; codecs=opus", "webm"),
        ("audio/ogg", "ogg"),
        ("audio/mp4", "mp4"),
        ("audio/wav", "wav"),
        ("audio/mpeg", "mp3"),
    ],
)
def test_the_format_follows_the_content_type(api, kind, suffix):
    fake = Fake()
    app, c, h = api(fake)
    res = post(c, h, kind=kind)
    assert res.status_code == 200, res.text
    assert fake.calls == [(SOUND, suffix)]


@pytest.mark.parametrize(
    "kind",
    ["", "text/plain", "application/json", "video/webm", "audio/x-evil", "image/png"],
)
def test_other_formats_are_refused(api, kind):
    fake = Fake()
    app, c, h = api(fake)
    assert post(c, h, kind=kind).status_code == 415
    assert fake.calls == []


def test_an_empty_or_tiny_recording_is_refused(api):
    fake = Fake()
    app, c, h = api(fake)
    for body in (b"", b"abc", b"x" * 199):
        assert post(c, h, body=body).status_code == 400
    assert fake.calls == []


def test_a_recording_that_is_too_big_is_refused(api, monkeypatch):
    monkeypatch.setattr(vr, "MAX_BYTES", 4096)
    fake = Fake()
    app, c, h = api(fake)
    assert post(c, h, body=b"x" * 4097).status_code == 413
    assert post(c, h, body=b"x" * 4096).status_code == 200
    assert len(fake.calls) == 1


def test_a_missing_dependency_is_said_plainly(api, monkeypatch):
    monkeypatch.setattr(vr, "available", lambda: False)
    app, c, h = api(Fake())
    res = post(c, h)
    assert res.status_code == 501 and "faster-whisper" in res.json()["detail"]
    assert c.get("/v1/voice/status", headers=h).json()["available"] is False


# -- the text --------------------------------------------------------------


def test_the_language_is_french_unless_told_otherwise(api, monkeypatch):
    monkeypatch.delenv("OPENULTRON_VOICE_LANGUAGE", raising=False)
    fake = Fake()
    app, c, h = api(fake)
    post(c, h)
    monkeypatch.setenv("OPENULTRON_VOICE_LANGUAGE", "en")
    post(c, h)
    monkeypatch.setenv("OPENULTRON_VOICE_LANGUAGE", "auto")
    post(c, h)
    assert fake.languages == ["fr", "en", None]
    assert fake.vad == [True, True, True]  # silence must not become words


def test_the_text_comes_back_trimmed_and_capped(api):
    app, c, h = api(
        Fake(Result(text="  bonjour tout le monde \n", language="fr", seconds=3.26))
    )
    body = post(c, h).json()
    assert body == {
        "text": "bonjour tout le monde",
        "language": "fr",
        "duration_seconds": 3.3,
    }
    app, c, h = api(Fake(Result(text="x" * (vr.MAX_CHARS + 500))))
    assert len(post(c, h).json()["text"]) == vr.MAX_CHARS
    app, c, h = api(Fake(Result(text="")))
    assert post(c, h).json()["text"] == ""  # silence is not an error


def test_what_is_said_is_never_logged_or_journaled(api, home, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    noted: list[str] = []
    monkeypatch.setattr(vr.journal, "log", lambda cat, msg, **kw: noted.append(msg))
    secret = "mon mot de passe est correct horse battery staple"
    app, c, h = api(Fake(Result(text=secret, seconds=5)))
    assert post(c, h).json()["text"] == secret
    everything = caplog.text
    for path in (home / "oj").rglob("*"):
        if path.is_file():
            everything += path.read_text(errors="ignore")
    assert "correct horse" not in everything
    assert noted == ["Dictée vocale (5 s)"]  # only the length is noted


def test_a_failure_does_not_echo_what_the_decoder_says(api):
    boom = RuntimeError("cannot open /home/loic/secret/path.webm: corrupt")
    app, c, h = api(Fake(error=boom))
    res = post(c, h)
    assert res.status_code == 500
    assert "/home/loic" not in res.text and "RuntimeError" in res.json()["detail"]
    # the lock is free again after a failure
    app.state.voice_stt = Fake()
    assert post(c, h).status_code == 200


def test_one_transcription_at_a_time(api):
    gate = threading.Event()
    slow = Fake(gate=gate)
    app, c, h = api(slow)
    first: list = []
    t = threading.Thread(target=lambda: first.append(post(c, h)))
    t.start()
    for _ in range(100):
        if slow.calls:
            break
        time.sleep(0.05)
    assert slow.calls, "the first transcription never started"
    assert post(c, h).status_code == 429  # the second one waits for its turn
    gate.set()
    t.join(10)
    assert first[0].status_code == 200
    assert post(c, h).status_code == 200  # free again


# -- the real model (skipped when it is not installed or not cached) -------


def _tone(path, seconds=1.2):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000)))
                for i in range(int(16000 * seconds))
            )
        )


HUB = os.path.expanduser(
    "~/.cache/huggingface/hub"
)  # the real one, before HOME changes
MODEL_CACHE = os.path.join(HUB, "models--Systran--faster-whisper-small")
real = pytest.mark.skipif(
    not (vr.available.__wrapped__() if hasattr(vr.available, "__wrapped__") else True)
    or not os.path.isdir(MODEL_CACHE),
    reason="needs faster-whisper and its cached small model",
)


@real
@pytest.mark.parametrize("fmt", ["wav", "webm"])
def test_the_real_model_decodes_what_the_browser_sends(api, tmp_path, monkeypatch, fmt):
    if fmt == "webm" and not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg to make a webm sample")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")  # never download in a test
    monkeypatch.setenv("HF_HUB_CACHE", HUB)  # HOME is a temporary folder here
    monkeypatch.setattr(vr, "available", lambda: True)
    wav = tmp_path / "tone.wav"
    _tone(wav)
    sample = wav
    if fmt == "webm":
        sample = tmp_path / "tone.webm"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(wav),
                "-c:a",
                "libopus",
                str(sample),
            ],
            check=True,
        )
    app, c, h = api()  # the real backend, built on first use
    res = post(c, h, body=sample.read_bytes(), kind=f"audio/{fmt}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body["text"], str)  # a tone says nothing, but it was decoded
    assert 1.0 <= body["duration_seconds"] <= 1.5


@real
def test_silence_stays_empty_with_the_real_model(api, tmp_path, monkeypatch):
    """Whisper invents "Sous-titres ... Amara.org" on silence unless filtered."""
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_CACHE", HUB)
    monkeypatch.delenv("OPENULTRON_VOICE_LANGUAGE", raising=False)
    monkeypatch.delenv("OPENULTRON_VOICE_MODEL", raising=False)
    monkeypatch.delenv("OPENULTRON_PHONE_VOICE_MODEL", raising=False)
    monkeypatch.setattr(vr, "available", lambda: True)
    quiet = tmp_path / "silence.wav"
    with wave.open(str(quiet), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000 * 3)
    app, c, h = api()
    res = post(c, h, body=quiet.read_bytes(), kind="audio/wav")
    assert res.status_code == 200, res.text
    assert res.json()["text"] == ""
