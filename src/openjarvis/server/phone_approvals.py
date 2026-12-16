"""What a Claude Code window may be allowed to do from the phone, and how to show it.

A window followed by the phone robot (``phone_bridge.follow_window``) can ask for
a permission (``can_use_tool``) while Loïc is away from the screen. The phone
then gets a card, but the code decides first what a card may offer:

* ``blocked`` — never on Telegram. What the app's rules never let through on
  their own and that is too dangerous to grant from a phone: writing inside
  ``.git``, ``git push`` to a protected branch, with a force / delete option or
  without a named branch, history rewriting (``reset``, ``rebase``, ``clean``…),
  a deletion that is not written word for word in the owner's list, ``sudo``,
  piping into a shell, leaving the sandbox. Refused from the phone (it stays
  answerable in the app for a turn typed in the app).
* ``confirm`` — destructive or sends something outside: a listed deletion,
  ``mv`` / ``chmod`` / an overwrite, a safe ``git push``, ``gh`` that writes,
  ``curl`` that sends data, ``ssh`` / ``scp``, an MCP tool that is not a read,
  a file edit outside the repo. No Accept button: the owner has to type the
  confirmation text shown on the card.
* ``button`` — everything else (an edit inside the repo, an ordinary command):
  Accept / Refuse buttons.

Standard library only, no I/O except checking whether a file exists.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from openjarvis.server import custom_rules
from openjarvis.server.repo_memory import is_inside

BLOCKED = "blocked"
CONFIRM = "confirm"
BUTTON = "button"

MAX_COMMAND_CHARS = 1500
MAX_SNIPPET_CHARS = 300

_DELETE = re.compile(
    r"(^|[\s;&|(`/\\])(rm|rmdir|unlink|shred)(\s|$)"
    r"|\bfind\b.*\s-(delete|exec)\b"
    r"|\bgit\b.*\b(rm|clean)\b"
)
_ROOT = re.compile(r"(^|[\s;&|(`])(sudo|su|doas|mkfs\S*|dd)(\s|$)")
_SHELL_PIPE = re.compile(r"\|\s*(sudo\s+)?(sh|bash|zsh|dash)\b|\b:\(\)\s*\{")
_GIT_PUSH = re.compile(r"\bgit\b.*\bpush\b")
_GIT_REWRITE = re.compile(
    r"\bgit\b.*\b(reset|rebase|filter-branch|filter-repo|update-ref|reflog\s+expire)\b"
    r"|\bgit\b.*\bcheckout\s+(-f|--force)\b"
    r"|\bgit\b.*\bbranch\s+-[dD]\b"
    r"|\bgit\b.*\b(tag|stash)\s+.*(-d|--delete|drop|clear)\b"
)
_OTHER_DESTRUCTIVE = re.compile(
    r"(^|[\s;&|(`/\\])(mv|chmod|chown|truncate|kill|pkill|killall)(\s|$)"
    r"|(?<![\d&])>>?\s*(?!/dev/null\b)(?!&)\S"
    r"|\bgit\b.*\brestore\b|\bgit\b.*\bcheckout\s+(--|\.)"
)
_GH_WRITE = re.compile(
    r"\bgh\s+(pr|issue|release|repo|gist|secret|variable|workflow|label|run)\s+"
    r"(create|merge|close|reopen|comment|edit|delete|review|ready|upload|fork|"
    r"rename|archive|set|remove|run|cancel|rerun|transfer|lock|unlock)\b"
    r"|\bgh\s+api\b.*(-X|--method|-f\b|-F\b|--field|--raw-field|--input)"
)
_NETWORK_SEND = re.compile(
    r"\bcurl\b.*(\s-d\b|--data|\s-F\b|--form|\s-T\b|--upload-file|\s-X\s*(POST|PUT|PATCH|DELETE)"
    r"|--request\s*(POST|PUT|PATCH|DELETE))"
    r"|\bwget\b.*(--post|--method|--body)"
    r"|(^|[\s;&|(`])(ssh|scp|sftp|rsync|ftp|nc|ncat|telnet|sendmail|mail|mutt)(\s|$)"
    r"|\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bdocker\s+push\b"
    r"|\bcargo\s+publish\b|\buv\s+publish\b"
)
# Code run inline by an interpreter or a nested shell: never just a button.
_INLINE = re.compile(
    r"(^|[\s;&|(`])(sh|bash|zsh|dash|ksh|fish)\s+(-\w*c\b|-c)"
    r"|(^|[\s;&|(`])(eval|exec|source|xargs)(\s|$)"
    r"|(^|[\s;&|(`])(python[\d.]*|node|deno|bun|perl|ruby|php|osascript)\s+"
    r"(.*\s)?(-c|-e|--eval|-r|eval)(\s|$)"
)
# A deletion or a send written inside inline code.
_INLINE_DANGER = re.compile(
    r"\b(rm|rmdir|unlink|shred|rmtree|remove|removedirs|rimraf|rmSync|unlinkSync|"
    r"rm_rf|delete|truncate)\b"
)
_INLINE_SEND = re.compile(
    r"\b(urlopen|urllib|requests|httpx|socket|fetch|http\.request|https\.request|"
    r"smtplib|LWP|Net::|open-uri|curl|wget)\b"
)


def _unquoted(command: str) -> str:
    """The command without quotes or backslashes: ``"rm"`` and ``r\\m`` → ``rm``."""
    return re.sub(r"[\"'\\]", "", command)


# MCP tools of a window that only look (the screen's browser opens pages).
_MCP_LOOKS = frozenset(
    {"browser_navigate", "browser_snapshot", "browser_take_screenshot"}
)


def _repo_path(path: str, cwd: str) -> Optional[str]:
    """Path relative to the repo, or None when it is outside."""
    if not cwd or not is_inside(path, Path(cwd)):
        return None
    return os.path.relpath(os.path.realpath(path), os.path.realpath(cwd))


def risk(tool: Any, tool_input: Any, cwd: str, rules: Any = None) -> tuple[str, str]:
    """``(blocked|confirm|button, why)`` for one permission request of a window."""
    name = str(tool or "")
    given = tool_input if isinstance(tool_input, dict) else {}
    rules = rules if isinstance(rules, custom_rules.CustomRules) else None
    if given.get("dangerouslyDisableSandbox"):
        return BLOCKED, "it asks to leave the sandbox"
    if name in custom_rules.EDIT_TOOLS:
        path = given.get("file_path") or given.get("notebook_path")
        if not isinstance(path, str) or not path:
            return BLOCKED, "no file named"
        rel = _repo_path(path, cwd)
        if rel is None:
            if ".git" in Path(path).parts:
                return BLOCKED, "it writes inside .git"
            return CONFIRM, "it writes outside the repo"
        if ".git" in rel.split(os.sep):
            return BLOCKED, "it writes inside .git"
        return BUTTON, ""
    if name == "Bash":
        return _bash_risk(given.get("command"), rules)
    parts = name.split("__", 2)
    if len(parts) == 3 and parts[0] == "mcp":
        verb = parts[2].split("_", 1)[0]
        if verb in custom_rules.MCP_READ_VERBS or parts[2] in _MCP_LOOKS:
            return BUTTON, ""
        return CONFIRM, "it may send or change something outside"
    return BUTTON, ""


def _bash_risk(
    command: Any, rules: Optional[custom_rules.CustomRules]
) -> tuple[str, str]:
    if not isinstance(command, str) or not command.strip():
        return BLOCKED, "no command"
    tokens = custom_rules.simple_tokens(command)
    plain = _unquoted(command)
    if _INLINE.search(command) or _INLINE.search(plain):
        if _INLINE_DANGER.search(command) or _ROOT.search(plain):
            return BLOCKED, "inline code that deletes or runs as another user"
        if _INLINE_SEND.search(command):
            return CONFIRM, "inline code that may send something outside"
        return CONFIRM, "it runs inline code or a nested shell"
    if _ROOT.search(command) or _ROOT.search(plain):
        return BLOCKED, "it runs as another user or writes raw disks"
    if _SHELL_PIPE.search(command) or _SHELL_PIPE.search(plain):
        return BLOCKED, "it pipes into a shell"
    if _GIT_PUSH.search(command) or _GIT_PUSH.search(plain):
        if tokens is not None and custom_rules._safe_push(tokens):
            return CONFIRM, "it pushes to GitHub"
        return BLOCKED, (
            "git push only from the app unless it names a branch that is not "
            "protected, without force or delete"
        )
    if _GIT_REWRITE.search(command) or _GIT_REWRITE.search(plain):
        return BLOCKED, "it rewrites git history or deletes branches"
    if _DELETE.search(command) or _DELETE.search(plain):
        listed = (
            rules is not None
            and tokens is not None
            and any(
                custom_rules.matches(p, tokens, confine=True)
                for p in rules.allow_deletes
            )
        )
        if not listed:
            return BLOCKED, "a deletion that is not in your list"
        return CONFIRM, "it deletes files"
    if any(r.search(t) for r in (_GH_WRITE, _NETWORK_SEND) for t in (command, plain)):
        return CONFIRM, "it sends something outside this machine"
    if _OTHER_DESTRUCTIVE.search(command) or _OTHER_DESTRUCTIVE.search(plain):
        return CONFIRM, "it moves, overwrites or stops something"
    return BUTTON, ""


def _clip(text: str, size: int) -> str:
    text = text.strip()
    return text if len(text) <= size else text[:size].rstrip() + " …"


MAX_REASON_CHARS = 1500


def describe(
    tool: Any, tool_input: Any, cwd: str, reason: Any = None, from_hook: bool = False
) -> str:
    """What will happen, for the card: the file and the change, or the command.

    For a tool of a connector (``mcp__…``) the reason given with the request is
    what tells the owner what is about to happen (title, size, who can open it):
    the raw arguments can be a base64 file that hides everything else. Only the
    text of this app's own hooks counts (``from_hook``): any other reason (a rule,
    the auto mode, someone's own hook) leaves the arguments on the card.
    """
    name = str(tool or "?")
    given = tool_input if isinstance(tool_input, dict) else {}
    if (
        from_hook
        and name.startswith("mcp__")
        and isinstance(reason, str)
        and reason.strip()
    ):
        return _clip(reason, MAX_REASON_CHARS)
    path = given.get("file_path") or given.get("notebook_path")
    shown = ""
    if isinstance(path, str) and path:
        shown = _repo_path(path, cwd) or path
    if name == "Edit":
        every = " (every occurrence)" if given.get("replace_all") else ""
        return (
            f"Edit {shown}{every}\n"
            f"- {_clip(str(given.get('old_string') or ''), MAX_SNIPPET_CHARS)}\n"
            f"+ {_clip(str(given.get('new_string') or ''), MAX_SNIPPET_CHARS)}"
        )
    if name == "MultiEdit":
        edits = given.get("edits") if isinstance(given.get("edits"), list) else []
        first = edits[0] if edits and isinstance(edits[0], dict) else {}
        return (
            f"Edit {shown} ({len(edits)} changes), first one:\n"
            f"- {_clip(str(first.get('old_string') or ''), MAX_SNIPPET_CHARS)}\n"
            f"+ {_clip(str(first.get('new_string') or ''), MAX_SNIPPET_CHARS)}"
        )
    if name == "Write":
        content = str(given.get("content") or "")
        exists = isinstance(path, str) and Path(path).exists()
        what = "replaces the whole file" if exists else "new file"
        return (
            f"Write {shown} ({what}, {content.count(chr(10)) + 1} lines)\n"
            f"{_clip(content, MAX_SNIPPET_CHARS)}"
        )
    if name == "NotebookEdit":
        return f"Edit the notebook {shown}"
    if name == "Bash":
        command = _clip(str(given.get("command") or ""), MAX_COMMAND_CHARS)
        note = str(given.get("description") or "").strip()
        return f"Run:\n{command}" + (f"\n({_clip(note, 200)})" if note else "")
    try:
        args = json.dumps(given, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        args = str(given)
    return f"{name}\n{_clip(args, 600)}"
