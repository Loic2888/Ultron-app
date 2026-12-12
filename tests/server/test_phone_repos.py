"""Switching repos by talking to Ultron on Telegram (#53).

Fake Telegram, a fake screen and two simulated Claude Code windows (A and B):
never the network, never a real `claude`.
"""

# ruff: noqa: E501

from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

from openjarvis.server import phone_bridge as pb
from openjarvis.server import phone_repos
from tests.server.test_phone_bridge import (
    OWNER,
    TOKEN,
    USER,
    FakeWindow,
    Recommender,
    buttons_of,
    done,
    make,
    msg,
    press,
    said,
    settle,
    voice_msg,
)


class Screen:
    """The browser side of the bridge: open repos, their chats, what they show."""

    def __init__(self, home):
        self.home = home
        self.calls: list[tuple[str, dict]] = []
        self.clients = 1
        self.open: dict[str, dict] = {}  # path -> {"name", "chats": [chat keys]}
        self.chats: dict[str, dict] = {}  # key -> {"repo", "window", "answer", ...}
        self.windows: dict[str, FakeWindow] = {}

    def add_window(self, app, repo, key, wid, answer=""):
        win = FakeWindow(cwd=str(repo))
        win.id = wid
        win.busy = False
        pb.manager_of(app).sessions[wid] = win
        self.windows[wid] = win
        self.chats[key] = {
            "repo": str(repo),
            "window": wid,
            "answer": answer,
            "title": f"Chat {key}",
            "approvals": [],
        }
        self.open.setdefault(str(repo), {"name": repo.name, "chats": []})
        self.open[str(repo)]["chats"].append(key)
        return win

    async def call(self, name, args, timeout=None):
        self.calls.append((name, args))
        if name == "list_workspace":
            return {
                "ok": True,
                "result": {
                    "repos": [
                        {
                            "path": path,
                            "name": info["name"],
                            "claude_chats": [
                                {
                                    "chat": k,
                                    "title": self.chats[k]["title"],
                                    "busy": self.windows[self.chats[k]["window"]].busy,
                                    "session": self.chats[k]["window"],
                                }
                                for k in info["chats"]
                            ],
                        }
                        for path, info in self.open.items()
                    ]
                },
            }
        if name == "open_repo":
            path = args["path"]
            if not os.path.isdir(path):
                return {"ok": False, "error": "Path does not exist"}
            self.open.setdefault(path, {"name": os.path.basename(path), "chats": []})
            return {
                "ok": True,
                "result": {"path": path, "name": os.path.basename(path)},
            }
        if name == "read_chat":
            chat = self.chats[args["chat"]]
            win = self.windows[chat["window"]]
            return {
                "ok": True,
                "result": {
                    "opened": True,
                    "session": chat["window"],
                    "status": "ready",
                    "busy": win.busy,
                    "waiting_for_owner_approval": chat["approvals"],
                    "last_answer": chat["answer"],
                },
            }
        if name == "send_prompt":
            chat = self.chats.get(args["chat"])
            if chat is None:
                return {"ok": False, "error": f'No Claude Code chat "{args["chat"]}".'}
            win = self.windows[chat["window"]]
            if win.busy:
                return {"ok": False, "error": f"{chat['title']} is still working."}
            win.busy = True
            await win.push({**USER, "text": args["text"]})
            return {
                "ok": True,
                "result": {
                    "sent": True,
                    "chat": args["chat"],
                    "session": chat["window"],
                    "title": chat["title"],
                    "repo": chat["repo"],
                },
            }
        if name == "new_claude_tab":
            raise AssertionError("no new tab expected in these tests")
        return {"ok": False, "error": "unknown"}


def repo(home, name):
    path = home / name
    (path / ".git").mkdir(parents=True)
    return path


def setup(tmp_path):
    home = tmp_path.resolve()
    bridge, fake = make()
    bridge.home = home
    bridge.app.state.phone_bridge = bridge
    screen = bridge.app.state.jarvis_bridge = Screen(home)
    return bridge, fake, screen, home


async def close(bridge):
    await bridge.stop_relays()
    await bridge.api.close()


async def finish_turn(win, text):
    win.busy = False
    await win.push(said(text), done(text))


class TestParseSwitch:
    @pytest.mark.parametrize(
        "text,name",
        [
            ("passe sur Jalon", "Jalon"),
            ("Passe sur le repo Ultron-app", "Ultron-app"),
            ("repasse sur A.", "A"),
            ("va sur le projet app-jalon", "app-jalon"),
            ("Ultron, passe sur B !", "B"),
            ("switch to the repo my_lib", "my_lib"),
            ("bascule sur CRM", "CRM"),
        ],
    )
    def test_switch_phrases(self, text, name):
        assert phone_repos.parse_switch(text) == name

    @pytest.mark.parametrize(
        "text",
        [
            "corrige le test",
            "passe sur le fichier README et corrige toutes les fautes",
            "passe sur ../../etc",
            "passe sur /etc/passwd",
            "",
        ],
    )
    def test_not_a_switch(self, text):
        assert phone_repos.parse_switch(text) is None

    def test_to_ultron(self):
        assert phone_repos.to_ultron("Ultron, ouvre un terminal")
        assert phone_repos.to_ultron("ultron: status")
        assert not phone_repos.to_ultron("Ultronique")
        assert not phone_repos.to_ultron("lance les tests")


class TestRegistry:
    def test_active_repo_survives_a_restart_and_holds_no_secret(self, tmp_path):
        file = tmp_path / "state" / "phone_repos.json"
        reg = phone_repos.RepoRegistry(file)
        reg.note(str(tmp_path / "A"), chat="kA", window="wA", title="Chat 1")
        reg.activate(str(tmp_path / "A"))
        reg.set_state(str(tmp_path / "A"), "done")
        again = phone_repos.RepoRegistry(file)
        entry = again.active_entry()
        assert entry is not None and entry.name == "A"
        assert entry.chat == "kA" and entry.state == "done"
        assert entry.window == ""  # server sessions do not survive a restart
        assert stat.S_IMODE(file.stat().st_mode) == 0o600
        data = json.loads(file.read_text())
        assert set(data) == {"version", "active", "repos"}
        assert TOKEN not in file.read_text()

    def test_a_broken_file_is_ignored(self, tmp_path):
        file = tmp_path / "phone_repos.json"
        file.write_text("{not json")
        reg = phone_repos.RepoRegistry(file)
        assert reg.active is None and reg.entries == {}
        assert reg.is_active("/anything")  # no active repo: everything relayed


class TestSwitchingRepos:
    def test_scenario_a_then_b_then_back_to_a(self, tmp_path):
        """The criteria of #53, step by step."""

        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            bridge.recommender = Recommender("Lance les tests")
            a, b = repo(home, "A"), repo(home, "B")
            win_a = screen.add_window(bridge.app, a, "kA", "wA")
            win_b = screen.add_window(
                bridge.app, b, "kB", "wB", answer="B a fini la doc."
            )

            # 1. « passe sur A »: A becomes active, its state arrives.
            await bridge.handle_update(msg("passe sur A"))
            assert ("open_repo", {"path": str(a)}) in screen.calls
            assert ("read_chat", {"chat": "kA", "max_chars": 3000}) in screen.calls
            assert fake.sent()[-1].startswith("📂 A — repo actif")
            assert bridge.repos.active == str(a)

            # 2. an instruction goes straight to A's window; its answer arrives.
            await bridge.handle_update(msg("ajoute un test"))
            assert (
                "send_prompt",
                {"chat": "kA", "text": "ajoute un test"},
            ) in screen.calls
            assert fake.sent()[-1] == "📂 A — ▶️ envoyé à la fenêtre."
            await finish_turn(win_a, "A: test ajouté.")
            await settle(bridge, fake, lambda: "📂 A — done" in fake.sent()[-1])
            assert "A: test ajouté." in fake.sent()[-1]
            assert "Suite recommandée : Lance les tests" in fake.sent()[-1]

            # A gets another instruction, then the owner switches to B.
            await bridge.handle_update(msg("et la doc aussi"))
            assert win_a.busy
            n = len(fake.sent())
            await bridge.handle_update(msg("passe sur B"))
            state_b = fake.sent()[-1]
            assert state_b.startswith("📂 B — repo actif")
            assert "B a fini la doc." in state_b
            assert "Suite recommandée : Lance les tests" in state_b
            assert bridge.repos.active == str(b)
            assert len(fake.sent()) == n + 1

            # 3. A finishes meanwhile: one line, not its answer.
            await finish_turn(win_a, "A: doc écrite, 300 lignes de détails")
            await settle(bridge, fake, lambda: len(fake.sent()) == n + 2)
            await asyncio.sleep(0.1)
            assert len(fake.sent()) == n + 2
            line = fake.sent()[-1]
            assert line == "📂 A a terminé — dites « passe sur A » pour voir."
            assert "300 lignes" not in line
            assert bridge.repos.get(str(a)).state == "done"

            # B's window still answers in full.
            await bridge.handle_update(msg("relis le README"))
            assert (
                "send_prompt",
                {"chat": "kB", "text": "relis le README"},
            ) in screen.calls
            await finish_turn(win_b, "B: README relu.")
            await settle(bridge, fake, lambda: "📂 B — done" in fake.sent()[-1])

            # 4. « repasse sur A »: its last answer and the next step arrive.
            screen.chats["kA"]["answer"] = "A: doc écrite, 300 lignes de détails"
            await bridge.handle_update(msg("repasse sur A"))
            back = fake.sent()[-1]
            assert back.startswith("📂 A — repo actif")
            assert "A: doc écrite, 300 lignes de détails" in back
            assert "Suite recommandée" in back
            card = fake.last_card()
            assert card is not None and card["text"] == back
            assert [x["text"] for x in buttons_of(card)[0]] == [
                "Oui, fais-le",
                "Autre chose",
            ]
            # and a plain message goes to A again
            await bridge.handle_update(msg("merci, commite"))
            assert screen.calls[-1] == (
                "send_prompt",
                {"chat": "kA", "text": "merci, commite"},
            )

            # every relayed message starts with the repo's name
            for text in fake.sent():
                if "done" in text or "terminé" in text or "actif" in text:
                    assert text.startswith("📂 ")
            await close(bridge)

        asyncio.run(go())

    def test_several_matches_ask_with_buttons(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            one, two = repo(home, "app-one"), repo(home / "work", "app-two")
            screen.add_window(bridge.app, one, "k1", "w1")
            screen.add_window(bridge.app, two, "k2", "w2", answer="deux")
            await bridge.handle_update(msg("passe sur app"))
            card = fake.last_card()
            assert "Plusieurs repos" in card["text"]
            labels = [row[0]["text"] for row in buttons_of(card)]
            assert labels == ["app-one — ~/app-one", "app-two — ~/work/app-two"]
            assert bridge.repos.active is None
            data = buttons_of(card)[1][0]["callback_data"]
            await bridge.handle_update(press(data))
            assert bridge.repos.active == str(two)
            assert fake.sent()[-1].startswith("📂 app-two — repo actif")
            # the other button is no longer open
            await bridge.handle_update(press(buttons_of(card)[0][0]["callback_data"]))
            assert fake.calls[-1][1]["text"] == "This choice is no longer open."
            await close(bridge)

        asyncio.run(go())

    def test_an_exact_name_wins_over_partial_matches(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            app, other = repo(home, "app"), repo(home, "app-old")
            screen.add_window(bridge.app, app, "k1", "w1")
            screen.add_window(bridge.app, other, "k2", "w2")
            await bridge.handle_update(msg("/repo app"))
            assert bridge.repos.active == str(app)
            await close(bridge)

        asyncio.run(go())

    def test_missing_repo_and_closed_app_are_explained(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            await bridge.handle_update(msg("passe sur Nulle-part"))
            assert "Aucun repo « Nulle-part »" in fake.sent()[-1]
            a = repo(home, "A")
            del bridge.app.state.jarvis_bridge  # no browser window: no screen
            await bridge.handle_update(msg("/repo A"))
            assert "l'app n'est pas ouverte sur le PC" in fake.sent()[-1]
            assert bridge.repos.active is None
            # a followed repo that was deleted since
            bridge.repos.note(str(home / "Gone"))
            await bridge._activate_repo(str(home / "Gone"))
            assert "n'existe plus" in fake.sent()[-1]
            assert bridge.repos.get(str(home / "Gone")) is None
            assert a.exists()
            await close(bridge)

        asyncio.run(go())

    def test_repos_outside_the_home_folder_are_never_offered(self, tmp_path):
        async def go():
            home = tmp_path / "home"
            home.mkdir()
            bridge, fake, screen, _ = setup(tmp_path)
            bridge.home = home.resolve()
            outside = repo(tmp_path, "secret-repo")
            screen.add_window(bridge.app, outside, "k1", "w1")  # open in the app
            await bridge.handle_update(msg("passe sur secret-repo"))
            assert "Aucun repo" in fake.sent()[-1]
            assert not any(name == "open_repo" for name, _ in screen.calls)
            await close(bridge)

        asyncio.run(go())

    def test_slash_commands_without_ai(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            await bridge.handle_update(msg("/ici"))
            assert fake.sent()[-1].startswith("Aucun repo actif")
            await bridge.handle_update(msg("/repo"))
            assert "Which repo?" in fake.sent()[-1]
            a, b = repo(home, "A"), repo(home, "B")
            screen.add_window(bridge.app, a, "kA", "wA")
            screen.add_window(bridge.app, b, "kB", "wB")
            await bridge.handle_update(msg("/repo B"))
            await bridge.handle_update(msg("/repo A"))
            bridge.repos.set_state(str(b), "waiting")
            await bridge.handle_update(msg("/repos"))
            listing = fake.sent()[-1]
            assert "▶️ A — ouvert" in listing
            assert "• B — en attente (approbation)" in listing
            await bridge.handle_update(msg("/ici"))
            assert fake.sent()[-1].startswith("Repo actif : A")
            assert bridge.session is None  # no Ultron session was started
            await close(bridge)

        asyncio.run(go())

    def test_state_says_when_the_window_waits_or_works(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            a = repo(home, "A")
            win = screen.add_window(bridge.app, a, "kA", "wA", answer="old")
            screen.chats["kA"]["approvals"] = [{"tool": "Bash", "what": "npm test"}]
            await bridge.handle_update(msg("passe sur A"))
            assert (
                "⛔ Attend votre approbation dans l'app : Bash — npm test"
                in fake.sent()[-1]
            )
            assert bridge.recommender.calls == []
            screen.chats["kA"]["approvals"] = []
            win.busy = True
            await bridge.handle_update(msg("passe sur A"))
            assert "⏳ En cours" in fake.sent()[-1]
            assert bridge.recommender.calls == []
            # busy: a new instruction is refused by the screen, the reason is shown
            await bridge.handle_update(msg("encore"))
            assert fake.sent()[-1] == "📂 A — pas envoyé : Chat kA is still working."
            await close(bridge)

        asyncio.run(go())

    def test_caps_apply_to_messages_for_the_active_window(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            a = repo(home, "A")
            screen.add_window(bridge.app, a, "kA", "wA")
            await bridge.handle_update(msg("passe sur A"))
            bridge.usage["five_hour"] = 0.9
            n = len(screen.calls)
            await bridge.handle_update(msg("lance les tests"))
            assert "5 h subscription window" in fake.sent()[-1]
            assert len(screen.calls) == n
            await close(bridge)

        asyncio.run(go())

    def test_messages_for_ultron_carry_the_active_repo(self, tmp_path, monkeypatch):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            a = repo(home, "A")
            screen.add_window(bridge.app, a, "kA", "wA")
            tasks = []

            async def task(text, context=""):
                tasks.append((text, context))

            monkeypatch.setattr(bridge, "_task", task)
            await bridge.handle_update(msg("Ultron, ouvre un terminal"))
            assert tasks == [("Ultron, ouvre un terminal", "")]
            await bridge.handle_update(msg("passe sur A"))
            n = len(screen.calls)
            await bridge.handle_update(msg("Ultron, ouvre un terminal"))
            assert tasks[-1] == (
                "Ultron, ouvre un terminal",
                f"[Active repo on the phone: A ({a})]\n",
            )
            assert len(screen.calls) == n  # nothing sent to the window
            await close(bridge)

        asyncio.run(go())

    def test_a_voice_message_switches_like_text_never_as_a_command(
        self, tmp_path, monkeypatch
    ):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            b = repo(home, "B")
            screen.add_window(bridge.app, b, "kB", "wB")
            heard = iter(["passe sur B", "/repos"])
            monkeypatch.setattr(bridge, "transcribe", lambda audio, suffix: next(heard))
            await bridge.handle_update(voice_msg())
            assert bridge.repos.active == str(b)
            await bridge.handle_update(voice_msg())
            # a spoken "/repos" is text for the active window, not the command
            assert screen.calls[-1] == ("send_prompt", {"chat": "kB", "text": "/repos"})
            await close(bridge)

        asyncio.run(go())

    def test_active_repo_is_kept_after_a_restart(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            a = repo(home, "A")
            screen.add_window(bridge.app, a, "kA", "wA")
            await bridge.handle_update(msg("passe sur A"))
            await close(bridge)
            again, fake2 = make()
            assert again.repos.active == str(a)
            await again.handle_update(msg("/ici"))
            assert fake2.sent()[-1].startswith("Repo actif : A")
            await again.api.close()
            assert phone_repos.repos_file().exists()

        asyncio.run(go())

    def test_ultron_sending_to_a_window_makes_its_repo_active(self, tmp_path):
        async def go():
            bridge, fake, screen, home = setup(tmp_path)
            a, b = repo(home, "A"), repo(home, "B")
            win_a = screen.add_window(bridge.app, a, "kA", "wA")
            win_b = screen.add_window(bridge.app, b, "kB", "wB")
            await win_a.push(USER)
            await bridge.follow_window(win_a, str(a), "Chat kA", chat="kA")
            assert bridge.repos.active == str(a)
            await win_b.push(USER)
            await bridge.follow_window(win_b, str(b), "Chat kB", chat="kB")
            assert bridge.repos.active == str(b)
            await win_a.push(done("A ok"))
            await settle(bridge, fake, lambda: len(fake.sent()) == 1)
            assert fake.sent() == ["📂 A a terminé — dites « passe sur A » pour voir."]
            assert OWNER  # the owner's chat only
            await close(bridge)

        asyncio.run(go())
