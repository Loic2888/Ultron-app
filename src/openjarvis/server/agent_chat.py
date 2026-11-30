"""Follow the exchanges between a Claude Code window and its sub-agents.

A window briefs a sub-agent with its ``Task``/``Agent`` tool; the sub-agent then
works (its own tool and skill calls carry ``parent_tool_use_id``) and ends with
a report, which comes back as the result of that tool call. The tracker watches
the stream of one window and writes those three kinds of message to the journal
(``agent_chat.jsonl``), shown in Agents > Agent chat. Nothing about the owner's
talk with the window or with Ultron is recorded here.
"""

from __future__ import annotations

from typing import Any, Callable

from openjarvis.server import journal

DELEGATING_TOOLS = ("Task", "Agent")
WINDOW = "Claude Code"
PREFIX = "ultron-"
# The sub-agent's last call: its content is the report (shown as the report).
HANDBACK_TOOL = "SubagentHandback"
MAX_ARG = 300


def agent_label(subagent_type: Any) -> str:
    name = str(subagent_type or "").strip() or "general-purpose"
    return name[len(PREFIX) :] if name.startswith(PREFIX) else name


def _blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return (
        [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    )


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def describe_call(name: str, args: Any) -> str:
    """One line for a tool or skill call of a sub-agent."""
    data = args if isinstance(args, dict) else {}
    if name == "Skill":
        return f"Skill : {data.get('skill') or data.get('name') or '?'}"
    detail = (
        data.get("command")
        or data.get("file_path")
        or data.get("path")
        or data.get("pattern")
        or data.get("url")
        or data.get("query")
        or ""
    )
    detail = " ".join(str(detail).split())[:MAX_ARG]
    return f"{name} : {detail}" if detail else name


class Tracker:
    """One per Claude Code window; feed it every event of the stream."""

    def __init__(
        self,
        repo: str,
        chat: str,
        write: Callable[..., None] = journal.agent_message,
    ) -> None:
        self.repo, self.chat, self.write = repo, chat, write
        self.agents: dict[str, str] = {}  # delegating tool call id -> agent

    def _say(
        self,
        agent: str,
        sender: str,
        to: str,
        kind: str,
        text: str,
        task: str,
        ok: bool = True,
    ) -> None:
        self.write(
            repo=self.repo,
            chat=self.chat,
            agent=agent,
            sender=sender,
            to=to,
            kind=kind,
            text=text,
            task=task,
            ok=ok,
        )

    def observe(self, event: dict[str, Any]) -> None:
        # A resumed window replays old events: they were recorded the first time.
        if event.get("replayed") is True:
            return
        kind = event.get("type")
        parent = event.get("parent_tool_use_id")
        if kind == "assistant":
            for block in _blocks(event):
                if block.get("type") != "tool_use":
                    continue
                if not parent and block.get("name") in DELEGATING_TOOLS:
                    args = (
                        block.get("input")
                        if isinstance(block.get("input"), dict)
                        else {}
                    )
                    agent = agent_label(args.get("subagent_type"))
                    task = str(block.get("id") or "")
                    self.agents[task] = agent
                    brief = str(args.get("prompt") or args.get("description") or "")
                    self._say(agent, WINDOW, agent, "delegate", brief, task)
                elif (
                    isinstance(parent, str)
                    and parent in self.agents
                    and block.get("name") != HANDBACK_TOOL
                ):
                    agent = self.agents[parent]
                    text = describe_call(
                        str(block.get("name") or ""), block.get("input")
                    )
                    self._say(agent, agent, agent, "action", text, parent)
        elif kind == "system" and event.get("subtype") == "task_notification":
            # With a hand-back, the report comes here, not in the tool result.
            task = str(event.get("tool_use_id") or "")
            report = event.get("handback_report")
            text = report.get("text") if isinstance(report, dict) else None
            if task in self.agents and isinstance(text, str) and text.strip():
                agent = self.agents.pop(task)
                ok = event.get("status") in (None, "completed")
                self._say(agent, agent, WINDOW, "report", text, task, ok=ok)
        elif kind == "user" and not parent:
            for block in _blocks(event):
                task = str(block.get("tool_use_id") or "")
                if block.get("type") == "tool_result" and task in self.agents:
                    agent = self.agents.pop(task)
                    self._say(
                        agent,
                        agent,
                        WINDOW,
                        "report",
                        _result_text(block.get("content")),
                        task,
                        ok=block.get("is_error") is not True,
                    )
