# ruff: noqa: E501  (the XML of the writer is long literal text)
"""Read and write ``.xlsx`` files with the standard library only.

Why not a library: a spreadsheet may come from anywhere, and nothing here needs
more than the cell values. Reading never runs anything (no macro, no formula:
the value Excel last stored is read), refuses a file that unzips to more than
``MAX_UNZIPPED`` bytes (counted while reading, whatever the zip header says) and
any XML part that declares a DOCTYPE or an entity (checked by the parser itself,
over the whole part). A sheet is read as a stream, row by row: its size in memory
does not depend on the size of the sheet. Writing makes a plain workbook (text and
numbers, one worksheet per sheet).
"""

from __future__ import annotations

import datetime as _dt
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Optional
from xml.parsers import expat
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


MAX_SHARED_CHARS = 40_000_000  # all the shared text of a workbook, once clipped
MAX_SCAN_ROWS = 200_000  # a sheet is not read further: the rest is only said to exist
MAX_SCAN_CELLS = 500_000  # bounds the time: a few seconds at the worst
# XML elements read from one sheet before it is cut short (about 7 microseconds each).
MAX_SHEET_ELEMENTS = 1_500_000
MAX_SST_ELEMENTS = 3_000_000  # shared strings (one `si` plus its runs, per string)
MAX_SMALL_ELEMENTS = 200_000  # workbook, styles and relations
# The only elements a parent keeps: everything else is seen as an event, used and
# dropped, so what a part holds in memory does not grow with the size of the part.
CELL_PARTS = frozenset({"v", "f", "is", "t", "r"})
# The only elements whose text is read, and how much of it is kept (a text is gathered
# in pieces and joined once: gluing piece to piece again and again is quadratic).
TEXT_TAGS = frozenset({"t", "v", "f"})
MAX_TEXT = 1_000_000
MAX_DEPTH = 64  # a real workbook is about 8 levels deep
PREAMBLE_MAX = 20  # title lines kept above a table
MAX_COL_INDEX = 20_000  # wider than any real sheet; also guards a bad `r="ZZZZZ1"`


class _Budget:
    """Counts what is really unzipped (a zip header can lie about its sizes)."""

    def __init__(self, limit: int) -> None:
        self.left = limit

    def take(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise XlsxError("The file unzips to too much data: refused.")


class _Reader:
    """A zip member read in blocks that all count against the budget."""

    def __init__(self, handle: Any, budget: _Budget) -> None:
        self.handle, self.budget = handle, budget

    def read(self, n: int = -1) -> bytes:
        chunk = self.handle.read(65536 if n is None or n < 0 else min(n, 65536))
        self.budget.take(len(chunk))
        return chunk


def _no_entities(*_args: Any) -> None:
    raise XlsxError("This file declares XML entities or a DOCTYPE: refused.")


class _TooMany(XlsxError):
    """A part holds more elements than we read (a sheet is then simply cut short)."""


class _El:
    """The few things of an XML element this reader needs (tag, attributes, text)."""

    __slots__ = ("tag", "attrib", "text", "children")

    def __init__(self, tag: str, attrib: dict[str, str]) -> None:
        self.tag, self.attrib, self.text = tag, attrib, None
        self.children: list[_El] = []

    def get(self, key: str, default: Any = None) -> Any:
        return self.attrib.get(key, default)

    def find(self, tag: str) -> Optional["_El"]:
        return next((c for c in self.children if c.tag == tag), None)

    def iter(self, tag: str):
        """The descendants named ``tag``, in document order (a loop: no recursion)."""
        todo = list(reversed(self.children))
        while todo:
            child = todo.pop()
            if child.tag == tag:
                yield child
            todo.extend(reversed(child.children))

    def __iter__(self):
        return iter(self.children)

    def clear(self) -> None:
        self.children = []
        self.text = None


def _qname(name: str) -> str:
    uri, _, local = name.rpartition(" ")
    return f"{{{uri}}}{local}" if uri else local


def _stream(reader: _Reader, attach: Optional[frozenset[str]] = None, limit: int = 0):
    """``("start" | "end", element)`` events of an XML part, read block by block.

    The parser is expat itself, with a handler that refuses any DOCTYPE or entity
    declaration wherever it is in the part. An element is attached to its parent
    only if its local name is in ``attach`` (``None``: all of them), and the part is
    refused (``_TooMany``) past ``limit`` elements: a few bytes of empty tags can
    stand for millions of elements.
    """
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartDoctypeDeclHandler = _no_entities
    parser.EntityDeclHandler = _no_entities
    stack: list[_El] = []
    pieces: list[Optional[list[str]]] = []  # text pieces of each open element, or None
    sizes: list[int] = []
    out: list[tuple[str, _El]] = []
    count = 0

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal count
        count += 1
        if len(stack) >= MAX_DEPTH:
            raise XlsxError("A part of this file is nested too deeply: refused.")
        if limit and count > limit:
            raise _TooMany("This part of the file has too many elements.")
        local = name.rpartition(" ")[2]
        el = _El(_qname(name), {_qname(k): v for k, v in attrs.items()})
        if stack and (attach is None or local in attach):
            stack[-1].children.append(el)
        stack.append(el)
        pieces.append([] if local in TEXT_TAGS else None)
        sizes.append(0)
        out.append(("start", el))

    def end(_name: str) -> None:
        el = stack.pop()
        gathered, _size = pieces.pop(), sizes.pop()
        if gathered:
            el.text = "".join(gathered)[:MAX_TEXT]
        out.append(("end", el))

    def chars(data: str) -> None:
        if pieces and pieces[-1] is not None and sizes[-1] < MAX_TEXT:
            pieces[-1].append(data)
            sizes[-1] += len(data)

    parser.buffer_text = True
    parser.buffer_size = 1 << 16
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    while True:
        chunk = reader.read(65536)
        try:
            parser.Parse(chunk, not chunk)
        except expat.ExpatError:
            raise XlsxError("A part of this file is not valid XML.") from None
        except _TooMany:
            # What was read before the limit is still good: hand it over first.
            yield from out
            raise
        yield from out
        out.clear()
        if not chunk:
            return


def _events(
    zf: zipfile.ZipFile,
    budget: _Budget,
    name: str,
    attach: Optional[frozenset[str]] = None,
    limit: int = MAX_SMALL_ELEMENTS,
):
    """The events of one member, or None if it is missing."""
    try:
        handle = zf.open(name)
    except KeyError:
        return None
    return _stream(_Reader(handle, budget), attach, limit)


def _parse(zf: zipfile.ZipFile, budget: _Budget, name: str) -> Optional[_El]:
    """A small part (workbook, styles, relations) as one tree."""
    stream = _events(zf, budget, name)
    if stream is None:
        return None
    root = None
    for event, elem in stream:
        if event == "end":
            root = elem
    return root


def _until_too_many(stream: Any, hit: list[bool]):
    """The events of a sheet, ending quietly (and saying so) if it has too many."""
    try:
        yield from stream
    except _TooMany:
        hit.append(True)


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref.upper())
    if not letters:
        return 0
    n = 0
    for ch in letters.group(0)[:6]:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _int(text: Optional[str], default: int = 0) -> int:
    try:
        return int(text or default)
    except ValueError:
        return default


def _date_styles(zf: zipfile.ZipFile, budget: _Budget) -> set[int]:
    """Indexes of the cell styles whose number format is a date or a time."""
    root = _parse(zf, budget, "xl/styles.xml")
    if root is None:
        return set()
    custom: dict[int, str] = {}
    for fmt in root.iter(f"{NS}numFmt"):
        custom[_int(fmt.get("numFmtId"), -1)] = fmt.get("formatCode", "")
    out: set[int] = set()
    xfs = root.find(f"{NS}cellXfs")
    for i, xf in enumerate(xfs if xfs is not None else []):
        fid = _int(xf.get("numFmtId"))
        code = re.sub(r'"[^"]*"', "", custom.get(fid, ""))
        if fid in _BUILTIN_DATE or (fid in custom and _DATE_TOKENS.search(code)):
            out.add(i)
    return out


def _shared_strings(zf: zipfile.ZipFile, budget: _Budget, max_cell: int) -> list[str]:
    """The shared text, each string clipped once to ``max_cell`` characters."""
    stream = _events(zf, budget, "xl/sharedStrings.xml", CELL_PARTS, MAX_SST_ELEMENTS)
    if stream is None:
        return []
    out: list[str] = []
    total = 0
    for event, elem in stream:
        if event != "end" or elem.tag != f"{NS}si":
            continue
        text = "".join(t.text or "" for t in elem.iter(f"{NS}t"))[:max_cell]
        total += len(text)
        if total > MAX_SHARED_CHARS:
            raise XlsxError("Too much text in this workbook: refused.")
        out.append(text)
        elem.clear()
    return out


def _number(text: str) -> str:
    try:
        value = float(text)
        if value != value or value in (float("inf"), float("-inf")):
            return text
        return (
            str(int(value))
            if value == int(value) and abs(value) < 1e15
            else repr(value)
        )
    except (ValueError, OverflowError):
        return text


def _date(text: str) -> str:
    try:
        moment = _EPOCH + _dt.timedelta(days=float(text))
    except (ValueError, OverflowError):
        return text
    if moment.hour == moment.minute == moment.second == 0:
        return moment.strftime("%Y-%m-%d")
    return moment.strftime("%Y-%m-%d %H:%M")


def _sheet_files(zf: zipfile.ZipFile, budget: _Budget) -> list[tuple[str, str]]:
    """(name, path inside the zip) of each worksheet, in workbook order."""
    book = _parse(zf, budget, "xl/workbook.xml")
    rels = _parse(zf, budget, "xl/_rels/workbook.xml.rels")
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


def _cell_text(
    c: _El, strings: list[str], dates: set[int], max_cell: int
) -> Optional[str]:
    kind = c.get("t")
    v = c.find(f"{NS}v")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in c.iter(f"{NS}t"))[:max_cell]
    if v is None or v.text is None:
        # A formula Excel never calculated: show the formula itself.
        f = c.find(f"{NS}f")
        if f is None or not (f.text or "").strip():
            return None
        return ("=" + f.text.strip())[:max_cell]
    if kind == "s":
        index = _int(v.text, -1)
        return strings[index] if 0 <= index < len(strings) else ""
    if kind == "b":
        return "TRUE" if v.text.strip() == "1" else "FALSE"
    if kind in ("str", "e"):
        return v.text[:max_cell]
    if _int(c.get("s")) in dates:
        return _date(v.text)[:max_cell]
    return _number(v.text)[:max_cell]


def _read_sheet(
    zf: zipfile.ZipFile,
    budget: _Budget,
    path: str,
    strings: list[str],
    dates: set[int],
    max_rows: int,
    max_cols: int,
    max_cell: int,
) -> dict[str, Any]:
    """One worksheet, read as a stream: only the kept rows are ever held in memory."""
    stream = _events(zf, budget, path, CELL_PARTS, MAX_SHEET_ELEMENTS)
    empty = {
        "preamble": [],
        "columns": [],
        "rows": [],
        "total_rows": 0,
        "truncated": False,
    }
    if stream is None:
        return empty
    # Lines met before a row with two filled cells: a title block, or (if no such
    # row ever comes) the whole of a one-column sheet. Only the first ones are kept.
    before: list[list[str]] = []
    before_count = 0
    columns: Optional[list[str]] = None
    kept: list[list[str]] = []
    total = 0
    scanned = 0
    scanned_cells = 0
    cells: dict[int, str] = {}
    next_col = 0
    sheet_data: Optional[_El] = None
    capped = False
    too_many: list[bool] = []
    for event, elem in _until_too_many(stream, too_many):
        tag = elem.tag
        if event == "start":
            if tag == f"{NS}sheetData":
                sheet_data = elem
            elif tag == f"{NS}row":
                cells, next_col = {}, 0
            continue
        if tag == f"{NS}c":
            ref = elem.get("r")
            idx = _col_index(ref) if ref else next_col
            next_col = idx + 1
            if idx < min(max_cols, MAX_COL_INDEX):
                text = _cell_text(elem, strings, dates, max_cell)
                if text is not None:
                    cells[idx] = text
            elem.clear()
            scanned_cells += 1
            if scanned_cells >= MAX_SCAN_CELLS:
                capped = True
                break
        elif tag == f"{NS}row":
            scanned += 1
            filled = sum(1 for x in cells.values() if x.strip())
            row = None
            if cells:
                width = max(cells) + 1
                row = [cells.get(i, "") for i in range(width)]
            elem.clear()
            if sheet_data is not None and scanned % 500 == 0:
                sheet_data.clear()
            if row is not None:
                if columns is None:
                    if filled >= 2:
                        columns = row
                    elif filled:
                        before_count += 1
                        if len(before) <= max_rows:
                            before.append(row)
                else:
                    total += 1
                    if len(kept) < max_rows:
                        kept.append(row)
            if scanned >= MAX_SCAN_ROWS:
                capped = True
                break
    capped = capped or bool(too_many)
    if columns is None:
        # No row had two filled cells: the first non-empty line is the header.
        if not before:
            return empty
        columns, kept, total = before[0], before[1:], before_count - 1
        preamble: list[str] = []
    else:
        preamble = [
            " · ".join(x for x in r if x.strip()) for r in before[:PREAMBLE_MAX]
        ]
    width = min(max([len(columns)] + [len(r) for r in kept]), max_cols)
    pad = lambda r: (r + [""] * (width - len(r)))[:width]  # noqa: E731
    return {
        "preamble": preamble,
        "columns": pad(columns),
        "rows": [pad(r) for r in kept],
        "total_rows": total,
        "truncated": total > len(kept) or capped,
    }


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
    ``total_rows`` counts what was there (up to ``MAX_SCAN_ROWS`` lines are read).
    """
    if isinstance(source, bytes):
        data = source
    else:
        with Path(source).open("rb") as handle:
            data = handle.read(MAX_FILE + 1)  # never more, whatever the file size
    if len(data) > MAX_FILE:
        raise XlsxError(f"The file is too large (at most {MAX_FILE // 1_000_000} MB).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise XlsxError("This is not an .xlsx file (not a valid zip).") from None
    with zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_UNZIPPED:
            raise XlsxError("The file unzips to too much data: refused.")
        budget = _Budget(MAX_UNZIPPED)
        try:
            strings = _shared_strings(zf, budget, max_cell)
            dates = _date_styles(zf, budget)
            sheets = _sheet_files(zf, budget)
            if len(sheets) > max_sheets:
                raise XlsxError(
                    f"Too many sheets ({len(sheets)}, at most {max_sheets})."
                )
            return [
                {
                    "name": name,
                    **_read_sheet(
                        zf, budget, path, strings, dates, max_rows, max_cols, max_cell
                    ),
                }
                for name, path in sheets
            ]
        except zipfile.BadZipFile:
            raise XlsxError("This .xlsx file is damaged.") from None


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
