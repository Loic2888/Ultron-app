"""Journal: logs, Claude Code memory and last known plan usage."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import journal
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr

FRONTEND = "http://localhost:5173"


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(journal.create_journal_router())
    app.state.allowed_origins = [FRONTEND]
    app.state.bind_host = "127.0.0.1"
    c = TestClient(app, base_url="http://localhost:8010")
    headers = {
        "origin": FRONTEND,
        "host": "localhost:8010",
        wr.TOKEN_HEADER: tr.get_terminal_token(app),
    }
    return c, headers


class TestLogs:
    def test_routes_need_the_token(self, client):
        c, _ = client
        assert c.get("/v1/journal/logs").status_code in (401, 403)
        assert c.get("/v1/journal/memory").status_code in (401, 403)

    def test_add_read_and_clear(self, client):
        c, h = client
        r = c.post(
            "/v1/journal/logs",
            headers=h,
            json={"category": "repo", "message": "Repo ouvert : OpenJarvis"},
        )
        assert r.status_code == 200
        entries = c.get("/v1/journal/logs", headers=h).json()["entries"]
        assert entries[-1]["message"] == "Repo ouvert : OpenJarvis"
        assert entries[-1]["category"] == "repo"
        assert entries[-1]["level"] == "info"
        assert abs(entries[-1]["ts"] - time.time() * 1000) < 5000
        assert c.delete("/v1/journal/logs", headers=h).status_code == 200
        assert c.get("/v1/journal/logs", headers=h).json()["entries"] == []

    def test_empty_message_refused_and_unknown_level_is_info(self, client):
        c, h = client
        bad = c.post(
            "/v1/journal/logs", headers=h, json={"category": "x", "message": " "}
        )
        assert bad.status_code == 400
        c.post(
            "/v1/journal/logs",
            headers=h,
            json={"category": "x", "message": "m", "level": "weird"},
        )
        assert c.get("/v1/journal/logs", headers=h).json()["entries"][-1]["level"] == (
            "info"
        )

    def test_long_text_is_clipped_and_file_is_trimmed(self, tmp_path, monkeypatch):
        journal.log("x", "a" * 5000)
        assert len(journal.read_logs()[-1]["message"]) <= journal.MAX_TEXT
        monkeypatch.setattr(journal, "MAX_FILE_BYTES", 2_000)
        monkeypatch.setattr(journal, "KEEP_AFTER_TRIM", 5)
        for i in range(60):
            journal.log("x", f"line {i}")
        entries = journal.read_logs()
        assert len(entries) < 60
        assert entries[-1]["message"] == "line 59"

    def test_corrupt_line_is_skipped(self):
        journal.log("x", "good")
        path = journal.journal_dir() / "logs.jsonl"
        path.write_text(path.read_text() + "not json\n")
        assert [e["message"] for e in journal.read_logs()] == ["good"]


class TestMemoryAndUsage:
    def test_turn_is_remembered_with_repo_and_files(self, client):
        c, h = client
        journal.remember_turn(
            repo="/home/u/proj",
            chat="c1",
            prompt="fix the bug",
            files=["a.py"],
            tools={"Edit": 1},
            answer="Fixed it.",
            ok=True,
            started=time.time() - 3,
        )
        item = c.get("/v1/journal/memory", headers=h).json()["entries"][-1]
        assert item["repo"] == "/home/u/proj"
        assert item["files"] == ["a.py"]
        assert item["answer"] == "Fixed it."
        assert item["seconds"] >= 3

    def test_usage_round_trip(self):
        assert journal.load_usage() is None
        win = {"five_hour": {"utilization": 0.1, "resetsAt": 1}}
        journal.save_usage(win)
        data = journal.load_usage()
        assert data["windows"] == win
        assert data["seen_at"] <= time.time()


class TestInfoAndPhoneStatus:
    def test_info_gives_paths_only(self, client):
        c, h = client
        assert c.get("/v1/journal/info").status_code in (401, 403)
        body = c.get("/v1/journal/info", headers=h).json()
        assert body["journal_dir"].endswith("journal")
        assert body["memory_dir"].endswith("memory")

    def test_phone_status_never_shows_secrets(self, monkeypatch):
        from openjarvis.server.phone_bridge import create_phone_router

        monkeypatch.setenv("OPENULTRON_PHONE_BOT_TOKEN", "123:SECRET")
        monkeypatch.setenv("OPENULTRON_PHONE_OWNER_ID", "424242")
        app = FastAPI()
        app.include_router(create_phone_router())
        app.state.allowed_origins = [FRONTEND]
        app.state.bind_host = "127.0.0.1"
        c = TestClient(app, base_url="http://localhost:8010")
        h = {
            "origin": FRONTEND,
            "host": "localhost:8010",
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        assert c.get("/v1/phone/status").status_code in (401, 403)
        res = c.get("/v1/phone/status", headers=h)
        assert res.json()["configured"] is True
        assert res.json()["running"] is False
        assert res.json()["model"] == "claude-sonnet-5-5"
        assert "SECRET" not in res.text and "424242" not in res.text


DAY = 86_400


def _write(name, rows):
    import json

    directory = journal.journal_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )


def _log_row(days_ago, message, now=None):
    now = now if now is not None else time.time()
    return {
        "ts": int((now - days_ago * DAY) * 1000),
        "level": "info",
        "category": "x",
        "message": message,
        "repo": None,
    }


class TestRetention:
    def test_logs_over_180_days_are_deleted_others_kept(self):
        _write(
            "logs.jsonl",
            [_log_row(200, "old"), _log_row(179, "edge"), _log_row(1, "new")],
        )
        removed = journal.prune_old(force=True)
        assert removed["logs.jsonl"] == 1
        names = [e["message"] for e in journal.read_logs()]
        assert "old" not in names and {"edge", "new"} <= set(names)

    def test_tasks_over_90_days_are_deleted(self):
        row = lambda d: {  # noqa: E731
            "ts": int((time.time() - d * DAY) * 1000),
            "repo": "/r",
            "prompt": f"p{d}",
            "files": [],
            "tools": {},
            "answer": "",
            "ok": True,
            "seconds": 1,
        }
        _write("memory.jsonl", [row(100), row(89), row(2)])
        assert journal.prune_old(force=True)["memory.jsonl"] == 1
        assert [e["prompt"] for e in journal.read_memory()] == ["p89", "p2"]

    def test_prune_is_checked_once_a_day_and_logged(self, monkeypatch):
        _write("logs.jsonl", [_log_row(300, "ancient")])
        assert journal.prune_old()  # first time: runs
        assert journal.prune_old() == {}  # same day: skipped
        messages = [e["message"] for e in journal.read_logs()]
        assert any("Purge automatique" in m for m in messages)
        assert "ancient" not in messages

    def test_the_first_write_triggers_the_prune(self):
        _write("logs.jsonl", [_log_row(400, "ancient")])
        journal.log("x", "fresh")
        assert "ancient" not in [e["message"] for e in journal.read_logs()]

    def test_nothing_to_delete_changes_nothing(self):
        _write("logs.jsonl", [_log_row(1, "a"), _log_row(2, "b")])
        path = journal.journal_dir() / "logs.jsonl"
        before = path.read_text()
        assert journal.prune_old(force=True)["logs.jsonl"] == 0
        assert path.read_text() == before

    def test_repo_memory_folders_are_never_touched(self):
        notes = journal.journal_dir().parent / "memory" / "proj" / "notes.md"
        notes.parent.mkdir(parents=True)
        notes.write_text("keep me")
        journal.prune_old(force=True)
        assert notes.read_text() == "keep me"


class TestWindowAndSearch:
    def test_default_is_7_days_and_days_goes_back(self, client):
        c, h = client
        _write(
            "logs.jsonl",
            [
                _log_row(100, "three months"),
                _log_row(20, "three weeks"),
                _log_row(1, "yesterday"),
            ],
        )
        got = c.get("/v1/journal/logs", headers=h).json()
        assert [e["message"] for e in got["entries"]] == ["yesterday"]
        assert got["days"] == 7
        month = c.get("/v1/journal/logs?days=30", headers=h).json()["entries"]
        assert [e["message"] for e in month] == ["three weeks", "yesterday"]
        six = c.get("/v1/journal/logs?days=180", headers=h).json()["entries"]
        assert len(six) == 3

    def test_days_is_capped_at_the_retention(self, client):
        c, h = client
        assert c.get("/v1/journal/logs?days=9999", headers=h).json()["days"] == 180
        assert c.get("/v1/journal/memory?days=9999", headers=h).json()["days"] == 90
        assert c.get("/v1/journal/logs?days=0", headers=h).json()["days"] == 1

    def test_search_finds_text_category_and_repo_case_insensitively(self, client):
        c, h = client
        journal.log("claude", "Message envoyé à Claude Code", repo="/home/me/Alpha")
        journal.log("repo", "Ouverture repo beta")
        by_text = c.get("/v1/journal/logs?q=ENVOYÉ", headers=h).json()["entries"]
        assert len(by_text) == 1
        assert len(c.get("/v1/journal/logs?q=alpha", headers=h).json()["entries"]) == 1
        assert len(c.get("/v1/journal/logs?q=repo", headers=h).json()["entries"]) == 1
        assert c.get("/v1/journal/logs?q=zzz", headers=h).json()["entries"] == []

    def test_memory_window_and_search(self, client):
        c, h = client
        journal.remember_turn(
            repo="/r/alpha",
            chat="c",
            prompt="fix the bug",
            files=["a.py"],
            tools={},
            answer="done",
            ok=True,
            started=time.time(),
        )
        got = c.get("/v1/journal/memory?q=a.py", headers=h).json()["entries"]
        assert len(got) == 1
        assert c.get("/v1/journal/memory?q=nothing", headers=h).json()["entries"] == []

    def test_info_tells_the_retention(self, client):
        c, h = client
        info = c.get("/v1/journal/info", headers=h).json()
        assert info["log_days_kept"] == 180 and info["task_days_kept"] == 90
