"""Workspace files: browse folders, open and save files of a local repo.

Reading and writing files from a web page is as sensitive as a shell, so every
request must pass the same gates as the terminal (see ``terminal_routes``):
loopback bind, loopback ``Host``, known ``Origin`` and the per-process token,
sent in the ``X-Jarvis-Token`` header (a custom header forces a CORS preflight,
which hostile origins fail).

Extra rules for files:

* every path is resolved (symlinks followed) and must stay inside ``$HOME``;
* nothing is ever deleted or renamed here (those actions need the human
  approval flow, which comes later);
* writes into a ``.git`` directory are refused;
* only UTF-8 text up to ``MAX_READ_BYTES`` is opened.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - fastapi is a server extra
    raise ImportError("fastapi is required for workspace routes")

from openjarvis.server import journal, repo_clone
from openjarvis.server.terminal_routes import (
    get_terminal_token,
    host_header_is_loopback,
    is_loopback_address,
    origin_allowed,
)

MAX_READ_BYTES = 2 * 1024 * 1024
MAX_WRITE_BYTES = 5 * 1024 * 1024
MAX_ENTRIES = 3000
TOKEN_HEADER = "x-jarvis-token"


# --------------------------------------------------------------------------
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------


def resolve_inside_home(
    requested: Optional[str],
    home: Optional[Path] = None,
    *,
    must_exist: bool = True,
) -> Path:
    """Resolve ``requested`` and make sure it is inside ``$HOME``.

    Raises ``ValueError`` otherwise. With ``must_exist=False`` the final
    component may be missing (new file) but its parent must be a directory.
    """
    base = (home or Path.home()).resolve()
    if not requested:
        return base
    path = Path(requested).expanduser()
    if not path.is_absolute():
        path = base / path
    if must_exist:
        resolved = path.resolve()
        if not resolved.exists():
            raise ValueError("Path does not exist")
    else:
        name = path.name
        if not name or name in (".", "..") or "\x00" in name:
            raise ValueError("Invalid file name")
        parent = path.parent.resolve()
        if not parent.is_dir():
            raise ValueError("Parent folder does not exist")
        resolved = parent / name
        if resolved.is_symlink():
            resolved = resolved.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValueError("Path must be inside your home directory")
    return resolved


def inside_git_dir(path: Path) -> bool:
    return ".git" in path.parts


def read_branch(repo: Path) -> Optional[str]:
    """Current branch (or short hash when detached), without running git."""
    dot_git = repo / ".git"
    try:
        if dot_git.is_file():  # worktree or submodule: "gitdir: <path>"
            text = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if not text.startswith("gitdir:"):
                return None
            git_dir = (repo / text[len("gitdir:") :].strip()).resolve()
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return None
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if head.startswith("ref: refs/heads/"):
        return head[len("ref: refs/heads/") :]
    return head[:8] or None


def describe_repo(path: Path) -> dict[str, Any]:
    is_git = (path / ".git").exists()
    return {
        "path": str(path),
        "name": path.name or str(path),
        "is_git": is_git,
        "branch": read_branch(path) if is_git else None,
    }


def list_entries(path: Path, *, dirs_only: bool = False) -> tuple[list[dict], bool]:
    """Folders first, then files, each sorted case-insensitively."""
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    truncated = False
    with os.scandir(path) as it:
        for count, entry in enumerate(it):
            if count >= MAX_ENTRIES:
                truncated = True
                break
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
            except OSError:
                continue
            if is_dir:
                item: dict[str, Any] = {"name": entry.name, "type": "dir"}
                if dirs_only:  # the folder picker highlights repositories
                    item["is_git"] = os.path.exists(os.path.join(entry.path, ".git"))
                dirs.append(item)
            elif not dirs_only:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                files.append({"name": entry.name, "type": "file", "size": size})
    key = lambda e: e["name"].lower()  # noqa: E731
    return sorted(dirs, key=key) + sorted(files, key=key), truncated


def mtime_token(path: Path) -> str:
    """Modification time as a string (nanoseconds overflow JS numbers)."""
    return str(path.stat().st_mtime_ns)


def decode_text(data: bytes) -> str:
    """UTF-8 text or ``ValueError`` (binary files are not opened)."""
    if b"\x00" in data[:8000]:
        raise ValueError("Binary file")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("File is not UTF-8 text") from exc


def atomic_write(path: Path, data: bytes) -> None:
    """Write via a temp file in the same folder, keeping the file mode."""
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".jarvis-save-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_COPY_BYTES = 500 * 1024 * 1024
MAX_COPY_FILES = 20_000


def unique_name(folder: Path, name: str) -> str:
    """``name`` if free in ``folder``, else ``name copy``, ``name copy 2``..."""

    def taken(candidate: str) -> bool:
        path = folder / candidate
        return path.exists() or path.is_symlink()

    if not taken(name):
        return name
    stem, ext = os.path.splitext(name)
    for n in range(1, 1000):
        suffix = " copy" if n == 1 else f" copy {n}"
        candidate = f"{stem}{suffix}{ext}"
        if not taken(candidate):
            return candidate
    raise ValueError("Too many copies of this name")


def check_name(name: str) -> str:
    """A single file or folder name: no separator, no dot-dot, no NUL."""
    name = (name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError("Invalid name")
    if len(name.encode("utf-8")) > 255:
        raise ValueError("Name is too long")
    return name


def check_relative(rel: str) -> list[str]:
    """Parts of a relative path (``dir/sub/file.txt``), each a valid name."""
    parts = [p for p in (rel or "").replace("\\", "/").split("/") if p]
    if not parts or len(parts) > 40:
        raise ValueError("Invalid path")
    return [check_name(p) for p in parts]


def tree_size(path: Path) -> tuple[int, int]:
    """(bytes, number of files) under ``path``; symlinks are not followed."""
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size, 1
        except OSError:
            return 0, 1
    total = files = 0
    for root, dirs, names in os.walk(path, followlinks=False):
        files += len(names)
        for n in names:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
        if files > MAX_COPY_FILES or total > MAX_COPY_BYTES:
            break
    return total, files


def copy_into(src: Path, dest_dir: Path) -> Path:
    """Copy a file or folder into ``dest_dir`` under a free name; never overwrites."""
    if not dest_dir.is_dir():
        raise ValueError("Destination is not a folder")
    if inside_git_dir(dest_dir) or inside_git_dir(src):
        raise PermissionError("Copying from or into .git is not allowed")
    if src.is_dir() and (dest_dir == src or src in dest_dir.parents):
        raise ValueError("A folder cannot be copied into itself")
    size, files = tree_size(src)
    if size > MAX_COPY_BYTES or files > MAX_COPY_FILES:
        raise ValueError("Too big to copy here (over 500 MB or 20 000 files)")
    target = dest_dir / unique_name(dest_dir, src.name)
    if src.is_dir():
        shutil.copytree(src, target, symlinks=True)
    else:
        shutil.copy2(src, target)
    return target


TRASH_DIR = ".jarvis-trash"
CONFIRM_TTL = 120.0
MAX_PENDING = 50


def resolve_entry(path: str, home: Optional[Path] = None) -> Path:
    """Like ``resolve_inside_home`` but a final symlink is the entry itself.

    Renaming or deleting a link must act on the link, never on what it points to.
    """
    raw = Path(path).expanduser()
    if raw.is_absolute() and raw.is_symlink():
        parent = resolve_inside_home(str(raw.parent), home)
        return parent / raw.name
    return resolve_inside_home(path, home)


def protected_reason(target: Path, home: Optional[Path] = None) -> Optional[str]:
    """Why ``target`` must not be renamed or deleted from the file tree, if so."""
    root = (home or Path.home()).resolve()
    if target == root:
        return "The home folder cannot be changed"
    if inside_git_dir(target):
        return "Files inside .git cannot be changed"
    try:
        top = target.relative_to(root).parts[0]
    except (ValueError, IndexError):
        return "Path must be inside your home directory"
    if top.startswith(".") or top == TRASH_DIR:
        return "Hidden folders in the home (settings, keys, trash) are protected"
    if target.is_dir() and not target.is_symlink() and (target / ".git").exists():
        return "A repository folder cannot be renamed or deleted from here"
    return None


def move_to_trash(path: str, home: Optional[Path] = None) -> dict[str, str]:
    """Move a file or folder to ~/.jarvis-trash (recoverable), never rm."""
    root = (home or Path.home()).resolve()
    target = resolve_entry(path, home)
    if target == root:
        raise ValueError("The home folder cannot be deleted")
    top = target.relative_to(root).parts[0]
    if top.startswith(".") or top == TRASH_DIR:
        raise ValueError(
            "Hidden folders in the home (settings, keys, trash) are protected"
        )
    if (root / TRASH_DIR) in target.parents:
        raise ValueError("Already in the trash")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    trash = root / TRASH_DIR / f"{stamp}-{target.name}"
    n = 1
    while trash.exists():
        n += 1
        trash = root / TRASH_DIR / f"{stamp}-{n}-{target.name}"
    trash.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(target), str(trash))
    return {"moved_to": str(trash)}


class Confirmations:
    """One-shot confirmations bound to an exact action.

    ``prepare`` shows the owner what will happen and hands back a token;
    ``consume`` accepts that token once, only for the same action, path and
    name, within ``CONFIRM_TTL`` seconds. Deleting or renaming without it fails.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[tuple[str, str, str], float]] = {}

    def issue(self, action: str, path: str, new_name: str = "") -> str:
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v[1] > now}
            if len(self._items) >= MAX_PENDING:
                oldest = min(self._items, key=lambda k: self._items[k][1])
                del self._items[oldest]
            self._items[token] = ((action, path, new_name), now + CONFIRM_TTL)
        return token

    def consume(self, token: str, action: str, path: str, new_name: str = "") -> bool:
        with self._lock:
            item = self._items.pop(token or "", None)
        if item is None:
            return False
        key, expires = item
        return key == (action, path, new_name) and expires > time.monotonic()


def plan_action(
    action: str, path: str, new_name: str = ""
) -> tuple[Path, Optional[Path], dict[str, Any]]:
    """Validate a delete or rename and say what it will do (nothing is changed)."""
    target = resolve_entry(path)
    reason = protected_reason(target)
    if reason:
        raise PermissionError(reason)
    size, files = tree_size(target)
    kind = "dir" if target.is_dir() and not target.is_symlink() else "file"
    summary: dict[str, Any] = {
        "action": action,
        "name": target.name,
        "type": kind,
        "files": files,
        "bytes": size,
    }
    destination = None
    if action == "rename":
        name = check_name(new_name)
        if name == target.name:
            raise ValueError("That is already its name")
        destination = target.parent / name
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"“{name}” already exists")
        summary["new_name"] = name
    return target, destination, summary


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


class CloneBody(BaseModel):
    url: str
    parent: str
    name: str = ""


class WriteBody(BaseModel):
    path: str
    content: str
    # ``mtime`` returned by the last read/save. When given and the file has
    # changed on disk since, the write is refused (409) so a stale editor
    # buffer never silently overwrites what Claude Code (or you) just saved.
    expected_mtime: Optional[str] = None


class CreateBody(BaseModel):
    parent: str
    name: str
    type: str  # "file" or "dir"


class CopyBody(BaseModel):
    src: str
    dest_dir: str


class PrepareBody(BaseModel):
    action: str  # "delete" or "rename"
    path: str
    new_name: str = ""


class DeleteBody(BaseModel):
    path: str
    token: str


class RenameBody(BaseModel):
    path: str
    new_name: str
    token: str


def _forbid(reason: str) -> HTTPException:
    return HTTPException(status_code=403, detail=reason)


def guard(request: Request) -> None:
    """All the gates, in the order that leaks the least."""
    app = request.app
    if os.name != "posix" or not is_loopback_address(
        getattr(app.state, "bind_host", None)
    ):
        raise _forbid("The workspace is only available when the server is local")
    host = request.headers.get("host")
    if not host_header_is_loopback(host):
        raise _forbid("Unexpected Host header")
    allowed = list(getattr(app.state, "allowed_origins", []) or [])
    if not origin_allowed(request.headers.get("origin"), host, allowed):
        raise _forbid("Origin not allowed")
    token = request.headers.get(TOKEN_HEADER, "")
    expected = get_terminal_token(app)
    if not hmac.compare_digest(token.encode(), expected.encode()):
        raise _forbid("Missing or wrong token")


def _bad(exc: ValueError, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail=str(exc))


def create_workspace_router() -> APIRouter:
    router = APIRouter(tags=["workspace"])

    @router.get("/v1/workspace/home")
    async def workspace_home(request: Request) -> dict[str, Any]:
        guard(request)
        return {"home": str(Path.home().resolve())}

    @router.get("/v1/workspace/repo")
    async def workspace_repo(request: Request, path: str) -> dict[str, Any]:
        guard(request)
        try:
            resolved = resolve_inside_home(path)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 404)
        if not resolved.is_dir():
            raise HTTPException(status_code=400, detail="Not a folder")
        return describe_repo(resolved)

    @router.post("/v1/workspace/clone")
    async def workspace_clone(request: Request, body: CloneBody) -> dict[str, Any]:
        """Clone a repository into a folder of the home directory."""
        guard(request)
        try:
            parent = resolve_inside_home(body.parent)
            if not parent.is_dir():
                raise ValueError("The destination is not a folder")
            target = await asyncio.to_thread(
                repo_clone.clone_repo, body.url, parent, body.name
            )
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        journal.log("repo", f"Repo cloné : {target.name}", repo=str(target))
        return describe_repo(target)

    @router.get("/v1/workspace/tree")
    async def workspace_tree(
        request: Request, path: str = "", dirs_only: bool = False
    ) -> dict[str, Any]:
        guard(request)
        try:
            resolved = resolve_inside_home(path)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 404)
        if not resolved.is_dir():
            raise HTTPException(status_code=400, detail="Not a folder")
        try:
            entries, truncated = list_entries(resolved, dirs_only=dirs_only)
        except PermissionError:
            raise HTTPException(status_code=403, detail="Folder is not readable")
        return {"path": str(resolved), "entries": entries, "truncated": truncated}

    @router.get("/v1/workspace/file")
    async def workspace_read(request: Request, path: str) -> dict[str, Any]:
        guard(request)
        try:
            resolved = resolve_inside_home(path)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 404)
        if not resolved.is_file():
            raise HTTPException(status_code=400, detail="Not a file")
        size = resolved.stat().st_size
        if size > MAX_READ_BYTES:
            raise HTTPException(
                status_code=413, detail="File is too large to open (over 2 MB)"
            )
        try:
            text = decode_text(resolved.read_bytes())
        except ValueError as exc:
            raise _bad(exc, 415)
        except PermissionError:
            raise HTTPException(status_code=403, detail="File is not readable")
        return {
            "path": str(resolved),
            "content": text,
            "size": size,
            "mtime": mtime_token(resolved),
        }

    @router.put("/v1/workspace/file")
    async def workspace_write(request: Request, body: WriteBody) -> dict[str, Any]:
        guard(request)
        try:
            resolved = resolve_inside_home(body.path, must_exist=False)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        if inside_git_dir(resolved):
            raise _forbid("Files inside .git cannot be written")
        if resolved.is_dir():
            raise HTTPException(status_code=400, detail="Path is a folder")
        data = body.content.encode("utf-8")
        if len(data) > MAX_WRITE_BYTES:
            raise HTTPException(status_code=413, detail="Content is too large")
        if body.expected_mtime is not None and resolved.exists():
            if mtime_token(resolved) != body.expected_mtime:
                raise HTTPException(
                    status_code=409,
                    detail="The file changed on disk since you opened it",
                )
        try:
            atomic_write(resolved, data)
        except PermissionError:
            raise HTTPException(status_code=403, detail="File is not writable")
        journal.log("fichier", f"Fichier enregistré : {resolved}")
        return {
            "path": str(resolved),
            "size": len(data),
            "mtime": mtime_token(resolved),
        }

    @router.post("/v1/workspace/create")
    async def workspace_create(request: Request, body: CreateBody) -> dict[str, Any]:
        guard(request)
        if body.type not in ("file", "dir"):
            raise HTTPException(status_code=400, detail="Type must be file or dir")
        try:
            parent = resolve_inside_home(body.parent)
            name = check_name(body.name)
            target = resolve_inside_home(str(parent / name), must_exist=False)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        if not parent.is_dir():
            raise HTTPException(status_code=400, detail="Parent is not a folder")
        if inside_git_dir(target):
            raise _forbid("Nothing can be created inside .git")
        if target.exists() or target.is_symlink():
            raise HTTPException(status_code=409, detail=f"“{name}” already exists")
        try:
            if body.type == "dir":
                target.mkdir()
            else:
                target.touch(exist_ok=False)
        except PermissionError:
            raise HTTPException(status_code=403, detail="Folder is not writable")
        journal.log("fichier", f"Créé : {target}")
        return {"path": str(target), "type": body.type}

    @router.post("/v1/workspace/copy")
    async def workspace_copy(request: Request, body: CopyBody) -> dict[str, Any]:
        guard(request)
        try:
            src = resolve_inside_home(body.src)
            dest = resolve_inside_home(body.dest_dir)
            target = await asyncio.to_thread(copy_into, src, dest)
        except PermissionError as exc:
            raise _forbid(str(exc) or "Not allowed")
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Copy failed ({exc.strerror})")
        journal.log("fichier", f"Copié : {src} → {target}")
        return {"path": str(target)}

    @router.post("/v1/workspace/upload")
    async def workspace_upload(request: Request, dir: str, rel: str) -> dict[str, Any]:
        """Raw body = file bytes saved as ``dir/rel``; parents made, no overwrite."""
        guard(request)
        try:
            base = resolve_inside_home(dir)
            parts = check_relative(rel)
            target = base.joinpath(*parts)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        if not base.is_dir():
            raise HTTPException(status_code=400, detail="Destination is not a folder")
        try:
            real_parent = target.parent
            while not real_parent.exists():
                real_parent = real_parent.parent
            resolve_inside_home(str(real_parent))  # symlinks must not lead outside
        except ValueError as exc:
            raise _bad(exc, 403)
        if inside_git_dir(target):
            raise _forbid("Nothing can be written inside .git")
        if target.exists() or target.is_symlink():
            raise HTTPException(status_code=409, detail=f"“{parts[-1]}” already exists")
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="File is too large (over 50 MB)"
            )
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413, detail="File is too large (over 50 MB)"
                )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(target, bytes(data))
        except PermissionError:
            raise HTTPException(status_code=403, detail="Folder is not writable")
        journal.log("fichier", f"Importé : {target}")
        return {"path": str(target), "size": len(data)}

    @router.post("/v1/workspace/upload-dir")
    async def workspace_upload_dir(
        request: Request, dir: str, rel: str
    ) -> dict[str, Any]:
        """Creates an (empty) folder ``dir/rel``; an existing folder is fine."""
        guard(request)
        try:
            base = resolve_inside_home(dir)
            parts = check_relative(rel)
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)
        target = base.joinpath(*parts)
        try:
            resolve_inside_home(str(base))
            if inside_git_dir(target):
                raise _forbid("Nothing can be created inside .git")
            target.mkdir(parents=True, exist_ok=True)
            resolve_inside_home(str(target))
        except ValueError as exc:
            raise _bad(exc, 403)
        except (FileExistsError, NotADirectoryError):
            raise HTTPException(status_code=409, detail="A file is in the way")
        except PermissionError:
            raise HTTPException(status_code=403, detail="Folder is not writable")
        return {"path": str(target)}

    confirmations = Confirmations()

    def _plan(action: str, path: str, new_name: str = ""):
        try:
            return plan_action(action, path, new_name)
        except PermissionError as exc:
            raise _forbid(str(exc))
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise _bad(exc, 403 if "inside" in str(exc) else 400)

    @router.post("/v1/workspace/prepare")
    async def workspace_prepare(request: Request, body: PrepareBody) -> dict[str, Any]:
        """Check a rename/delete and say what it does; returns the one-shot token."""
        guard(request)
        if body.action not in ("delete", "rename"):
            raise HTTPException(
                status_code=400, detail="Action must be delete or rename"
            )
        target, _dest, summary = _plan(body.action, body.path, body.new_name)
        token = confirmations.issue(
            body.action, str(target), summary.get("new_name", "")
        )
        return {"token": token, "expires_in": int(CONFIRM_TTL), "summary": summary}

    @router.post("/v1/workspace/rename")
    async def workspace_rename(request: Request, body: RenameBody) -> dict[str, Any]:
        guard(request)
        target, dest, _summary = _plan("rename", body.path, body.new_name)
        if not confirmations.consume(
            body.token, "rename", str(target), check_name(body.new_name)
        ):
            raise _forbid("This rename was not confirmed (or the confirmation expired)")
        assert dest is not None
        try:
            os.rename(target, dest)
        except PermissionError:
            raise HTTPException(status_code=403, detail="Not allowed to rename this")
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Rename failed ({exc.strerror})"
            )
        journal.log("fichier", f"Renommé : {target} → {dest.name}")
        return {"path": str(dest)}

    @router.post("/v1/workspace/delete")
    async def workspace_delete(request: Request, body: DeleteBody) -> dict[str, Any]:
        """Moves to ~/.jarvis-trash (recoverable); never removes for good."""
        guard(request)
        target, _dest, _summary = _plan("delete", body.path)
        if not confirmations.consume(body.token, "delete", str(target)):
            raise _forbid(
                "This deletion was not confirmed (or the confirmation expired)"
            )
        try:
            moved = await asyncio.to_thread(move_to_trash, str(target))
        except ValueError as exc:
            raise _bad(exc, 403)
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Delete failed ({exc.strerror})"
            )
        journal.log("fichier", f"Supprimé (corbeille) : {target}")
        return {"moved_to": moved["moved_to"]}

    return router
