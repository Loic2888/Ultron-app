# ruff: noqa: E501  (XML fixtures are long literal text)
"""Spreadsheets as artifacts: the stdlib reader/writer and the import tool."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from openjarvis.server import artifacts, artifacts_mcp, xlsx

CAPS = dict(max_sheets=20, max_rows=5000, max_cols=100, max_cell=2000)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


@pytest.fixture()
def repo(home):
    folder = home / "repo"
    folder.mkdir()
    return folder


def book(rows_by_sheet: dict[str, list[list[str]]]) -> bytes:
    return xlsx.write_workbook(
        [{"name": n, "columns": r[0], "rows": r[1:]} for n, r in rows_by_sheet.items()]
    )


# ---- reading and writing ---------------------------------------------------------


def test_what_we_write_we_read_back():
    data = book(
        {
            "Recette": [
                ["N°", "Test", "Résultat"],
                ["1", "Connexion é€", "Réussi"],
                ["2", "x", "Échec"],
            ],
            "Synthèse": [["Résultat", "Nombre"], ["Réussi", "1"]],
        }
    )
    sheets = xlsx.read_workbook(data, **CAPS)
    assert [s["name"] for s in sheets] == ["Recette", "Synthèse"]
    assert sheets[0]["columns"] == ["N°", "Test", "Résultat"]
    assert sheets[0]["rows"] == [["1", "Connexion é€", "Réussi"], ["2", "x", "Échec"]]
    assert sheets[1]["rows"] == [["Réussi", "1"]]


def test_the_title_rows_above_the_table_become_a_preamble():
    data = xlsx.write_workbook(
        [
            {
                "name": "S",
                "columns": ["Recette des modules"],
                "rows": [["PR #480"], ["N°", "Test"], ["1", "a"]],
            }
        ]
    )
    (sheet,) = xlsx.read_workbook(data, **CAPS)
    assert sheet["preamble"] == ["Recette des modules", "PR #480"]
    assert sheet["columns"] == ["N°", "Test"] and sheet["rows"] == [["1", "a"]]


def test_caps_cut_rows_columns_and_cells_and_say_so():
    wide = [["c%d" % i for i in range(10)]] + [["x" * 50] * 10 for _ in range(30)]
    (sheet,) = xlsx.read_workbook(
        book({"S": wide}), max_sheets=5, max_rows=10, max_cols=4, max_cell=8
    )
    assert len(sheet["columns"]) == 4 and len(sheet["rows"]) == 10
    assert sheet["total_rows"] == 30 and sheet["truncated"] is True
    assert all(len(c) <= 8 for r in sheet["rows"] for c in r)


def test_too_many_sheets_is_refused():
    many = {f"s{i}": [["a", "b"], ["1", "2"]] for i in range(6)}
    with pytest.raises(xlsx.XlsxError, match="Too many sheets"):
        xlsx.read_workbook(
            book(many), max_sheets=5, max_rows=10, max_cols=10, max_cell=10
        )


def _rewrite(data: bytes, part: str, new: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, new if item.filename == part else src.read(item))
    return out.getvalue()


def test_dates_numbers_booleans_and_formulas_are_read_as_values():
    base = book({"S": [["a", "b"], ["x", "y"]]})
    sheet_xml = (
        b'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="inlineStr"><is><t>d</t></is></c><c r="B1" t="inlineStr"><is><t>n</t></is></c>'
        b'<c r="C1" t="inlineStr"><is><t>b</t></is></c><c r="D1" t="inlineStr"><is><t>f</t></is></c></row>'
        b'<row r="2"><c r="A2" s="1"><v>46371</v></c><c r="B2"><v>3.0</v></c><c r="C2" t="b"><v>1</v></c>'
        b'<c r="D2"><f>SUM(B2:B3)</f></c></row></sheetData></worksheet>'
    )
    styles = (
        b'<?xml version="1.0"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>'
    )
    data = _rewrite(
        _rewrite(base, "xl/worksheets/sheet1.xml", sheet_xml), "xl/styles.xml", styles
    )
    (sheet,) = xlsx.read_workbook(data, **CAPS)
    assert sheet["rows"] == [["2026-12-15", "3", "TRUE", "=SUM(B2:B3)"]]


def test_a_file_with_xml_entities_is_refused():
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'
    )
    data = _rewrite(
        book({"S": [["a", "b"], ["1", "2"]]}), "xl/worksheets/sheet1.xml", evil
    )
    with pytest.raises(xlsx.XlsxError, match="entities"):
        xlsx.read_workbook(data, **CAPS)


def test_not_a_spreadsheet_and_zip_bombs_are_refused(monkeypatch):
    with pytest.raises(xlsx.XlsxError, match="not an .xlsx"):
        xlsx.read_workbook(b"hello", **CAPS)
    monkeypatch.setattr(xlsx, "MAX_UNZIPPED", 100)
    with pytest.raises(xlsx.XlsxError, match="too much data"):
        xlsx.read_workbook(book({"S": [["a", "b"], ["1", "2"]]}), **CAPS)


# ---- the import ------------------------------------------------------------------


def test_a_workbook_of_the_repo_becomes_an_artifact(repo):
    (repo / "docs").mkdir()
    (repo / "docs" / "r.xlsx").write_bytes(
        book({"A": [["x", "y"], ["1", "2"]], "B": [["z", "w"], ["3", "4"]]})
    )
    made = artifacts.import_file("Recette", "docs/r.xlsx", repo=str(repo))
    assert made["type"] == "sheets" and made["sheets"] == ["A", "B"]
    assert made["truncated"] is False
    data = json.loads(artifacts.read(made["id"])["content"])
    assert [s["name"] for s in data["sheets"]] == ["A", "B"]
    assert data["sheets"][1]["rows"] == [["3", "4"]]


def test_a_csv_becomes_one_table_whatever_its_separator_and_encoding(repo):
    (repo / "t.csv").write_bytes(
        "Cas;Statut\nÉtape 1;OK\nÉtape 2;KO\n".encode("latin-1")
    )
    made = artifacts.import_file("T", "t.csv", repo=str(repo))
    (sheet,) = json.loads(artifacts.read(made["id"])["content"])["sheets"]
    assert sheet["columns"] == ["Cas", "Statut"]
    assert sheet["rows"] == [["Étape 1", "OK"], ["Étape 2", "KO"]]


@pytest.mark.parametrize(
    "path",
    ["../outside.xlsx", "/etc/passwd.xlsx", "missing.xlsx", "notes.txt", "", "docs"],
)
def test_files_outside_the_repo_or_of_another_kind_are_refused(repo, home, path):
    (home / "outside.xlsx").write_bytes(book({"S": [["a", "b"], ["1", "2"]]}))
    (repo / "notes.txt").write_text("x")
    (repo / "docs").mkdir()
    with pytest.raises(artifacts.ArtifactError):
        artifacts.import_file("T", path, repo=str(repo))
    assert artifacts.list_all() == []


def test_a_link_to_a_file_outside_the_repo_is_refused(repo, home):
    (home / "secret.xlsx").write_bytes(book({"S": [["a", "b"], ["1", "2"]]}))
    (repo / "link.xlsx").symlink_to(home / "secret.xlsx")
    with pytest.raises(artifacts.ArtifactError, match="inside the repo"):
        artifacts.import_file("T", "link.xlsx", repo=str(repo))


def test_no_repo_no_import(home):
    with pytest.raises(artifacts.ArtifactError, match="repo"):
        artifacts.import_file("T", "a.xlsx", repo=None)


def test_a_big_sheet_is_cut_to_fit_and_the_result_says_so(repo, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_BYTES", 20_000)
    rows = [["col", "other"]] + [[f"value {i}" * 5, "y" * 40] for i in range(1000)]
    (repo / "big.xlsx").write_bytes(book({"S": rows}))
    made = artifacts.import_file("Big", "big.xlsx", repo=str(repo))
    assert made["truncated"] is True and "left out" in made["note"]
    (sheet,) = json.loads(artifacts.read(made["id"])["content"])["sheets"]
    assert 0 < len(sheet["rows"]) < 1000 and sheet["truncated"] is True


def test_the_sheets_type_is_checked(repo):
    good = json.dumps({"sheets": [{"name": "s", "columns": ["a"], "rows": [["1"]]}]})
    assert artifacts.create("t", "sheets", good)["type"] == "sheets"
    for bad in (
        "[]",
        json.dumps({"sheets": []}),
        json.dumps({"sheets": [{"name": "s", "columns": ["a"], "rows": [[1]]}]}),
        json.dumps({"sheets": [{"name": 3, "columns": [], "rows": []}]}),
        json.dumps({"sheets": [{"name": "s", "columns": "a", "rows": []}]}),
    ):
        with pytest.raises(artifacts.ArtifactError):
            artifacts.create("t", "sheets", bad)


def test_the_window_imports_through_the_tool(repo, monkeypatch):
    (repo / "r.xlsx").write_bytes(book({"S": [["a", "b"], ["1", "2"]]}))
    monkeypatch.setenv("ARTIFACTS_REPO", str(repo))
    monkeypatch.setenv("ARTIFACTS_WINDOW", "w")
    reply = artifacts_mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "artifact_import",
                "arguments": {"title": "R", "path": "r.xlsx"},
            },
        }
    )
    assert reply["result"]["isError"] is False
    made = json.loads(reply["result"]["content"][0]["text"])
    assert made["type"] == "sheets" and made["window"] == "w"
    assert "artifact_import" in {t["name"] for t in artifacts_mcp.tool_list()}


REAL = Path(
    "/home/alkemia/Projects/ERP_Konsole/scripts/recette-staging/recette-crm-resultats.xlsx"
)


@pytest.mark.skipif(
    not REAL.exists(), reason="the real recette file is not on this machine"
)
def test_the_real_recette_file_becomes_one_table_per_sheet(home):
    repo = REAL.parents[2]
    made = artifacts.import_file(
        "Recette CRM", str(REAL.relative_to(repo)), repo=str(repo)
    )
    assert made["sheets"] == ["Recette", "Synthèse", "Points d'attention"]
    data = json.loads(artifacts.read(made["id"])["content"])
    recette = data["sheets"][0]
    assert recette["columns"][:6] == [
        "N°",
        "PR / ticket",
        "Module",
        "Test",
        "Rôle",
        "Résultat",
    ]
    assert len(recette["rows"]) > 30
    assert {r[5] for r in recette["rows"]} <= {
        "Réussi",
        "Échec",
        "À confirmer",
        "À faire à la main",
        "Non testable sur staging",
    }


# ---- the reader must stay small and strict whatever the file says -----------------------

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def raw_book(sheet_xml: str, extra: dict[str, bytes] | None = None) -> bytes:
    """A workbook with one hand-written sheet (the other parts come from the writer)."""
    base = book({"S": [["a", "b"], ["1", "2"]]})
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(base)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for item in src.infolist():
            if item.filename == "xl/worksheets/sheet1.xml":
                dst.writestr(item.filename, sheet_xml.encode())
            else:
                dst.writestr(item, src.read(item))
        for name, data in (extra or {}).items():
            dst.writestr(name, data)
    return out.getvalue()


def sheet_xml(rows: str) -> str:
    return f'<?xml version="1.0"?><worksheet xmlns="{MAIN_NS}"><sheetData>{rows}</sheetData></worksheet>'


def test_a_file_made_of_one_far_cell_per_row_is_read_in_a_small_memory(tmp_path):
    import subprocess
    import sys

    rows = "".join(f'<row><c r="CV{i}"><v>{i}</v></c></row>' for i in range(1, 300_001))
    path = tmp_path / "wide.xlsx"
    path.write_bytes(raw_book(sheet_xml(rows)))
    assert path.stat().st_size < 2_000_000  # tiny on disk, big once unzipped
    code = (
        "import resource, sys, json; "
        "resource.setrlimit(resource.RLIMIT_AS, (1_200_000_000, 1_200_000_000)); "
        "from openjarvis.server import xlsx; "
        "s = xlsx.read_workbook(sys.argv[1], max_sheets=20, max_rows=5000, max_cols=100, max_cell=2000); "
        "print(json.dumps([len(s[0]['rows']), s[0]['total_rows'], s[0]['truncated']]))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr[-400:]
    kept, total, truncated = json.loads(out.stdout)
    assert kept == 5000 and truncated is True and total >= 5000


def test_cells_without_a_position_follow_each_other():
    rows = (
        '<row><c t="inlineStr"><is><t>Test</t></is></c><c t="inlineStr"><is><t>Statut</t></is></c></row>'
        "<row><c><v>1</v></c><c><v>2</v></c></row>"
    )
    (sheet,) = xlsx.read_workbook(raw_book(sheet_xml(rows)), **CAPS)
    assert sheet["columns"] == ["Test", "Statut"] and sheet["rows"] == [["1", "2"]]


def test_a_doctype_or_an_entity_is_refused_wherever_it_hides():
    padding = "<!--" + "x" * 30_000 + "-->"
    for xml in (
        f'<?xml version="1.0"?>{padding}<!DOCTYPE x [<!ENTITY a "XX">]>'
        f'<worksheet xmlns="{MAIN_NS}"><sheetData><row><c t="inlineStr"><is><t>&a;</t></is></c></row></sheetData></worksheet>',
        f'<?xml version="1.0"?><!DOCTYPE worksheet><worksheet xmlns="{MAIN_NS}"><sheetData/></worksheet>',
    ):
        with pytest.raises(xlsx.XlsxError, match="entities|DOCTYPE"):
            xlsx.read_workbook(raw_book(xml), **CAPS)
    shared = (
        f'<?xml version="1.0"?>{padding}<!DOCTYPE s [<!ENTITY b "Y">]>'
        f'<sst xmlns="{MAIN_NS}"><si><t>&b;</t></si></sst>'
    ).encode()
    with pytest.raises(xlsx.XlsxError):
        xlsx.read_workbook(
            raw_book(
                sheet_xml("<row><c><v>1</v></c></row>"),
                {"xl/sharedStrings.xml": shared},
            ),
            **CAPS,
        )


def test_odd_numbers_and_styles_do_not_crash_the_reader():
    rows = (
        '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
        '<row><c s="abc"><v>nan</v></c><c><v>inf</v></c></row>'
        '<row><c t="s"><v>99999</v></c><c t="s"><v>x</v></c></row>'
    )
    (sheet,) = xlsx.read_workbook(raw_book(sheet_xml(rows)), **CAPS)
    assert sheet["rows"][0] == ["nan", "inf"] and sheet["rows"][1] == ["", ""]


def test_what_is_really_unzipped_is_counted_not_what_the_header_says():
    budget = xlsx._Budget(100)
    budget.take(60)
    with pytest.raises(xlsx.XlsxError, match="too much data"):
        budget.take(60)


def test_a_very_long_shared_string_is_clipped_once_and_the_reader_stays_small():
    big = "z" * 3_000_000
    shared = f'<?xml version="1.0"?><sst xmlns="{MAIN_NS}"><si><t>{big}</t></si></sst>'.encode()
    rows = (
        '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
        + "".join(
            '<row><c t="s"><v>0</v></c><c t="s"><v>0</v></c></row>' for _ in range(2000)
        )
    )
    (sheet,) = xlsx.read_workbook(
        raw_book(sheet_xml(rows), {"xl/sharedStrings.xml": shared}),
        max_sheets=5,
        max_rows=100,
        max_cols=10,
        max_cell=50,
    )
    assert len(sheet["rows"]) == 100 and all(
        len(c) == 50 for r in sheet["rows"] for c in r
    )
    assert sheet["total_rows"] == 2000 and sheet["truncated"] is True


def test_the_import_reports_bad_paths_and_csv_with_a_plain_reason(repo):
    for path, why in (("", "required"), ("a\x00b.xlsx", "not valid")):
        with pytest.raises(artifacts.ArtifactError, match=why):
            artifacts.import_file("T", path, repo=str(repo))
    (repo / "big.csv").write_text("a,b\n" + "x" * 200_000 + ",1\n", encoding="utf-8")
    with pytest.raises(artifacts.ArtifactError, match="cannot be read"):
        artifacts.import_file("T", "big.csv", repo=str(repo))


def test_a_sheet_with_too_many_cells_is_cut_short_and_said_so(monkeypatch):
    monkeypatch.setattr(xlsx, "MAX_SCAN_CELLS", 500)
    rows = "".join(
        f'<row><c r="A{i}"><v>{i}</v></c><c r="B{i}"><v>{i}</v></c></row>'
        for i in range(1, 2001)
    )
    (sheet,) = xlsx.read_workbook(raw_book(sheet_xml(rows)), **CAPS)
    assert sheet["truncated"] is True and 100 < len(sheet["rows"]) < 400


# ---- a few bytes of empty tags must not stand for gigabytes of elements ------------------

_PROBE = """
import resource, sys, json, time
resource.setrlimit(resource.RLIMIT_AS, (int(sys.argv[3]), int(sys.argv[3])))
from openjarvis.server import xlsx
for assignment in sys.argv[4:]:
    name, _, value = assignment.partition("=")
    setattr(xlsx, name, int(value))
t = time.time()
try:
    s = xlsx.read_workbook(sys.argv[1], max_sheets=20, max_rows=5000, max_cols=100, max_cell=2000)
    print(json.dumps({"ok": True, "rows": len(s[0]["rows"]), "truncated": s[0]["truncated"], "s": round(time.time() - t, 1)}))
except xlsx.XlsxError as exc:
    print(json.dumps({"ok": False, "error": str(exc), "s": round(time.time() - t, 1)}))
"""


def _probe(path, limit_bytes, **constants):
    import subprocess
    import sys

    args = [f"{k}={v}" for k, v in constants.items()]
    out = subprocess.run(
        [sys.executable, "-c", _PROBE, str(path), "-", str(limit_bytes), *args],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert out.returncode == 0, out.stderr[-500:]
    return json.loads(out.stdout)


def test_empty_tags_after_the_sheet_data_do_not_pile_up_in_memory(tmp_path):
    junk = "<a/>" * 2_500_000
    xml = (
        f'<?xml version="1.0"?><worksheet xmlns="{MAIN_NS}"><sheetData>'
        '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
        "<row><c><v>1</v></c><c><v>2</v></c></row>"
        f"</sheetData>{junk}</worksheet>"
    )
    path = tmp_path / "junk.xlsx"
    path.write_bytes(raw_book(xml))
    assert path.stat().st_size < 100_000
    # The old reader kept every element: more than 600 MB for these 2.5 million.
    result = _probe(path, 600_000_000)
    assert result["ok"] is True and result["rows"] == 1


def test_millions_of_empty_shared_strings_or_styles_are_refused_not_read(tmp_path):
    sst = (
        f'<?xml version="1.0"?><sst xmlns="{MAIN_NS}">' + "<si/>" * 1_000_000 + "</sst>"
    )
    path = tmp_path / "sst.xlsx"
    path.write_bytes(
        raw_book(
            sheet_xml("<row><c><v>1</v></c></row>"),
            {"xl/sharedStrings.xml": sst.encode()},
        )
    )
    result = _probe(path, 600_000_000, MAX_SST_ELEMENTS=200_000)
    assert result["ok"] is False and "too many elements" in result["error"]

    styles = (
        f'<?xml version="1.0"?><styleSheet xmlns="{MAIN_NS}">'
        + "<a/>" * 1_000_000
        + "</styleSheet>"
    )
    path = tmp_path / "styles.xlsx"
    path.write_bytes(
        raw_book(
            sheet_xml("<row><c><v>1</v></c></row>"), {"xl/styles.xml": styles.encode()}
        )
    )
    result = _probe(path, 600_000_000)
    assert result["ok"] is False and "too many elements" in result["error"]


def test_a_sheet_with_more_elements_than_we_read_is_cut_short_and_said_so(tmp_path):
    rows = "".join(
        f'<row><c r="A{i}"><v>{i}</v></c><c r="B{i}"><v>{i}</v></c></row>'
        for i in range(1, 3001)
    )
    path = tmp_path / "many.xlsx"
    path.write_bytes(raw_book(sheet_xml(rows)))
    result = _probe(path, 600_000_000, MAX_SHEET_ELEMENTS=1000)
    assert (
        result["ok"] is True
        and result["truncated"] is True
        and 0 < result["rows"] < 400
    )


def test_a_lot_of_text_between_tags_is_read_in_linear_time(tmp_path):
    """Line breaks or `&amp;` by the million used to be glued piece to piece (quadratic)."""
    newlines = "\n" * 1_500_000
    amps = "&amp;" * 600_000
    row = '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
    one_more = "<row><c><v>1</v></c><c><v>2</v></c></row>"
    cases = {
        "after.xlsx": (f"{row}{one_more}</sheetData>{newlines}", {}),
        "inside_t.xlsx": (
            f'<row><c t="inlineStr"><is><t>{amps}</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>{one_more}</sheetData>',
            {},
        ),
        "styles.xlsx": (
            f"{row}{one_more}</sheetData>",
            {
                "xl/styles.xml": f'<?xml version="1.0"?><styleSheet xmlns="{MAIN_NS}">{newlines}</styleSheet>'.encode()
            },
        ),
    }
    for name, (rows, extra) in cases.items():
        xml = f'<?xml version="1.0"?><worksheet xmlns="{MAIN_NS}"><sheetData>{rows}</worksheet>'
        path = tmp_path / name
        path.write_bytes(raw_book(xml, extra))
        result = _probe(path, 600_000_000)
        assert result["ok"] is True, (name, result)
        assert result["s"] < 8, (name, result)


def test_the_text_of_a_cell_is_clipped_not_kept_whole():
    from openjarvis.server import xlsx as x

    big = "w" * (x.MAX_TEXT + 5000)
    rows = (
        '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
        f'<row><c t="inlineStr"><is><t>{big}</t></is></c><c><v>2</v></c></row>'
    )
    (sheet,) = xlsx.read_workbook(
        raw_book(sheet_xml(rows)), max_sheets=5, max_rows=10, max_cols=10, max_cell=100
    )
    assert sheet["rows"][0][0] == "w" * 100


# ---- how deep the XML goes -------------------------------------------------------------


def test_a_deeply_nested_text_is_refused_with_a_reason_not_a_crash():
    depth = 1100
    nested = "<r>" * depth + "<t>deep</t>" + "</r>" * depth
    shared = (
        f'<?xml version="1.0"?><sst xmlns="{MAIN_NS}"><si>{nested}</si></sst>'
    ).encode()
    with pytest.raises(xlsx.XlsxError, match="nested too deeply"):
        xlsx.read_workbook(
            raw_book(
                sheet_xml("<row><c><v>1</v></c></row>"),
                {"xl/sharedStrings.xml": shared},
            ),
            **CAPS,
        )
    inline = '<row><c t="inlineStr"><is>' + nested + "</is></c><c><v>1</v></c></row>"
    with pytest.raises(xlsx.XlsxError, match="nested too deeply"):
        xlsx.read_workbook(raw_book(sheet_xml(inline)), **CAPS)


def test_millions_of_nested_elements_are_refused_at_once_in_a_small_memory(tmp_path):
    n = 3_000_000
    xml = (
        f'<?xml version="1.0"?><worksheet xmlns="{MAIN_NS}"><sheetData>'
        '<row><c t="inlineStr"><is><t>a</t></is></c><c t="inlineStr"><is><t>b</t></is></c></row>'
        f"</sheetData>{'<a>' * n}{'</a>' * n}</worksheet>"
    )
    path = tmp_path / "deep.xlsx"
    path.write_bytes(raw_book(xml))
    result = _probe(path, 600_000_000)
    assert result["ok"] is False and "nested too deeply" in result["error"]
    assert result["s"] < 8


def test_a_normal_workbook_is_far_below_the_depth_limit():
    assert xlsx.MAX_DEPTH >= 16
    (sheet,) = xlsx.read_workbook(book({"S": [["a", "b"], ["1", "2"]]}), **CAPS)
    assert sheet["rows"] == [["1", "2"]]


# ---- a huge file is refused before it is read ------------------------------------------


@pytest.mark.parametrize("name", ["big.csv", "big.xlsx"])
def test_a_huge_file_is_refused_without_being_read(repo, monkeypatch, name):
    path = repo / name
    with open(path, "wb") as handle:
        handle.truncate(3 * 1024**3)  # 3 GB, a hole: it costs nothing on disk

    def forbidden(self, *args, **kwargs):
        raise AssertionError("the file must not be read")

    monkeypatch.setattr(Path, "read_bytes", forbidden)
    real_open = Path.open

    def guarded_open(self, *args, **kwargs):
        if self == path.resolve() or self == path:
            raise AssertionError("the file must not even be opened")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    with pytest.raises(artifacts.ArtifactError, match="too large"):
        artifacts.import_file("Gros", name, repo=str(repo))


def test_a_file_that_grows_after_the_check_is_still_read_at_most_to_the_limit(
    repo, monkeypatch
):
    monkeypatch.setattr(xlsx, "MAX_FILE", 1000)
    path = repo / "grows.xlsx"
    path.write_bytes(b"x" * 5000)
    with pytest.raises(xlsx.XlsxError, match="too large"):
        xlsx.read_workbook(path, **CAPS)
    (repo / "grows.csv").write_bytes(b"a,b\n" + b"1,2\n" * 2000)
    monkeypatch.setattr(artifacts, "_source_file", lambda p, r: repo / "grows.csv")
    with pytest.raises(artifacts.ArtifactError, match="too large"):
        artifacts.import_file("G", "grows.csv", repo=str(repo))
