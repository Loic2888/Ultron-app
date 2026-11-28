"""The Integrations page: switches, mail account, connector list, GitHub accounts."""

from __future__ import annotations

import json
import os
import stat
import subprocess

import pytest

from openjarvis.server import integration_settings as st
from openjarvis.server import integrations as itg

from .test_integrations import FakeSMTP, Recorder


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    for n in ("SMTP_HOST", "SMTP_PORT", "USER", "PASSWORD", "FROM"):
        monkeypatch.delenv(f"OPENULTRON_MAIL_{n}", raising=False)
    # never start the real `claude mcp list` from a test
    monkeypatch.setattr(st, "_refresh_connectors", lambda: None)
    st._cache.update(items=[], checked_at=None, refreshing=False)
    return tmp_path


MCP = """Checking MCP server health…

claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected
claude.ai Notion: https://mcp.notion.com/mcp - ! Needs authentication
claude.ai Broken: https://x.example/mcp - ✗ Failed to connect
my-local: npx something - ✔ Connected
"""


class TestConnectorList:
    def test_parse(self):
        items = st.parse_mcp_list(MCP)
        assert [(i["name"], i["source"], i["state"]) for i in items] == [
            ("Gmail", "claude.ai", "connected"),
            ("Notion", "claude.ai", "needs_auth"),
            ("Broken", "claude.ai", "failed"),
            ("my-local", "local", "connected"),
        ]

    def test_cache_and_switch_state(self):
        st._cache.update(items=st.parse_mcp_list(MCP), checked_at=10**10)
        st.set_enabled("connector:Gmail", False)
        got = {i["name"]: i["enabled"] for i in st.connectors()["items"]}
        assert got["Gmail"] is False and got["Notion"] is True

    def test_stale_cache_starts_one_background_read(self, monkeypatch):
        started = []
        monkeypatch.setattr(st, "_refresh_connectors", lambda: started.append(1))
        out = st.connectors(background=False)
        assert started == [1] and out["items"] == []

    def test_tool_to_connector_name(self):
        assert st.tool_connector("mcp__claude_ai_Google_Calendar__list_events") == (
            "Google Calendar"
        )
        assert st.tool_connector("mcp__claude_ai_Gmail__get_thread") == "Gmail"
        assert st.tool_connector("Bash") is None


class TestSwitches:
    def test_round_trip_and_validation(self):
        assert st.is_enabled("github")
        st.set_enabled("github", False)
        assert not st.is_enabled("github") and st.load_disabled() == {"github"}
        st.set_enabled("github", True)
        assert st.is_enabled("github")
        for bad in ("", "x", "connector:", "connector:a/b", "../mail"):
            with pytest.raises(ValueError):
                st.set_enabled(bad, False)

    def test_github_tools_refuse_when_off(self, monkeypatch):
        monkeypatch.setattr(itg, "_run", Recorder("[]"))
        st.set_enabled("github", False)
        for call in (
            lambda: itg.github_overview(),
            lambda: itg.github_list("o/r"),
            lambda: itg.github_pr("o/r", 1),
            lambda: itg.github_comment("o/r", "pr", 1, "x"),
            lambda: itg.git_push("/x", "b"),
            lambda: itg.github_create_pr("/x", "t"),
        ):
            with pytest.raises(ValueError, match="turned off"):
                call()

    def test_calendar_and_mail_refuse_when_off(self):
        st.set_enabled("connector:Google Calendar", False)
        with pytest.raises(ValueError, match="turned off"):
            itg.calendar_create_event("t", "2026-12-03T10:00", "2026-12-03T11:00")
        st.set_enabled("mail", False)
        with pytest.raises(ValueError, match="turned off"):
            itg.mail_send("a@b.fr", "s", "b")

    def test_ask_connectors_drops_the_tools_of_a_disabled_connector(self, monkeypatch):
        rec = Recorder("ok")
        monkeypatch.setattr(itg, "_run", rec)
        monkeypatch.setattr(itg.shutil, "which", lambda *a, **k: "/bin/claude")
        st.set_enabled("connector:Gmail", False)
        itg.ask_connectors("q")
        cmd = rec.calls[0]["cmd"]
        allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
        assert not any("_Gmail__" in t for t in allowed)
        assert any("Google_Calendar" in t for t in allowed)

    def test_ask_connectors_with_everything_off(self, monkeypatch):
        monkeypatch.setattr(itg, "_run", Recorder("ok"))
        for t in itg.READ_ONLY_CONNECTOR_TOOLS:
            st.set_enabled(st.connector_key(st.tool_connector(t) or ""), False)
        with pytest.raises(ValueError, match="turned off"):
            itg.ask_connectors("q")


class TestMailAccount:
    def test_saved_in_a_private_file_and_never_shown(self):
        st.save_mail("smtp.gmail.com", 587, "me@gmail.com", "abcd efgh ijkl mnop")
        path = st._dir() / "mail.json"
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert json.loads(path.read_text())["password"] == "abcdefghijklmnop"
        pub = st.mail_public()
        assert pub == {
            "configured": True,
            "source": "app",
            "user": "me@gmail.com",
            "host": "smtp.gmail.com",
            "port": "587",
        }
        assert "abcdefgh" not in json.dumps(itg.status())

    def test_file_wins_over_env_and_env_is_the_fallback(self, monkeypatch):
        monkeypatch.setenv("OPENULTRON_MAIL_SMTP_HOST", "smtp.env.org")
        monkeypatch.setenv("OPENULTRON_MAIL_USER", "env@x.org")
        monkeypatch.setenv("OPENULTRON_MAIL_PASSWORD", "envpass")
        assert st.mail_public()["source"] == "env"
        st.save_mail("smtp.app.org", 465, "app@x.org", "apppass")
        assert st.mail_setting("USER") == "app@x.org"
        st.clear_mail()
        assert st.mail_setting("USER") == "env@x.org"

    @pytest.mark.parametrize(
        "args",
        [
            ("", 587, "a@b.fr", "p"),
            ("smtp.x.org; rm", 587, "a@b.fr", "p"),
            ("smtp.x.org", "abc", "a@b.fr", "p"),
            ("smtp.x.org", 0, "a@b.fr", "p"),
            ("smtp.x.org", 587, "not-an-address", "p"),
            ("smtp.x.org", 587, "a@b.fr", "   "),
        ],
    )
    def test_bad_input_is_refused_and_nothing_is_written(self, args):
        with pytest.raises(ValueError):
            st.save_mail(*args)
        assert not (st._dir() / "mail.json").exists()

    def test_mail_send_uses_the_saved_account(self, monkeypatch):
        FakeSMTP.sent, FakeSMTP.logins = [], []
        monkeypatch.setattr(itg.smtplib, "SMTP", FakeSMTP)
        st.save_mail("smtp.x.org", 587, "me@x.org", "secretpw")
        itg.mail_send("you@y.org", "Hi", "Body")
        assert FakeSMTP.logins == [("me@x.org", "secretpw")]

    def test_test_login_sends_nothing_and_reports_a_refusal(self, monkeypatch):
        FakeSMTP.sent, FakeSMTP.logins = [], []
        monkeypatch.setattr(itg.smtplib, "SMTP", FakeSMTP)
        with pytest.raises(ValueError, match="No mail account"):
            itg.mail_test()
        st.save_mail("smtp.x.org", 587, "me@x.org", "pw")
        assert itg.mail_test() == {"ok": True, "user": "me@x.org"}
        assert FakeSMTP.sent == []

        class Refusing(FakeSMTP):
            def login(self, user, password):
                raise itg.smtplib.SMTPAuthenticationError(535, b"no")

        monkeypatch.setattr(itg.smtplib, "SMTP", Refusing)
        with pytest.raises(ValueError, match="refused"):
            itg.mail_test()


GH_OUT = """github.com
  ✓ Logged in to github.com account Loic2888 (keyring)
  - Active account: true
  - Git operations protocol: https
  - Token: gho_************************************

  ✓ Logged in to github.com account other-user (keyring)
  - Active account: false
"""


class TestGithubAccounts:
    def fake_run(self, monkeypatch, out=GH_OUT):
        monkeypatch.setattr(itg.shutil, "which", lambda *a, **k: "/usr/bin/gh")
        monkeypatch.setattr(
            itg.subprocess,
            "run",
            lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, out, ""),
        )

    def test_accounts_are_listed_without_any_token(self, monkeypatch):
        self.fake_run(monkeypatch)
        accounts = itg.github_accounts()
        assert accounts == [
            {"host": "github.com", "user": "Loic2888", "active": True},
            {"host": "github.com", "user": "other-user", "active": False},
        ]
        assert "gho_" not in json.dumps(accounts)

    def test_switch_only_to_a_logged_in_account(self, monkeypatch):
        self.fake_run(monkeypatch)
        rec = Recorder("")
        monkeypatch.setattr(itg, "_run", rec)
        assert itg.github_switch("other-user") == {"active": "other-user"}
        assert rec.calls[0]["cmd"] == [
            "gh", "auth", "switch", "--hostname", "github.com", "--user", "other-user",
        ]  # fmt: skip
        for bad in ("stranger", "--help", "a b", ""):
            with pytest.raises(ValueError):
                itg.github_switch(bad)
