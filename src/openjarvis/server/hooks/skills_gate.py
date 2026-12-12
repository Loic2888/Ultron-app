"""Hook that keeps existing skills safe from silent changes (Memory → Skills).

``decide()`` already refuses to approve a change to an existing skill on its own, but
`claude` does not always ask: in ``acceptEdits`` mode and for what ``auto`` accepts by
itself, an edit never reaches ``decide()``. This ``PreToolUse`` hook closes that gap
in every mode: for a file-writing tool aimed at the skills folder, it answers "ask"
(the usual Accept / Refuse card) unless the call is one a window may make alone:

* writing a ``SKILL.md`` (or another ``.md`` of the skill) that does not exist yet, in a
  category that exists, as ``<category>/<skill>/<file>.md``;
* keeping the ``INDEX.md`` lists up to date (the root one, or a category's).

``Bash`` is covered too: a command that may concern the skills folder asks, unless it is
one plain read-only command (``cat``, ``ls``, ``grep``...). "May concern" is read
loosely
on purpose: once the quotes, backslashes and doubled slashes are removed, the command
has a path made of ``skills``, ``skill.md``, a ``skil?`` glob or ``.openjarvis/memory``,
or it runs in a folder under the memory folder (so ``cd ../skills`` is seen). A plain
word such as ``skills`` in ``git commit -m`` or ``grep skills src`` is not a path.
``cp``, ``mv``, ``sed -i``,
``tee``, a redirection or ``python -c`` aimed at a skill would otherwise change it with
no card in ``acceptEdits`` (and in Custom with "any command"). Limit: a command that
builds the path out of pieces that never contain those words (a shell variable holding
half of it, an unrelated link) is not seen. The hook also fails closed: if it cannot
read its input but that input names the
skills folder, it asks.

The rule is the same as ``memory_skills.allows`` (a test keeps the two equal); this
script is standalone (standard library only) because it starts for every edit.
The skills folder is the one argument. Any doubt means "ask".
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,58}[a-z0-9]|[a-z0-9]")
# The commands whose only job is to read. `less`/`more` (they run commands) and `uniq`
# (its second argument is an output file) are left out on purpose.
READ_ONLY = frozenset(
    "cat ls grep egrep fgrep rg head tail wc stat tree file du find "
    "sort diff cmp realpath readlink basename dirname".split()
)
# Writers dressed as readers: `find -execdir`, `rg --pre`, `sort -o out`...
SHELL_TRICKS = re.compile(
    r"[>;&|`<\n\r]|-exec(dir)?\b|-ok(dir)?\b|-delete\b|-fprint|-fls\b|--output\b|--pre\b"
    r"|--in-place"
)
OUTPUT_FLAG = re.compile(r"(^|\s)-o\b|(^|\s)-[a-zA-Z]*o\b")
OUTPUT_FLAG_COMMANDS = frozenset({"sort", "tree"})
# Harmless redirections that are no write at all.
HARMLESS = re.compile(r"\s*(2>\s*/dev/null|2>&1|&>\s*/dev/null|>\s*/dev/null)")
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
# A shell word that is a path: split it at the separators the shell would.
SEPARATORS = re.compile(r"[\s=;|&()<>,{}]+")
GLOB = frozenset("?*[]")
# Plain commands that only read, by their sub-command (`git log`, `git diff`...).
READ_ONLY_GIT = frozenset(
    "log show diff status blame ls-files rev-parse describe shortlog".split()
)


def _inside(path: str, root: Path) -> Optional[tuple[str, ...]]:
    try:
        rel = Path(os.path.realpath(path)).relative_to(Path(os.path.realpath(root)))
    except (ValueError, OSError):
        return None
    return rel.parts or None


def may_write_alone(tool: str, path: str, root: Path) -> bool:
    parts = _inside(path, root)
    if parts is None or not path.endswith(".md"):
        return False
    name = parts[-1]
    if name == "INDEX.md" and len(parts) <= 2:
        return len(parts) == 1 or (root / parts[0]).is_dir()
    if len(parts) == 3 and NAME.fullmatch(parts[0]) and NAME.fullmatch(parts[1]):
        category = root / parts[0]
        if not category.is_dir() or category.is_symlink():
            return False
        skill_file = root / parts[0] / parts[1] / "SKILL.md"
        return (
            tool == "Write"
            and not os.path.lexists(skill_file)
            and not os.path.lexists(path)
        )
    return False


def normalise(command: str) -> str:
    """The command with the quotes, backslashes, `//` and `/./` taken out."""
    text = re.sub(r"[\'\"\\]", "", command)
    return re.sub(r"/(\.?/)+", "/", text).lower()


def _is_skills_part(part: str) -> bool:
    return part in ("skills", "skill.md") or ("skil" in part and bool(GLOB & set(part)))


def concerns_folder(text: str) -> bool:
    """Does this text name the skills folder as a PATH, however it is spelled?

    Whole path components are looked at (``skills``, ``skill.md``, a glob such as
    ``skil?``, ``.openjarvis`` followed by ``memory`` or a glob), not any word that
    contains ``skil``: ``git add memory_skills.py`` or ``grep skills src`` are not."""
    flat = normalise(text)
    for word in SEPARATORS.split(flat):
        parts = word.split("/")
        if len(parts) < 2:
            continue
        if any(_is_skills_part(part) for part in parts):
            return True
        for i, part in enumerate(parts[:-1]):
            if part.startswith(".openjarvis") or part.startswith(".open"):
                nxt = parts[i + 1]
                if nxt.startswith("memory") or bool(GLOB & set(nxt)) or nxt == "":
                    return True
    return False


def names_folder(command: str, root: Path, cwd: str = "") -> bool:
    """Does this command (or the folder it runs in) concern the skills folder?"""
    if concerns_folder(command):
        return True
    flat = normalise(command)
    for known in (str(root), os.path.realpath(root)):
        if known.lower() in flat:
            return True
    if cwd and os.path.isabs(cwd):
        # A window keeping its memory runs in ~/.openjarvis/memory/<repo>: `../skills`
        # reaches the folder without naming it.
        return _inside(cwd, root.parent) is not None or _inside(cwd, root) is not None
    return False


def bash_is_read_only(command: str) -> bool:
    """One plain command whose first word only reads (no redirect, pipe, -o...)."""
    if "$(" in command or "`" in command:
        return False
    plain = HARMLESS.sub(" ", QUOTED.sub(" ", command))
    if SHELL_TRICKS.search(plain):
        return False
    words = plain.split()
    if not words:
        return False
    if words[0] == "git":
        return len(words) > 1 and words[1] in READ_ONLY_GIT
    if words[0] not in READ_ONLY:
        return False
    if words[0] in OUTPUT_FLAG_COMMANDS and OUTPUT_FLAG.search(plain):
        return False
    return True


def _ask(why: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": why,
        }
    }


def decide(event: dict[str, Any], root: Path) -> Optional[dict]:
    tool = event.get("tool_name")
    if tool == "Bash":
        args = event.get("tool_input")
        command = str(args.get("command") or "") if isinstance(args, dict) else ""
        cwd = str(event.get("cwd") or "")
        if names_folder(command, root, cwd) and not bash_is_read_only(command):
            return _ask(
                "This command names the skills folder and may change a skill: "
                "the owner has to accept it."
            )
        return None
    if tool not in WRITE_TOOLS:
        return None
    args = event.get("tool_input")
    args = args if isinstance(args, dict) else {}
    path = str(args.get("file_path") or args.get("notebook_path") or "")
    if not path or not os.path.isabs(path):
        return None  # not a file we can place; the usual rules apply
    if _inside(path, root) is None:
        return None  # not in the skills folder: not our business
    if may_write_alone(tool, path, root):
        return None
    return _ask(
        "This changes an existing skill (or something that is not a plain new "
        "skill): the owner has to accept it."
    )


def main() -> int:
    raw = ""
    try:
        raw = sys.stdin.read()
        event = json.loads(raw)
        answer = decide(event if isinstance(event, dict) else {}, Path(sys.argv[1]))
    except Exception:  # noqa: BLE001 - a hook failure must not stop a window, but...
        # ...never fail open on something that names the skills folder: ask.
        try:
            if concerns_folder(raw):
                print(json.dumps(_ask("The skills guard could not check this call.")))
        except Exception:  # noqa: BLE001
            pass
        return 0
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
