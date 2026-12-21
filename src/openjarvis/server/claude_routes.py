"""Claude Code chats: drive the official ``claude`` program from the browser.

Each chat tab is one *session*. A session owns a ``claude`` subprocess talking
the official ``stream-json`` protocol on stdin/stdout, started with the user's
own ``claude login`` (the subscription). This module never reads, copies or
forwards any token: it only launches the unmodified program, exactly as a
terminal would, and relays its messages.

Rules that keep this safe:

* every request passes the same gates as the terminal and the file routes
  (loopback bind, loopback ``Host``, known ``Origin``, per-process token in the
  ``X-Jarvis-Token`` header);
* the working folder must be inside ``$HOME`` (symlinks followed);
* the provider variables (``ANTHROPIC_*``, ``OPENJARVIS_*``, API keys) are
  removed from the child's environment, so it can only use the subscription;
* ``claude`` asks this server before using a tool that needs permission; the
  question goes to the page, which shows Accept / Refuse buttons. Nothing is
  allowed on its own, and ``bypassPermissions`` is not offered;
* a process that stays idle is stopped and resumed (``--resume``) on the next
  message, so a few open tabs cost almost no memory.

Events are kept in memory (and survive a page reload); a client reads them with
``GET .../events?after=N`` as a never-ending stream of JSON lines.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for claude routes")

from openjarvis.server import (
    agent_chat,
    artifact_drive,
    artifacts_mcp,
    browser_guide_mcp,
    browser_host,
    browser_mcp,
    custom_rules,
    jarvis_policy,
    journal,
    memory_skills,
    repo_memory,
)
from openjarvis.server.terminal_routes import terminal_env
from openjarvis.server.workspace_routes import guard, resolve_inside_home


def _max_sessions() -> int:
    """Chats open at once: 16 by default, ``OPENJARVIS_MAX_CHATS`` to change it.

    A started chat is one ``claude`` process (about 130 MB when idle, more when
    working): raise it only if the machine has the memory."""
    try:
        value = int(os.environ.get("OPENJARVIS_MAX_CHATS", ""))
    except ValueError:
        return 16
    return min(64, max(2, value))


MAX_SESSIONS = _max_sessions()
MAX_PROMPT_CHARS = 100_000
MAX_IMAGES = 5
MAX_IMAGE_B64 = 7_000_000  # ~5 MB of image once base64-encoded
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
# Text files attached to a message travel inside the prompt (nothing is stored on disk).
MAX_FILES = 5
MAX_FILE_CHARS = 200_000
MAX_FILES_CHARS = 500_000
MAX_EVENTS = 20_000
IDLE_STOP_SECONDS = 600.0
# While `claude` reports background work (a sub-agent, a command running in the
# background) the window is kept alive; this is the longest silence tolerated
# before it is stopped anyway, so a stuck task cannot hold a process forever.
BACKGROUND_STOP_SECONDS = 7200.0
KEEPALIVE_SECONDS = 15.0
PERMISSION_MODES = ("default", "acceptEdits", "plan", "custom", "auto")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-\[\]]{0,79}$")
KINDS = ("code", "jarvis")
EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")
# A window linked to a Browser tab works on a page the user is looking at: one
# task (turn) may take this many browser steps and this long, then it is stopped.
MAX_BROWSER_STEPS = 80
MAX_BROWSER_SECONDS = 20 * 60
_BROWSER_ID_RE = re.compile(r"^b-[0-9a-f]{12}$")
PROBE_EVERY_SECONDS = 600.0
STDOUT_LINE_LIMIT = 32 * 1024 * 1024  # thinking signatures make long lines
_UUID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def find_claude() -> Optional[str]:
    """Path of the official program, or None if it is not installed."""
    override = os.environ.get("OPENJARVIS_CLAUDE_BIN")
    if override:
        return override
    found = shutil.which("claude")
    if found:
        return found
    # Started from the desktop icon, the server runs in a login shell that has
    # not read ~/.bashrc, so PATH may miss the usual install folders.
    home = Path.home()
    for folder in (
        home / ".npm-global" / "bin",
        home / ".local" / "bin",
        home / ".claude" / "local",
        Path("/usr/local/bin"),
    ):
        candidate = folder / "claude"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _file_name(name: str) -> str:
    """A file name safe to show and to put in a tag (base name, no control chars)."""
    base = name.replace("\\", "/").split("/")[-1]
    # Direction marks too: `a\u202etxt.exe` would show reversed, hiding the extension.
    base = re.sub(
        r"[\x00-\x1f\x7f<>\"\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", base
    ).strip()
    return base[:120] or "file"


def check_files(files: list[dict[str, str]]) -> list[dict[str, str]]:
    """The attached text files, or a clear refusal (count, size, not text)."""
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=413, detail=f"Too many files (max {MAX_FILES})")
    out: list[dict[str, str]] = []
    total = 0
    for f in files:
        name = _file_name(f.get("name", ""))
        text = f.get("text", "")
        if "\x00" in text:
            raise HTTPException(status_code=400, detail=f"{name} is not a text file")
        if len(text) > MAX_FILE_CHARS:
            limit = MAX_FILE_CHARS // 1000
            raise HTTPException(
                status_code=413, detail=f"{name} is too large (max {limit} KB)"
            )
        total += len(text)
        if total > MAX_FILES_CHARS:
            raise HTTPException(
                status_code=413, detail="The files are too large together"
            )
        out.append({"name": name, "text": text})
    return out


def with_files(text: str, files: list[dict[str, str]]) -> str:
    """The prompt sent to `claude`: the message, then each file in its own tag."""
    if not files:
        return text
    parts = [text] if text else []
    for f in files:
        # Any look-alike of the tag, in any case or spacing, is turned into plain text:
        # a file can neither close its own tag nor open a second one.
        body = re.sub(r"<(?=\s*/?\s*attached_file)", "&lt;", f["text"], flags=re.I)
        parts.append(f'<attached_file name="{f["name"]}">\n{body}\n</attached_file>')
    return "\n\n".join(parts)


def _hook_command(name: str, *args: str, optional: bool = False) -> str:
    """Shell command of a hook.

    `optional`: the hook only adds context, so a missing script (the repo checked
    out on a branch without it while the server runs) must not block anything.
    Python exits 2 on a missing file, and exit 2 means "block" to `claude`: every
    message was refused. A failed `test -f` exits 1, a non-blocking error. The
    guards (PR, skills, browser, limits) stay strict: missing, they block.
    """
    script = Path(__file__).resolve().parent / "hooks" / name
    command = " ".join(
        shlex.quote(part) for part in (sys.executable, str(script), *args)
    )
    if optional:
        return f"test -f {shlex.quote(str(script))} && {command}"
    return command


MAX_REASON = 2000


def _reason_of(value: Any) -> Optional[str]:
    """The reason `claude` gives for an approval request, clipped, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text if len(text) <= MAX_REASON else text[:MAX_REASON].rstrip() + " …"


def _from_app_hook(req: dict[str, Any]) -> bool:
    return (
        req.get("decision_reason_type") == "hook"
        and req.get("decision_reason_hook_source") == "settings"
        and _reason_of(req.get("decision_reason")) is not None
    )


ASK_TOOL = "AskUserQuestion"
MAX_ANSWER = 2000


def check_answers(tool_input: Any, answers: Any) -> dict[str, str]:
    """The answers to the questions of ``AskUserQuestion``, checked against them.

    Every question must be answered, under its exact text, with plain text: the
    owner's words (a listed option or their own). Nothing else is ever added to
    the call, so this cannot be used to rewrite the arguments of another tool.
    """
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    texts = [
        q["question"]
        for q in questions or []
        if isinstance(q, dict) and isinstance(q.get("question"), str)
    ]
    if not texts or not isinstance(answers, dict):
        raise ValueError("These are not answers to this question.")
    clean: dict[str, str] = {}
    for text in texts:
        value = answers.get(text)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Every question needs an answer.")
        clean[text] = value.strip()[:MAX_ANSWER]
    if set(answers) - set(texts):
        raise ValueError("These are not answers to this question.")
    return clean


def pr_gate_settings(browser_control: Optional[str] = None) -> dict[str, Any]:
    """Settings of the hooks imposed in code on every Claude Code window.

    * PreToolUse on Bash refuses `gh pr create` outside the gandalf agent;
    * the sub-agent limits (`subagent_limits.py`): a refusal on Task/Agent when
      too many run, plus start/stop/tool events that keep the shared state ;
    * `browser_control`: the control file of the Browser tab this window shares
      (guide mode, pause), read by the browser hook at every call.
    """

    def entry(
        name: str,
        matcher: str | None = None,
        timeout: int = 10,
        args: tuple = (),
        optional: bool = False,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": _hook_command(name, *args, optional=optional),
                    "timeout": timeout,
                }
            ]
        }
        if matcher is not None:
            item["matcher"] = matcher
        return item

    limits = "subagent_limits.py"
    # The owner's general rules, handed over again at every message that follows a
    # change and to every sub-agent (the system prompt is frozen at the first message).
    rules = (
        str(repo_memory.general_rules_path()),
        str(repo_memory.memory_root() / ".rules_seen.json"),
    )
    return {
        "hooks": {
            "UserPromptSubmit": [entry("general_rules.py", args=rules, optional=True)],
            "PreToolUse": [
                entry("gandalf_pr_gate.py", "Bash"),
                entry(limits, "Task|Agent"),
                entry(
                    "browser_gate.py",
                    "mcp__playwright__.*",
                    args=(browser_control,) if browser_control else (),
                ),
                # What goes to the owner's Drive for an artifact is what the server
                # froze and checked (see `artifact_drive.py`), behind a card.
                entry(
                    "drive_gate.py",
                    "mcp__claude_ai_Google_Drive__(create_file|share_file)",
                    args=(str(artifact_drive.publish_dir()),),
                ),
                # A skill that exists is never changed without Accept / Refuse, in any
                # permission mode (`claude` would let some modes edit it alone).
                entry(
                    "skills_gate.py",
                    "Write|Edit|MultiEdit|NotebookEdit",
                    args=(str(memory_skills.skills_root()),),
                ),
            ],
            "PostToolUse": [
                entry(limits),
                entry(
                    "drive_gate.py",
                    "mcp__claude_ai_Google_Drive__(create_file|share_file)",
                    args=(str(artifact_drive.publish_dir()),),
                ),
            ],
            "SubagentStart": [
                entry(limits),
                entry("general_rules.py", args=rules, optional=True),
            ],
            "SubagentStop": [entry(limits)],
        }
    }


def claude_env(environ: dict[str, str] | os._Environ[str]) -> dict[str, str]:
    """Environment of the child: no provider keys, so only the subscription works."""
    env = terminal_env(environ)
    # Started from the desktop icon, PATH lacks what ~/.bashrc adds (pnpm, claude...),
    # so Claude would not find the project's tools.
    have = [d for d in env.get("PATH", "").split(os.pathsep) if d]
    extra = [
        str(Path.home() / sub)
        for sub in (".npm-global/bin", ".local/bin", ".cargo/bin")
        if (Path.home() / sub).is_dir() and str(Path.home() / sub) not in have
    ]
    env["PATH"] = os.pathsep.join([*have, *extra])
    return env


async def read_account() -> dict[str, Any]:
    """``claude auth status`` reduced to what the screen shows (no ids, no tokens)."""
    binary = find_claude()
    if binary is None:
        return {"installed": False, "logged_in": False}
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "auth",
            "status",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=claude_env(os.environ),
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
        data = json.loads(out.decode() or "{}")
    except (OSError, ValueError, asyncio.TimeoutError):
        return {"installed": True, "logged_in": False, "error": "unreadable"}
    if not isinstance(data, dict):
        return {"installed": True, "logged_in": False, "error": "unreadable"}
    return {
        "installed": True,
        "logged_in": bool(data.get("loggedIn")),
        "method": data.get("authMethod"),
        "email": data.get("email"),
        "organization": data.get("orgName"),
        "plan": data.get("subscriptionType"),
        "expires_at": data.get("loginExpiresAt"),
    }


async def probe_usage() -> bool:
    """One tiny ``claude`` request, only to read its ``rate_limit_event``.

    Same official program, same login, same cleaned environment as a chat; no
    tools, nothing saved to disk. Returns True when usage was read.
    """
    binary = find_claude()
    if binary is None:
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-p",
            "ok",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--no-session-persistence",
            "--model",
            "haiku",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(Path.home()),
            env=claude_env(os.environ),
            limit=STDOUT_LINE_LIMIT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 60)
    except (OSError, asyncio.TimeoutError):
        return False
    found = False
    for line in out.decode(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            windows = (event.get("rate_limit_info") or {}).get("unifiedWindows")
            if isinstance(windows, dict) and windows:
                journal.save_usage(windows)
                found = True
    return found


def project_dir_name(cwd: str) -> str:
    """How ``claude`` names the folder that holds a repo's transcripts."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def transcript_events(path: Path, limit: int = 2000) -> list[dict[str, Any]]:
    """Past messages of a conversation, in the shape of live events."""
    out: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        kind = rec.get("type")
        if kind in ("user", "assistant") and isinstance(rec.get("message"), dict):
            if rec.get("isSidechain") or rec.get("isMeta"):
                continue
            out.append({"type": kind, "message": rec["message"], "replayed": True})
    return out[-limit:]


class Session:
    """One chat tab: a conversation, its event log and (maybe) a live process."""

    def __init__(
        self,
        sid: str,
        cwd: str,
        permission_mode: str,
        model: Optional[str],
        resume: Optional[str],
        kind: str = "code",
        api_base: str = "",
        effort: Optional[str] = None,
        rules: Optional[custom_rules.CustomRules] = None,
    ) -> None:
        self.id = sid
        self.created_at = time.time()
        self.effort = effort
        self.rules = rules or custom_rules.CustomRules()
        self.kind = kind
        self.api_base = api_base
        # Jarvis only: the secret its MCP helper uses, and the owner's approvals.
        self.secret = secrets.token_urlsafe(32) if kind == "jarvis" else ""
        # Code windows: the secret of their guide helper (see browser_guide_mcp).
        self.guide_secret = secrets.token_urlsafe(32) if kind == "code" else ""
        self.config_dir: Optional[str] = None
        self.grants = jarvis_policy.Grants()
        # Code chats only: the repo's memory folder (see repo_memory).
        self.memory_dir: Optional[Path] = None
        # The Browser tab (server browser id) this window shares the page with.
        self.browser: Optional[str] = None
        self.browser_lookup: Optional[
            Callable[[str], Optional[browser_host.Browser]]
        ] = None
        self.browser_lost = False
        self.cwd = cwd
        self.permission_mode = permission_mode
        self.model = model
        self.claude_session_id: Optional[str] = resume
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.reader: Optional[asyncio.Task[None]] = None
        self.events: list[dict[str, Any]] = []
        self.first_seq = 0  # seq of events[0] (older ones were dropped)
        self.next_seq = 0
        self.pending: dict[str, dict[str, Any]] = {}
        self.busy = False
        self.closed = False
        self.last_activity = time.monotonic()
        # Background work `claude` says is running (sub-agents, background
        # commands), from its `background_tasks_changed` events.
        self.bg_tasks: list[dict[str, Any]] = []
        self.cond = asyncio.Condition()
        self.idle_task: Optional[asyncio.Task[None]] = None
        # The turn being answered, for the memory: prompt, files, tools.
        self.turn: Optional[dict[str, Any]] = None
        # Briefs given to sub-agents and their reports (Agents > Agent chat).
        self.agent_chat = agent_chat.Tracker(cwd, sid)

    # -- events --------------------------------------------------------

    async def emit(self, event: dict[str, Any]) -> None:
        if self.kind == "code":
            self.agent_chat.observe(event)
        async with self.cond:
            event = {"seq": self.next_seq, **event}
            self.next_seq += 1
            self.events.append(event)
            if len(self.events) > MAX_EVENTS:
                drop = len(self.events) - MAX_EVENTS
                del self.events[:drop]
                self.first_seq += drop
            self.cond.notify_all()

    @property
    def claude_mode(self) -> str:
        """What ``claude`` is told. "custom" runs as plain "default" and every
        question is decided by our own rules (see custom_rules).

        Ultron always runs as "default": in "auto" claude lets some MCP tools
        through without asking us, so the owner's Accept card for a sensitive
        tool never appeared. Here ``jarvis_policy.decide`` answers every request
        by code (safe: allow, sensitive: ask the owner, anything else: deny), so
        nothing extra is asked of the owner for the safe tools."""
        if self.kind == "jarvis" or self.permission_mode == "custom":
            return "default"
        return self.permission_mode

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": int(self.created_at),
            "model": self.model,
            "effort": self.effort,
            "rules": self.rules.as_dict(),
            "cwd": self.cwd,
            "kind": self.kind,
            "permission_mode": self.permission_mode,
            "claude_session_id": self.claude_session_id,
            "browser": self._shared_browser_id(),
            "busy": self.busy,
            "closed": self.closed,
            "alive": self.proc is not None and self.proc.returncode is None,
            "pending": list(self.pending.values()),
            "next_seq": self.next_seq,
        }

    # -- process -------------------------------------------------------

    def _write_mcp_config(self, config: dict[str, Any]) -> str:
        """Put the MCP config (it holds this chat's secret) in a private file.

        A command line is readable by every user of the machine (``ps``); a
        0600 file inside a 0700 folder is not.
        """
        if self.config_dir is None:
            self.config_dir = tempfile.mkdtemp(prefix="jarvis-mcp-")
        path = os.path.join(self.config_dir, "mcp.json")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(config, handle)
        return path

    def forget_config(self) -> None:
        if self.config_dir is not None:
            shutil.rmtree(self.config_dir, ignore_errors=True)
            self.config_dir = None

    def _shared_browser_id(self) -> Optional[str]:
        """The linked browser's id while it still runs (no side effect), else None."""
        if self.browser and self.browser_lookup and self.browser_lookup(self.browser):
            return self.browser
        return None

    def _linked_browser(self) -> Optional[browser_host.Browser]:
        """The Browser tab's browser, if this window is linked and it still runs."""
        if not self.browser or self.browser_lookup is None:
            return None
        found = self.browser_lookup(self.browser) if browser_mcp.is_enabled() else None
        if found is None:
            self.browser, self.browser_lost = None, True
        else:
            found.linked.add(self.id)  # the secret watch guards this page now
        return found

    def command(self, binary: str) -> list[str]:
        cmd = [
            binary,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--permission-prompt-tool",
            "stdio",
            "--permission-mode",
            self.claude_mode,
        ]
        if self.kind == "jarvis":
            # No built-in tools at all: Jarvis acts only through its own MCP tools.
            mcp = {
                "mcpServers": {
                    "jarvis": {
                        "command": sys.executable,
                        "args": ["-m", "openjarvis.server.jarvis_mcp"],
                        "env": {
                            "JARVIS_API": self.api_base,
                            "JARVIS_SECRET": self.secret,
                        },
                    }
                }
            }
            cmd += [
                "--tools",
                "",
                "--strict-mcp-config",
                "--mcp-config",
                self._write_mcp_config(mcp),
                "--disable-slash-commands",
                "--append-system-prompt",
                jarvis_policy.PROMPT,
            ]
        if self.kind == "code":
            linked = self._linked_browser()
            # Rule imposed in code: only the gandalf agent opens pull requests.
            cmd += [
                "--settings",
                json.dumps(
                    pr_gate_settings(str(linked.control_file) if linked else None)
                ),
            ]
            # Greyed next-prompt suggestion after each turn (`prompt_suggestion`).
            cmd += ["--prompt-suggestions", "true"]
            # Headless browser, only when turned on in Settings (see browser_mcp).
            if self.config_dir is None:
                self.config_dir = tempfile.mkdtemp(prefix="jarvis-mcp-")
            shots = os.path.join(self.config_dir, "browser")
            os.makedirs(shots, exist_ok=True)
            servers = (
                browser_mcp.mcp_servers(shots, linked.endpoint if linked else None)
                or {}
            )
            # Artifacts: pages and tables kept on this machine (see artifacts.py).
            servers.update(artifacts_mcp.mcp_servers(self.cwd, self.id))
            if linked is not None:
                # Point at things on the shared page (the user does the clicking).
                servers.update(
                    browser_guide_mcp.mcp_servers(self.api_base, self.guide_secret)
                )
            cmd += ["--mcp-config", self._write_mcp_config({"mcpServers": servers})]
            if browser_mcp.SERVER_NAME in servers:
                cmd += ["--add-dir", shots]
        if self.kind == "code":
            # `claude` keeps only the LAST --append-system-prompt: one option only.
            # The general rules (every repo) come first, then this repo's memory.
            parts = [repo_memory.general_prompt(), memory_skills.prompt()]
            if linked is not None:
                parts.append(browser_mcp.LINK_PROMPT)
            if self.memory_dir is not None:
                parts.append(repo_memory.prompt_for(self.memory_dir))
            cmd += ["--append-system-prompt", "\n\n".join(parts)]
        if self.kind == "code" and self.memory_dir is not None:
            cmd += [
                "--add-dir",
                str(self.memory_dir),
                # Where the specialist agents keep their own notes.
                "--add-dir",
                str(repo_memory.agents_memory_root()),
                # The skills made by the windows and the agents, sorted by category.
                "--add-dir",
                str(memory_skills.skills_root()),
            ]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        if self.claude_session_id:
            cmd += ["--resume", self.claude_session_id]
        return cmd

    async def ensure_process(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            return
        binary = find_claude()
        if not binary:
            raise HTTPException(
                status_code=503,
                detail="The `claude` program was not found. Install Claude Code "
                "and run `claude login` in a terminal.",
            )
        command = self.command(binary)
        if self.browser_lost:
            self.browser_lost = False
            await self.emit({"type": "jarvis", "kind": "browser_gone"})
        self.proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=claude_env(os.environ),
            limit=STDOUT_LINE_LIMIT,
            start_new_session=True,
        )
        self.reader = asyncio.create_task(self._read(self.proc))

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None and proc.stderr is not None
        stderr_task = asyncio.create_task(proc.stderr.read(8192))
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                await self._handle(event)
        except (asyncio.CancelledError, ConnectionError):
            pass
        finally:
            code = await proc.wait()
            try:
                err = (await asyncio.wait_for(stderr_task, 1.0)).decode(
                    "utf-8", "replace"
                )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                err = ""
            if self.proc is proc:
                was_busy = self.busy
                self.busy = False
                self.pending.clear()
                self.bg_tasks = []
                await self.emit(
                    {
                        "type": "jarvis",
                        "kind": "process_exit",
                        "code": code,
                        "during_turn": was_busy,
                        "stderr": err.strip()[-600:],
                    }
                )

    async def _handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        # Anything the process says means it is alive and working: the idle
        # clock must not run while a sub-agent keeps producing events.
        self.touch()
        if kind == "system" and event.get("subtype") == "background_tasks_changed":
            tasks = event.get("tasks")
            self.bg_tasks = (
                [t for t in tasks if isinstance(t, dict)]
                if isinstance(tasks, list)
                else []
            )
        if kind == "system" and event.get("subtype") == "init":
            sid = event.get("session_id")
            if isinstance(sid, str):
                self.claude_session_id = sid
        if kind == "control_request":
            req = event.get("request") or {}
            rid = event.get("request_id")
            if req.get("subtype") == "can_use_tool" and isinstance(rid, str):
                if self.kind == "jarvis":
                    verdict = jarvis_policy.decide(str(req.get("tool_name") or ""))
                    if verdict == "allow":
                        await self._reply(
                            rid,
                            {
                                "behavior": "allow",
                                "updatedInput": req.get("input") or {},
                            },
                        )
                        return
                    if verdict == "deny":
                        await self._reply(
                            rid,
                            {
                                "behavior": "deny",
                                "message": "Jarvis may only use its own tools.",
                            },
                        )
                        return
                if self.kind == "code" and req.get("tool_name") in {
                    artifacts_mcp.PREFIX + name for name in artifacts_mcp.TOOLS
                } | {
                    browser_guide_mcp.PREFIX + name for name in browser_guide_mcp.TOOLS
                }:
                    # The artifact tools only write the private artifact store
                    # (size and count limits enforced in artifacts.py).
                    await self._reply(
                        rid,
                        {"behavior": "allow", "updatedInput": req.get("input") or {}},
                    )
                    return
                if self.kind == "code" and (
                    repo_memory.allows(
                        req.get("tool_name"), req.get("input"), self.memory_dir
                    )
                    or repo_memory.allows(
                        req.get("tool_name"),
                        req.get("input"),
                        repo_memory.agents_memory_root(),
                        repo_memory.AGENT_SUFFIXES,
                    )
                    or memory_skills.allows(req.get("tool_name"), req.get("input"))
                ):
                    # Its own repo's memory notes, and the specialist agents'
                    # notes: the only things it may touch without asking.
                    await self._reply(
                        rid,
                        {"behavior": "allow", "updatedInput": req.get("input") or {}},
                    )
                    if req.get("tool_name") == "Write":
                        memory_skills.note_created(
                            str((req.get("input") or {}).get("file_path") or "")
                        )
                    if req.get("tool_name") != "Read":
                        journal.log(
                            "memory",
                            "Mémoire du repo mise à jour : "
                            + Path(str((req.get("input") or {}).get("file_path"))).name,
                            repo=self.cwd,
                        )
                    return
                if self.kind == "code" and self.permission_mode == "custom":
                    why = custom_rules.allows(
                        self.rules, req.get("tool_name"), req.get("input"), self.cwd
                    )
                    if why:
                        await self._reply(
                            rid,
                            {
                                "behavior": "allow",
                                "updatedInput": req.get("input") or {},
                            },
                        )
                        given = req.get("input") or {}
                        if req.get("tool_name") == "Bash":
                            journal.log(
                                "rules",
                                f"Accepté sans demander ({why}) : "
                                f"{str(given.get('command'))[:120]}",
                                repo=self.cwd,
                            )
                        elif req.get("tool_name") not in custom_rules.EDIT_TOOLS:
                            journal.log(
                                "rules",
                                f"Accepté sans demander ({why}) : "
                                f"{str(req.get('tool_name'))[:120]}",
                                repo=self.cwd,
                            )
                        return
                item = {
                    "request_id": rid,
                    "tool_name": req.get("tool_name"),
                    "display_name": req.get("display_name"),
                    "description": req.get("description"),
                    "input": req.get("input"),
                    # Why `claude` asks (for a hook: the card text it wrote).
                    "reason": _reason_of(req.get("decision_reason")),
                    # True only for the text of one of this app's own hooks (given
                    # to `claude` by --settings): the phone card relies on that one.
                    "reason_hook": _from_app_hook(req),
                }
                self.pending[rid] = item
                await self.emit({"type": "jarvis", "kind": "approval", **item})
            elif isinstance(rid, str):
                # Any other request is refused: this app never grants unknown things.
                await self._reply(rid, {"behavior": "deny", "message": "Unsupported"})
            return
        if kind == "control_response":
            return
        if kind == "rate_limit_event":
            windows = (event.get("rate_limit_info") or {}).get("unifiedWindows")
            if isinstance(windows, dict) and windows:
                journal.save_usage(windows)
        elif kind == "assistant":
            self._note_tools(event)
        elif kind == "result":
            self.busy = False
            self._finish_turn(event)
        await self.emit(event)

    def _note_tools(self, event: dict[str, Any]) -> None:
        turn = self.turn
        content = (event.get("message") or {}).get("content")
        if turn is None or not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name") or "?")
            turn["tools"][name] = turn["tools"].get(name, 0) + 1
            if self.browser and name.startswith("mcp__playwright__"):
                self._note_browser_step(turn)
            args = block.get("input") if isinstance(block.get("input"), dict) else {}
            if name in EDIT_TOOLS:
                path = args.get("file_path") or args.get("notebook_path")
                if (
                    isinstance(path, str)
                    and not (
                        self.memory_dir is not None
                        and repo_memory.is_inside(path, self.memory_dir)
                    )  # its own memory notes are not "work on the repo"
                    and not repo_memory.is_inside(
                        path, repo_memory.agents_memory_root()
                    )
                    and not repo_memory.is_inside(path, memory_skills.skills_root())
                    and self._relative(path) not in turn["files"]
                ):
                    turn["files"].append(self._relative(path))

    def _note_browser_step(self, turn: dict[str, Any]) -> None:
        """Count a step on the shared page ; past the limits the task is stopped."""
        turn["browser_steps"] = turn.get("browser_steps", 0) + 1
        browser = self.browser_lookup(self.browser) if self.browser_lookup else None
        if browser is not None:
            browser.touch()  # working on the page keeps the browser alive
        if turn.get("browser_limit"):
            return
        over = None
        if turn["browser_steps"] > MAX_BROWSER_STEPS:
            over = f"more than {MAX_BROWSER_STEPS} browser steps"
        elif time.time() - turn["started"] > MAX_BROWSER_SECONDS:
            over = f"more than {MAX_BROWSER_SECONDS // 60} minutes on the page"
        if over:
            turn["browser_limit"] = over
            asyncio.get_running_loop().create_task(self._browser_limit(over))

    async def _browser_limit(self, reason: str) -> None:
        journal.log(
            "claude",
            f"Tâche arrêtée sur le navigateur partagé ({reason})",
            repo=self.cwd,
            level="warn",
        )
        await self.emit({"type": "jarvis", "kind": "browser_limit", "detail": reason})
        try:
            await self.interrupt()
        except HTTPException:
            pass

    def _relative(self, path: str) -> str:
        try:
            return str(Path(path).resolve().relative_to(Path(self.cwd).resolve()))
        except (ValueError, OSError):
            return path

    def _finish_turn(self, event: dict[str, Any]) -> None:
        turn, self.turn = self.turn, None
        if turn is None or self.kind != "code":
            return
        ok = not event.get("is_error")
        answer = event.get("result") if isinstance(event.get("result"), str) else ""
        journal.remember_turn(
            repo=self.cwd,
            chat=self.id,
            prompt=turn["prompt"],
            files=turn["files"],
            tools=turn["tools"],
            answer=answer,
            ok=ok,
            started=turn["started"],
        )
        done = "terminé" if ok else "terminé avec une erreur"
        journal.log(
            "claude",
            f"Claude Code {done} sur {Path(self.cwd).name}"
            + (
                f" ({len(turn['files'])} fichier(s) modifié(s))"
                if turn["files"]
                else ""
            ),
            repo=self.cwd,
            level="info" if ok else "warn",
        )

    async def _write(self, payload: dict[str, Any]) -> None:
        proc = self.proc
        if proc is None or proc.returncode is not None or proc.stdin is None:
            raise HTTPException(status_code=409, detail="The session is not running")
        proc.stdin.write((json.dumps(payload) + "\n").encode())
        await proc.stdin.drain()

    async def _reply(self, request_id: str, response: dict[str, Any]) -> None:
        await self._write(
            {
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": request_id,
                    "response": response,
                },
            }
        )

    # -- actions -------------------------------------------------------

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    async def send(
        self,
        text: str,
        images: Optional[list[dict[str, str]]] = None,
        files: Optional[list[dict[str, str]]] = None,
    ) -> None:
        images = images or []
        files = files or []
        if self.closed:
            raise HTTPException(status_code=409, detail="The session is closed")
        if self.busy:
            raise HTTPException(status_code=409, detail="Claude is still answering")
        if self.browser and self._linked_browser() is None:
            # The shared browser is gone while the program still runs: restart it
            # (--resume) so it drops the link, and the chat says so.
            await self.stop_process()
        await self.ensure_process()
        self.busy = True
        self.touch()
        await self.emit(
            {
                "type": "jarvis",
                "kind": "user_message",
                "text": text,
                "images": images,
                # Names and sizes only: the content goes to `claude`, not to the screen.
                "files": [{"name": f["name"], "size": len(f["text"])} for f in files],
            }
        )
        self.turn = {"prompt": text, "started": time.time(), "files": [], "tools": {}}
        journal.log(
            "claude",
            f"Message envoyé à Claude Code sur {Path(self.cwd).name} : {text}",
            repo=self.cwd,
        )
        try:
            prompt = with_files(text, files)
            content: Any = prompt
            if images:
                content = [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": i["media_type"],
                            "data": i["data"],
                        },
                    }
                    for i in images
                ]
                if prompt:
                    content.append({"type": "text", "text": prompt})
            await self._write(
                {"type": "user", "message": {"role": "user", "content": content}}
            )
        except Exception:
            self.busy = False
            raise
        self._schedule_idle()

    async def decide(
        self,
        request_id: str,
        allow: bool,
        message: Optional[str] = None,
        answers: Optional[dict[str, str]] = None,
    ) -> None:
        item = self.pending.get(request_id)
        if item is None:
            raise HTTPException(status_code=404, detail="No such pending request")
        given: Optional[dict[str, str]] = None
        if answers is not None and allow:
            if item.get("tool_name") != ASK_TOOL:
                raise HTTPException(
                    status_code=400, detail="This request takes no answers."
                )
            try:
                given = check_answers(item.get("input"), answers)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        self.pending.pop(request_id, None)
        if allow and self.kind == "jarvis":
            # Remember the owner's Accept for exactly this call; the tool
            # endpoint refuses sensitive actions without it.
            tool = str(item.get("tool_name") or "")
            if jarvis_policy.risk_of(tool) == "sensitive":
                self.grants.add(tool, item.get("input"))
        journal.log(
            "approval",
            ("Accepté" if allow else "Refusé")
            + f" : {item.get('display_name') or item.get('tool_name')}"
            + f" ({Path(self.cwd).name})",
            repo=self.cwd,
        )
        if allow:
            updated = dict(item.get("input") or {})
            if given is not None:
                updated["answers"] = given
            response: dict[str, Any] = {"behavior": "allow", "updatedInput": updated}
        else:
            response = {"behavior": "deny", "message": message or "Refused by the user"}
        await self._reply(request_id, response)
        await self.emit(
            {
                "type": "jarvis",
                "kind": "approval_resolved",
                "request_id": request_id,
                "allow": allow,
            }
        )
        self.touch()

    async def interrupt(self) -> None:
        if not self.busy:
            return
        await self._write(
            {
                "type": "control_request",
                "request_id": uuid.uuid4().hex,
                "request": {"subtype": "interrupt"},
            }
        )

    async def stop_process(self) -> None:
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        self.proc = None  # the reader must not report this as a crash
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), 3.0)
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if self.reader:
            self.reader.cancel()
        self.busy = False
        self.pending.clear()
        self.bg_tasks = []

    def _unmark_browser(self) -> None:
        """This window no longer shares the page (it leaves the secret watch's list)."""
        if self.browser and self.browser_lookup:
            found = self.browser_lookup(self.browser)
            if found is not None:
                found.linked.discard(self.id)

    async def close(self) -> None:
        self._unmark_browser()
        self.closed = True
        if self.idle_task:
            self.idle_task.cancel()
        await self.stop_process()
        self.forget_config()
        await self.emit({"type": "jarvis", "kind": "closed"})

    def _schedule_idle(self) -> None:
        if self.idle_task:
            self.idle_task.cancel()
        self.idle_task = asyncio.create_task(self._idle_watch())

    def _idle_limit(self) -> float:
        """Silence tolerated before the process is stopped: a window with
        background work (sub-agent, background command) gets the long limit."""
        return BACKGROUND_STOP_SECONDS if self.bg_tasks else IDLE_STOP_SECONDS

    @staticmethod
    def _task_label(task: dict[str, Any]) -> str:
        kind = str(task.get("subagent_type") or task.get("task_type") or "task")
        desc = str(task.get("description") or "").strip()
        return f"{kind}: {desc}"[:120] if desc else kind

    async def _idle_watch(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(max(0.1, IDLE_STOP_SECONDS / 10))
                idle = time.monotonic() - self.last_activity
                if idle >= self._idle_limit() and not self.busy and not self.pending:
                    interrupted = [self._task_label(t) for t in self.bg_tasks]
                    await self.stop_process()
                    event: dict[str, Any] = {"type": "jarvis", "kind": "idle_stopped"}
                    if interrupted:
                        event["interrupted"] = interrupted
                        journal.log(
                            "claude",
                            f"Fenêtre arrêtée après {int(idle // 60)} min sans "
                            f"activité, travail en cours interrompu : "
                            f"{'; '.join(interrupted)[:300]}",
                            repo=self.cwd,
                            level="warn",
                        )
                    await self.emit(event)
                    return
        except asyncio.CancelledError:
            pass


MAX_EVICTED_KEPT = 500


class Manager:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        # Chats freed to make room (not closed by the user). The hub tells their
        # page so, instead of "gone": the page must not reopen them by itself.
        self.evicted: dict[str, None] = {}
        atexit.register(self.kill_all)

    def kill_all(self) -> None:
        for s in list(self.sessions.values()):
            s.forget_config()
            proc = s.proc
            if proc is not None and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass

    async def close_all(self) -> None:
        for s in list(self.sessions.values()):
            await s.close()
        self.sessions.clear()


def install_cleanup(app: Any) -> None:
    """Stop every chat (and delete private files) when the server shuts down.

    ``atexit`` alone is not enough: uvicorn ends the process with the signal it
    received, which skips ``atexit`` handlers.
    """

    @app.on_event("shutdown")
    async def _stop_chats() -> None:
        mgr = getattr(app.state, "claude_manager", None)
        if mgr is not None:
            await mgr.close_all()


class SessionLimit(Exception):
    """Every chat slot is in use."""


async def make_session(
    mgr: "Manager",
    *,
    cwd: Path,
    mode: str,
    model: Optional[str],
    resume: Optional[str],
    kind: str,
    api_port: int,
    effort: Optional[str] = None,
    rules: Optional[custom_rules.CustomRules] = None,
    browser: Optional[str] = None,
    browser_lookup: Optional[Callable[[str], Optional[browser_host.Browser]]] = None,
) -> Session:
    """Create and register a chat session (shared by the HTTP route and the phone)."""
    live = [s for s in mgr.sessions.values() if not s.closed]
    if len(live) >= MAX_SESSIONS:
        # Free the longest-unused chat that is doing nothing (no running
        # program, no answer pending): its conversation can still be
        # resumed from disk. Refuse only when every chat is in use.
        idle = [
            s
            for s in live
            if not s.busy
            and not s.pending
            and (s.proc is None or s.proc.returncode is not None)
        ]
        if not idle:
            raise SessionLimit(f"At most {MAX_SESSIONS} chats at once")
        oldest = min(idle, key=lambda s: s.last_activity)
        await oldest.close()
        mgr.sessions.pop(oldest.id, None)
        mgr.evicted[oldest.id] = None
        while len(mgr.evicted) > MAX_EVICTED_KEPT:
            mgr.evicted.pop(next(iter(mgr.evicted)))
    session = Session(
        uuid.uuid4().hex,
        str(cwd),
        # Ultron's own chat always runs in auto, whatever is asked: it has no
        # built-in tools, and its sensitive tools are gated again at execution.
        "auto" if kind == "jarvis" else mode,
        model,
        resume,
        kind=kind,
        api_base=f"http://127.0.0.1:{api_port}",
        effort=effort,
        rules=rules,
    )
    session.browser_lookup = browser_lookup
    if kind == "code" and browser and browser_lookup is not None:
        session.browser = browser
    mgr.sessions[session.id] = session
    if kind == "code":
        try:
            session.memory_dir = repo_memory.ensure_repo_memory(cwd)
            repo_memory.agents_memory_root().mkdir(parents=True, exist_ok=True)
            memory_skills.ensure_skills()
        except OSError:
            session.memory_dir = None  # no memory this time; the chat still works
    if resume:
        for ev in transcript_events(
            Path.home()
            / ".claude"
            / "projects"
            / project_dir_name(str(cwd))
            / f"{resume}.jsonl"
        ):
            await session.emit(ev)
    return session


def manager_of(app: Any) -> "Manager":
    mgr = getattr(app.state, "claude_manager", None)
    if mgr is None:
        mgr = Manager()
        app.state.claude_manager = mgr
    return mgr


def _manager(request: Request) -> Manager:
    return manager_of(request.app)


def _get(request: Request, sid: str) -> Session:
    session = _manager(request).sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="No such session")
    return session


class CreateBody(BaseModel):
    cwd: str
    permission_mode: str = "auto"
    model: Optional[str] = None
    resume: Optional[str] = None
    kind: str = "code"
    effort: Optional[str] = None
    rules: Optional[dict[str, Any]] = None
    browser: Optional[str] = None  # a Browser tab to share the page with


class ImageBody(BaseModel):
    media_type: str
    data: str


class FileBody(BaseModel):
    name: str
    text: str


class MessageBody(BaseModel):
    text: str = ""
    images: list[ImageBody] = []
    files: list[FileBody] = []


class DecideBody(BaseModel):
    request_id: str
    allow: bool
    message: Optional[str] = None
    # Only for AskUserQuestion: {question text: the owner's answer}.
    answers: Optional[dict[str, str]] = None


class ModeBody(BaseModel):
    permission_mode: str
    rules: Optional[dict[str, Any]] = None


class BrowserLinkBody(BaseModel):
    browser: Optional[str] = None  # None = unlink


class SettingsBody(BaseModel):
    model: Optional[str] = None  # None = the program's default
    effort: Optional[str] = None


def _check_model_effort(model: Optional[str], effort: Optional[str]) -> None:
    if model and not _MODEL_RE.match(model):
        raise HTTPException(status_code=400, detail="Bad model name")
    if effort and effort not in EFFORTS:
        raise HTTPException(status_code=400, detail="Unknown effort level")


def _checked_browser(request: Request, browser: Optional[str]) -> Optional[str]:
    """A Browser tab id that exists and may be shared, or None for no link."""
    if browser is None:
        return None
    if not _BROWSER_ID_RE.fullmatch(browser):
        raise HTTPException(status_code=400, detail="Bad browser id")
    if browser_host.manager(request.app).lookup(browser) is None:
        raise HTTPException(status_code=404, detail="No such browser")
    return browser


def create_claude_router() -> APIRouter:
    router = APIRouter(tags=["claude"])

    @router.get("/v1/claude/status")
    async def claude_status(request: Request) -> dict[str, Any]:
        guard(request)
        return {"installed": find_claude() is not None}

    @router.get("/v1/claude/account")
    async def claude_account(request: Request) -> dict[str, Any]:
        """Which Anthropic account the official ``claude`` program is signed in to."""
        guard(request)
        return await read_account()

    @router.get("/v1/claude/usage")
    async def claude_usage(request: Request) -> dict[str, Any]:
        """Last 5 h / 7 d usage seen in a ``rate_limit_event`` (may be None)."""
        guard(request)
        return {"usage": journal.load_usage()}

    @router.post("/v1/claude/usage/refresh")
    async def claude_usage_refresh(request: Request) -> dict[str, Any]:
        """Read fresh usage with one tiny ``claude`` request (10 min apart)."""
        guard(request)
        state = request.app.state
        last = getattr(state, "usage_probe_at", 0.0)
        if time.monotonic() - last >= PROBE_EVERY_SECONDS or last == 0.0:
            state.usage_probe_at = time.monotonic()
            await probe_usage()
        return {"usage": journal.load_usage()}

    @router.post("/v1/claude/sessions")
    async def create_session(request: Request, body: CreateBody) -> dict[str, Any]:
        guard(request)
        mgr = _manager(request)
        if body.permission_mode not in PERMISSION_MODES:
            raise HTTPException(status_code=400, detail="Unknown permission mode")
        if body.kind not in KINDS:
            raise HTTPException(status_code=400, detail="Unknown chat kind")
        _check_model_effort(body.model, body.effort)
        if body.resume is not None and not _UUID_RE.match(body.resume):
            raise HTTPException(status_code=400, detail="Bad conversation id")
        try:
            cwd = resolve_inside_home(body.cwd)
        except ValueError as exc:
            raise HTTPException(
                status_code=403 if "inside" in str(exc) else 404, detail=str(exc)
            )
        if not cwd.is_dir():
            raise HTTPException(status_code=400, detail="Not a folder")
        server = request.scope.get("server") or ("127.0.0.1", request.url.port or 80)
        try:
            session = await make_session(
                mgr,
                cwd=cwd,
                mode=body.permission_mode,
                model=body.model,
                resume=body.resume,
                kind=body.kind,
                api_port=server[1],
                effort=body.effort,
                rules=custom_rules.CustomRules.from_dict(body.rules),
                browser=_checked_browser(request, body.browser),
                browser_lookup=browser_host.manager(request.app).lookup,
            )
        except SessionLimit as exc:
            raise HTTPException(status_code=429, detail=str(exc))
        if session.kind == "code":
            journal.log(
                "claude",
                f"Fenêtre Claude Code ouverte sur {cwd.name}",
                repo=str(cwd),
            )
        return session.summary()

    @router.get("/v1/claude/sessions")
    async def list_sessions(
        request: Request, cwd: Optional[str] = None
    ) -> dict[str, Any]:
        guard(request)
        items = [
            s.summary()
            for s in _manager(request).sessions.values()
            if not s.closed and (cwd is None or s.cwd == cwd)
        ]
        return {"sessions": items}

    @router.get("/v1/claude/sessions/{sid}")
    async def get_session(request: Request, sid: str) -> dict[str, Any]:
        guard(request)
        return _get(request, sid).summary()

    @router.post("/v1/claude/sessions/{sid}/message")
    async def send_message(
        request: Request, sid: str, body: MessageBody
    ) -> dict[str, Any]:
        guard(request)
        session = _get(request, sid)
        text = body.text.strip()
        if not text and not body.images and not body.files:
            raise HTTPException(status_code=400, detail="Empty message")
        if len(text) > MAX_PROMPT_CHARS:
            raise HTTPException(status_code=413, detail="Message too long")
        if len(body.images) + len(body.files) > MAX_IMAGES:
            # pictures and files share the same limit as the screen (5 together)
            raise HTTPException(status_code=413, detail="Too many attachments (max 5)")
        for img in body.images:
            if img.media_type not in IMAGE_TYPES:
                raise HTTPException(status_code=400, detail="Unsupported image type")
            if len(img.data) > MAX_IMAGE_B64:
                raise HTTPException(status_code=413, detail="Image too large")
        files = check_files([f.model_dump() for f in body.files])
        await session.send(text, [i.model_dump() for i in body.images], files)
        return {"ok": True}

    @router.post("/v1/claude/sessions/{sid}/decision")
    async def decide(request: Request, sid: str, body: DecideBody) -> dict[str, Any]:
        guard(request)
        await _get(request, sid).decide(
            body.request_id, body.allow, body.message, body.answers
        )
        return {"ok": True}

    @router.post("/v1/claude/sessions/{sid}/interrupt")
    async def interrupt(request: Request, sid: str) -> dict[str, Any]:
        guard(request)
        await _get(request, sid).interrupt()
        return {"ok": True}

    @router.post("/v1/claude/sessions/{sid}/mode")
    async def set_mode(request: Request, sid: str, body: ModeBody) -> dict[str, Any]:
        guard(request)
        session = _get(request, sid)
        if body.permission_mode not in PERMISSION_MODES:
            raise HTTPException(status_code=400, detail="Unknown permission mode")
        if session.busy or session.pending:
            raise HTTPException(
                status_code=409, detail="Wait until Claude has finished to change mode"
            )
        if body.rules is not None:
            session.rules = custom_rules.CustomRules.from_dict(body.rules)
        if body.permission_mode != session.permission_mode:
            before = session.claude_mode
            session.permission_mode = body.permission_mode
            journal.log(
                "claude",
                f"Mode de permission : {body.permission_mode} "
                f"({Path(session.cwd).name})",
                repo=session.cwd,
            )
            if session.claude_mode != before:
                # The next message restarts the program (and resumes) in the new mode.
                await session.stop_process()
        return session.summary()

    @router.post("/v1/claude/sessions/{sid}/settings")
    async def set_settings(
        request: Request, sid: str, body: SettingsBody
    ) -> dict[str, Any]:
        guard(request)
        session = _get(request, sid)
        _check_model_effort(body.model, body.effort)
        if session.busy or session.pending:
            raise HTTPException(
                status_code=409, detail="Wait until Claude has finished to change this"
            )
        if (body.model or None, body.effort or None) != (
            session.model,
            session.effort,
        ):
            session.model = body.model or None
            session.effort = body.effort or None
            journal.log(
                "claude",
                f"Modèle {session.model or 'par défaut'}, effort "
                f"{session.effort or 'par défaut'} ({Path(session.cwd).name})",
                repo=session.cwd,
            )
            await session.stop_process()  # restarts with --resume on the next message
        return session.summary()

    @router.post("/v1/claude/sessions/{sid}/browser")
    async def link_browser(
        request: Request, sid: str, body: BrowserLinkBody
    ) -> dict[str, Any]:
        """Share (or stop sharing) the page of a Browser tab with this window."""
        guard(request)
        session = _get(request, sid)
        if session.kind != "code":
            raise HTTPException(status_code=400, detail="Only Claude Code windows")
        browser = _checked_browser(request, body.browser)
        if browser != session.browser:
            if session.busy or session.pending:
                raise HTTPException(
                    status_code=409, detail="Wait until Claude has finished to link"
                )
            session._unmark_browser()
            session.browser = browser
            session.browser_lookup = browser_host.manager(request.app).lookup
            journal.log(
                "claude",
                f"Navigateur {'relié' if browser else 'délié'} "
                f"({Path(session.cwd).name})",
                repo=session.cwd,
            )
            await session.stop_process()  # restarts with --resume and the new link
        return session.summary()

    @router.delete("/v1/claude/sessions/{sid}")
    async def close_session(request: Request, sid: str) -> dict[str, Any]:
        guard(request)
        session = _get(request, sid)
        await session.close()
        _manager(request).sessions.pop(sid, None)
        if session.kind == "code":
            journal.log(
                "claude",
                f"Fenêtre Claude Code fermée sur {Path(session.cwd).name}",
                repo=session.cwd,
            )
        return {"ok": True}

    @router.get("/v1/claude/sessions/{sid}/events")
    async def events(
        request: Request, sid: str, after: int = -1, follow: bool = True
    ) -> StreamingResponse:
        guard(request)
        session = _get(request, sid)

        async def stream():
            cursor = after + 1
            while True:
                async with session.cond:
                    start = max(cursor, session.first_seq)
                    batch = session.events[start - session.first_seq :]
                    if not batch:
                        if session.closed or not follow:
                            return
                        try:
                            await asyncio.wait_for(
                                session.cond.wait(), KEEPALIVE_SECONDS
                            )
                        except asyncio.TimeoutError:
                            pass
                        batch = session.events[
                            max(cursor, session.first_seq) - session.first_seq :
                        ]
                if await request.is_disconnected():
                    return
                if not batch:
                    yield b'{"keepalive":true}\n'
                    continue
                cursor = batch[-1]["seq"] + 1
                yield b"".join(
                    json.dumps(e, separators=(",", ":")).encode() + b"\n" for e in batch
                )

        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return router
