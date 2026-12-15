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
import csv
import fcntl
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from openjarvis.server import xlsx

TYPES = {
    "html": "html",
    "markdown": "md",
    "csv": "csv",
    "json": "json",
    "sheets": "json",
}
MAX_BYTES = 2_000_000  # per version, as UTF-8
MAX_ARTIFACTS = 200
MAX_VERSIONS = 20
MAX_TITLE = 120
MAX_SHEETS = 20
MAX_ROWS = 5000
MAX_COLS = 100
MAX_CELL = 2000
IMPORT_EXTENSIONS = (".xlsx", ".csv")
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
    if kind == "sheets":
        _check_sheets(content)
    return content


def _check_sheets(content: str) -> None:
    """``{"sheets": [{"name", "columns": [str], "rows": [[str]]}]}`` within the caps."""
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise ArtifactError(f"The content is not valid JSON: {exc}") from None
    sheets = data.get("sheets") if isinstance(data, dict) else None
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= MAX_SHEETS:
        raise ArtifactError(
            f'Expected {{"sheets": [...]}} with 1 to {MAX_SHEETS} sheets.'
        )
    for sheet in sheets:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("name"), str):
            raise ArtifactError("Each sheet needs a text name.")
        columns, rows = sheet.get("columns"), sheet.get("rows")
        if not isinstance(columns, list) or not all(
            isinstance(c, str) for c in columns
        ):
            raise ArtifactError(
                f"Sheet {sheet['name']!r}: columns must be a list of text."
            )
        if len(columns) > MAX_COLS:
            raise ArtifactError(f"Sheet {sheet['name']!r}: at most {MAX_COLS} columns.")
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise ArtifactError(f"Sheet {sheet['name']!r}: at most {MAX_ROWS} rows.")
        for row in rows:
            if (
                not isinstance(row, list)
                or len(row) > MAX_COLS
                or not all(isinstance(c, str) and len(c) <= MAX_CELL for c in row)
            ):
                raise ArtifactError(
                    f"Sheet {sheet['name']!r}: rows are lists of text "
                    f"(at most {MAX_COLS} cells of {MAX_CELL} characters)."
                )
        pre = sheet.get("preamble", [])
        if not isinstance(pre, list) or not all(isinstance(x, str) for x in pre):
            raise ArtifactError(
                f"Sheet {sheet['name']!r}: preamble must be a list of text."
            )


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


def _source_file(path: str, repo: Optional[str]) -> Path:
    """The file to import: inside the window's repo, a spreadsheet, a sane size."""
    if not repo:
        raise ArtifactError("Importing a file needs the repo of the window.")
    text = str(path or "").strip()
    if not text:
        raise ArtifactError("A file path is required.")
    if "\x00" in text:
        raise ArtifactError("This file path is not valid.")
    base = Path(repo).resolve()
    raw = Path(text)
    found = (raw if raw.is_absolute() else base / raw).resolve()
    if found != base and base not in found.parents:
        raise ArtifactError("The file must be inside the repo of this window.")
    if found.suffix.lower() not in IMPORT_EXTENSIONS:
        raise ArtifactError(
            f"Only {', '.join(IMPORT_EXTENSIONS)} files can be imported."
        )
    if not found.is_file():
        raise ArtifactError(f"No such file: {raw}")
    # Before reading a single byte: a data export of several GB is a real case.
    if found.stat().st_size > xlsx.MAX_FILE:
        raise ArtifactError(
            f"The file is too large (at most {xlsx.MAX_FILE // 1_000_000} MB)."
        )
    return found


def _csv_sheet(found: Path) -> dict[str, Any]:
    with found.open("rb") as handle:
        raw = handle.read(xlsx.MAX_FILE + 1)  # never more, even if the file grows
    if len(raw) > xlsx.MAX_FILE:
        raise ArtifactError(
            f"The file is too large (at most {xlsx.MAX_FILE // 1_000_000} MB)."
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    first = text.split("\n", 1)[0]
    sep = max((",", ";", "\t"), key=first.count)
    try:
        rows = [
            [cell[:MAX_CELL] for cell in row[:MAX_COLS]]
            for row in csv.reader(io.StringIO(text), delimiter=sep)
            if any(c.strip() for c in row)
        ]
    except csv.Error as exc:
        raise ArtifactError(f"This CSV cannot be read: {exc}.") from None
    head = rows[0] if rows else []
    body = rows[1:]
    return {
        "name": found.stem[:31] or "Sheet",
        "preamble": [],
        "columns": head,
        "rows": body[:MAX_ROWS],
        "total_rows": len(body),
        "truncated": len(body) > MAX_ROWS,
    }


def _fit(sheets: list[dict[str, Any]]) -> tuple[str, bool]:
    """The sheets as one version's content: rows are dropped (and said so) if needed."""
    limit = max(len(s["rows"]) for s in sheets) if sheets else 0
    cut = False
    while True:
        shown = []
        for sheet in sheets:
            rows = sheet["rows"][:limit]
            shown.append(
                {
                    **sheet,
                    "rows": rows,
                    "truncated": bool(sheet.get("truncated"))
                    or len(rows) < len(sheet["rows"]),
                }
            )
        text = json.dumps({"sheets": shown}, ensure_ascii=False)
        if len(text.encode("utf-8")) <= MAX_BYTES or limit <= 20:
            return text, cut or any(s["truncated"] for s in shown)
        limit = max(20, limit // 2)
        cut = True


def import_file(
    title: str, path: str, *, repo: Optional[str], window: Optional[str] = None
) -> dict[str, Any]:
    """Make an artifact of a spreadsheet or CSV of the window repo (a table per sheet).

    Read only: no macro runs, a formula shows the value Excel stored. The result
    says whether rows or columns were left out.
    """
    found = _source_file(path, repo)
    try:
        if found.suffix.lower() == ".csv":
            sheets = [_csv_sheet(found)]
        else:
            sheets = xlsx.read_workbook(
                found,
                max_sheets=MAX_SHEETS,
                max_rows=MAX_ROWS,
                max_cols=MAX_COLS,
                max_cell=MAX_CELL,
            )
    except xlsx.XlsxError as exc:
        raise ArtifactError(str(exc)) from None
    if not sheets:
        raise ArtifactError("This file has no sheet.")
    text, truncated = _fit(sheets)
    made = create(title, "sheets", text, repo=repo, window=window)
    made["sheets"] = [s["name"] for s in sheets]
    made["truncated"] = truncated
    if truncated:
        made["note"] = (
            "Some rows or columns were left out (limits: "
            f"{MAX_ROWS} rows, {MAX_COLS} columns, {MAX_BYTES // 1_000_000} MB; "
            "a very large sheet is read only in part)."
        )
    return made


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
