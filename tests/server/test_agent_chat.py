"""Agent chat: briefs, skill calls and reports between a window and a sub-agent."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import agent_chat as ac
from openjarvis.server import journal
from openjarvis.server import terminal_routes as tr
from openjarvis.server import workspace_routes as wr


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return tmp_path


def assistant(*blocks, parent=None):
    return {
        "type": "assistant",
        "parent_tool_use_id": parent,
        "message": {"content": list(blocks)},
    }


def tool_use(id_, name, **args):
    return {"type": "tool_use", "id": id_, "name": name, "input": args}


def result(id_, text, error=False):
    return {
        "type": "user",
        "parent_tool_use_id": None,
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": id_,
                    "content": text,
                    "is_error": error,
                }
            ]
        },
    }


def run(events):
    t = ac.Tracker("/h/proj", "s1")
    for e in events:
        t.observe(e)
    return journal.read_agent_chat()


class TestTracker:
    def test_brief_skill_and_report_in_order(self, home):
        rows = run(
            [
                assistant(
                    tool_use(
                        "t1",
                        "Task",
                        subagent_type="ultron-cybersecurity",
                        prompt="Audit this repo",
                    )
                ),
                assistant(tool_use("c1", "Skill", skill="secure-me"), parent="t1"),
                assistant(
                    tool_use("c2", "Read", file_path="/h/proj/a.py"), parent="t1"
                ),
                result("t1", "Found 2 issues"),
            ]
        )
        assert [(r["kind"], r["from"], r["to"]) for r in rows] == [
            ("delegate", "Claude Code", "cybersecurity"),
            ("action", "cybersecurity", "cybersecurity"),
            ("action", "cybersecurity", "cybersecurity"),
            ("report", "cybersecurity", "Claude Code"),
        ]
        assert rows[0]["text"] == "Audit this repo"
        assert rows[1]["text"] == "Skill : secure-me"
        assert rows[2]["text"] == "Read : /h/proj/a.py"
        assert rows[3]["text"] == "Found 2 issues" and rows[3]["ok"] is True
        assert {r["repo"] for r in rows} == {"/h/proj"}

    def test_report_keeps_line_breaks_and_an_error_is_marked(self, home):
        rows = run(
            [
                assistant(tool_use("t", "Agent", subagent_type="x", prompt="p")),
                result("t", "# Report\n\n- one", error=True),
            ]
        )
        assert rows[-1]["text"] == "# Report\n\n- one" and rows[-1]["ok"] is False

    def test_ordinary_tools_and_the_owners_talk_are_not_recorded(self, home):
        rows = run(
            [
                assistant(tool_use("b", "Bash", command="ls")),
                result("b", "files"),
                {"type": "user", "message": {"content": "hello"}},
                assistant({"type": "text", "text": "hi"}),
            ]
        )
        assert rows == []

    def test_handback_report_comes_from_the_task_notification(self, home):
        rows = run(
            [
                assistant(tool_use("t", "Task", subagent_type="x", prompt="p")),
                assistant(tool_use("h", "SubagentHandback", message="R"), parent="t"),
                {
                    "type": "system",
                    "subtype": "task_notification",
                    "tool_use_id": "t",
                    "status": "completed",
                    "handback_report": {"text": "The real report"},
                },
                result("t", "This agent's report was delivered to you as a message"),
            ]
        )
        assert [r["kind"] for r in rows] == ["delegate", "report"]
        assert rows[1]["text"] == "The real report"

    def test_replayed_events_are_ignored(self, home):
        event = assistant(tool_use("t", "Task", subagent_type="x", prompt="p"))
        assert run([{**event, "replayed": True}]) == []

    def test_a_report_is_written_once(self, home):
        rows = run(
            [
                assistant(tool_use("t", "Task", subagent_type="x", prompt="p")),
                result("t", "done"),
                result("t", "done"),
            ]
        )
        assert [r["kind"] for r in rows] == ["delegate", "report"]

    def test_long_reports_are_clipped(self, home):
        rows = run(
            [
                assistant(tool_use("t", "Task", subagent_type="x", prompt="p")),
                result("t", "x" * 20000),
            ]
        )
        assert len(rows[-1]["text"]) <= journal.MAX_CHAT_TEXT


class TestRoute:
    def test_needs_the_token_then_lists(self, home):
        app = FastAPI()
        app.include_router(journal.create_journal_router())
        app.state.allowed_origins = ["http://localhost:5173"]
        app.state.bind_host = "127.0.0.1"
        c = TestClient(app, base_url="http://localhost:8010")
        headers = {
            "origin": "http://localhost:5173",
            "host": "localhost:8010",
            wr.TOKEN_HEADER: tr.get_terminal_token(app),
        }
        assert c.get("/v1/journal/agent-chat").status_code in (401, 403)
        run([assistant(tool_use("t", "Task", subagent_type="x", prompt="go"))])
        got = c.get("/v1/journal/agent-chat?q=go", headers=headers).json()
        assert got["entries"][0]["text"] == "go"
