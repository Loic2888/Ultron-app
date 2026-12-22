"""Phone access through Telegram, tested against a fake Telegram (no network)."""

# ruff: noqa: E501, F811

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import time

import httpx
import pytest
from fastapi import FastAPI

from openjarvis.server import phone_bridge as pb
from tests.server.test_claude_routes import home  # noqa: F401  (fixture)

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX only")

OWNER = 4242
TOKEN = "123456:SECRET-TOKEN-VALUE"

# Fake `claude` for a Jarvis session. "tools: a|b@path" asks permission for each
# tool, "hang" waits for an interrupt, anything else is echoed.
FAKE = r"""#!{python}
import json, os, sys
def out(d): print(json.dumps(d), flush=True)
def result(**kw): out({{"type": "result", "subtype": "success", "is_error": False, "result": "ok", **kw}})
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request" and msg["request"]["subtype"] == "interrupt":
        out({{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": None}})
        continue
    if msg.get("type") != "user":
        continue
    text = msg["message"]["content"]
    argv = sys.argv
    model = argv[argv.index("--model") + 1] if "--model" in argv else "default-model"
    out({{"type": "system", "subtype": "init", "session_id": "99999999-aaaa-bbbb-cccc-000000000000", "model": model}})
    out({{"type": "rate_limit_event", "rate_limit_info": {{"unifiedWindows": {{
        "five_hour": {{"utilization": float(os.environ.get("FAKE_FIVE", "0.1"))}},
        "seven_day": {{"utilization": 0.2}}}}}}}})
    if text == "hang":
        continue
    if text.startswith("tools:"):
        seen = []
        for i, name in enumerate(text.split("tools:", 1)[1].strip().split("|")):
            tool, _, path = name.partition("@")
            out({{"type": "control_request", "request_id": "q%d" % i, "request": {{
                "subtype": "can_use_tool", "tool_name": tool, "display_name": tool,
                "input": {{"path": path}} if path else {{}}}}}})
            reply = json.loads(sys.stdin.readline())
            seen.append(tool + ":" + reply["response"]["response"]["behavior"])
        out({{"type": "assistant", "message": {{"role": "assistant", "content": [
            {{"type": "text", "text": ";".join(seen)}}]}}}})
        result()
    else:
        out({{"type": "assistant", "message": {{"role": "assistant", "content": [
            {{"type": "text", "text": "echo: " + text}}]}}}})
        result()
"""


@pytest.fixture()
def fake_claude(tmp_path, monkeypatch):
    path = tmp_path / "fake-claude"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", str(path))


class FakeWindow:
    """The part of a Claude Code chat the relay reads: events, a condition, a cwd."""

    kind = "code"
    proc = None  # no process: a manager's clean-up at exit has nothing to kill

    def __init__(self, cwd="/home/x/Ultron-app"):
        self.id = "w1"
        self.cwd = cwd
        self.closed = False
        self.first_seq = 0
        self.next_seq = 0
        self.events: list[dict] = []
        self.cond = asyncio.Condition()
        self.busy = True
        self.interrupted = False
        self.pending: dict = {}
        self.sent: list[str] = []

    async def send(self, text, images=None):
        self.sent.append(text)
        self.busy = True

    async def interrupt(self):
        self.interrupted = True
        self.busy = False

    def forget_config(self):  # the manager calls it when the server stops
        pass

    async def close(self):
        self.closed = True

    async def push(self, *events):
        async with self.cond:
            for event in events:
                self.events.append({"seq": self.next_seq, **event})
                self.next_seq += 1
            self.cond.notify_all()


USER = {"type": "jarvis", "kind": "user_message", "text": "go"}


def said(text, name="Ultron-app", **kw):
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        **kw,
    }


def edit(path):
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": path}}
            ],
        },
    }


def done(text="all done", **kw):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": text,
        **kw,
    }


class FakeTelegram:
    """Records what the bridge sends; replies like the Bot API."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[list[dict]] = []
        self.fail_next = None

    async def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        params = json.loads(request.content or b"{}")
        self.calls.append((method, params))
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        if method == "getUpdates":
            await asyncio.sleep(0.01)  # a real long poll waits; never spin the loop
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": self.updates.pop(0) if self.updates else [],
                },
            )
        if method == "getFile":
            return httpx.Response(
                200, json={"ok": True, "result": {"file_path": "voice/file_1.oga"}}
            )
        if "/file/bot" in request.url.path:
            return httpx.Response(200, content=b"OggS-fake-audio")
        if method == "sendMessage":
            n = sum(1 for m, _ in self.calls if m == "sendMessage")
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 100 + n}}
            )
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self):
        return [p["text"] for m, p in self.calls if m == "sendMessage"]

    def last_card(self):
        for m, p in reversed(self.calls):
            if m == "sendMessage" and "reply_markup" in p:
                return p
        return None


def msg(text, user=OWNER, chat=OWNER, chat_type="private", is_bot=False):
    return {
        "update_id": 1,
        "message": {
            "from": {"id": user, "is_bot": is_bot},
            "chat": {"id": chat, "type": chat_type},
            "text": text,
        },
    }


def ultron(text, **kw):
    """A message for the assistant (everything else goes to the repo's window)."""
    return msg("/ultron " + text, **kw)


def voice_msg(duration=5, size=1000, user=OWNER, chat=OWNER, chat_type="private"):
    m = msg("", user=user, chat=chat, chat_type=chat_type)
    del m["message"]["text"]
    m["message"]["voice"] = {
        "file_id": "F1",
        "duration": duration,
        "file_size": size,
    }
    return m


def press(data, user=OWNER, chat=OWNER, chat_type="private"):
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb1",
            "from": {"id": user},
            "data": data,
            "message": {"chat": {"id": chat, "type": chat_type}},
        },
    }


def make(app=None, **cfg):
    app = app or FastAPI()
    app.state.bind_port = 8010
    fake = FakeTelegram()
    api = pb.TelegramApi(
        TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    )
    config = pb.PhoneConfig(token=TOKEN, owner_id=OWNER, **cfg)
    bridge = pb.PhoneBridge(app, config, api, home=None)
    # Never call a real `claude` for the recommended next step in tests.
    bridge.recommender = Recommender()
    bridge.suggestion_wait = 0.0
    bridge.load_usage = lambda: None  # never read the real ~/.openjarvis journal
    return bridge, fake


class Recommender:
    """Stands in for generate_recommendation: records calls, returns `text`."""

    def __init__(self, text=None, windows=None):
        self.text = text
        self.windows = windows or {}
        self.calls: list[dict] = []

    async def __call__(self, **kw):
        self.calls.append(kw)
        return self.text, self.windows


async def settle(bridge, fake, until, secs=10):
    for _ in range(int(secs * 50)):
        if until():
            return True
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out; sent={fake.sent()}")


async def finish(bridge):
    await bridge._drop_session()
    await bridge.api.close()


# ---------------------------------------------------------------------------


class TestConfig:
    def test_needs_both_values(self):
        assert pb.PhoneConfig.from_env({}) is None
        assert pb.PhoneConfig.from_env({"OPENULTRON_PHONE_BOT_TOKEN": "t"}) is None
        assert pb.PhoneConfig.from_env({"OPENULTRON_PHONE_OWNER_ID": "5"}) is None

    def test_owner_must_be_a_positive_number(self):
        for bad in ("abc", "-100123", "0", "12.5", ""):
            assert (
                pb.PhoneConfig.from_env(
                    {
                        "OPENULTRON_PHONE_BOT_TOKEN": "t",
                        "OPENULTRON_PHONE_OWNER_ID": bad,
                    }
                )
                is None
            )

    def test_reads_values_and_limits(self):
        cfg = pb.PhoneConfig.from_env(
            {
                "OPENULTRON_PHONE_BOT_TOKEN": " t ",
                "OPENULTRON_PHONE_OWNER_ID": "77",
                "OPENULTRON_PHONE_MAX_PER_HOUR": "5",
                "OPENULTRON_PHONE_MAX_TEXT": "oops",
            }
        )
        assert (cfg.token, cfg.owner_id, cfg.max_per_hour, cfg.max_text) == (
            "t",
            77,
            5,
            2000,
        )

    def test_the_model_defaults_to_sonnet_5_5_and_can_be_set(self):
        base = {
            "OPENULTRON_PHONE_BOT_TOKEN": "t",
            "OPENULTRON_PHONE_OWNER_ID": "77",
        }
        assert pb.PhoneConfig.from_env(base).model == "claude-sonnet-5-6"
        assert (
            pb.PhoneConfig.from_env(
                {**base, "OPENULTRON_PHONE_MODEL": " sonnet "}
            ).model
            == "sonnet"
        )
        old = {**base, "OPENJARVIS_PHONE_MODEL": "claude-opus-5-5"}
        assert pb.PhoneConfig.from_env(old).model == "claude-opus-5-5"
        both = {**old, "OPENULTRON_PHONE_MODEL": "claude-sonnet-5-5"}
        assert pb.PhoneConfig.from_env(both).model == "claude-sonnet-5-5"

    def test_the_old_openjarvis_names_still_work(self):
        cfg = pb.PhoneConfig.from_env(
            {
                "OPENJARVIS_PHONE_BOT_TOKEN": "old",
                "OPENJARVIS_PHONE_OWNER_ID": "5",
                "OPENJARVIS_PHONE_MAX_PER_HOUR": "9",
            }
        )
        assert (cfg.token, cfg.owner_id, cfg.max_per_hour) == ("old", 5, 9)

    def test_the_openultron_names_win_over_the_old_ones(self):
        cfg = pb.PhoneConfig.from_env(
            {
                "OPENULTRON_PHONE_BOT_TOKEN": "new",
                "OPENJARVIS_PHONE_BOT_TOKEN": "old",
                "OPENULTRON_PHONE_OWNER_ID": "7",
                "OPENJARVIS_PHONE_OWNER_ID": "5",
            }
        )
        assert (cfg.token, cfg.owner_id) == ("new", 7)

    def test_both_prefixes_are_removed_from_child_environments(self):
        from openjarvis.server.terminal_routes import terminal_env

        env = terminal_env(
            {
                "PATH": "/bin",
                "OPENULTRON_PHONE_BOT_TOKEN": "secret",
                "OPENJARVIS_PHONE_BOT_TOKEN": "secret",
            }
        )
        assert not any("PHONE" in key or "secret" in env[key] for key in env)

    def test_token_is_never_printed(self):
        cfg = pb.PhoneConfig(token=TOKEN, owner_id=1)
        assert TOKEN not in repr(cfg) and TOKEN not in str(cfg)


class TestTelegramApi:
    def test_errors_never_contain_the_token(self):
        def boom(request):
            raise httpx.ConnectError(f"cannot connect to {request.url}")

        api = pb.TelegramApi(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(boom))
        )
        with pytest.raises(pb.TelegramError) as err:
            asyncio.run(api.call("getMe"))
        assert TOKEN not in str(err.value) and "network error" in str(err.value)

    def test_api_refusal_is_reported(self):
        def refuse(request):
            return httpx.Response(
                409, json={"ok": False, "description": "Conflict: another getUpdates"}
            )

        api = pb.TelegramApi(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(refuse))
        )
        with pytest.raises(pb.TelegramError, match="Conflict"):
            asyncio.run(api.get_updates(None, 0))

    def test_chunks(self):
        assert pb.chunks("a" * 9000) == ["a" * 3800, "a" * 3800, "a" * 1400]
        assert pb.chunks("   ") == ["(empty)"]


class TestWhoMayTalk:
    @pytest.mark.parametrize(
        "update",
        [
            msg("hello", user=999, chat=999),
            msg(
                "hello", user=999, chat=OWNER
            ),  # someone writing into the owner's chat id
            msg("hello", user=OWNER, chat=-5, chat_type="group"),
            msg("hello", user=OWNER, chat=OWNER, chat_type="supergroup"),
            msg("hello", is_bot=True),
            {"update_id": 3, "channel_post": {"chat": {"id": OWNER}, "text": "hi"}},
            {
                "update_id": 4,
                "message": {
                    "chat": {"id": OWNER, "type": "private"},
                    "text": "no sender",
                },
            },
            {"update_id": 5, "message": "garbage"},
            press("y:abcd", user=999, chat=999),
            press("y:abcd", user=OWNER, chat=-5, chat_type="group"),
        ],
    )
    def test_everyone_else_is_ignored_silently(self, update, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(update)
            assert fake.calls == []  # not even an answer
            assert bridge.session is None
            await finish(bridge)

        asyncio.run(go())

    def test_rejections_are_counted(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(msg("x", user=1, chat=1))
            await bridge.handle_update(msg("x", user=2, chat=2))
            assert bridge.rejected == 2
            await finish(bridge)

        asyncio.run(go())


@posix_only
class TestOwnerTasks:
    def test_help_and_unknown_commands(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(msg("/start"))
            await bridge.handle_update(msg("/bogus"))
            assert "Ultron on your phone" in fake.sent()[0]
            assert fake.sent()[1].startswith("Unknown command")
            assert bridge.session is None  # commands do not start a session
            await finish(bridge)

        asyncio.run(go())

    def test_a_message_gets_jarvis_answer(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("hello jarvis"))
            await settle(bridge, fake, lambda: "echo: hello jarvis" in fake.sent())
            assert bridge.session.kind == "jarvis"
            await finish(bridge)

        asyncio.run(go())

    def test_status(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("hi"))
            await settle(bridge, fake, lambda: "echo: hi" in fake.sent())
            await bridge.handle_update(msg("/status"))
            status = fake.sent()[-1]
            assert "Idle" in status and "10%" in status and "20%" in status
            assert "closed" in status and "39" in status
            await finish(bridge)

        asyncio.run(go())

    def test_the_answer_of_a_followed_window_reaches_the_owner(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            # an earlier turn must not be sent again
            await win.push(
                {"type": "jarvis", "kind": "user_message", "text": "old"},
                said("old answer"),
                done("old answer"),
                USER,
                said("working on it"),
                edit("/home/x/Ultron-app/src/a.py"),
                edit("/home/x/Ultron-app/src/a.py"),
                edit("/home/x/Ultron-app/README.md"),
            )
            await bridge.follow_window(win, "/home/x/Ultron-app", "Chat 1")
            await win.push(done("The change is made."))
            await settle(bridge, fake, lambda: len(fake.sent()) >= 1)
            text = fake.sent()[0]
            assert text.startswith("📂 Ultron-app — done")
            assert "The change is made." in text and "old answer" not in text
            assert "Files changed (2): src/a.py, README.md" in text
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_every_turn_is_relayed_and_nothing_leaks_between_turns(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/home/x/Ultron-app")
            await win.push(edit("/home/x/Ultron-app/a.py"), done("first"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            await win.push(USER, said("thinking"), done("second"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 2)
            assert "first" in fake.sent()[0] and "a.py" in fake.sent()[0]
            assert "second" in fake.sent()[1] and "a.py" not in fake.sent()[1]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_window_is_followed_once(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            first = bridge.watchers["w1"]
            await bridge.follow_window(win, "/r/app")
            assert bridge.watchers["w1"] is first
            await win.push(done("x"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert len(fake.sent()) == 1  # one relay, one message
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_errors_interruptions_and_approvals_are_reported(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "jarvis", "kind": "approval", "tool_name": "Bash"},
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": None,
                },
                USER,
                {
                    "type": "result",
                    "subtype": "error_max_turns",
                    "is_error": True,
                    "result": "Too many turns",
                },
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 3)
            first, second, third = fake.sent()
            assert "waits for your approval" in first and "Bash" in first
            assert "app — stopped" in second and "Interrupted." in second
            assert "app — error" in third and "Too many turns" in third
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_long_answer_is_shortened_and_a_slow_turn_gets_one_notice(
        self, monkeypatch
    ):
        monkeypatch.setattr(pb, "WINDOW_SLOW_SECONDS", 0.05)

        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await settle(
                bridge, fake, lambda: any("still working" in t for t in fake.sent())
            )
            await asyncio.sleep(0.2)
            assert sum("still working" in t for t in fake.sent()) == 1
            await win.push(done("x" * 20000))
            await settle(
                bridge, fake, lambda: any("shortened" in t for t in fake.sent())
            )
            assert sum(len(t) for t in fake.sent()) < 2 * pb.MAX_RELAY_CHARS
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_real_chat_session_is_relayed(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            mgr = pb.manager_of(bridge.app)
            window = await pb.make_session(
                mgr,
                cwd=home,
                mode="auto",
                model=None,
                resume=None,
                kind="code",
                api_port=8010,
            )
            await window.send("hello window")
            await bridge.follow_window(window, str(home), "Chat 1")
            await settle(bridge, fake, lambda: len(fake.sent()) >= 1)
            assert fake.sent()[0].startswith(f"📂 {home.name} — done")
            # the fake claude's final answer, then the next step
            assert "— done\n\nok\n\nSuite recommandée" in fake.sent()[0]
            await window.send("second")
            await settle(bridge, fake, lambda: len(fake.sent()) >= 2)
            await bridge.stop_relays()
            await window.close()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_telegram_failure_does_not_stop_the_relay(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            fake.fail_next = httpx.ConnectError("network down")
            await win.push(done("lost answer"))
            await settle(bridge, fake, lambda: fake.fail_next is None)
            await win.push(USER, done("second answer"))
            await settle(bridge, fake, lambda: "second answer" in " ".join(fake.sent()))
            assert not bridge.watchers["w1"].done()  # still following
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_relays_stop_at_the_hourly_limit_with_one_notice(self):
        now = [1000.0]

        async def go():
            bridge, fake = make(max_per_hour=3)
            bridge.clock = lambda: now[0]
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            for n in range(6):
                await win.push(USER, done(f"answer {n}"))
            await settle(bridge, fake, lambda: len(fake.sent()) >= 4)
            await asyncio.sleep(0.3)
            sent = fake.sent()
            assert [t.startswith("📂") for t in sent] == [True, True, True, False]
            assert (
                "Relay paused" in sent[3] and len(sent) == 4
            )  # one notice, then silence
            # an hour later the relay speaks again
            now[0] += 3601
            await win.push(USER, done("answer later"))
            await settle(bridge, fake, lambda: "answer later" in " ".join(fake.sent()))
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_turn_started_from_the_phone_has_a_time_limit(self):
        async def go():
            bridge, fake = make(window_timeout=0.15)
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await settle(bridge, fake, lambda: win.interrupted)
            await settle(bridge, fake, lambda: any("Stopped" in t for t in fake.sent()))
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_turn_typed_in_the_app_is_not_stopped_by_the_phone_limit(self):
        async def go():
            bridge, fake = make(window_timeout=0.1)
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(done("first"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            await win.push(USER)  # typed in the app: nobody called follow_window
            await asyncio.sleep(0.4)
            assert win.interrupted is False
            assert not any("Stopped" in t for t in fake.sent())
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_the_limit_applies_even_if_the_relay_saw_the_message_first(self):
        async def go():
            bridge, fake = make(window_timeout=0.15)
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(done("first"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            await win.push(USER)  # the relay reads it before follow_window is called
            await settle(bridge, fake, lambda: bridge.turns["w1"].seq == 2)
            win.busy = True
            await bridge.follow_window(win, "/r/app")
            await settle(bridge, fake, lambda: win.interrupted)
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_the_window_limit_can_be_set(self):
        base = {"OPENULTRON_PHONE_BOT_TOKEN": "t", "OPENULTRON_PHONE_OWNER_ID": "77"}
        assert pb.PhoneConfig.from_env(base).window_timeout == 1800.0
        env = {**base, "OPENULTRON_PHONE_WINDOW_SECONDS": "600"}
        assert pb.PhoneConfig.from_env(env).window_timeout == 600.0

    def test_secrets_never_reach_the_phone(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            leak = (
                "key sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123 and "
                "ghp_" + "a" * 36 + " and OPENAI_API_KEY=abcd1234efgh5678\n"
                "-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkq\n"
                "-----END RSA PRIVATE KEY-----\n"
                f"bot {TOKEN} and 123456789:" + "A" * 35 + " done"
            )
            await win.push(done(leak))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            text = fake.sent()[0]
            for secret in (
                "sk-ant-api03",
                "ghp_aaaa",
                "abcd1234efgh5678",
                "MIIEvQIBADANBgkq",
                "SECRET-TOKEN-VALUE",
                "123456789:AAAA",
            ):
                assert secret not in text, secret
            assert "[REDACTED" in text and "OPENAI_API_KEY=[REDACTED]" in text
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_cut_private_key_and_url_credentials_are_hidden(self):
        key = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nAAAAB3NzaC1yc2E"
        out = pb.scrub(f"Here: {key}")  # no END line: the text was cut
        assert "b3BlbnNz" not in out and "[REDACTED:private_key]" in out
        text = "git clone https://alice:S3cr3tPass@github.com/org/repo.git and ssh://bob:pw@host/x"
        out = pb.scrub(text)
        assert "S3cr3tPass" not in out and ":pw@" not in out
        assert "https://[REDACTED]@github.com/org/repo.git" in out
        for plain in (
            "see https://github.com/org/repo and git@github.com:org/repo.git",
            "mailto:me@example.com and http://localhost:8010/v1",
        ):
            assert pb.scrub(plain) == plain

    def test_a_key_cut_by_the_length_limit_is_never_sent(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            # the key starts just before the limit, so its END line would be cut off
            lead = "x" * (pb.MAX_RELAY_CHARS - 60)
            key = (
                "-----BEGIN PRIVATE KEY-----\n"
                + "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 4
                + "\n-----END PRIVATE KEY-----"
            )
            await win.push(done(lead + "\n" + key + "\nmore text"))
            await settle(bridge, fake, lambda: len(fake.sent()) >= 1)
            sent = "\n".join(fake.sent())
            assert "MIIEvQIB" not in sent and "BEGIN PRIVATE KEY" not in sent
            assert "[REDACTED:private_key]" in sent
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_scrub_leaves_ordinary_text_alone(self):
        text = "Fixed the token handling in auth.py; see the password policy docs."
        assert pb.scrub(text) == text
        assert pb.scrub("token: short") == "token: short"

    def test_a_closed_window_ends_its_relay(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            win.closed = True
            async with win.cond:
                win.cond.notify_all()
            await settle(bridge, fake, lambda: "w1" not in bridge.watchers)
            await bridge.api.close()

    def test_the_phone_runs_sonnet_5_5_by_default(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("hi"))
            await settle(bridge, fake, lambda: "echo: hi" in fake.sent())
            assert bridge.session.model == "claude-sonnet-5-6"
            await bridge.handle_update(msg("/status"))
            assert "Model: claude-sonnet-5-6." in fake.sent()[-1]
            await finish(bridge)

        asyncio.run(go())

    def test_the_model_can_be_changed(self, home, fake_claude):
        async def go():
            bridge, fake = make(model="claude-haiku-5-5")
            await bridge.handle_update(ultron("hi"))
            await settle(bridge, fake, lambda: "echo: hi" in fake.sent())
            assert bridge.session.model == "claude-haiku-5-5"
            await bridge.handle_update(msg("/status"))
            assert "Model: claude-haiku-5-5." in fake.sent()[-1]
            await finish(bridge)

        asyncio.run(go())

    def test_new_starts_a_fresh_conversation(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("one"))
            await settle(bridge, fake, lambda: "echo: one" in fake.sent())
            first = bridge.session.id
            await bridge.handle_update(msg("/new"))
            assert bridge.session is None
            await bridge.handle_update(ultron("two"))
            await settle(bridge, fake, lambda: "echo: two" in fake.sent())
            assert bridge.session.id != first
            await finish(bridge)

        asyncio.run(go())


@posix_only
class TestApprovalsOnThePhone:
    async def _ask(self, bridge, fake, target):
        await bridge.handle_update(ultron(f"tools: mcp__jarvis__delete_path@{target}"))
        await settle(bridge, fake, lambda: fake.last_card() is not None)
        return fake.last_card()

    def test_card_has_buttons_and_nothing_happens_before_the_answer(
        self, home, fake_claude
    ):
        async def go():
            bridge, fake = make()
            card = await self._ask(bridge, fake, str(home / "x"))
            assert (
                "move to the trash" in card["text"] and str(home / "x") in card["text"]
            )
            buttons = card["reply_markup"]["inline_keyboard"][0]
            assert [b["text"] for b in buttons] == ["Accept", "Refuse"]
            assert all(len(b["callback_data"]) < 64 for b in buttons)
            assert bridge.session.pending  # still waiting
            await finish(bridge)

        asyncio.run(go())

    def test_accept_grants_exactly_this_call(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            target = str(home / "x")
            card = await self._ask(bridge, fake, target)
            yes = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            await bridge.handle_update(press(yes))
            await settle(bridge, fake, lambda: any("allow" in t for t in fake.sent()))
            assert bridge.session.grants.consume(
                "mcp__jarvis__delete_path", {"path": target}
            )
            assert any(
                m == "answerCallbackQuery" and p["text"] == "Accepted."
                for m, p in fake.calls
            )
            await settle(
                bridge,
                fake,
                lambda: any(m == "editMessageReplyMarkup" for m, _ in fake.calls),
            )
            await finish(bridge)

        asyncio.run(go())

    def test_refuse_grants_nothing(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            target = str(home / "x")
            card = await self._ask(bridge, fake, target)
            no = card["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
            await bridge.handle_update(press(no))
            await settle(bridge, fake, lambda: any("deny" in t for t in fake.sent()))
            assert not bridge.session.grants.consume(
                "mcp__jarvis__delete_path", {"path": target}
            )
            await finish(bridge)

        asyncio.run(go())

    def test_only_the_owner_can_press_the_buttons(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            card = await self._ask(bridge, fake, str(home / "x"))
            yes = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            before = len(fake.calls)
            await bridge.handle_update(press(yes, user=999, chat=999))
            await bridge.handle_update(press(yes, user=999, chat=OWNER))
            assert len(fake.calls) == before and bridge.session.pending
            await finish(bridge)

        asyncio.run(go())

    def test_stale_or_forged_buttons_do_nothing(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await self._ask(bridge, fake, str(home / "x"))
            await bridge.handle_update(press("y:ffffffff"))
            await bridge.handle_update(press("z:whatever"))
            await bridge.handle_update(press("nonsense"))
            answers = [p["text"] for m, p in fake.calls if m == "answerCallbackQuery"]
            assert answers == ["This request is no longer open."] * 3
            assert bridge.session.pending
            await finish(bridge)

        asyncio.run(go())

    def test_cannot_talk_over_a_pending_approval(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await self._ask(bridge, fake, str(home / "x"))
            await bridge.handle_update(ultron("and also this"))
            assert "Answer the approval above" in fake.sent()[-1]
            await finish(bridge)

        asyncio.run(go())


@posix_only
class TestCaps:
    def test_too_long(self, home, fake_claude):
        async def go():
            bridge, fake = make(max_text=20)
            await bridge.handle_update(ultron("x" * 21))
            assert "Too long" in fake.sent()[-1] and bridge.session is None
            await finish(bridge)

        asyncio.run(go())

    def test_hourly_limit_and_window_slides(self, home, fake_claude):
        async def go():
            now = [0.0]
            bridge, fake = make(max_per_hour=2)
            bridge.clock = lambda: now[0]
            for i in range(2):
                await bridge.handle_update(ultron(f"m{i}"))
                await settle(bridge, fake, lambda i=i: f"echo: m{i}" in fake.sent())
            await bridge.handle_update(ultron("m2"))
            assert "Hourly limit" in fake.sent()[-1]
            now[0] = 3601.0
            await bridge.handle_update(ultron("m3"))
            await settle(bridge, fake, lambda: "echo: m3" in fake.sent())
            await finish(bridge)

        asyncio.run(go())

    def test_pauses_when_the_subscription_is_nearly_used_up(
        self, home, fake_claude, monkeypatch
    ):
        monkeypatch.setenv("FAKE_FIVE", "0.9")

        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("first"))  # learns the usage
            await settle(bridge, fake, lambda: "echo: first" in fake.sent())
            await bridge.handle_update(ultron("second"))
            assert "paused" in fake.sent()[-1] and "90%" in fake.sent()[-1]
            assert "echo: second" not in fake.sent()
            await finish(bridge)

        asyncio.run(go())

    def test_busy_message_and_stop(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("hang"))
            await settle(bridge, fake, lambda: bridge.session.busy)
            await bridge.handle_update(ultron("another"))
            assert "Still working" in fake.sent()[-1]
            await bridge.handle_update(msg("/stop"))
            await settle(bridge, fake, lambda: "Stopped." in fake.sent())
            await settle(bridge, fake, lambda: not bridge.session.busy)
            await finish(bridge)

        asyncio.run(go())

    def test_stop_with_nothing_running(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(msg("/stop"))
            assert fake.sent() == ["Nothing is running."]
            await finish(bridge)

        asyncio.run(go())

    def test_a_task_that_runs_too_long_is_stopped(self, home, fake_claude):
        async def go():
            bridge, fake = make(turn_timeout=0.3)
            await bridge.handle_update(ultron("hang"))
            await settle(
                bridge, fake, lambda: any("longer than" in t for t in fake.sent())
            )
            await settle(bridge, fake, lambda: not bridge.session.busy)
            await finish(bridge)

        asyncio.run(go())

    def test_a_missing_claude_program_is_explained(self, home, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", "")
        monkeypatch.setenv("PATH", "/nonexistent")

        async def go():
            bridge, fake = make()
            await bridge.handle_update(ultron("hello"))
            assert (
                "Could not start" in fake.sent()[-1]
                and "claude login" in fake.sent()[-1]
            )
            await finish(bridge)

        asyncio.run(go())


@posix_only
class TestRunLoop:
    def test_old_messages_are_discarded_at_start_and_new_ones_handled(
        self, home, fake_claude
    ):
        async def go():
            bridge, fake = make()
            stale = [
                {
                    "update_id": 10,
                    "message": ultron("delete everything yesterday")["message"],
                }
            ]
            fresh = [{"update_id": 11, "message": ultron("hello now")["message"]}]
            fake.updates = [stale, [], fresh]  # backlog probe, first poll, second poll
            task = asyncio.create_task(bridge.run())
            await settle(bridge, fake, lambda: "echo: hello now" in fake.sent())
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert "Ultron is online" in fake.sent()[0]
            assert not any("yesterday" in t for t in fake.sent())
            polls = [p for m, p in fake.calls if m == "getUpdates"]
            assert polls[0]["offset"] == -1 and polls[0]["timeout"] == 0
            assert polls[2]["offset"] == 11  # acknowledges the discarded backlog
            await finish(bridge)

        asyncio.run(go())

    def test_a_network_error_is_retried(self, home, fake_claude):
        async def go():
            bridge, fake = make()
            fake.fail_next = httpx.ConnectError("down")
            fake.updates = [
                [],
                [],
                [{"update_id": 1, "message": ultron("after outage")["message"]}],
            ]
            task = asyncio.create_task(bridge.run())
            await settle(
                bridge, fake, lambda: "echo: after outage" in fake.sent(), secs=20
            )
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await finish(bridge)

        asyncio.run(go())


class TestInstall:
    def test_disabled_without_configuration(self):
        from fastapi.testclient import TestClient

        app = FastAPI()
        pb.install_phone_bridge(app, environ={})
        with TestClient(app):
            assert not hasattr(app.state, "phone_bridge")

    def test_enabled_when_configured_and_stopped_cleanly(self, monkeypatch, caplog):
        from fastapi.testclient import TestClient

        calls = []

        class Stub(pb.PhoneBridge):
            async def run(self):
                calls.append("run")
                await asyncio.sleep(3600)

        monkeypatch.setattr(pb, "PhoneBridge", Stub)
        app = FastAPI()
        pb.install_phone_bridge(
            app,
            environ={
                "OPENULTRON_PHONE_BOT_TOKEN": TOKEN,
                "OPENULTRON_PHONE_OWNER_ID": str(OWNER),
            },
        )
        with caplog.at_level(logging.INFO):
            with TestClient(app):
                assert hasattr(app.state, "phone_bridge")
        assert calls == ["run"]
        assert TOKEN not in caplog.text
        assert logging.getLogger("httpx").level >= logging.WARNING

    def test_children_never_see_the_phone_secrets(self):
        from openjarvis.server.terminal_routes import terminal_env

        env = terminal_env(
            {
                "OPENULTRON_PHONE_BOT_TOKEN": "x",
                "OPENULTRON_PHONE_OWNER_ID": "1",
                "TELEGRAM_BOT_TOKEN": "y",
                "PATH": "/bin",
            }
        )
        assert env.get("PATH") == "/bin"
        assert not [k for k in env if "PHONE" in k or "TELEGRAM" in k]


class TestVoice:
    def test_a_voice_message_is_transcribed_locally_and_becomes_a_task(
        self, home, monkeypatch
    ):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            win.busy = False
            bridge.active = {"path": "/r/app", "name": "app", "window": win}
            seen = []

            def fake_stt(audio, suffix):
                seen.append((audio, suffix))
                return "open the project"

            monkeypatch.setattr(bridge, "transcribe", fake_stt)
            await bridge.handle_update(voice_msg())
            sent = fake.sent()
            await bridge.stop_relays()
            await bridge.api.close()
            return seen, sent, win.sent

        seen, sent, window_got = asyncio.run(go())
        assert seen == [(b"OggS-fake-audio", "oga")]
        assert "Heard: open the project" in sent
        assert window_got == ["open the project"]  # straight to the window

    def test_a_spoken_slash_command_is_not_a_command(self, monkeypatch):
        async def go():
            bridge, fake = make()
            monkeypatch.setattr(bridge, "transcribe", lambda a, s: "/new")
            called = []

            async def task(text):
                called.append(text)

            monkeypatch.setattr(bridge, "_to_window", task)
            bridge.active = {"path": "/r/app", "name": "app", "window": None}
            await bridge.handle_update(voice_msg())
            await bridge.api.close()
            return called

        assert asyncio.run(go()) == ["/new"]

    def test_too_long_or_too_big_is_refused_without_download(self):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(voice_msg(duration=pb.MAX_VOICE_SECONDS + 1))
            await bridge.handle_update(voice_msg(size=pb.MAX_VOICE_BYTES + 1))
            await bridge.api.close()
            return fake

        fake = asyncio.run(go())
        assert len(fake.sent()) == 2
        assert not any(m == "getFile" for m, _ in fake.calls)

    def test_a_stranger_voice_message_is_ignored(self):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(voice_msg(user=999))
            await bridge.api.close()
            return bridge, fake

        bridge, fake = asyncio.run(go())
        assert fake.calls == [] and bridge.rejected == 1

    def test_silence_and_failures_are_reported(self, monkeypatch):
        async def go():
            bridge, fake = make()
            monkeypatch.setattr(bridge, "transcribe", lambda a, s: "")
            await bridge.handle_update(voice_msg())

            def boom(a, s):
                raise RuntimeError("model missing")

            monkeypatch.setattr(bridge, "transcribe", boom)
            await bridge.handle_update(voice_msg())
            await bridge.api.close()
            return fake.sent()

        sent = asyncio.run(go())
        assert sent[0].startswith("I heard nothing")
        assert "RuntimeError" in sent[1] and "model missing" not in sent[1]

    def test_the_token_never_appears_in_a_download_error(self):
        async def go():
            bridge, fake = make()
            fake.fail_next = None
            await bridge.api.close()
            bridge.api._client = httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda r: (_ for _ in ()).throw(httpx.ConnectError(str(r.url)))
                )
            )
            with pytest.raises(pb.TelegramError) as err:
                await bridge.api.download("F1", 10)
            await bridge.api.close()
            return str(err.value)

        assert TOKEN not in asyncio.run(go())


# ---------------------------------------------------------------------------
# The recommended next step joined to each relayed answer (#52)


def suggestion(text):
    return {"type": "prompt_suggestion", "suggestion": text}


class Screen:
    """The browser bridge: records the screen commands, answers like jarvisBridge."""

    def __init__(self, ok=True, error=None):
        self.calls: list[tuple[str, dict]] = []
        self.ok = ok
        self.error = error
        self.clients = 1

    async def call(self, name, args, timeout=None):
        self.calls.append((name, args))
        if not self.ok:
            return {"ok": False, "result": None, "error": self.error}
        return {
            "ok": True,
            "result": {
                "sent": True,
                "chat": args["chat"],
                "session": "w1",
                "title": "Chat 1",
                "repo": "/home/x/Ultron-app",
            },
        }


def buttons_of(params):
    return (params.get("reply_markup") or {}).get("inline_keyboard")


def offer_token(fake):
    card = fake.last_card()
    return buttons_of(card)[0][0]["callback_data"].split(":", 1)[1]


async def followed_window(bridge, chat="k1"):
    """A FakeWindow registered like a real chat and followed for the phone."""
    win = FakeWindow()
    win.busy = False
    pb.manager_of(bridge.app).sessions[win.id] = win
    bridge.app.state.phone_bridge = bridge
    await win.push(USER)
    await bridge.follow_window(win, "/home/x/Ultron-app", "Chat 1", chat=chat)
    return win


class TestRecommendedNextStep:
    def test_claude_s_own_suggestion_ends_the_answer_with_buttons(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            await win.push(
                said("done it"), suggestion("Lance les tests"), done("Fait.")
            )
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            card = fake.last_card()
            assert card["text"].startswith("📂 Ultron-app — done")
            assert card["text"].endswith(
                "➡️ Suite recommandée : Lance les tests\n"
                "Répondez « oui » ou touchez le bouton pour la lancer."
            )
            labels = [b["text"] for b in buttons_of(card)[0]]
            assert labels == ["Oui, fais-le", "Autre chose"]
            assert bridge.recommender.calls == []  # no extra request
            assert bridge.suggestions["w1"] == "Lance les tests"
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_suggestion_sent_just_after_the_result_is_awaited(self):
        async def go():
            bridge, fake = make()
            bridge.suggestion_wait = 5.0
            win = await followed_window(bridge)
            await win.push(done("Fait."))
            await asyncio.sleep(0.1)
            assert fake.sent() == []  # waits for claude's suggestion
            await win.push(suggestion("Ouvre la PR de cette branche"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert "Suite recommandée : Ouvre la PR" in fake.sent()[0]
            assert bridge.recommender.calls == []
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_without_a_suggestion_the_phone_model_writes_one(self):
        async def go():
            bridge, fake = make(model="claude-sonnet-5-5")
            bridge.recommender = Recommender(
                '"Ajoute un test pour le cas vide"\nPuis relance pytest\nx\ny',
                {"five_hour": {"utilization": 0.4}},
            )
            win = await followed_window(bridge)
            await win.push(edit("/home/x/Ultron-app/a.py"), done("Corrigé."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            call = bridge.recommender.calls[0]
            assert call["answer"] == "Corrigé." and call["files"] == ["a.py"]
            assert call["model"] == "claude-sonnet-5-5" and call["name"] == "Ultron-app"
            text = fake.last_card()["text"]
            assert (
                "Suite recommandée : Ajoute un test pour le cas vide\nPuis relance pytest\nx\n"
                in text
            )
            assert "\ny\n" not in text  # three lines at most
            assert bridge.usage["five_hour"] == 0.4  # counted against the caps
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_no_suggestion_at_all_says_so_without_buttons(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            await win.push(done("Fait."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert fake.sent()[0].endswith(
                "Suite recommandée : aucune trouvée. Écrivez la suite vous-même."
            )
            assert fake.last_card() is None
            bridge.recommender.text = "RIEN"
            await win.push(USER, done("Fini."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 2)
            assert "rien de plus" in fake.sent()[1] and fake.last_card() is None
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_sensitive_suggestion_has_no_button(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            for i, text in enumerate(
                [
                    "Pousse la branche sur origin",
                    "Supprime le dossier build",
                    "Crée un nouveau repo pour l'API",
                    "Envoie le mail au client",
                ]
            ):
                await win.push(USER, suggestion(text), done("ok"))
                await settle(bridge, fake, lambda: len(fake.sent()) == i + 1)
                assert "action sensible" in fake.sent()[i]
            assert fake.last_card() is None and bridge.offers == {}
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_errors_stops_and_approvals_say_what_blocks(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            await win.push(
                {
                    "type": "result",
                    "subtype": "error_max_turns",
                    "is_error": True,
                    "result": "Too many turns",
                },
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert "Pas de suite recommandée : la fenêtre a échoué" in fake.sent()[0]
            await win.push(
                USER,
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": None,
                },
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 2)
            assert "le tour a été interrompu" in fake.sent()[1]
            win.pending = {"q1": {"tool_name": "Bash"}}
            await win.push(USER, suggestion("Continue"), done("J'attends."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 3)
            assert "attend votre approbation dans l'app (Bash)" in fake.sent()[2]
            assert bridge.recommender.calls == [] and fake.last_card() is None
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_no_generation_when_the_subscription_is_nearly_used_up(self):
        async def go():
            bridge, fake = make()
            bridge.usage["five_hour"] = 0.9
            bridge.recommender = Recommender("Fais X")
            win = await followed_window(bridge)
            await win.push(done("Fait."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert bridge.recommender.calls == []
            assert "Pas de suite recommandée. Remote tasks are paused" in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_answer_and_suggestion_stay_under_the_telegram_limit(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            for size in (3790, 9000, 100):
                fake.calls.clear()
                await win.push(USER, suggestion("Relis le diff"), done("x" * size))
                await settle(bridge, fake, lambda: fake.last_card() is not None)
                texts = fake.sent()
                assert all(len(t) <= pb.MAX_REPLY_CHARS for t in texts)
                assert (
                    fake.last_card()["text"].endswith("pour la lancer.")
                    and "Suite recommandée : Relis le diff" in fake.last_card()["text"]
                )
                sent = [p for m, p in fake.calls if m == "sendMessage"]
                assert buttons_of(sent[-1]) and not any(
                    buttons_of(p) for p in sent[:-1]
                )
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_yes_button_sends_the_suggestion_to_the_same_window(self):
        async def go():
            bridge, fake = make()
            screen = bridge.app.state.jarvis_bridge = Screen()
            win = await followed_window(bridge, chat="k7")
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            token = offer_token(fake)
            await bridge.handle_update(press(f"s:{token}"))
            assert screen.calls == [
                ("send_prompt", {"chat": "k7", "text": "Lance les tests"})
            ]
            assert (
                "answerCallbackQuery",
                {"callback_query_id": "cb1", "text": "Sent."},
            ) in fake.calls
            assert any(m == "editMessageReplyMarkup" for m, _ in fake.calls)
            assert "▶️ Envoyé à Ultron-app : Lance les tests" in fake.sent()[-1]
            assert len(bridge.sent_at) == 1  # counted like a message of the owner
            assert bridge.offers == {} and bridge.last_offer is None
            # pressed again: nothing runs twice
            await bridge.handle_update(press(f"s:{token}"))
            assert len(screen.calls) == 1
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_plain_oui_does_the_same(self):
        async def go():
            bridge, fake = make()
            screen = bridge.app.state.jarvis_bridge = Screen()
            win = await followed_window(bridge)
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            await bridge.handle_update(msg("Oui, fais-le !"))
            assert screen.calls == [
                ("send_prompt", {"chat": "k1", "text": "Lance les tests"})
            ]
            # the window's next message is followed as a phone turn (time limit)
            assert bridge.turns["w1"].chat == "k1"
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_oui_after_something_else_goes_to_the_window(self, monkeypatch):
        async def go():
            bridge, fake = make()
            screen = bridge.app.state.jarvis_bridge = Screen()
            tasks = []

            async def task(text):
                tasks.append(text)

            monkeypatch.setattr(bridge, "_to_window", task)
            win = await followed_window(bridge)
            bridge.active = {"path": str(win.cwd), "name": "app", "window": win}
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            await bridge.handle_update(msg("plutôt regarde le README"))
            await bridge.handle_update(msg("oui"))
            assert tasks == ["plutôt regarde le README", "oui"]
            assert screen.calls == []
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_other_button_drops_the_offer(self):
        async def go():
            bridge, fake = make()
            screen = bridge.app.state.jarvis_bridge = Screen()
            win = await followed_window(bridge)
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            token = offer_token(fake)
            await bridge.handle_update(press(f"o:{token}"))
            assert "Écrivez ce que vous voulez" in fake.sent()[-1]
            assert bridge.offers == {} and screen.calls == []
            await bridge.handle_update(press(f"s:{token}"))
            assert screen.calls == [] and "plus d'actualité" in fake.sent()[-1]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_the_yes_button_obeys_the_same_rules(self):
        now = [1000.0]

        async def go():
            bridge, fake = make(max_per_hour=5)
            bridge.clock = lambda: now[0]
            screen = bridge.app.state.jarvis_bridge = Screen()
            win = await followed_window(bridge)

            async def offer():
                fake.calls.clear()
                await win.push(USER, suggestion("Lance les tests"), done("Fait."))
                await settle(bridge, fake, lambda: fake.last_card() is not None)
                return offer_token(fake)

            # subscription nearly used up
            bridge.usage["seven_day"] = 0.99
            await bridge.handle_update(press(f"s:{await offer()}"))
            assert screen.calls == [] and "weekly window" in fake.sent()[-1]
            bridge.usage["seven_day"] = 0.1
            # too old
            token = await offer()
            now[0] += pb.OFFER_SECONDS + 1
            await bridge.handle_update(press(f"s:{token}"))
            assert screen.calls == [] and "plus d'actualité" in fake.sent()[-1]
            # a new message to the window makes the offer stale
            token = await offer()
            await win.push(USER)
            await settle(bridge, fake, lambda: token not in bridge.offers)
            await bridge.handle_update(press(f"s:{token}"))
            assert screen.calls == []
            # the screen refuses (busy, approval waiting...): its reason is shown
            screen.ok, screen.error = False, "Chat 1 is still working."
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: bridge.last_offer is not None)
            await bridge.handle_update(press(f"s:{bridge.last_offer}"))
            assert "Pas envoyé : Chat 1 is still working." in fake.sent()[-1]
            # closed window
            screen.ok = True
            token = await offer()
            win.closed = True
            await bridge.handle_update(press(f"s:{token}"))
            assert len(screen.calls) == 1 and "est fermée" in fake.sent()[-1]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_no_screen_is_explained(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            await bridge.handle_update(msg("oui"))
            assert "No Ultron screen is open" in fake.sent()[-1]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_window_without_a_known_chat_gets_no_button(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge, chat="")
            await win.push(suggestion("Lance les tests"), done("Fait."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert "demandez-la à Ultron" in fake.sent()[0]
            assert fake.last_card() is None
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_secrets_in_a_suggestion_are_hidden(self):
        async def go():
            bridge, fake = make()
            win = await followed_window(bridge)
            await win.push(suggestion(f"Utilise le jeton {TOKEN}"), done("Fait."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert TOKEN not in fake.sent()[0] and "[REDACTED" in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())


class TestSuggestionHelpers:
    @pytest.mark.parametrize(
        "text",
        [
            "Supprime le fichier",
            "delete the old branch",
            "git push la branche",
            "Merge la PR",
            "Crée un repo pour ça",
            "create a new repository",
            "Envoie un e-mail à Paul",
            "send a message to the team",
            "git reset --hard origin/main",
            "rm -rf build",
            "Déploie en prod",
            "Pousse la branche",
            "Fusionne la PR",
        ],
    )
    def test_sensitive(self, text):
        assert pb.is_sensitive(text)

    @pytest.mark.parametrize(
        "text",
        [
            "Lance les tests",
            "Ajoute un test pour le cas vide",
            "Relis le diff",
            "Ouvre la PR via Gandalf",
        ],
    )
    def test_ordinary(self, text):
        assert not pb.is_sensitive(text)

    def test_tidy(self):
        assert pb.tidy_suggestion("  « Lance les tests »  ") == "Lance les tests"
        assert pb.tidy_suggestion("a\n\nb\nc\nd") == "a\nb\nc"
        long = pb.tidy_suggestion("x" * 1000)
        assert len(long) == pb.MAX_SUGGESTION_CHARS and long.endswith("…")

    def test_compose_keeps_the_tail_whole(self):
        assert pb.compose("body", "tail") == ["body\n\ntail"]
        parts = pb.compose("x" * (pb.MAX_REPLY_CHARS - 3), "tail")
        assert parts == ["x" * (pb.MAX_REPLY_CHARS - 3), "tail"]


RECOMMEND_FAKE = r"""#!{python}
import json, sys
prompt = sys.stdin.read()
open({log!r}, "w").write(json.dumps({{"argv": sys.argv, "prompt": prompt}}))
def out(d): print(json.dumps(d), flush=True)
out({{"type": "rate_limit_event", "rate_limit_info": {{"unifiedWindows": {{
    "five_hour": {{"utilization": 0.3}}}}}}}})
out({{"type": "result", "subtype": "success", "is_error": False,
     "result": "Lance pytest sur tests/server"}})
"""


class TestGenerateRecommendation:
    @posix_only
    def test_uses_the_official_program_without_tools(self, tmp_path, monkeypatch):
        log = tmp_path / "call.json"
        path = tmp_path / "fake-claude"
        path.write_text(RECOMMEND_FAKE.format(python=sys.executable, log=str(log)))
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", str(path))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
        repo = tmp_path / "repo"
        repo.mkdir()
        os.system(f"git -C {repo} init -q -b feat/x && touch {repo}/new.py")

        text, windows = asyncio.run(
            pb.generate_recommendation(
                name="repo",
                answer="J'ai corrigé le bug.",
                cwd=str(repo),
                files=["a.py"],
                model="claude-sonnet-5-5",
            )
        )
        assert text == "Lance pytest sur tests/server"
        assert windows == {"five_hour": {"utilization": 0.3}}
        call = json.loads(log.read_text())
        argv = call["argv"]
        assert argv[argv.index("--tools") + 1] == ""
        assert "--no-session-persistence" in argv
        assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
        assert "J'ai corrigé le bug." not in " ".join(argv)  # only through stdin
        prompt = call["prompt"]
        assert "J'ai corrigé le bug." in prompt and "a.py" in prompt
        assert "Branche : feat/x" in prompt and "new.py" in prompt

    def test_missing_program_gives_nothing(self, monkeypatch):
        monkeypatch.setattr(pb, "find_claude", lambda: None)
        assert asyncio.run(
            pb.generate_recommendation(
                name="r", answer="a", cwd="/tmp", files=[], model="m"
            )
        ) == (None, {})


# ---- the relay: Telegram <-> the window of the active repo (ticket 60) ----------------


class FakeScreen:
    """The app's screen as the bridge sees it: it opens windows when asked."""

    # the repos open in the app (what ``list_workspace`` answers)
    OPEN = [
        {"path": "/r/app", "name": "app", "claude_chats": [{"busy": True}]},
        {"path": "/r/lib", "name": "lib", "claude_chats": []},
    ]

    def __init__(self, app):
        self.app = app
        self.calls: list[tuple[str, dict]] = []
        self.windows: list[FakeWindow] = []
        self.clients = 1  # a screen is open
        self.fail: set[str] = set()  # commands that answer "not ok"
        app.state.jarvis_bridge = self

    async def call(self, name, args, timeout=None):
        self.calls.append((name, args))
        if name in self.fail:
            return {"ok": False, "error": f"{name} refused"}
        if name == "new_claude_tab":
            win = FakeWindow(cwd=args["repo"])
            win.id = f"win{len(self.windows) + 1}"
            self.windows.append(win)
            pb.manager_of(self.app).sessions[win.id] = win
            await win.push(
                {"type": "jarvis", "kind": "user_message", "text": args["prompt"]}
            )
            return {
                "ok": True,
                "result": {
                    "chat": "k" if len(self.windows) == 1 else f"k{len(self.windows)}",
                    "session": win.id,
                    "repo": args["repo"],
                    "prompt_sent": True,
                },
            }
        if name == "list_workspace":
            return {
                "ok": True,
                "result": {
                    "repos": list(self.OPEN),
                },
            }
        return {"ok": True, "result": {"path": args.get("path")}}

    def named(self, name):
        return [a for n, a in self.calls if n == name]


REPOS = [
    {"path": "/r/ultron-app", "name": "ultron-app"},
    {"path": "/r/app-jalon", "name": "app-jalon"},
    {"path": "/r/lib", "name": "lib"},
]


@pytest.fixture(autouse=True)
def no_folder_scan(monkeypatch):
    """Never scan the real home folder for sub-folders."""
    monkeypatch.setattr(pb, "find_folders", lambda q: [])


@pytest.fixture()
def repos(monkeypatch):
    monkeypatch.setattr(FakeScreen, "OPEN", [])  # nothing open: the disk answers
    monkeypatch.setattr(
        pb, "find_repos", lambda q: [r for r in REPOS if q.lower() in r["name"]]
    )


def relay_bridge(tmp_path=None, **cfg):
    bridge, fake = make(**cfg)
    screen = FakeScreen(bridge.app)
    if tmp_path is not None:
        bridge.state_path = tmp_path / "phone_state.json"
    return bridge, fake, screen


async def end(bridge):
    await bridge.stop_relays()
    await bridge._drop_session()
    await bridge.api.close()


class TestRelayMode:
    def test_a_message_without_a_repo_starts_nothing(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("fix the login"))
            assert "No repo yet" in fake.sent()[0]
            assert (
                bridge.session is None and screen.calls == []
            )  # no assistant, no window
            await end(bridge)

        asyncio.run(go())

    def test_go_to_a_repo_by_its_exact_name_and_it_is_remembered(self, repos, tmp_path):
        async def go():
            bridge, fake, screen = relay_bridge(tmp_path)
            await bridge.handle_update(msg("Passe sur le repo ultron-app"))
            assert "Now on ultron-app." in fake.sent()[0]
            assert screen.named("open_repo") == [{"path": "/r/ultron-app"}]
            assert bridge.active["path"] == "/r/ultron-app"
            assert bridge.session is None  # still no assistant
            assert (tmp_path / "phone_state.json").exists()  # remembered
            await end(bridge)

        asyncio.run(go())

    def test_the_active_repo_survives_a_restart(self, tmp_path):
        repo = tmp_path / "myrepo"
        repo.mkdir()
        state = tmp_path / "s.json"
        pb.phone_repos.save_active(state, str(repo))
        assert pb.phone_repos.load_active(state) == str(repo)
        repo.rmdir()
        assert pb.phone_repos.load_active(state) is None
        assert pb.phone_repos.load_active(tmp_path / "missing.json") is None

    def test_an_ordinary_sentence_is_a_prompt_not_a_repo_change(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            for text in (
                "va sur la page de login et corrige le bug",
                "go to settings",
                "travaille sur l'authentification",
            ):
                await bridge.handle_update(msg(text))
            assert bridge.active["path"] == "/r/ultron-app"
            first = screen.named("new_claude_tab")
            assert [a["prompt"] for a in first] == [
                "va sur la page de login et corrige le bug"
            ]
            await end(bridge)

        asyncio.run(go())

    def test_repo_command_with_a_prompt_switches_and_starts_the_window(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(
                msg('/repo ultron-app "regarde les tickets à faire"')
            )
            assert bridge.active["name"] == "ultron-app"
            assert screen.named("new_claude_tab") == [
                {"repo": "/r/ultron-app", "prompt": "regarde les tickets à faire"}
            ]
            assert any("Now on ultron-app" in t for t in fake.sent())
            win = screen.windows[0]
            await win.push(done("3 tickets."))
            await settle(
                bridge, fake, lambda: any("3 tickets." in t for t in fake.sent())
            )
            win.busy = False
            # an already open window gets the next prompt, whatever the repo command says
            await bridge.handle_update(msg("/repo ultron-app et ensuite les tests"))
            assert win.sent == ["et ensuite les tests"]
            assert len(screen.named("new_claude_tab")) == 1
            await end(bridge)

        asyncio.run(go())

    def test_a_repo_name_with_spaces_is_quoted(self, monkeypatch):
        monkeypatch.setattr(
            pb,
            "find_repos",
            lambda q: [{"path": "/r/app jalon", "name": "app jalon"}],
        )

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo 'app jalon' fix the build"))
            assert screen.named("new_claude_tab") == [
                {"repo": "/r/app jalon", "prompt": "fix the build"}
            ]
            await end(bridge)

        asyncio.run(go())

    def test_an_ambiguous_repo_keeps_its_prompt_until_a_button_is_pressed(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo app run the tests"))  # two repos
            assert screen.named("new_claude_tab") == []  # nothing sent yet
            card = fake.last_card()
            data = card["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
            await bridge.handle_update(press(data))
            assert bridge.active["name"] == "app-jalon"
            assert screen.named("new_claude_tab") == [
                {"repo": "/r/app-jalon", "prompt": "run the tests"}
            ]
            await end(bridge)

        asyncio.run(go())

    def test_a_repo_without_a_prompt_opens_no_window(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo lib"))
            assert (
                bridge.active["name"] == "lib" and screen.named("new_claude_tab") == []
            )
            await end(bridge)

        asyncio.run(go())

    def test_a_partial_name_needs_the_repo_command(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("go to ultron"))  # not exact: a prompt
            assert "No repo yet" in fake.sent()[-1]
            await bridge.handle_update(msg("/repo ultron"))
            assert bridge.active["name"] == "ultron-app"
            await bridge.handle_update(msg("/repo zzz"))
            assert "No repo named" in fake.sent()[-1]
            await end(bridge)

        asyncio.run(go())

    def test_a_repo_open_in_the_app_wins_over_the_disk(self, repos, monkeypatch):
        monkeypatch.setattr(
            FakeScreen,
            "OPEN",
            [{"path": "/w/Jalon-aj824/app-jalon", "name": "app-jalon"}],
        )

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo app-jalon"))  # also on disk
            assert bridge.active["path"] == "/w/Jalon-aj824/app-jalon"
            assert "Now on app-jalon" in fake.sent()[-1]
            await end(bridge)

        asyncio.run(go())

    def test_an_exact_repo_on_disk_beats_a_partial_open_one(self, repos, monkeypatch):
        monkeypatch.setattr(
            FakeScreen, "OPEN", [{"path": "/r/app-jalon", "name": "app-jalon"}]
        )
        monkeypatch.setattr(
            pb, "find_repos", lambda q: [{"path": "/r/app", "name": "app"}]
        )

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo app"))
            assert bridge.active["path"] == "/r/app"
            await end(bridge)

        asyncio.run(go())

    def test_a_sub_folder_that_is_not_open_asks_which_one_to_open(
        self, repos, monkeypatch
    ):
        folders = [
            {"path": "/w/Jalon/app-jalon", "name": "app-jalon"},
            {"path": "/w/Jalon-aj824/app-jalon", "name": "app-jalon"},
        ]
        monkeypatch.setattr(pb, "find_folders", lambda q: folders)
        monkeypatch.setattr(pb, "find_repos", lambda q: [])

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo app-jalon run the tests"))
            card = fake.last_card()
            assert "not open" in card["text"]
            labels = [
                b["text"]
                for row in card["reply_markup"]["inline_keyboard"]
                for b in row
            ]
            assert labels == ["app-jalon (Jalon)", "app-jalon (Jalon-aj824)"]
            assert screen.named("new_claude_tab") == []  # nothing sent yet
            data = card["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
            await bridge.handle_update(press(data))
            assert screen.named("open_repo")[-1] == {"path": "/w/Jalon-aj824/app-jalon"}
            assert screen.named("new_claude_tab") == [
                {"repo": "/w/Jalon-aj824/app-jalon", "prompt": "run the tests"}
            ]
            await end(bridge)

        asyncio.run(go())

    def test_a_sentence_never_matches_a_plain_folder(self, repos, monkeypatch):
        monkeypatch.setattr(
            pb, "find_folders", lambda q: [{"path": "/w/docs", "name": "docs"}]
        )

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("go to docs"))  # a prompt, not a switch
            assert bridge.active is None or bridge.active["name"] != "docs"
            await end(bridge)

        asyncio.run(go())

    def test_an_ambiguous_name_offers_buttons(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo app"))  # ultron-app, app-jalon
            card = fake.last_card()
            names = [
                b["text"]
                for row in card["reply_markup"]["inline_keyboard"]
                for b in row
            ]
            assert names == ["ultron-app", "app-jalon"]
            data = card["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
            await bridge.handle_update(press(data))
            assert bridge.active["name"] == "app-jalon"
            await bridge.handle_update(press(data))  # a second tap does nothing
            await end(bridge)

        asyncio.run(go())

    def test_the_first_message_opens_a_window_and_the_next_ones_go_into_it(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("add a login page"))
            assert screen.named("new_claude_tab") == [
                {"repo": "/r/ultron-app", "prompt": "add a login page"}
            ]
            win = screen.windows[0]
            await win.push(done("Login page added."))
            await settle(
                bridge, fake, lambda: any("Login page added." in t for t in fake.sent())
            )
            win.busy = False
            await bridge.handle_update(msg("now add tests"))
            assert win.sent == ["now add tests"]
            assert len(screen.named("new_claude_tab")) == 1  # same window
            assert bridge.session is None  # the assistant never started
            await end(bridge)

        asyncio.run(go())

    def test_a_phone_window_gets_the_yes_button_and_it_reaches_that_window(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("add a login page"))
            assert bridge.active["chat"] == "k"
            win = screen.windows[0]
            await win.push(done("Login page added."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            token = offer_token(fake)
            await bridge.handle_update(press(f"s:{token}"))
            sends = screen.named("send_prompt")
            assert sends and sends[-1]["chat"] == "k"
            assert sends[-1]["text"] == "Lance les tests"
            await end(bridge)

        asyncio.run(go())

    def test_the_yes_button_goes_to_the_window_it_was_offered_for(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("first"))
            win1 = screen.windows[0]
            await win1.push(done("One."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            # Ultron opens a second window in the same repo: it becomes the active one
            win2 = FakeWindow(cwd="/r/ultron-app")
            win2.id, win2.busy = "win2", False
            pb.manager_of(bridge.app).sessions["win2"] = win2
            await bridge.follow_window(win2, "/r/ultron-app", chat="k2")
            win1.busy = False
            await bridge.handle_update(msg("more"))
            assert win2.sent == ["more"] and win1.sent == []
            await win2.push(done("Two."))
            await settle(bridge, fake, lambda: any("Two." in t for t in fake.sent()))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            await bridge.handle_update(press(f"s:{offer_token(fake)}"))
            assert screen.named("send_prompt")[-1]["chat"] == "k2"
            await end(bridge)

        asyncio.run(go())

    def test_a_window_reporting_a_full_subscription_pauses_the_relay(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("first"))
            win = screen.windows[0]
            limit = {
                "type": "rate_limit_event",
                "rate_limit_info": {
                    "unifiedWindows": {"five_hour": {"utilization": 0.97}}
                },
            }
            await win.push(limit, done("One."))
            await settle(bridge, fake, lambda: any("One." in t for t in fake.sent()))
            win.busy = False
            await bridge.handle_update(msg("next"))
            assert "paused" in fake.sent()[-1] and win.sent == []
            # an old figure no longer blocks: the next window event will refresh it
            real = bridge.clock
            bridge.clock = lambda: real() + pb.USAGE_STALE_SECONDS + 1
            await bridge.handle_update(msg("next"))
            assert win.sent == ["next"]
            await end(bridge)

        asyncio.run(go())

    def test_the_app_saved_usage_also_pauses_the_robot(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            saved = {
                "seen_at": time.time() - 30,
                "windows": {"seven_day": {"utilization": 0.97}},
            }
            bridge.load_usage = lambda: saved
            await bridge.handle_update(msg("first"))
            assert "paused" in fake.sent()[-1] and screen.named("new_claude_tab") == []
            saved["seen_at"] = time.time() - pb.USAGE_STALE_SECONDS - 5  # too old
            await bridge.handle_update(msg("first"))
            assert len(screen.named("new_claude_tab")) == 1
            await end(bridge)

        asyncio.run(go())

    def test_a_phone_apostrophe_is_understood(self):
        parse = pb.phone_repos.parse_switch
        assert parse("passe sur l\u2019app") == "app"
        assert parse("va sur l'app") == "app"

    def test_names_that_start_like_an_article_are_kept(self):
        parse = pb.phone_repos.parse_switch
        assert parse("va sur Lens") == "Lens"
        assert parse("go to theme-kit") == "theme-kit"
        assert parse("passe sur laravel-app") == "laravel-app"
        assert parse("passe sur l'app") == "app"
        assert parse("passe sur le repo lib") == "lib"
        assert parse("go to the lib") == "lib"

    def test_coming_back_shows_the_next_step_line_again(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("first"))
            await screen.windows[0].push(done("One."))
            await settle(bridge, fake, lambda: fake.last_card() is not None)
            await bridge.handle_update(msg("/repo lib"))
            await bridge.handle_update(msg("/repo ultron-app"))
            assert "Lance les tests" in fake.sent()[-1]
            await end(bridge)

        asyncio.run(go())

    def test_repo_shows_the_last_answer_and_next_step_of_an_existing_window(
        self, repos
    ):
        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            # a window that already answered before the robot knew about it
            win = FakeWindow(cwd="/r/ultron-app")
            win.id = "old"
            win.busy = False
            await win.push(
                USER, edit("/r/ultron-app/a.py"), said("Fixed."), done("Fixed it.")
            )
            pb.manager_of(bridge.app).sessions[win.id] = win
            await bridge.handle_update(msg("/repo ultron-app"))
            texts = fake.sent()
            assert any("Now on ultron-app" in t for t in texts)
            assert any("Fixed it." in t and "a.py" in t for t in texts)
            assert "Lance les tests" in texts[-1]
            await end(bridge)

        asyncio.run(go())

    def test_the_yes_button_goes_to_the_window_whose_answer_was_shown(
        self, repos, monkeypatch
    ):
        monkeypatch.setattr(
            FakeScreen,
            "OPEN",
            [
                {
                    "path": "/r/ultron-app",
                    "name": "ultron-app",
                    "claude_chats": [
                        {"chat": "c1", "session": "w-one", "busy": False},
                        {"chat": "c2", "session": "w-two", "busy": False},
                    ],
                }
            ],
        )

        async def go(second_known):
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            for wid in ("w-one", "w-two"):
                win = FakeWindow(cwd="/r/ultron-app")
                win.id = wid
                win.busy = False
                await win.push(USER, said("x"), done(f"Answer {wid}."))
                pb.manager_of(bridge.app).sessions[wid] = win
            if not second_known:  # the shown window is not in any open tab
                monkeypatch.setattr(
                    FakeScreen,
                    "OPEN",
                    [
                        {
                            "path": "/r/ultron-app",
                            "name": "ultron-app",
                            "claude_chats": [{"chat": "c1", "session": "w-one"}],
                        }
                    ],
                )
            await bridge.handle_update(msg("/repo ultron-app"))
            offers = list(bridge.offers.values())
            await end(bridge)
            return fake, offers

        fake, offers = asyncio.run(go(True))
        assert "Answer w-two." in fake.sent()[-1]
        assert [o.chat for o in offers] == ["c2"]
        fake, offers = asyncio.run(go(False))
        assert offers == [] and "demandez-la à Ultron" in fake.sent()[-1]

    def test_repo_reads_the_conversation_on_disk_when_no_window_has_it(
        self, repos, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(pb.Path, "home", staticmethod(lambda: tmp_path))
        folder = (
            tmp_path / ".claude" / "projects" / pb.project_dir_name("/r/ultron-app")
        )
        folder.mkdir(parents=True)
        lines = [
            {"type": "user", "message": {"role": "user", "content": "fix it"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Edit",
                            "input": {"file_path": "/r/ultron-app/a.py"},
                        }
                    ],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "tool_result", "content": "ok"}],
                },
            },
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Fixed on disk."}],
                },
            },
        ]
        (folder / "abc.jsonl").write_text("\n".join(json.dumps(x) for x in lines))

        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            await bridge.handle_update(msg("/repo ultron-app"))
            texts = fake.sent()
            await end(bridge)
            return texts

        texts = asyncio.run(go())
        assert any("Fixed on disk." in t and "a.py" in t for t in texts)
        assert "Lance les tests" in texts[-1]

    def test_an_empty_new_tab_never_shows_another_conversation_from_disk(
        self, repos, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(pb.Path, "home", staticmethod(lambda: tmp_path))
        folder = (
            tmp_path / ".claude" / "projects" / pb.project_dir_name("/r/ultron-app")
        )
        folder.mkdir(parents=True)
        old = [
            {"type": "user", "message": {"role": "user", "content": "before"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "PREVIOUS conversation."}],
                },
            },
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "[Request interrupted by user]"}
                    ],
                },
            },
        ]
        (folder / "previous.jsonl").write_text("\n".join(json.dumps(x) for x in old))
        monkeypatch.setattr(
            FakeScreen,
            "OPEN",
            [
                {
                    "path": "/r/ultron-app",
                    "name": "ultron-app",
                    "claude_chats": [{"chat": "c-new", "session": "fresh"}],
                }
            ],
        )

        async def go(resume):
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            win = FakeWindow(cwd="/r/ultron-app")
            win.id = "fresh"
            win.busy = False
            win.claude_session_id = resume
            pb.manager_of(bridge.app).sessions[win.id] = win
            await bridge.handle_update(msg("/repo ultron-app"))
            offers = list(bridge.offers.values())
            texts = fake.sent()
            await end(bridge)
            return texts, offers

        texts, offers = asyncio.run(go(None))  # a tab just opened with "+"
        assert not any("PREVIOUS" in t for t in texts) and offers == []
        assert any("no answer yet" in t for t in texts)
        # the same tab resuming that very conversation: its text (the interruption
        # marker is not a new message), shown for information, button to its tab
        texts, offers = asyncio.run(go("previous"))
        assert any("PREVIOUS conversation." in t for t in texts)
        assert [o.chat for o in offers] == ["c-new"]

    def test_repo_with_a_resumed_window_without_result_shows_its_last_text(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            bridge.recommender = Recommender("Lance les tests")
            win = FakeWindow(cwd="/r/ultron-app")
            win.id = "resumed"
            win.busy = False
            # what a resumed conversation replays: messages, never a "result"
            await win.push(
                {
                    "type": "user",
                    "message": {"role": "user", "content": "go"},
                    "replayed": True,
                },
                {**said("Earlier answer."), "replayed": True},
            )
            pb.manager_of(bridge.app).sessions[win.id] = win
            await bridge.handle_update(msg("/repo ultron-app"))
            texts = fake.sent()
            await end(bridge)
            return texts

        texts = asyncio.run(go())
        assert any("Earlier answer." in t for t in texts)
        assert not any("no answer yet" in t for t in texts)

    def test_new_is_not_undone_by_going_back_and_forth(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("go"))
            await bridge.handle_update(msg("/new"))
            await bridge.handle_update(msg("/repo lib"))
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("again"))
            assert len(screen.named("new_claude_tab")) == 2  # a fresh window
            await end(bridge)

        asyncio.run(go())

    def test_the_repo_is_opened_in_the_app_before_its_first_window(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            screen.calls.clear()
            await bridge.handle_update(msg("go"))
            names = [n for n, _ in screen.calls]
            assert names.index("open_repo") < names.index("new_claude_tab")
            await end(bridge)

        asyncio.run(go())

    def test_a_repo_the_app_cannot_open_is_said_plainly(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            screen.fail.add("open_repo")
            await bridge.handle_update(msg("go"))
            assert "open_repo refused" in fake.sent()[-1]
            assert screen.named("new_claude_tab") == []
            await end(bridge)

        asyncio.run(go())

    def test_a_busy_or_waiting_window_is_not_written_to(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("go"))
            win = screen.windows[0]
            win.busy = True
            await bridge.handle_update(msg("more"))
            assert "Still working" in fake.sent()[-1]
            win.busy, win.pending = False, {"r": {}}
            await bridge.handle_update(msg("more"))
            assert "approval" in fake.sent()[-1] and win.sent == []
            await end(bridge)

        asyncio.run(go())

    def test_no_screen_is_explained(self, repos):
        async def go():
            bridge, fake = make()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("go"))
            assert "screen" in fake.sent()[-1].lower()
            await end(bridge)

        asyncio.run(go())

    def test_the_usual_limits_apply_to_the_window(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge(max_text=10)
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("x" * 11))
            assert "Too long" in fake.sent()[-1]
            bridge.usage["five_hour"] = 0.9
            await bridge.handle_update(msg("short"))
            assert "paused" in fake.sent()[-1] and screen.named("new_claude_tab") == []
            await end(bridge)

        asyncio.run(go())

    def test_another_repo_that_finishes_gets_one_line_and_comes_back_on_request(
        self, repos
    ):
        async def go():
            bridge, fake, screen = relay_bridge()
            calls = []

            async def advice(*, name, answer, cwd, files, model):
                calls.append(1)
                return "Run the tests", {}

            bridge.recommender = advice
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("work on A"))
            win_a = screen.windows[0]
            await bridge.handle_update(msg("/repo lib"))
            await win_a.push(done("A is done."))
            await settle(
                bridge, fake, lambda: any("finished" in t for t in fake.sent())
            )
            line = [t for t in fake.sent() if "finished" in t][0]
            assert "go to ultron-app" in line and "A is done." not in line
            assert calls == []  # no extra request for a repo nobody is on
            await bridge.handle_update(msg("go to ultron-app"))
            assert "A is done." in fake.sent()[-1]  # its answer comes back
            await end(bridge)

        asyncio.run(go())

    def test_stop_and_new(self, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("go"))
            win = screen.windows[0]
            win.busy = True
            await bridge.handle_update(msg("/stop"))
            assert win.interrupted and "Stopping" in fake.sent()[-1]
            await bridge.handle_update(msg("/new"))
            assert bridge.active["window"] is None
            await bridge.handle_update(msg("again"))
            assert len(screen.named("new_claude_tab")) == 2  # a fresh window
            await end(bridge)

        asyncio.run(go())

    def test_repos_and_status(self, repos, monkeypatch):
        monkeypatch.undo()  # back to the default open repos (app, lib)
        monkeypatch.setattr(pb, "find_folders", lambda q: [])
        monkeypatch.setattr(
            pb, "find_repos", lambda q: [r for r in REPOS if q.lower() in r["name"]]
        )

        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo lib"))
            await bridge.handle_update(msg("/repos"))
            text = fake.sent()[-1]
            assert "app — working" in text and "▶ lib — no window" in text
            await bridge.handle_update(msg("/status"))
            assert "Active repo: lib" in fake.sent()[-1]
            await end(bridge)

        asyncio.run(go())

    def test_ultron_is_only_started_by_its_command(self, home, fake_claude, repos):
        async def go():
            bridge, fake, screen = relay_bridge()
            await bridge.handle_update(msg("/repo ultron-app"))
            await bridge.handle_update(msg("/ultron list my pull requests"))
            await settle(
                bridge, fake, lambda: "echo: list my pull requests" in fake.sent()
            )
            assert bridge.session.kind == "jarvis"
            assert screen.named("new_claude_tab") == []  # the window was not touched
            await end(bridge)

        asyncio.run(go())


class TestRepoHelpers:
    def test_parse_switch(self):
        parse = pb.phone_repos.parse_switch
        assert parse("passe sur ultron-app") == "ultron-app"
        assert parse("Va sur le repo App Jalon !") == "App Jalon"
        assert parse("travaille sur le projet lib.") == "lib"
        assert parse("switch to lib") == "lib"
        assert parse("go to the repository foo") == "foo"
        for text in (
            "corrige le bug",
            "va sur la page login et corrige",  # a sentence, not a name
            "go to settings, then deploy",
            "va sur ?",
            "travaille sur une nouvelle fonctionnalité de recherche avancée",
        ):
            assert parse(text) is None, text

    def test_split_repo_command(self):
        split = pb.phone_repos.split_repo_command
        assert split("ultron-app") == ("ultron-app", "")
        assert split('ultron-app "regarde les tickets"') == (
            "ultron-app",
            "regarde les tickets",
        )
        assert split("ultron-app regarde les tickets") == (
            "ultron-app",
            "regarde les tickets",
        )
        assert split("'app jalon' fix it") == ("app jalon", "fix it")
        assert split('"app jalon" « fix it »') == ("app jalon", "fix it")
        assert split("«app jalon»") == ("app jalon", "")
        assert split("   ") == ("", "")

    def test_pick(self):
        found = [{"name": "ultron-app"}, {"name": "app-jalon"}, {"name": "App_Jalon2"}]
        pick = pb.phone_repos.pick
        assert pick("Ultron App", found, exact_only=True) == [found[0]]
        assert pick("app", found, exact_only=True) == []
        assert len(pick("app", found, exact_only=False)) == 3
