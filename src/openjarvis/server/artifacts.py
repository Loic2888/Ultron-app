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
import html as htmllib
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import unicodedata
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
FOLDER_RE = re.compile(r"^f-[0-9a-f]{8}$")
MAX_FOLDERS = 50
MAX_FOLDER_NAME = 60
TRASH_DIR = ".jarvis-trash"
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
    shown = {k: meta.get(k) for k in keys}
    folder = meta.get("folder")
    shown["folder"] = (
        folder if isinstance(folder, str) and FOLDER_RE.match(folder) else None
    )
    drive = meta.get("drive")
    shown["drive"] = drive if isinstance(drive, list) else []
    return shown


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


# ---- folders and trash: tidying up by hand (the windows never touch these) ----------


def _folders_path() -> Path:
    return root() / ".folders.json"


def _read_folders() -> list[dict[str, Any]]:
    try:
        data = json.loads(_folders_path().read_text("utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("folders") if isinstance(data, dict) else None
    return [
        {
            "id": f["id"],
            "name": str(f.get("name") or ""),
            "created_at": f.get("created_at"),
        }
        for f in items or []
        if isinstance(f, dict)
        and isinstance(f.get("id"), str)
        and FOLDER_RE.match(f["id"])
    ]


def _write_folders(folders: list[dict[str, Any]]) -> None:
    _write_atomic(_folders_path(), json.dumps({"folders": folders}))


def _clean_folder_name(name: Any) -> str:
    # NFC: "é" typed as one character or as e + accent is the same folder name
    text = unicodedata.normalize("NFC", str(name or ""))
    text = " ".join(_CONTROL.sub(" ", text).split())[:MAX_FOLDER_NAME]
    if not text:
        raise ArtifactError("A folder needs a name.")
    return text


def list_folders() -> list[dict[str, Any]]:
    return _read_folders()


def create_folder(name: str) -> dict[str, Any]:
    clean = _clean_folder_name(name)
    with _locked():
        folders = _read_folders()
        if len(folders) >= MAX_FOLDERS:
            raise ArtifactError(f"Too many folders (at most {MAX_FOLDERS}).")
        if any(f["name"].casefold() == clean.casefold() for f in folders):
            raise ArtifactError("A folder with this name already exists.")
        folder = {
            "id": f"f-{secrets.token_hex(4)}",
            "name": clean,
            "created_at": time.time(),
        }
        _write_folders(folders + [folder])
    return folder


def rename_folder(folder_id: str, name: str) -> dict[str, Any]:
    clean = _clean_folder_name(name)
    with _locked():
        folders = _read_folders()
        found = next((f for f in folders if f["id"] == folder_id), None)
        if found is None:
            raise ArtifactError("Unknown folder.")
        if any(
            f["id"] != folder_id and f["name"].casefold() == clean.casefold()
            for f in folders
        ):
            raise ArtifactError("A folder with this name already exists.")
        found["name"] = clean
        _write_folders(folders)
    return found


def delete_folder(folder_id: str) -> int:
    """Remove a folder; its artifacts go back to the top (none is deleted)."""
    moved = 0
    with _locked():
        folders = _read_folders()
        if not any(f["id"] == folder_id for f in folders):
            raise ArtifactError("Unknown folder.")
        _write_folders([f for f in folders if f["id"] != folder_id])
        for path in root().iterdir():
            if not ID_RE.fullmatch(path.name):
                continue
            try:
                meta = _read_meta(path.name)
            except ArtifactError:
                continue
            if meta.get("folder") == folder_id:
                meta["folder"] = None
                _write_atomic(path / "meta.json", json.dumps(meta))
                moved += 1
    return moved


def set_folder(artifact_id: str, folder_id: Optional[str]) -> dict[str, Any]:
    with _locked():
        meta = _read_meta(artifact_id)
        if folder_id is not None and not any(
            f["id"] == folder_id for f in _read_folders()
        ):
            raise ArtifactError("Unknown folder.")
        meta["folder"] = folder_id
        _write_atomic(_dir(artifact_id) / "meta.json", json.dumps(meta))
    return _public(meta)


def trash(artifact_id: str) -> str:
    """Move an artifact to ~/.jarvis-trash (recoverable), never remove it for good."""
    with _locked():
        _read_meta(artifact_id)  # unknown id: refused
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        target = Path.home() / TRASH_DIR / f"{stamp}-artifact-{artifact_id}"
        n = 1
        while target.exists():
            n += 1
            target = target.with_name(f"{stamp}-{n}-artifact-{artifact_id}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(_dir(artifact_id)), str(target))
    return str(target)


def purge_for_tests(artifact_id: str) -> None:  # pragma: no cover - test helper
    shutil.rmtree(_dir(artifact_id), ignore_errors=True)


# ---- export ------------------------------------------------------------------------

#: What each type can be downloaded as. The page of an HTML artifact is already one
#: self-contained file (it may not load anything from outside), markdown stays text.
EXPORTS: dict[str, tuple[str, ...]] = {
    "html": ("html",),
    "markdown": ("md",),
    "csv": ("csv", "xlsx"),
    "json": ("json", "xlsx"),
    "sheets": ("xlsx", "csv"),
}
MIME = {
    "html": "text/html; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


#: The policy that goes in front of an HTML artifact, in the app and in a download.
#: Same text as `ARTIFACT_CSP` in `frontend/.../artifactModel.ts` (a test checks).
ARTIFACT_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; font-src data:; media-src data:"
)


def protected_html(html: str) -> str:
    """A page with our doctype and policy first, so it loads nothing from outside.

    This is the document shown in the app, inside a sandboxed frame of the app.
    """
    return (
        '<!doctype html><meta http-equiv="Content-Security-Policy" '
        f'content="{ARTIFACT_CSP}">{html}'
    )


def standalone_html(html: str) -> str:
    """The page as a file to open or to put on Drive: the page inside a sandboxed frame.

    A policy in a ``<meta>`` stops what a page *loads*, not a page that sends itself
    elsewhere (``location=...``, ``<meta refresh>``): in the app the frame around it
    does that, so a file brings its own frame. The frame has ``allow-scripts`` only:
    no top navigation, no same origin, no forms, no popups. The wrapper has no
    script of its own; the page is inside ``srcdoc``, escaped.
    """
    inner = htmllib.escape(protected_html(html), quote=True)
    return (
        '<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{ARTIFACT_CSP}">'
        "<style>html,body,iframe{margin:0;border:0;width:100%;height:100%}</style>"
        '<iframe sandbox="allow-scripts" referrerpolicy="no-referrer" '
        f'srcdoc="{inner}"></iframe>'
    )


_SECRET_HEADER = re.compile(
    r"(?i)pass(?:word|wd)?\b|mot\s*de\s*passe|\bmdp\b|secret|token|api[\s_-]*key|"
    r"cl[ée]\s*(?:api|secr)"
)


def secret_columns(art: dict[str, Any]) -> list[str]:
    """Names of the table columns that look like passwords or keys and hold values."""
    if art["type"] not in ("csv", "json", "sheets"):
        return []
    try:
        sheets = sheets_of(art)
    except (ArtifactError, ValueError):
        return []
    found: list[str] = []
    for sheet in sheets:
        for i, name in enumerate(sheet["columns"]):
            if not _SECRET_HEADER.search(name):
                continue
            if any(len(r) > i and str(r[i]).strip() for r in sheet["rows"]):
                found.append(name)
    return found


def file_stem(title: str) -> str:
    """A title as a safe file name (letters, digits, dot, dash; 80 characters)."""
    stem = re.sub(r"[^\w.-]+", "-", title.strip(), flags=re.UNICODE).strip("-.")
    return stem[:80] or "artifact"


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)?%?")


def csv_cell(value: Any) -> str:
    """A cell as a CSV file may carry it: never something a spreadsheet would run.

    Excel and Sheets calculate a cell that starts with ``=``, ``+``, ``-`` or ``@``
    when a CSV is opened (``=HYPERLINK(...)``, ``=cmd|...``). Such a cell gets a
    leading quote, which is the usual remedy; a plain number (``-12``, ``+3,5``) is
    left as it is.
    """
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_START) and not _NUMBER.fullmatch(text.strip()):
        return "'" + text
    return text


def _csv_text(columns: list[str], rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([csv_cell(c) for c in columns])
    writer.writerows([[csv_cell(c) for c in row] for row in rows])
    return out.getvalue()


def safe_csv(text: str) -> str:
    """A CSV text with every cell made safe, keeping its separator."""
    first = text.split("\n", 1)[0]
    sep = max((",", ";", "\t"), key=first.count)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=sep, lineterminator="\r\n")
    try:
        for row in csv.reader(io.StringIO(text), delimiter=sep):
            writer.writerow([csv_cell(c) for c in row])
    except csv.Error as exc:
        raise ArtifactError(f"This CSV cannot be read: {exc}.") from None
    return out.getvalue()


def sheets_of(art: dict[str, Any]) -> list[dict[str, Any]]:
    """The artifact as sheets ``{name, columns, rows}`` (csv, json list, sheets)."""
    kind, content = art["type"], art["content"]
    if kind == "sheets":
        return json.loads(content)["sheets"]
    if kind == "csv":
        rows = [
            r for r in csv.reader(io.StringIO(content)) if any(c.strip() for c in r)
        ]
        if not rows:
            raise ArtifactError("This CSV is empty.")
        return [{"name": art["title"][:31], "columns": rows[0], "rows": rows[1:]}]
    if kind == "json":
        data = json.loads(content)
        ok = isinstance(data, list) and data and all(isinstance(r, dict) for r in data)
        if not ok:
            raise ArtifactError("Only a JSON list of objects can become a table.")
        columns: list[str] = []
        for record in data:
            columns += [k for k in record if k not in columns]

        def shown(v: Any) -> str:
            if v is None:
                return ""
            return (
                json.dumps(v, ensure_ascii=False)
                if isinstance(v, (dict, list))
                else str(v)
            )

        rows = [[shown(r.get(c)) for c in columns] for r in data]
        return [{"name": art["title"][:31], "columns": columns, "rows": rows}]
    raise ArtifactError("This type has no table.")


def export(
    artifact_id: str,
    fmt: str,
    version: Optional[int] = None,
    sheet: Optional[int] = None,
) -> tuple[bytes, str, str]:
    """``(file bytes, file name, media type)`` of an artifact in one of its formats."""
    art = read(artifact_id, version)
    kind = art["type"]
    if fmt not in EXPORTS.get(kind, ()):
        raise ArtifactError(
            f"A {kind} artifact can be exported as: {', '.join(EXPORTS.get(kind, ()))}."
        )
    name = f"{file_stem(art['title'])}.{fmt}"
    if kind == "html":
        return standalone_html(art["content"]).encode("utf-8"), name, MIME[fmt]
    if kind == "csv" and fmt == "csv":
        return safe_csv(art["content"]).encode("utf-8"), name, MIME["csv"]
    if kind == "markdown" or kind == fmt:
        return art["content"].encode("utf-8"), name, MIME[fmt]
    sheets = sheets_of(art)
    if fmt == "csv":
        index = 0 if sheet is None else sheet
        if not 0 <= index < len(sheets):
            raise ArtifactError(f"No such sheet (0 to {len(sheets) - 1}).")
        chosen = sheets[index]
        if len(sheets) > 1:
            name = f"{file_stem(art['title'])}-{file_stem(chosen['name'])}.csv"
        # A BOM so that Excel reads the accents right.
        text = "\ufeff" + _csv_text(chosen["columns"], chosen["rows"])
        return text.encode("utf-8"), name, MIME["csv"]
    # The title lines found above a table go back above it.
    book = []
    for sh in sheets:
        pre = [line for line in sh.get("preamble") or [] if isinstance(line, str)]
        if pre:
            sh = {
                **sh,
                "columns": [pre[0]],
                "rows": [[line] for line in pre[1:]] + [sh["columns"]] + sh["rows"],
            }
        book.append(sh)
    try:
        return xlsx.write_workbook(book), name, MIME["xlsx"]
    except xlsx.XlsxError as exc:
        raise ArtifactError(str(exc)) from None
