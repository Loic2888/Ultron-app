"""Skills made by the Claude Code windows and the agents (Memory → Skills).

Everything lives in ``…/memory/skills/``, sorted by category so nobody has to read
it all:

    skills/INDEX.md                      one line per category
    skills/<category>/INDEX.md           one line per skill
    skills/<category>/<skill>/SKILL.md   the skill (``name`` + ``description`` header)

A window finds a skill by reading ``INDEX.md``, picking ONE category, reading its
``INDEX.md`` and opening the skill: two indexes and the skill, never the folder.

Rules enforced here, in code (the window's prompt only explains them):

* a window may **create** a skill in an existing category without asking;
* **changing** an existing ``SKILL.md`` always goes through Accept / Refuse;
* the indexes may be rewritten (they are only lists);
* only ``.md`` files, resolved paths (links followed), nothing outside the folder.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request

from openjarvis.server import journal, repo_memory

SKILLS_DIR = "skills"
INDEX = "INDEX.md"
SKILL_FILE = "SKILL.md"
MAX_SKILL_BYTES = 60_000
MAX_SKILLS = 2000

# The general rule, written in the rules file of a new installation (the owner's own
# file is never rewritten by the program) and repeated in the skills prompt.
RULE_TEXT = (
    "Quand tu fais quelque chose de NOUVEAU qui marche et qui se refera (une "
    "procédure, pas une correction ponctuelle), crée un skill dans le dossier des "
    "skills, rangé dans la bonne catégorie, sans demander. Si tu utilises un skill "
    "mais dois le retravailler derrière, propose de l'améliorer : résume ce qui "
    "change, Loïc valide par Accepter/Refuser ; ne modifie jamais un skill "
    "existant sans cet accord."
)

# Starting categories (extensible: a new one is created with Accept / Refuse).
SEED_CATEGORIES: dict[str, str] = {
    "git-et-pr": "git, branches, commits, pull requests, revues",
    "tests": "lancer, écrire et réparer des tests",
    "securite": "audits, secrets, durcissement",
    "front": "interface, composants, build du front",
    "devops": "installation, déploiement, environnement, outils en ligne de commande",
}

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,58}[a-z0-9]|[a-z0-9]")


class SkillError(ValueError):
    """A skill name, category or path that is not acceptable."""


def skills_root() -> Path:
    return repo_memory.memory_root() / SKILLS_DIR


def valid_name(name: Any) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def _index_header() -> str:
    return (
        "# Index des skills\n\n"
        "Une ligne par catégorie : `catégorie/` — de quoi elle parle. Choisis UNE "
        "catégorie, lis son `INDEX.md`, puis ouvre le skill voulu.\n\n"
    )


def ensure_skills() -> Path:
    """The skills folder, with its starting categories and their indexes."""
    root = skills_root()
    root.mkdir(parents=True, exist_ok=True)
    index = root / INDEX
    if not index.exists():
        lines = [f"- `{name}/` — {about}" for name, about in SEED_CATEGORIES.items()]
        index.write_text(_index_header() + "\n".join(lines) + "\n", "utf-8")
    for name, about in SEED_CATEGORIES.items():
        directory = root / name
        directory.mkdir(exist_ok=True)
        category_index = directory / INDEX
        if not category_index.exists():
            category_index.write_text(
                f"# Skills — {name}\n\n{about}.\n\n"
                "Une ligne par skill : `skill/` — quand l'utiliser.\n\n",
                "utf-8",
            )
    return root


# -- what a window may do without asking ----------------------------------------


def _parts(path: str, root: Path) -> Optional[tuple[str, ...]]:
    """The path relative to the skills folder (links followed), else None."""
    if not path or not os.path.isabs(path):
        return None
    try:
        real = Path(os.path.realpath(path))
        base = Path(os.path.realpath(root))
        rel = real.relative_to(base)
    except (ValueError, OSError):
        return None
    return rel.parts or None


def allows(tool_name: Any, tool_input: Any) -> bool:
    """May this call run without asking? Read, create, and keep the indexes."""
    if tool_name not in repo_memory.MEMORY_TOOLS or not isinstance(tool_input, dict):
        return False
    path = str(tool_input.get("file_path") or "")
    if not path.endswith(".md"):
        return False
    root = skills_root()
    parts = _parts(path, root)
    if parts is None:
        return False
    if tool_name == "Read":
        return True
    name = parts[-1]
    if name == INDEX and len(parts) <= 2:  # the lists are always kept up to date
        return len(parts) == 1 or (root / parts[0]).is_dir()
    # A new skill, in a category that already exists: <category>/<skill>/<file>.md
    if len(parts) == 3 and valid_name(parts[0]) and valid_name(parts[1]):
        if not (root / parts[0]).is_dir() or (root / parts[0]).is_symlink():
            return False
        # A skill is only ever created: once its SKILL.md exists, any change (to it
        # or to its folder) goes through Accept / Refuse.
        skill_file = root / parts[0] / parts[1] / SKILL_FILE
        return (
            tool_name == "Write"
            and not os.path.lexists(skill_file)
            and not os.path.lexists(Path(path))
        )
    return False


# -- reading (for the Memory page, and the search) ---------------------------------


def parse_header(text: str) -> dict[str, str]:
    """The ``key: value`` lines of the ``---`` header of a SKILL.md."""
    out: dict[str, str] = {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return out
    for line in lines[1:40]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and re.fullmatch(r"[a-z_]+", key.strip()):
            out[key.strip()] = value.strip().strip("\"'")
    return out


def _read_text(path: Path) -> Optional[str]:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > MAX_SKILL_BYTES:
            return None
        return path.read_text("utf-8", errors="replace")
    except OSError:
        return None


def list_skills() -> list[dict[str, Any]]:
    """Categories, each with its skills (name, description, who, when)."""
    root = skills_root()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    total = 0
    for directory in sorted(root.iterdir(), key=lambda p: p.name):
        if not directory.is_dir() or directory.is_symlink():
            continue
        if not valid_name(directory.name):
            continue
        skills: list[dict[str, Any]] = []
        for skill_dir in sorted(directory.iterdir(), key=lambda p: p.name):
            if (
                total >= MAX_SKILLS
                or not skill_dir.is_dir()
                or skill_dir.is_symlink()
                or not valid_name(skill_dir.name)
            ):
                continue
            file = skill_dir / SKILL_FILE
            text = _read_text(file)
            if text is None:
                continue
            header = parse_header(text)
            total += 1
            skills.append(
                {
                    "name": skill_dir.name,
                    "description": header.get("description", ""),
                    "created_by": header.get("created_by", ""),
                    "created_at": header.get("created_at", ""),
                    "modified": int(file.stat().st_mtime),
                }
            )
        out.append({"category": directory.name, "skills": skills})
    return out


def read_skill(category: str, skill: str) -> Optional[str]:
    if not valid_name(category) or not valid_name(skill):
        return None
    return _read_text(skills_root() / category / skill / SKILL_FILE)


def search(category: str = "", query: str = "") -> list[dict[str, Any]]:
    """Skills of one category (or all) whose name or description has *query*."""
    needle = (query or "").strip().lower()
    found: list[dict[str, Any]] = []
    for cat in list_skills():
        if category and cat["category"] != category:
            continue
        for skill in cat["skills"]:
            hay = f"{skill['name']} {skill['description']}".lower()
            if not needle or all(word in hay for word in needle.split()):
                found.append({"category": cat["category"], **skill})
    return found


# -- the instructions given to the windows -----------------------------------------


def prompt() -> str:
    """How a window finds and makes skills (added to the general prompt)."""
    root = skills_root()
    return (
        f"SKILLS (modes d'emploi réutilisables). Dossier : {root}\n"
        "Organisation : INDEX.md (une ligne par catégorie), puis "
        "<catégorie>/INDEX.md (une ligne par skill), puis "
        "<catégorie>/<skill>/SKILL.md.\n"
        "Pour chercher : lis INDEX.md, choisis UNE catégorie, lis seulement son "
        "INDEX.md, puis ouvre le skill voulu. Ne lis jamais tout le dossier.\n"
        "QUAND créer : seulement pour une procédure NOUVELLE qui a marché et qui "
        "se refera, pas pour une correction ponctuelle ni à chaque message ; avant "
        "de créer, cherche si un skill existe déjà (index de la catégorie). Si tu "
        "utilises un skill mais dois le retravailler derrière, PROPOSE de "
        "l'améliorer : modifie-le avec l'outil d'édition, ce qui déclenche "
        "Accepter/Refuser pour Loïc ; refusé, rien ne change.\n"
        "Pour créer un skill : "
        "<catégorie>/<nom-en-minuscules-avec-tirets>/SKILL.md, dans une catégorie "
        "qui existe déjà (vérifie qu'aucune ne convient avant d'en proposer une "
        "nouvelle : pas de doublon tests / testing). En-tête obligatoire : "
        "`---`, `name:`, `description:` (quand l'utiliser), `created_by:` "
        "(window ou le nom de l'agent), `created_at:` (AAAA-MM-JJ), `---`, puis "
        "le mode d'emploi. Mets ensuite à jour <catégorie>/INDEX.md. Un skill "
        "existant ne se modifie qu'avec l'accord de Loïc (Accepter/Refuser). "
        "N'y écris jamais de secret ni de donnée personnelle."
    )


# -- routes -------------------------------------------------------------------------


def create_skills_router() -> APIRouter:
    from openjarvis.server.workspace_routes import guard

    router = APIRouter(tags=["memory"])

    @router.get("/v1/memory/skills")
    async def get_skills(request: Request) -> dict[str, Any]:
        guard(request)
        ensure_skills()
        return {"categories": list_skills(), "dir": str(skills_root())}

    @router.get("/v1/memory/skills/search")
    async def find_skills(
        request: Request, category: str = "", q: str = ""
    ) -> dict[str, Any]:
        guard(request)
        if category and not valid_name(category):
            raise HTTPException(status_code=400, detail="Invalid category")
        return {"skills": search(category, q)}

    @router.get("/v1/memory/skills/{category}/{skill}")
    async def get_skill(request: Request, category: str, skill: str) -> dict[str, Any]:
        guard(request)
        text = read_skill(category, skill)
        if text is None:
            raise HTTPException(status_code=404, detail="No such skill")
        return {"category": category, "skill": skill, "text": text}

    return router


def note_created(path: str) -> None:
    """Log the creation of a skill by a window (for the page Logs)."""
    parts = _parts(path, skills_root())
    if parts and len(parts) == 3 and parts[-1] == SKILL_FILE:
        journal.log("memory", f"Skill créé : {parts[0]}/{parts[1]}")
