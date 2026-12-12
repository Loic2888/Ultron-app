"""Phone access through Telegram, tested against a fake Telegram (no network)."""

# ruff: noqa: E501, F811

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys

import httpx
import pytest
from fastapi import FastAPI

from openjarvis.server import phone_bridge as pb
from tests.server.test_claude_routes import home  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def quick_suggestion_wait(monkeypatch):
    monkeypatch.setattr(pb, "SUGGESTION_WAIT_SECONDS", 0.05)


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

    async def no_advice(prompt, answer, files, model=None):
        return ""

    bridge.recommender = no_advice  # never start a real `claude` from a test
    return bridge, fake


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
        assert pb.PhoneConfig.from_env(base).model == "claude-sonnet-5-5"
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
            assert fake.sent()[0].endswith("ok")  # the fake claude's final answer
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

    def test_scrub_leaves_ordinary_text_alone(self):
        text = "Fixed the token handling in auth.py; see the password policy docs."
        assert pb.scrub(text) == text
        assert pb.scrub("token: short") == "token: short"

    # ---- the next step sent with an answer (ticket 52) ---------------------------

    def _tokens(self, fake):
        card = fake.last_card()
        row = card["reply_markup"]["inline_keyboard"][0]
        return {b["callback_data"].split(":")[0]: b["callback_data"] for b in row}

    def test_claudes_own_suggestion_is_sent_with_buttons(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(
                {"type": "jarvis", "kind": "user_message", "text": "fix the bug"}
            )
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Fixed."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            text = fake.sent()[0]
            assert "Fixed." in text and "➡️ Next: Run the tests" in text
            buttons = self._tokens(fake)
            assert set(buttons) == {"s", "x"}
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_suggestion_arriving_just_after_the_result_is_waited_for(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(done("Done."))
            await asyncio.sleep(0.01)
            await win.push({"type": "prompt_suggestion", "suggestion": "Commit it"})
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert "➡️ Next: Commit it" in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_without_one_a_next_step_is_asked_for_from_the_request_and_answer(self):
        async def go():
            bridge, fake = make()
            calls = []

            async def advice(prompt, answer, files, model=None):
                calls.append((prompt, answer, files, model))
                return "Fix the lint errors"

            bridge.recommender = advice
            win = FakeWindow()
            await win.push(
                {"type": "jarvis", "kind": "user_message", "text": "add a login page"},
                edit("/home/x/Ultron-app/src/login.py"),
            )
            await bridge.follow_window(win, "/home/x/Ultron-app")
            await win.push(done("Login page added."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert calls == [
                (
                    "add a login page",
                    "Login page added.",
                    ["src/login.py"],
                    bridge.cfg.model,
                )
            ]
            assert "➡️ Next: Fix the lint errors" in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_no_next_step_after_an_error_or_when_nothing_is_advised(self):
        async def go():
            bridge, fake = make()
            calls = []

            async def advice(prompt, answer, files, model=None):
                calls.append(1)
                return ""

            bridge.recommender = advice
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {
                    "type": "result",
                    "subtype": "error_max_turns",
                    "is_error": True,
                    "result": "Too many turns",
                },
                USER,
                done("All good."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 2)
            assert calls == [1]  # asked once, for the turn that finished
            for text in fake.sent():
                assert "Next:" not in text
            assert "reply_markup" not in " ".join(str(c) for c in fake.calls)
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_a_sensitive_next_step_gets_no_button(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Push the branch"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert "➡️ Next: Push the branch" in fake.sent()[0]
            assert fake.last_card() is None
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_yes_sends_the_suggestion_to_the_same_window_once(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            win.busy = False
            yes = self._tokens(fake)["s"]
            await bridge.handle_update(press(yes))
            assert win.sent == ["Run the tests"]
            assert any(m == "editMessageReplyMarkup" for m, _ in fake.calls)
            await bridge.handle_update(press(yes))  # a second tap does nothing
            assert win.sent == ["Run the tests"]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_yes_is_refused_while_the_window_works_or_waits_or_is_closed(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            yes = self._tokens(fake)["s"]
            win.busy = True
            await bridge.handle_update(press(yes))
            win.busy, win.pending = False, {"r1": {}}
            await bridge.handle_update(press(yes))
            win.pending, win.closed = {}, True
            await bridge.handle_update(press(yes))
            assert win.sent == []
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_something_else_drops_the_suggestion(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            buttons = self._tokens(fake)
            win.busy = False
            await bridge.handle_update(press(buttons["x"]))
            await bridge.handle_update(press(buttons["s"]))
            assert win.sent == []
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_the_word_yes_accepts_the_latest_suggestion(self):
        async def go():
            bridge, fake = make()
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            win.busy = False
            await bridge.handle_update(msg("Oui !"))
            assert win.sent == ["Run the tests"]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_yes_respects_the_hourly_limit_and_the_subscription(self):
        async def go():
            bridge, fake = make(max_per_hour=1)
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            await win.push(
                {"type": "prompt_suggestion", "suggestion": "Run the tests"},
                done("Done."),
            )
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            win.busy = False
            bridge.sent_at.append(bridge.clock())  # the one message of the hour is used
            await bridge.handle_update(press(self._tokens(fake)["s"]))
            assert win.sent == []
            bridge.sent_at.clear()
            bridge.usage["five_hour"] = 0.9
            await bridge.handle_update(press(self._tokens(fake)["s"]))
            assert win.sent == []
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(go())

    def test_no_extra_request_when_disabled_or_the_subscription_is_low(self):
        async def go(**cfg):
            bridge, fake = make(**cfg)
            calls = []

            async def advice(prompt, answer, files, model=None):
                calls.append(1)
                return "x"

            bridge.recommender = advice
            win = FakeWindow()
            await win.push(USER)
            await bridge.follow_window(win, "/r/app")
            return bridge, fake, win, calls

        async def disabled():
            bridge, fake, win, calls = await go(suggestions=False)
            await win.push(done("Done."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert calls == [] and "Next:" not in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        async def low():
            bridge, fake, win, calls = await go()
            bridge.usage["five_hour"] = 0.9
            await win.push(done("Done."))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert calls == [] and "Next:" not in fake.sent()[0]
            await bridge.stop_relays()
            await bridge.api.close()

        asyncio.run(disabled())
        asyncio.run(low())

    def test_suggestions_can_be_turned_off_by_the_environment(self):
        base = {"OPENULTRON_PHONE_BOT_TOKEN": "t", "OPENULTRON_PHONE_OWNER_ID": "77"}
        assert pb.PhoneConfig.from_env(base).suggestions is True
        off = {**base, "OPENULTRON_PHONE_SUGGEST": "off"}
        assert pb.PhoneConfig.from_env(off).suggestions is False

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
            assert bridge.session.model == "claude-sonnet-5-5"
            await bridge.handle_update(msg("/status"))
            assert "Model: claude-sonnet-5-5." in fake.sent()[-1]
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


class TestNextStepModule:
    def test_parse(self):
        from openjarvis.server import phone_next_step as ns

        assert ns.parse("  « Lance les tests »\n") == "Lance les tests"
        assert (
            ns.parse("AUCUNE") == ""
            and ns.parse("aucune.") == ""
            and ns.parse("") == ""
        )
        assert len(ns.parse("x" * 2000)) == ns.MAX_SUGGESTION_CHARS

    def test_sensitive_steps(self):
        from openjarvis.server import phone_next_step as ns

        for text in (
            "Push the branch",
            "Supprime les anciens fichiers",
            "Fais un git push --force",
            "Déploie en production",
            "Envoie un mail à Paul",
            "Merge la PR",
        ):
            assert ns.is_sensitive(text), text
        for text in ("Run the tests", "Lance les tests puis corrige le lint"):
            assert not ns.is_sensitive(text), text

    def test_the_prompt_carries_the_request_the_answer_and_the_files(self):
        from openjarvis.server import phone_next_step as ns

        text = ns.build_prompt("add login", "Added.", ["a.py", "b.py"])
        assert "add login" in text and "Added." in text and "a.py, b.py" in text

    @posix_only
    def test_recommend_runs_a_small_claude_request(self, tmp_path, monkeypatch):
        from openjarvis.server import phone_next_step as ns

        script = tmp_path / "claude"
        script.write_text(
            "#!%s\nimport json, sys\n"
            "args = sys.argv\n"
            "assert '--tools' in args and '--no-session-persistence' in args\n"
            "print(json.dumps({'result': 'Lance les tests', 'is_error': False}))\n"
            % sys.executable
        )
        script.chmod(0o755)
        monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", str(script))
        out = asyncio.run(ns.recommend("do it", "done", [], model="claude-sonnet-5-5"))
        assert out == "Lance les tests"

    @posix_only
    def test_recommend_gives_nothing_on_failure(self, tmp_path, monkeypatch):
        from openjarvis.server import phone_next_step as ns

        script = tmp_path / "claude"
        script.write_text("#!%s\nprint('not json')\n" % sys.executable)
        script.chmod(0o755)
        monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", str(script))
        assert asyncio.run(ns.recommend("a", "b", [])) == ""
        monkeypatch.setenv("OPENJARVIS_CLAUDE_BIN", str(tmp_path / "missing"))
        assert asyncio.run(ns.recommend("a", "b", [])) == ""


# ---- the relay: Telegram <-> the window of the active repo (ticket 60) ----------------


class FakeScreen:
    """The app's screen as the bridge sees it: it opens windows when asked."""

    def __init__(self, app):
        self.app = app
        self.calls: list[tuple[str, dict]] = []
        self.windows: list[FakeWindow] = []
        self.clients = 1  # a screen is open
        app.state.jarvis_bridge = self

    async def call(self, name, args, timeout=None):
        self.calls.append((name, args))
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
                    "chat": "k",
                    "session": win.id,
                    "repo": args["repo"],
                    "prompt_sent": True,
                },
            }
        if name == "list_workspace":
            return {
                "ok": True,
                "result": {
                    "repos": [
                        {
                            "path": "/r/app",
                            "name": "app",
                            "claude_chats": [{"busy": True}],
                        },
                        {"path": "/r/lib", "name": "lib", "claude_chats": []},
                    ]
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


@pytest.fixture()
def repos(monkeypatch):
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

            async def advice(prompt, answer, files, model=None):
                calls.append(1)
                return "Run the tests"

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

    def test_repos_and_status(self, repos):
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
