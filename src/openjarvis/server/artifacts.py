"""Artifacts: pages and tables a Claude Code window makes for its owner.

The ``Artifact`` tool of ``claude`` is a hosted feature that is switched off here,
so the app has its own: a window calls the tools of ``artifacts_mcp`` and the
result is kept **on this machine**, in ``<config dir>/artifacts/<id>/``:

    meta.json      title, type, repo, window, dates, current version
    v1.html ...    one file per version (the newest 20 are kept)

Nothing leaves the machine here. How an artifact is shown (sandboxed iframe) and
how it is shared (an owner-approved action) are other layers on top of this one.
This module is the only place that writes the store, and it enforces the limits.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

TYPES = {"html": "html", "markdown": "md", "csv": "csv", "json": "json"}
MAX_BYTES = 2_000_000  # per version, as UTF-8
MAX_ARTIFACTS = 200
MAX_VERSIONS = 20
MAX_TITLE = 120
ID_RE = re.compile(r"^a-[0-9a-f]{12}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ArtifactError(Exception):
    """A refused request, with a reason fit to show to the window."""


def config_dir() -> Path:
    home = os.environ.get("OPENJARVIS_HOME")
    return Path(home) if home else Path.home() / ".openjarvis"


def root() -> Path:
    return config_dir() / "artifacts"


@contextlib.contextmanager
def _locked():
    """One writer at a time, across processes (the windows and the app).

    Without it two updates of the same artifact both read version N and both write
    N+1: one is lost without a trace, and the count of artifacts can pass its cap.
    """
    base = root()
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _dir(artifact_id: str) -> Path:
    if not isinstance(artifact_id, str) or not ID_RE.fullmatch(artifact_id):
        raise ArtifactError("Unknown artifact id.")
    return root() / artifact_id


def _clean_title(title: Any) -> str:
    text = _CONTROL.sub(" ", str(title or "")).strip()
    if not text:
        raise ArtifactError("A title is required.")
    return text[:MAX_TITLE]


def _check_content(kind: str, content: Any) -> str:
    if not isinstance(content, str) or not content.strip():
        raise ArtifactError("The content is empty.")
    if "\x00" in content:
        raise ArtifactError("The content has a NUL character: text only.")
    if len(content.encode("utf-8")) > MAX_BYTES:
        raise ArtifactError(
            f"The content is too large (at most {MAX_BYTES // 1_000_000} MB)."
        )
    if kind == "json":
        try:
            json.loads(content)
        except ValueError as exc:
            raise ArtifactError(f"The content is not valid JSON: {exc}") from None
    return content


def _write_atomic(path: Path, text: str) -> None:
    # A name of its own for each writer: two of them must never share a temp file.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_meta(artifact_id: str) -> dict[str, Any]:
    try:
        meta = json.loads((_dir(artifact_id) / "meta.json").read_text("utf-8"))
    except (OSError, ValueError):
        raise ArtifactError("Unknown artifact id.") from None
    if not isinstance(meta, dict):
        raise ArtifactError("Unknown artifact id.")
    return meta


def _file(artifact_id: str, kind: str, version: int) -> Path:
    return _dir(artifact_id) / f"v{version}.{TYPES[kind]}"


def _public(meta: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "title",
        "type",
        "repo",
        "window",
        "created_at",
        "updated_at",
        "version",
        "versions",
        "size",
    )
    return {k: meta.get(k) for k in keys}


def create(
    title: str,
    kind: str,
    content: str,
    *,
    repo: Optional[str] = None,
    window: Optional[str] = None,
) -> dict[str, Any]:
    if kind not in TYPES:
        raise ArtifactError(f"Unknown type {kind!r}. Use one of: {', '.join(TYPES)}.")
    clean = _clean_title(title)
    text = _check_content(kind, content)
    with _locked():
        base = root()
        if sum(1 for p in base.iterdir() if ID_RE.fullmatch(p.name)) >= MAX_ARTIFACTS:
            raise ArtifactError(
                f"Too many artifacts (at most {MAX_ARTIFACTS}). Update an existing one."
            )
        artifact_id = f"a-{secrets.token_hex(6)}"
        folder = _dir(artifact_id)
        folder.mkdir()
        now = time.time()
        meta = {
            "id": artifact_id,
            "title": clean,
            "type": kind,
            "repo": repo or None,
            "window": window or None,
            "created_at": now,
            "updated_at": now,
            "version": 1,
            "versions": [1],
            "size": len(text.encode("utf-8")),
        }
        _write_atomic(_file(artifact_id, kind, 1), text)
        _write_atomic(folder / "meta.json", json.dumps(meta))
    return _public(meta)


def update(
    artifact_id: str, content: str, title: Optional[str] = None
) -> dict[str, Any]:
    with _locked():
        meta = _read_meta(artifact_id)
        kind = str(meta.get("type"))
        if kind not in TYPES:
            raise ArtifactError("Unknown artifact id.")
        text = _check_content(kind, content)
        version = int(meta.get("version") or 0) + 1
        _write_atomic(_file(artifact_id, kind, version), text)
        versions = [int(v) for v in meta.get("versions") or []] + [version]
        meta.update(
            title=_clean_title(title) if title else meta.get("title"),
            updated_at=time.time(),
            version=version,
            versions=versions[-MAX_VERSIONS:],
            size=len(text.encode("utf-8")),
        )
        # The meta is written first: a stop in between leaves spare files, never a
        # meta that points to files that are gone.
        _write_atomic(_dir(artifact_id) / "meta.json", json.dumps(meta))
        for old in versions[:-MAX_VERSIONS]:
            _file(artifact_id, kind, old).unlink(missing_ok=True)
    return _public(meta)


def list_all() -> list[dict[str, Any]]:
    base = root()
    if not base.is_dir():
        return []
    found = []
    for path in base.iterdir():
        if not ID_RE.fullmatch(path.name):
            continue
        try:
            found.append(_public(_read_meta(path.name)))
        except ArtifactError:
            continue
    return sorted(found, key=lambda m: m.get("updated_at") or 0, reverse=True)


def read(artifact_id: str, version: Optional[int] = None) -> dict[str, Any]:
    meta = _read_meta(artifact_id)
    kind = str(meta.get("type"))
    versions = [int(v) for v in meta.get("versions") or []]
    wanted = int(version) if version is not None else int(meta.get("version") or 0)
    if kind not in TYPES or wanted not in versions:
        raise ArtifactError(f"No such version (available: {versions}).")
    try:
        content = _file(artifact_id, kind, wanted).read_text("utf-8")
    except OSError:
        raise ArtifactError("This version is missing on disk.") from None
    return {**_public(meta), "shown_version": wanted, "content": content}


def purge_for_tests(artifact_id: str) -> None:  # pragma: no cover - test helper
    shutil.rmtree(_dir(artifact_id), ignore_errors=True)
