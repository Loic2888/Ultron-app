# ruff: noqa: E501  (the XML of the writer is long literal text)
"""Read and write ``.xlsx`` files with the standard library only.

Why not a library: a spreadsheet may come from anywhere, and nothing here needs
more than the cell values. Reading never runs anything (no macro, no formula:
the value Excel last stored is read), refuses a file that unzips to more than
``MAX_UNZIPPED`` bytes (zip bombs) and any XML part that declares entities
(``<!DOCTYPE``/``<!ENTITY``: entity expansion). Writing makes a plain workbook
(text and numbers, one worksheet per sheet).
"""

from __future__ import annotations

import datetime as _dt
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Optional
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

MAX_UNZIPPED = 60_000_000
MAX_FILE = 20_000_000
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_EPOCH = _dt.datetime(1899, 12, 30)
# Built-in number formats that are dates or times.
_BUILTIN_DATE = set(range(14, 23)) | set(range(45, 48))
_DATE_TOKENS = re.compile(r"(?<![\\_*\[])[ymdhs]", re.IGNORECASE)


class XlsxError(Exception):
    """A file that cannot be read, with a reason fit to show."""


def _parse(zf: zipfile.ZipFile, name: str) -> Optional[ET.Element]:
    try:
        raw = zf.read(name)
    except KeyError:
        return None
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in raw[:20000].lower():
        raise XlsxError("This file declares XML entities: refused.")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise XlsxError(f"{name} is not valid XML.") from None


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref.upper())
    if not letters:
        return 0
    n = 0
    for ch in letters.group(0):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _date_styles(zf: zipfile.ZipFile) -> set[int]:
    """Indexes of the cell styles whose number format is a date or a time."""
    root = _parse(zf, "xl/styles.xml")
    if root is None:
        return set()
    custom: dict[int, str] = {}
    for fmt in root.iter(f"{NS}numFmt"):
        try:
            custom[int(fmt.get("numFmtId", ""))] = fmt.get("formatCode", "")
        except ValueError:
            continue
    out: set[int] = set()
    xfs = root.find(f"{NS}cellXfs")
    for i, xf in enumerate(xfs if xfs is not None else []):
        try:
            fid = int(xf.get("numFmtId", "0"))
        except ValueError:
            continue
        code = re.sub(r'"[^"]*"', "", custom.get(fid, ""))
        if fid in _BUILTIN_DATE or (fid in custom and _DATE_TOKENS.search(code)):
            out.add(i)
    return out


def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    root = _parse(zf, "xl/sharedStrings.xml")
    if root is None:
        return []
    return ["".join(t.text or "" for t in si.iter(f"{NS}t")) for si in root]


def _number(text: str) -> str:
    try:
        value = float(text)
    except ValueError:
        return text
    return str(int(value)) if value == int(value) and abs(value) < 1e15 else repr(value)


def _date(text: str) -> str:
    try:
        moment = _EPOCH + _dt.timedelta(days=float(text))
    except (ValueError, OverflowError):
        return text
    if moment.hour == moment.minute == moment.second == 0:
        return moment.strftime("%Y-%m-%d")
    return moment.strftime("%Y-%m-%d %H:%M")


def _sheet_files(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(name, path inside the zip) of each worksheet, in workbook order."""
    book = _parse(zf, "xl/workbook.xml")
    rels = _parse(zf, "xl/_rels/workbook.xml.rels")
    if book is None or rels is None:
        raise XlsxError("This is not a spreadsheet (no workbook found).")
    targets = {
        r.get("Id"): r.get("Target", "") for r in rels.iter(f"{PKG_REL}Relationship")
    }
    sheets = []
    for sheet in book.iter(f"{NS}sheet"):
        target = targets.get(sheet.get(f"{REL_NS}id"), "")
        path = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        sheets.append((sheet.get("name") or f"Sheet{len(sheets) + 1}", path))
    return sheets


def read_workbook(
    source: str | Path | bytes,
    *,
    max_sheets: int,
    max_rows: int,
    max_cols: int,
    max_cell: int,
) -> list[dict[str, Any]]:
    """Each sheet as ``{name, preamble, columns, rows, total_rows, truncated}``.

    Cells are text. The header is the first row with at least two filled cells;
    the rows above it (a title, a subtitle) come back as ``preamble`` lines.
    Rows and columns past the caps are dropped and ``truncated`` says so;
    ``total_rows`` counts what was there.
    """
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    if len(data) > MAX_FILE:
        raise XlsxError(f"The file is too large (at most {MAX_FILE // 1_000_000} MB).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise XlsxError("This is not an .xlsx file (not a valid zip).") from None
    with zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_UNZIPPED:
            raise XlsxError("The file unzips to too much data: refused.")
        strings = _shared_strings(zf)
        dates = _date_styles(zf)
        sheets = _sheet_files(zf)
        if len(sheets) > max_sheets:
            raise XlsxError(f"Too many sheets ({len(sheets)}, at most {max_sheets}).")
        out = []
        for name, path in sheets:
            root = _parse(zf, path)
            if root is None:
                continue
            grid: list[list[str]] = []
            for row in root.iter(f"{NS}row"):
                cells: dict[int, str] = {}
                for c in row.iter(f"{NS}c"):
                    idx = _col_index(c.get("r", "A1"))
                    if idx >= max_cols:
                        continue
                    kind = c.get("t")
                    v = c.find(f"{NS}v")
                    if kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{NS}t"))
                    elif v is None or v.text is None:
                        # A formula Excel never calculated: show the formula itself.
                        f = c.find(f"{NS}f")
                        if f is None or not (f.text or "").strip():
                            continue
                        text = "=" + f.text.strip()
                    elif kind == "s":
                        try:
                            text = strings[int(v.text)]
                        except (ValueError, IndexError):
                            text = ""
                    elif kind == "b":
                        text = "TRUE" if v.text.strip() == "1" else "FALSE"
                    elif kind in ("str", "e"):
                        text = v.text
                    elif int(c.get("s", "0") or 0) in dates:
                        text = _date(v.text)
                    else:
                        text = _number(v.text)
                    cells[idx] = text[:max_cell]
                if cells:
                    width = max(cells) + 1
                    grid.append([cells.get(i, "") for i in range(width)])
            filled = lambda row: sum(1 for x in row if x.strip())  # noqa: E731
            head = next((i for i, r in enumerate(grid) if filled(r) >= 2), 0)
            preamble = [
                " · ".join(x for x in r if x.strip()) for r in grid[:head] if filled(r)
            ]
            grid = grid[head:]
            if not grid:
                out.append(
                    {
                        "name": name,
                        "preamble": preamble,
                        "columns": [],
                        "rows": [],
                        "total_rows": 0,
                        "truncated": False,
                    }
                )
                continue
            width = min(max(len(r) for r in grid), max_cols)
            grid = [(r + [""] * (width - len(r)))[:width] for r in grid]
            body = grid[1:]
            out.append(
                {
                    "name": name,
                    "preamble": preamble,
                    "columns": grid[0],
                    "rows": body[:max_rows],
                    "total_rows": len(body),
                    "truncated": len(body) > max_rows,
                }
            )
        return out


# ---- writing --------------------------------------------------------------------


def _col_name(i: int) -> str:
    name = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        name = chr(65 + rem) + name
    return name


_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _cell(ref: str, value: Any, header: bool = False) -> str:
    text = _XML_BAD.sub("", "" if value is None else str(value))
    if text == "":
        return ""
    style = ' s="1"' if header else ""
    if (
        not header
        and re.fullmatch(r"-?\d{1,15}(\.\d{1,15})?", text)
        and not re.match(r"-?0\d", text)
    ):
        return f'<c r="{ref}"{style}><v>{text}</v></c>'
    body = f'<t xml:space="preserve">{escape(text)}</t>'
    return f'<c r="{ref}"{style} t="inlineStr"><is>{body}</is></c>'


def _safe_sheet_name(name: str, used: set[str]) -> str:
    clean = re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:31] or "Sheet"
    candidate, n = clean, 2
    while candidate.lower() in used:
        suffix = f" ({n})"
        candidate = clean[: 31 - len(suffix)] + suffix
        n += 1
    used.add(candidate.lower())
    return candidate


def write_workbook(sheets: list[dict[str, Any]]) -> bytes:
    """A plain ``.xlsx`` with one worksheet per ``{name, columns, rows}``."""
    if not sheets:
        raise XlsxError("Nothing to write.")
    used: set[str] = set()
    names = [_safe_sheet_name(str(s.get("name") or "Sheet"), used) for s in sheets]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        n = len(sheets)
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                for i in range(1, n + 1)
            )
            + "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            + "".join(
                f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
                for i, name in enumerate(names, 1)
            )
            + "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(
                f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, n + 1)
            )
            + f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
            "</styleSheet>",
        )
        for i, sheet in enumerate(sheets, 1):
            rows = [sheet.get("columns") or []] + list(sheet.get("rows") or [])
            xml = [
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            ]
            for r, row in enumerate(rows, 1):
                cells = "".join(
                    _cell(f"{_col_name(c)}{r}", v, header=(r == 1))
                    for c, v in enumerate(row)
                )
                xml.append(f'<row r="{r}">{cells}</row>')
            xml.append("</sheetData></worksheet>")
            zf.writestr(f"xl/worksheets/sheet{i}.xml", "".join(xml))
    return buf.getvalue()
