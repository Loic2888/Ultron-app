"""The "what next?" line sent with a Claude Code window's answer on Telegram.

Two sources: the ``prompt_suggestion`` event ``claude`` sends after a few turns, and,
when there is none, one small side request to ``claude`` (same program, same login,
same cleaned environment as a chat; no tools, nothing saved to disk) that proposes a
single next instruction from the request and the answer.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Optional

from openjarvis.server.claude_routes import claude_env, find_claude

MAX_SUGGESTION_CHARS = 400
RECOMMEND_TIMEOUT_SECONDS = 45.0

_PROMPT = (
    "Tu aides un développeur qui pilote Claude Code depuis son téléphone. Voici sa "
    "demande, puis la réponse de Claude Code. Propose UNE seule suite logique, en "
    "une ou deux phrases courtes, écrite comme la consigne que le développeur "
    "enverrait à Claude Code (par exemple : « Lance les tests puis corrige ce qui "
    "échoue »). N'écris que cette consigne, sans introduction. S'il n'y a rien de "
    "plus à faire, écris exactement : AUCUNE\n\n"
    "Demande :\n{prompt}\n\nRéponse :\n{answer}\n\nFichiers modifiés : {files}"
)

# A next step that touches what the owner must decide himself never gets a button.
# This only decides whether a one-tap button is offered: the real guard stays in the
# window (its own permission cards and the server's rules).
_SENSITIVE = re.compile(
    r"(?i)\b(supprim\w*|efface\w*|delete\w*|remove\w* (the )?(repo|branch|file)|"
    r"rm -rf|push\w*|force\w*|merge\w*|fusionn\w*|d[ée]ploi\w*|deploy\w*|publi\w*|"
    r"release|drop\w*|reset --hard|envoie\w* (un )?(mail|e-?mail|message)|"
    r"send\w* (an )?(mail|e-?mail|message)|cr[ée]e\w* (un )?(nouveau )?repo|"
    r"create (a )?(new )?repo)\b"
)


def build_prompt(prompt: str, answer: str, files: list[str]) -> str:
    return _PROMPT.format(
        prompt=prompt.strip()[:1500] or "(inconnue)",
        answer=answer.strip()[:3000] or "(vide)",
        files=", ".join(files[:12]) or "aucun",
    )


def parse(output: str) -> str:
    """The instruction found in the side request's answer, or "" when none."""
    text = output.strip().strip("«»\"'` ").strip()
    if not text or text.upper().rstrip(".") == "AUCUNE":
        return ""
    return text[:MAX_SUGGESTION_CHARS]


def is_sensitive(suggestion: str) -> bool:
    return bool(_SENSITIVE.search(suggestion))


async def recommend(
    prompt: str, answer: str, files: list[str], model: Optional[str] = None
) -> str:
    """One small ``claude`` request; "" on any failure or when nothing is advised."""
    binary = find_claude()
    if binary is None:
        return ""
    cmd = [
        binary,
        "-p",
        build_prompt(prompt, answer, files),
        "--output-format",
        "json",
        "--tools",
        "",
        "--no-session-persistence",
    ]
    if model:
        cmd += ["--model", model]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(Path.home()),
            env=claude_env(os.environ),
        )
        out, _ = await asyncio.wait_for(proc.communicate(), RECOMMEND_TIMEOUT_SECONDS)
    except (OSError, asyncio.TimeoutError):
        return ""
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        return ""
    if not isinstance(data, dict) or data.get("is_error") is True:
        return ""
    result = data.get("result")
    return parse(result) if isinstance(result, str) else ""
