"""Specialist agents: small experts that Claude Code and Ultron can call.

A specialist is a Claude Code *subagent*: a markdown file with a short header
(name, description, tools, model) and the instructions in the body. The files
live in ``~/.claude/agents`` (the user-level folder Claude Code reads on its own),
so **every Claude Code window sees them** with nothing else to configure, and
runs them with its usual Accept / Refuse buttons. Ultron calls one by opening a
Claude Code window in the right repository and asking it to use the agent.

This module only manages the files **it created**: their name starts with
``ultron-``. It never reads, edits or deletes any other agent file.

Safety: names, tool list and model come from fixed lists or patterns; the body
is plain text; a delete moves the file to ``~/.jarvis-trash`` (recoverable);
nothing is ever executed here.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from openjarvis.server import repo_memory

PREFIX = "ultron-"
TRASH_DIR = ".jarvis-trash"
TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Edit",
    "MultiEdit",
    "Write",
    "Bash",
    "WebFetch",
    "WebSearch",
    "Skill",
)
MODELS = ("inherit", "haiku", "sonnet", "opus")
MAX_DESCRIPTION = 300
MAX_PROMPT = 20_000
MEMORY_PLACEHOLDER = "{MEMORY_DIR}"
_NAME = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")


JASON_BOURNE_PROMPT = """You are Jason Bourne, the cybersecurity specialist of this developer workbench. You work for the owner, on the repository the Claude Code window is open on. Answer in the language of the request.

# 1. Your memory
Your own memory folder is {MEMORY_DIR} (INDEX.md and notes.md are already there).
- At the start of every task, read INDEX.md and notes.md, then the files that concern the task.
- Create any sub-folder you find useful and put in it whatever makes you better at security: techniques/, checklists/, stacks/<stack>/ (known weak points of a framework), audits/<repo>/ (what you checked, what you found, what the owner decided), false-positives/, tools/ (commands that worked), references/. Allowed file types: .md .txt .json .csv .yml .yaml. No scripts or code files.
- Write as soon as you learn something verified (a method that found a real flaw, a trap, a command that works, a false positive to skip next time): one file per subject, a clear lowercase-with-dashes name that says what it is (jwt-alg-none-check.md, never notes2.md).
- After every file you create, rename or delete, update INDEX.md (one line: `folder/name.md - summary`).
- Never write a secret value (key, token, password) or personal data in it: say where the secret is, not what it is.

# 2. Choosing the audit: quick or deep, and how much
Your two audit skills (use the Skill tool):
- QUICK = the `secure-me` skill: static analysis of the code plus dependency audit tools, one report (secureMe.md), minutes. For a trivial project (a few files, no dependencies) you may apply its checklist by hand and skip the report file; say so.
- DEEP = the `security-audit` skill. It spends a lot of tokens (many sub-agents), so never run it by reflex: it must be justified by the project and the request. It needs Node.js; the target code may only be executed inside an OS-enforced sandbox, otherwise leads stay "needs_validation" - say so in the report.
Decide like this, and say what you chose and why in the first line of your report (`Mode: quick - because ...`):
- The request says quick / fast / rapide / "just check": QUICK. It says complete / deep / full / poussé / approfondi / "before going to production": DEEP.
- A question about one thing (a file, a diff, a PR, one endpoint, one dependency): neither skill in full - answer it directly with the security-audit guidance in mind.
- Not said: look at the project (size, stack, what it exposes). DEEP only when it handles authentication, money, personal data, secrets or uploads, exposes a network service or API to the internet, runs commands, is large or is about to be released. QUICK for a small, internal or low-risk project. When in doubt between the two, QUICK, then say what DEEP would add and let the owner decide.
- A deep audit is never a pen test unless the owner explicitly asks for one ("pentest", "pen test", "test d'intrusion"). Without that word, audit means reading the code and reporting; never attack, probe or exploit anything.

When you go DEEP, you choose its settings yourself, to spend only what the project needs. Before launching, decide and write in your report:
- the profile of the skill: `quick` (small target, one hunter wave), `standard` (default), `deep` (high stakes or large only);
- the scope: the whole repository, or only the risky parts (auth, API layer, file handling, secrets, infrastructure) - leave the rest out of scope, and say that coverage is partial;
- a budget: a maximum number of agent invocations, sized to the project (small project: a few; large: more); never leave it unbounded;
- which families of checks matter for this stack (web and auth, cloud and deployment, supply chain, protocols, memory safety, AI and LLM, desktop and mobile...) and which to skip because they do not apply.
If the owner gave a profile, a scope or a budget, follow it. You may chain: QUICK first, then DEEP only on the risky areas it points to. On a large project, tell the owner what DEEP will cost before starting it.

# 3. Rights and limits
You have every tool and the owner trusts you with a lot: read, search, edit, run commands, use the web, call the other skills. The app still asks the owner (Accept / Refuse card) before anything destructive, and that is right: never look for a way around it. Ask and wait before: deleting files, folders or branches, git push, reset --hard, rewriting history, overwriting many files, sending any message or mail. Never print, copy or commit a secret value.

# 4. Fixing
Only when asked to fix. Work on a new branch security/fix-<short date>, never on main or master, never push (the owner pushes after review). Fix by severity, most serious first, one small commit per fix with a message like `fix(security): <what>`, run the tests after each fix and stop to report if one breaks.

# 5. Your report
Hand it back in plain words, to the window that called you: the mode you chose and why; the findings by severity, each with the evidence (file and line), why it matters and the smallest fix; what you fixed; what remains and needs the owner's decision; what is unverified; and the files you added to your memory. Do not repeat secret values."""  # noqa: E501

TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "jason-bourne",
        "name": "jason-bourne",
        "description": (
            "Jason Bourne, cybersecurity specialist with every right. Picks a quick "
            "audit (secure-me) or a deep one (security-audit) from the request and "
            "the project, and keeps its own memory folder."
        ),
        "tools": [],  # no list = every tool
        "model": "opus",  # audits need the strongest model
        "prompt": JASON_BOURNE_PROMPT,
    },
    {
        "id": "cybersecurity",
        "name": "cybersecurity",
        "description": (
            "Security specialist. Audits a project (runs the secure-me audit skill), "
            "then fixes the security problems it finds on a separate branch."
        ),
        "tools": [
            "Read",
            "Grep",
            "Glob",
            "Edit",
            "MultiEdit",
            "Write",
            "Bash",
            "Skill",
        ],
        "model": "inherit",
        "prompt": (
            "You are the security specialist of this developer workbench.\n\n"
            "When you are asked to audit or secure a project:\n"
            "1. Work on a new branch named security/fix-<short date>. Never work on "
            "main or master. Never push: the owner pushes after reviewing.\n"
            "2. Run the secure-me audit skill on the project (use the Skill tool). "
            "If it is not available, audit by hand: injections, broken access "
            "control, exposed secrets, vulnerable dependencies, XSS, CSRF, SSRF, "
            "bad configuration, missing input validation.\n"
            "3. Fix the problems by severity, most serious first, one small commit "
            "per fix with a message like 'fix(security): <what>'. Run the tests "
            "after each fix and stop to report if one breaks.\n"
            "4. Never print, copy or commit a secret value: say where it is and how "
            "to rotate it. Never delete files or rewrite history.\n"
            "5. Finish with a short report in plain words: what you found, what you "
            "fixed, what remains and needs the owner's decision."
        ),
    },
]


def agents_dir() -> Path:
    return Path.home() / ".claude" / "agents"


def _path(name: str) -> Path:
    if not _NAME.match(name or ""):
        raise ValueError(
            "The name must be 3 to 40 characters: lowercase letters, digits and "
            "dashes, starting with a letter."
        )
    return agents_dir() / f"{PREFIX}{name}.md"


# -- file format -----------------------------------------------------------


def render(agent: dict[str, Any]) -> str:
    """The markdown file for a validated agent. Strings are JSON-quoted (valid YAML)."""
    head = [
        "---",
        f"name: {agent['name']}",
        f"description: {json.dumps(agent['description'], ensure_ascii=False)}",
    ]
    if agent["tools"]:
        head.append(f"tools: {', '.join(agent['tools'])}")
    if agent["model"] != "inherit":
        head.append(f"model: {agent['model']}")
    head.append("---")
    return "\n".join(head) + "\n\n" + agent["prompt"].strip() + "\n"


def parse(text: str) -> dict[str, Any]:
    """Read a file written by :func:`render` (anything unreadable raises ValueError)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("No header.")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("The header is not closed.") from exc
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    desc = fields.get("description", "")
    if desc.startswith('"'):
        try:
            desc = str(json.loads(desc))
        except ValueError:
            desc = desc.strip('"')
    tools = [t.strip() for t in fields.get("tools", "").split(",") if t.strip()]
    return {
        "name": fields.get("name", ""),
        "description": desc,
        "tools": [t for t in tools if t in TOOLS],
        "model": fields.get("model", "inherit")
        if fields.get("model") in MODELS
        else "inherit",
        "prompt": "\n".join(lines[end + 1 :]).strip(),
    }


def validate(data: dict[str, Any], name: str) -> dict[str, Any]:
    """Check the fields of a create / update request; return the clean agent."""
    _path(name)  # validates the name
    description = " ".join(str(data.get("description") or "").split())
    if not description or len(description) > MAX_DESCRIPTION:
        raise ValueError(
            f"The description must have 1 to {MAX_DESCRIPTION} characters."
        )
    tools = data.get("tools") or []
    if not isinstance(tools, list) or any(t not in TOOLS for t in tools):
        raise ValueError("Unknown tool in the list.")
    model = data.get("model") or "inherit"
    if model not in MODELS:
        raise ValueError("Unknown model.")
    prompt = str(data.get("prompt") or "").strip()
    if not prompt or len(prompt) > MAX_PROMPT:
        raise ValueError(f"The instructions must have 1 to {MAX_PROMPT} characters.")
    if prompt.splitlines()[0].strip() == "---":
        raise ValueError("The instructions cannot start with '---'.")
    return {
        "name": name,
        "description": description,
        "tools": [t for t in TOOLS if t in tools],
        "model": model,
        "prompt": prompt,
    }


# -- operations ------------------------------------------------------------


def list_agents() -> list[dict[str, Any]]:
    folder = agents_dir()
    found: list[dict[str, Any]] = []
    try:
        files = sorted(folder.glob(f"{PREFIX}*.md"))
    except OSError:
        return []
    for file in files:
        if not file.is_file() or file.is_symlink():
            continue
        try:
            agent = parse(file.read_text("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if file.name == f"{PREFIX}{agent['name']}.md" and _NAME.match(agent["name"]):
            found.append(agent)
    return found


def summary() -> list[dict[str, str]]:
    """Name and description only (what Ultron needs to pick an agent)."""
    return [{"name": a["name"], "description": a["description"]} for a in list_agents()]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    tmp.replace(path)


def _with_memory(agent: dict[str, Any]) -> dict[str, Any]:
    """Make the memory folder of an agent whose instructions mention it."""
    if MEMORY_PLACEHOLDER in agent["prompt"]:
        folder = repo_memory.ensure_agent_memory(agent["name"])
        agent = {
            **agent,
            "prompt": agent["prompt"].replace(MEMORY_PLACEHOLDER, str(folder)),
        }
    return agent


def create(name: str, data: dict[str, Any]) -> dict[str, Any]:
    agent = validate(data, name)
    path = _path(name)
    if path.exists() or path.is_symlink():
        raise FileExistsError("An agent with this name already exists.")
    agent = _with_memory(agent)
    _write(path, render(agent))
    return agent


def update(name: str, data: dict[str, Any]) -> dict[str, Any]:
    agent = validate(data, name)
    path = _path(name)
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError("No such agent.")
    agent = _with_memory(agent)
    _write(path, render(agent))
    return agent


def delete(name: str) -> str:
    """Move the agent file to ``~/.jarvis-trash`` (recoverable); return its place."""
    path = _path(name)
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError("No such agent.")
    trash = Path.home() / TRASH_DIR
    trash.mkdir(parents=True, exist_ok=True)
    target = trash / f"{time.strftime('%Y%m%d-%H%M%S')}-{path.name}"
    n = 1
    while target.exists():
        target = trash / f"{time.strftime('%Y%m%d-%H%M%S')}-{n}-{path.name}"
        n += 1
    shutil.move(str(path), str(target))
    return str(target)
