"""convert's export writers (engine/export.py), each decoded the strictest way its readers will.

Every format is read back by a strict parser over hostile values: NaN and infinity, integers
past 2^53, 38-digit decimals, instants with offsets, dates before 1900, BLOBs, nested values,
control characters, U+FFFF, cells past Excel's 32,767 characters, formulas and zero rows.
A writer that leaves one of them as its library writes it by default produces a file the
strict reader refuses (DuckDB writes NaN bare into JSON) or reads differently (openpyxl runs
'=1+1' as a formula and reads '#N/A' as an error).
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import subprocess
import sys
import time
import tomllib
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import openpyxl
import pytest

from aimart_parquet.engine import export as export_module
from aimart_parquet.engine.export import (
    EXTENSIONS,
    MAX_MARKDOWN_BYTES,
    XLSX_MAX_COLUMNS,
    XLSX_MAX_ROWS,
    XLSX_MAX_UNITS,
    export_hint,
    export_table,
    xlsx_refusal,
)
from aimart_parquet.engine.limits import Limits
from aimart_parquet.engine.tabular import preview
from aimart_parquet.errors import InputTooLarge, InvalidInput

if TYPE_CHECKING:
    from aimart_parquet.engine.export import ExportInfo

ROOT = Path(__file__).resolve().parents[2]
LONG = "é" * 20_000 + "😀" * 7_000  # 34,000 UTF-16 units: past Excel's 32,767
HOSTILE = f"""
SELECT * FROM (VALUES
 (1, 'nan'::DOUBLE, 9007199254740993::BIGINT, 12345678901234567890123456789012345678::DECIMAL(38,0),
  1.50::DECIMAL(10,2), 1000000000000000::BIGINT, TIMESTAMPTZ '2025-01-02 03:04:05.123456+02',
  DATE '1850-01-01', TIMESTAMP '1899-12-31 23:59:59.5', '\\x00\\xff'::BLOB,
  [1.5, 'inf'::DOUBLE], {{'a': 9007199254740993::BIGINT, 'b': 'x'}}, MAP {{'k': 'nan'::DOUBLE}},
  'ctrl' || chr(1) || chr(11) || chr(65535) || ' end', '=1+1', '', '{LONG}',
  TIME '12:30:00.000500'),
 (2, '-inf'::DOUBLE, -1::BIGINT, 1::DECIMAL(38,0), NULL, 5::BIGINT, NULL,
  DATE '2025-01-02', TIMESTAMP '2025-01-02 03:04:05', NULL,
  NULL, NULL, NULL,
  '#N/A', '@SUM(A1)', NULL, 'short', NULL)
) t(id, d, big, huge, small, d15, tz, old, ts, bl, lst, st, mp, ctrl, formula, empty, long, tm)
"""


def parquet(tmp_path: Path, sql: str, name: str = "out.parquet") -> Path:
    """``sql``'s result as the convert's out.parquet, alone in a work directory of its own."""
    work = tmp_path / f"work{len(list(tmp_path.iterdir()))}"
    work.mkdir()
    path = work / name
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(f"COPY ({sql}) TO '{path}' (FORMAT parquet)")
    con.close()
    return path


def run(pq: Path, fmt: str, **limits: Any) -> tuple[ExportInfo, Path]:
    out = pq.parent / f"export.{EXTENSIONS[fmt]}"
    info = export_table(
        pq,
        out,
        fmt,
        workdir=pq.parent,
        limits=Limits(**limits),
        max_cell_chars=2000,
        markdown_rows=500,
    )
    return info, out


def _no_constant(name: str) -> Any:
    raise ValueError(f"not JSON: {name}")


def strict(raw: bytes | str) -> Any:
    """RFC 8259 only: Python's json would read NaN and Infinity, which JSON does not have."""
    return json.loads(raw, parse_constant=_no_constant)


@pytest.fixture
def hostile(tmp_path: Path) -> Path:
    return parquet(tmp_path, HOSTILE)


# ------------------------------------------------------------------------------ json, ndjson
def test_json_is_strict_and_writes_what_json_cannot_hold_by_the_rules(hostile: Path) -> None:
    info, out = run(hostile, "json")
    rows = strict(out.read_bytes())  # DuckDB's own writer: NaN bare, a file no parser reads
    assert [r["id"] for r in rows] == [1, 2]
    first, second = rows
    assert (first["d"], second["d"]) == (None, None)  # NaN, -inf
    assert first["big"] == "9007199254740993"  # the whole column is text once one is past 2^53
    assert second["big"] == "-1"
    assert first["huge"] == "12345678901234567890123456789012345678"  # exact digits
    assert first["small"] == 1.5  # 15 digits or fewer: a JSON number
    assert first["d15"] == 10**15  # under 2^53: a number
    assert first["tz"] == "2025-01-02T01:04:05.123456+00:00"  # preview's isoformat, in UTC
    assert first["old"] == "1850-01-01"
    assert first["ts"] == "1899-12-31T23:59:59.500000"
    assert first["bl"] == "00ff"
    assert first["lst"] == [1.5, None]  # NaN and infinity are null at every depth
    assert first["st"] == {"a": "9007199254740993", "b": "x"}
    assert first["mp"] == {"k": None}
    assert first["ctrl"] == "ctrl\x01\x0b￿ end"  # escaped, and read back exactly
    assert first["formula"] == "=1+1"
    assert first["empty"] == ""
    assert second["empty"] is None
    assert first["long"] == LONG
    assert first["tm"] == "12:30:00.000500"
    assert info.rows == 2
    assert info.size_bytes == out.stat().st_size
    assert info.notes == [
        "2 NaN or infinite values in column 'd' are null: JSON has no NaN or Infinity.",
        "Column 'big' is written as text: it holds integers beyond +-9,007,199,254,740,991, "
        "which JSON readers round.",
        "Column 'huge' is written as text of its exact digits: it holds decimals of more than 15 "
        "significant digits, which JSON numbers round.",
        "1 NaN or infinite value in column 'lst' at lst[] is null: JSON has no NaN or Infinity.",
        "Column 'st' at st.a is written as text: it holds integers beyond +-9,007,199,254,740,991, "
        "which JSON readers round.",
        "1 NaN or infinite value in column 'mp' at mp{} is null: JSON has no NaN or Infinity.",
    ]


def test_ndjson_and_jsonl_are_one_strict_object_per_line_and_the_same_bytes(
    hostile: Path,
) -> None:
    _, ndjson = run(hostile, "ndjson")
    _, jsonl = run(hostile, "jsonl")
    assert ndjson.read_bytes() == jsonl.read_bytes()
    lines = ndjson.read_bytes().split(b"\n")
    assert lines[-1] == b""  # each object ends with a line feed
    objects = [strict(line) for line in lines[:-1]]
    assert [o["id"] for o in objects] == [1, 2]
    assert objects[0]["d"] is None


def test_json_names_a_column_exactly_as_the_table_does(tmp_path: Path) -> None:
    pq = parquet(tmp_path, 'SELECT \'nan\'::DOUBLE AS "Total ""EUR""", 1 AS "a,b"')
    info, out = run(pq, "json")
    assert strict(out.read_bytes()) == [{'Total "EUR"': None, "a,b": 1}]
    # The column's own case in the note (str.capitalize() lowercased it once).
    assert info.notes[0].startswith("1 NaN or infinite value in column 'Total \"EUR\"' is null")


def test_exact_numbers_stay_json_numbers(tmp_path: Path) -> None:
    pq = parquet(
        tmp_path,
        "SELECT 123456789012.345::DECIMAL(18,3) AS dec, 9007199254740991::BIGINT AS edge, "
        "0.000001::DECIMAL(20,10) AS tiny, 1e20::DECIMAL(38,0) AS round, 2.5::FLOAT AS f",
    )
    info, out = run(pq, "json")
    assert strict(out.read_bytes()) == [
        {"dec": 123456789012.345, "edge": 2**53 - 1, "tiny": 1e-06, "round": 1e20, "f": 2.5}
    ]
    assert info.notes == []


@pytest.mark.parametrize(
    ("fmt", "content"),
    [("json", b"[\n\t\n]\n"), ("ndjson", b""), ("csv", b"a,b\n")],
)
def test_zero_rows(tmp_path: Path, fmt: str, content: bytes) -> None:
    pq = parquet(tmp_path, "SELECT 1 AS a, 'x' AS b WHERE false")
    info, out = run(pq, fmt)
    assert out.read_bytes() == content
    assert info.rows == 0
    if fmt == "json":
        assert strict(out.read_bytes()) == []


def test_values_nested_too_deep_are_refused(tmp_path: Path) -> None:
    deep = "1"
    for _ in range(17):
        deep = f"[{deep}]"
    pq = parquet(tmp_path, f"SELECT {deep} AS x")
    with pytest.raises(InvalidInput) as info:
        run(pq, "json")
    assert info.value.message == (
        "Column 'x' nests values more than 16 levels deep, deeper than a json export writes."
    )
    assert info.value.hint == export_hint("json")
    shallow = parquet(tmp_path, "SELECT " + "[" * 16 + "1" + "]" * 16 + " AS x")
    _, out = run(shallow, "json")  # 16 levels are written
    assert strict(out.read_bytes())[0]["x"] is not None


def test_times_and_blobs_are_written_as_preview_shows_them(tmp_path: Path) -> None:
    pq = parquet(
        tmp_path,
        "SELECT TIMESTAMP '2025-01-02 03:04:05' AS ts, TIMESTAMP '0099-01-02 03:04:05.000001' "
        "AS early, TIMESTAMPTZ '2025-06-01 12:00:00+05:30' AS tz, DATE '2025-01-02' AS d, "
        "TIME '01:02:03' AS t, '\\x01\\xab'::BLOB AS b",
    )
    _, out = run(pq, "json")
    shown = preview(pq, columns=None, offset=0, limit=1, fmt="json", max_chars=2000)
    assert shown.rows is not None
    assert list(strict(out.read_bytes())[0].values()) == shown.rows[0]


# ------------------------------------------------------------------------------ csv
def test_csv_reads_back_exactly_with_python_and_duckdb(hostile: Path) -> None:
    info, out = run(hostile, "csv")
    raw = out.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")  # no BOM
    assert b"\r\n" not in raw.replace(b'"cr', b"")  # LF line ends
    header, first, second = list(csv.reader(io.StringIO(raw.decode(), newline="")))
    assert header == [
        "id", "d", "big", "huge", "small", "d15", "tz", "old", "ts", "bl",
        "lst", "st", "mp", "ctrl", "formula", "empty", "long", "tm",
    ]  # fmt: skip
    row = dict(zip(header, first, strict=True))
    assert row["big"] == "9007199254740993"  # exact: CSV is text, no JSON rule at the top level
    assert row["huge"] == "12345678901234567890123456789012345678"
    assert row["small"] == "1.50"
    assert row["d"] == "nan"
    assert row["tz"] == "2025-01-02T01:04:05.123456+00:00"
    assert row["ts"] == "1899-12-31T23:59:59.500000"
    assert row["bl"] == "00ff"
    assert strict(row["lst"]) == [1.5, None]  # nested values are strict JSON text
    assert strict(row["st"]) == {"a": "9007199254740993", "b": "x"}
    assert strict(row["mp"]) == {"k": None}
    assert row["ctrl"] == "ctrl\x01\x0b￿ end"
    assert row["formula"] == "=1+1"  # never rewritten
    assert row["long"] == LONG
    assert b',"",' in raw  # '' is written "" ...
    assert dict(zip(header, second, strict=True))["empty"] == ""  # ...and null as nothing
    # DuckDB's reader turns a quoted "" into null unless told not to (allow_quoted_nulls).
    read = duckdb.sql(
        f"SELECT id, empty, formula FROM read_csv('{out}', header=true, allow_quoted_nulls=false)"
    ).fetchall()
    assert read == [(1, "", "=1+1"), (2, None, "@SUM(A1)")]
    assert info.rows == 2


def test_csv_counts_cells_a_spreadsheet_would_run_and_never_rewrites_them(
    tmp_path: Path,
) -> None:
    pq = parquet(
        tmp_path,
        "SELECT * FROM (VALUES ('=1+1', '-5', 'x'), ('@SUM(A1)', '+1.5e3', '-x'), "
        "(chr(9) || 'tab', '-.5', NULL), ('plain', NULL, '+')) t(a, \"=b\", c)",
    )
    info, out = run(pq, "csv")
    rows = list(csv.reader(io.StringIO(out.read_text(), newline="")))
    assert [r[0] for r in rows[1:]] == ["=1+1", "@SUM(A1)", "\ttab", "plain"]
    assert info.notes == [
        "5 values in columns 'a', 'c' and 1 column name start with =, +, - or @ (or a tab or "
        "carriage return): a spreadsheet may run them as formulas; for Excel ask for xlsx."
    ]


def test_csv_of_plain_text_has_no_notes(tmp_path: Path) -> None:
    info, _ = run(parquet(tmp_path, "SELECT 'a' AS x, -3 AS n, -1.5 AS f"), "csv")
    assert info.notes == []


def test_a_one_column_csv_counts_the_nulls_it_writes_as_empty_lines(tmp_path: Path) -> None:
    """A null in a table of one column is a line with nothing on it, which pandas, pyarrow and
    csv.DictReader skip: 5 rows read back as 3, and nothing said so (review 2026-11-30)."""
    pq = parquet(tmp_path, "SELECT * FROM (VALUES ('a'), (NULL), (''), ('b'), (NULL)) t(x)")
    info, out = run(pq, "csv")
    assert out.read_bytes() == b'x\na\n\n""\nb\n\n'  # '' is "", so only the nulls are empty
    assert info.rows == 5
    assert len(list(csv.DictReader(io.StringIO(out.read_text(), newline="")))) == 3
    assert info.notes == [
        "2 rows are null in the table's only column and written as empty lines, which readers "
        "that skip blank lines (pandas, pyarrow, Python's csv.DictReader) drop; ask for ndjson "
        "to keep every row."
    ]
    one, _ = run(parquet(tmp_path, "SELECT * FROM (VALUES (1), (NULL)) t(n)"), "csv")
    assert one.notes == [
        "1 row is null in the table's only column and written as an empty line, which readers "
        "that skip blank lines (pandas, pyarrow, Python's csv.DictReader) drop; ask for ndjson "
        "to keep every row."
    ]
    two, _ = run(parquet(tmp_path, "SELECT * FROM (VALUES ('a', 1), (NULL, NULL)) t(x, n)"), "csv")
    assert two.notes == []  # ',' is a line


# ------------------------------------------------------------------------------ xlsx
def _sheet_xml(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read("xl/worksheets/sheet1.xml").decode()


def test_xlsx_text_is_never_a_formula_or_an_error(hostile: Path) -> None:
    _, out = run(hostile, "xlsx")
    xml = _sheet_xml(out)
    assert "<f>" not in xml
    assert "<f " not in xml
    assert 't="e"' not in xml  # '#N/A' would be an error cell
    ws = openpyxl.load_workbook(out)["data"]
    cells = {c.value: c for row in ws.iter_rows() for c in row if isinstance(c.value, str)}
    for text in ("=1+1", "@SUM(A1)", "#N/A"):
        assert cells[text].data_type == "s", text
    assert cells["=1+1"].quotePrefix
    assert cells["@SUM(A1)"].quotePrefix
    assert not cells["#N/A"].quotePrefix


def test_xlsx_writes_what_excel_cannot_hold_as_text_with_notes(hostile: Path) -> None:
    info, out = run(hostile, "xlsx")
    ws = openpyxl.load_workbook(out)["data"]
    header, first, second = (list(row) for row in ws.iter_rows(values_only=True))
    assert header[:5] == ["id", "d", "big", "huge", "small"]
    row = dict(zip(header, first, strict=True))
    assert (row["id"], row["small"]) == (1, 1.5)
    assert (row["d"], dict(zip(header, second, strict=True))["d"]) == ("nan", "-inf")
    assert row["big"] == "9007199254740993"  # 16 digits: Excel keeps 15
    assert row["huge"] == "12345678901234567890123456789012345678"
    assert row["d15"] == "1000000000000000"  # 10^15 is 16 digits
    assert row["tz"] == dt.datetime(2025, 1, 2, 1, 4, 5, 123000)  # UTC wall time, to the ms
    assert row["old"] == "1850-01-01"  # before 1900: text
    assert row["ts"] == "1899-12-31T23:59:59.500000"
    assert dict(zip(header, second, strict=True))["ts"] == "2025-01-02T03:04:05"  # whole column
    assert row["bl"] == "00ff"
    assert strict(row["lst"]) == [1.5, None]
    assert row["ctrl"] == "ctrl��� end"  # XML 1.0 has no form for them
    assert row["empty"] is None  # '' is an empty cell, as null is (noted)
    assert row["long"].endswith("…")
    assert len(row["long"].encode("utf-16-le")) // 2 == XLSX_MAX_UNITS  # emoji count two
    assert row["tm"].strftime("%H:%M:%S") == "12:30:00"  # its 0.5 ms are not kept (noted)
    assert info.notes == [
        "2 NaN or infinite values in column 'd' are written as the text nan, inf or -inf: "
        "Excel numbers have none.",
        "Column 'big' is written as text: it holds integers of 16 digits or more, which Excel "
        "rounds to 15.",
        "Column 'huge' is written as text of its exact digits: it holds decimals of more than 15 "
        "significant digits, which Excel rounds.",
        "Column 'd15' is written as text: it holds integers of 16 digits or more, which Excel "
        "rounds to 15.",
        "Column 'tz' is written as UTC wall time: Excel times have no zone.",
        "1 value in column 'tz' has digits finer than a millisecond, which Excel does not keep.",
        "Column 'old' is written as text: it holds dates outside 1900-01-01 to 9999-12-31 (or "
        "infinite ones), which Excel cannot show as dates.",
        "Column 'ts' is written as text: it holds dates outside 1900-01-01 to 9999-12-31 (or "
        "infinite ones), which Excel cannot show as dates.",
        "1 NaN or infinite value in column 'lst' at lst[] is null: JSON has no NaN or Infinity.",
        "Column 'st' at st.a is written as text: it holds integers beyond +-9,007,199,254,740,991, "
        "which JSON readers round.",
        "1 NaN or infinite value in column 'mp' at mp{} is null: JSON has no NaN or Infinity.",
        "1 value in column 'tm' has digits finer than a millisecond, which Excel does not keep.",
        "1 text cell held characters XML cannot carry (control characters, U+FFFE or U+FFFF); "
        "each became U+FFFD.",
        "1 text cell was longer than Excel's 32,767 characters and was cut, ending with '…'.",
        "1 empty text value is written as an empty cell, as missing values are: an xlsx sheet "
        "cannot tell them apart.",
    ]


def test_xlsx_keeps_numbers_dates_and_booleans_as_excel_values(tmp_path: Path) -> None:
    pq = parquet(
        tmp_path,
        "SELECT 42 AS n, 2.5 AS f, 0.1::DOUBLE AS g, true AS b, DATE '1900-01-01' AS d, "
        "TIMESTAMP '9999-12-31 23:59:59' AS ts, 'text' AS s, repeat('x', 20000) AS fits",
    )
    info, out = run(pq, "xlsx")
    ws = openpyxl.load_workbook(out)["data"]
    assert list(ws.iter_rows(min_row=2, values_only=True)) == [
        (
            42,
            2.5,
            0.1,
            True,
            dt.datetime(1900, 1, 1),
            dt.datetime(9999, 12, 31, 23, 59, 59),
            "text",
            "x" * 20000,  # long, but within Excel's 32,767: not cut
        )
    ]
    assert info.notes == []


def test_xlsx_of_zero_rows_is_its_header(tmp_path: Path) -> None:
    info, out = run(parquet(tmp_path, "SELECT 1 AS a, '=x' AS \"=b\" WHERE false"), "xlsx")
    ws = openpyxl.load_workbook(out)["data"]
    assert list(ws.iter_rows(values_only=True)) == [("a", "=b")]
    assert "<f>" not in _sheet_xml(out)
    assert info.rows == 0


def test_xlsx_limits_are_refused_before_anything_is_written(tmp_path: Path) -> None:
    assert xlsx_refusal(2, 3, 6) is None
    cells = xlsx_refusal(1_000, 600, 500_000)
    assert cells is not None
    assert cells.message == (
        "The table has 600,000 cells (1,000 rows x 600 columns), over the 500,000-cell limit "
        "for an xlsx export."
    )
    assert cells.hint == export_hint("xlsx")
    assert "ask for csv or ndjson" in cells.hint.lower()
    columns = xlsx_refusal(1, XLSX_MAX_COLUMNS + 1, 10**9)
    assert columns is not None
    assert columns.message == "The table has 16,385 columns, over the 16,384 an xlsx sheet holds."
    rows = xlsx_refusal(XLSX_MAX_ROWS + 1, 1, 10**9)
    assert rows is not None
    assert rows.message == (
        "The table has 1,048,576 rows, over the 1,048,575 an xlsx sheet holds below its header."
    )
    pq = parquet(tmp_path, "SELECT * FROM range(10) t(a)")
    with pytest.raises(InputTooLarge):
        run(pq, "xlsx", max_export_xlsx_cells=9)
    assert not (pq.parent / "export.xlsx").exists()


# ------------------------------------------------------------------------------ caps, errors
def test_an_export_over_its_byte_cap_is_refused_and_removed(tmp_path: Path) -> None:
    pq = parquet(tmp_path, "SELECT * FROM range(1000) t(a)")
    with pytest.raises(InputTooLarge) as info:
        run(pq, "csv", max_export_bytes=1000)
    size = info.value.details["export_bytes"]
    assert size > 1000
    assert info.value.message == (
        f"The csv export is {size:,} bytes, over the 1,000 bytes limit for an export."
    )
    assert info.value.details["limit_bytes"] == 1000
    assert info.value.hint == export_hint("csv")
    assert not (pq.parent / "export.csv").exists()  # the job's files count toward its cap


def test_the_size_message_states_megabytes(tmp_path: Path) -> None:
    assert export_module._size(64 * 1024 * 1024) == "64 MB"
    assert export_module._size(85_250_000) == "81.3 MB"


def test_duckdb_out_of_memory_is_a_413_naming_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def runs_out(*_: Any, **__: Any) -> None:
        raise duckdb.OutOfMemoryException("Out of Memory Error: failed to allocate")

    monkeypatch.setattr(export_module._Rules, "decide", runs_out)
    with pytest.raises(InputTooLarge) as info:
        run(parquet(tmp_path, "SELECT 1 AS a"), "ndjson")
    assert info.value.message == "The ndjson export needs more memory than this server allows."
    assert info.value.hint == export_hint("ndjson")


def test_a_value_duckdb_cannot_write_is_a_typed_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot(*_: Any, **__: Any) -> None:
        raise duckdb.ConversionException("Conversion Error: could not convert a value")

    monkeypatch.setattr(export_module._Rules, "decide", cannot)
    with pytest.raises(InvalidInput) as info:
        run(parquet(tmp_path, "SELECT 1 AS a"), "csv")
    assert info.value.message == (
        "The table holds values a csv export cannot write: Conversion Error: could not convert "
        "a value"
    )


def test_a_format_it_does_not_write_is_a_bug_not_a_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown export format 'pdf'"):
        run_any(parquet(tmp_path, "SELECT 1 AS a"), "pdf")


def run_any(pq: Path, fmt: str) -> ExportInfo:
    return export_table(
        pq,
        pq.parent / "export.bin",
        fmt,
        workdir=pq.parent,
        limits=Limits(),
        max_cell_chars=2000,
        markdown_rows=500,
    )


def test_the_hints_name_only_what_the_call_can_change() -> None:
    assert export_hint("csv") == (
        "Omit output_format and query the Parquet, or send fewer rows or columns; you were not "
        "charged."
    )
    assert export_hint("xlsx").startswith("Ask for csv or ndjson instead, or omit output_format")
    # A file has no 64 KiB limit: before, a refused markdown export did not say so.
    assert export_hint("markdown").startswith(
        "Ask for csv or ndjson instead, or omit output_format"
    )


# ------------------------------------------------------------------------------ wide tables
def _select_list(sql: str) -> list[str]:
    """The top-level entries of ``SELECT a, f(b, c), ... FROM source``."""
    body = sql.removeprefix("SELECT ").rsplit(" FROM ", 1)[0]
    entries, depth, start, quoted = [], 0, 0, False
    for i, ch in enumerate(body):
        if ch == "'":
            quoted = not quoted
        elif quoted:
            continue
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "," and depth == 0:
            entries.append(body[start:i].strip())
            start = i + 1
    return [*entries, body[start:].strip()]


def test_the_aggregate_pass_asks_in_bounded_selects_with_no_conjunction(tmp_path: Path) -> None:
    """DuckDB plans one SELECT in time quadratic in its expressions when an aggregate holds a
    conjunction: with one ``count_if(isnan(x) OR isinf(x))`` per column in a single SELECT, a
    json export of 4,000 float columns took 10.8 s, and a csv of 2,000 text columns (``AND
    NOT``) 29 s, a 504 nobody paid for that held a job slot (review 2026-11-30). Mixed kinds
    side by side also check that every answer comes back to its own column across SELECTs."""
    wide = 300  # of each kind: 900 columns, past one SELECT's share in every format
    columns_sql = ", ".join(
        f"'nan'::DOUBLE AS d{i}, '=x' AS t{i}, TIMESTAMP '2025-01-02 03:04:05.0005' AS ts{i}"
        for i in range(wide)
    )
    pq = parquet(tmp_path, f"SELECT {columns_sql}")
    con = duckdb.connect()
    asked: list[str] = []

    class Recording:
        def execute(self, sql: str) -> Any:
            asked.append(sql)
            return con.execute(sql)

    source = f"read_parquet('{pq}')"
    rel = con.sql(f"SELECT * FROM {source}")
    columns = list(zip(rel.columns, rel.types, strict=True))
    decide, decided = export_module._Rules.decide, {}
    for fmt in ("csv", "json", "xlsx"):
        asked.clear()
        decided[fmt] = decide(Recording(), source, columns, fmt)  # type: ignore[arg-type]
        entries = [_select_list(sql) for sql in asked]
        assert len(entries) > 1, fmt
        assert max(len(e) for e in entries) <= export_module._AGGREGATES_PER_SELECT
        assert [x for e in entries for x in e if " OR " in x or " AND " in x] == []
    assert decided["csv"].notes == [
        "300 values in columns 't0', 't1', 't2', 't3', 't4', ... start with =, +, - or @ (or a "
        "tab or carriage return): a spreadsheet may run them as formulas; for Excel ask for xlsx."
    ]
    json_rules = decided["json"]
    assert json_rules.non_finite == {(3 * i + 1, ()) for i in range(wide)}
    assert len(json_rules.notes) == wide
    xlsx_notes = decided["xlsx"].notes
    assert len(xlsx_notes) == 2 * wide
    assert xlsx_notes[:2] == [
        "1 NaN or infinite value in column 'd0' is written as the text nan, inf or -inf: Excel "
        "numbers have none.",
        "1 value in column 'ts0' has digits finer than a millisecond, which Excel does not keep.",
    ]
    assert xlsx_notes[-1] == (
        "1 value in column 'ts299' has digits finer than a millisecond, which Excel does not keep."
    )


@pytest.mark.parametrize(
    ("fmt", "value"), [("json", "'nan'::DOUBLE"), ("xlsx", "'nan'::DOUBLE"), ("csv", "'=x'")]
)
def test_a_table_of_4000_columns_exports_in_seconds(tmp_path: Path, fmt: str, value: str) -> None:
    """Before, on one laptop core: 10.8 s (json), about 9 s (xlsx) and nearly 2 minutes (csv),
    where converting the same table took about a second; on Modal's quarter of a core the
    export ran out of the convert's 60 s. Now under a second each (the json COPY's
    ``list_filter`` included: a CASE per column took 4.95 s for 8,000). An in-process bound,
    not an isolated job's: it leaves a slow CI runner room and still fails the quadratic plan."""
    pq = parquet(tmp_path, "SELECT " + ", ".join(f"{value} AS c{i}" for i in range(4000)))
    started = time.perf_counter()
    info, out = run(pq, fmt)
    took = time.perf_counter() - started
    assert info.rows == 1
    assert out.stat().st_size == info.size_bytes
    assert took < 6, f"{fmt} export of 4,000 columns took {took:.1f} s"


# ------------------------------------------------------------------------------ markdown
def test_markdown_is_cut_to_its_row_limit(tmp_path: Path) -> None:
    pq = parquet(tmp_path, "SELECT * FROM range(1000) t(a)")
    out = pq.parent / "export.md"
    info = export_table(
        pq, out, "markdown", workdir=pq.parent, limits=Limits(), max_cell_chars=50, markdown_rows=3
    )
    assert info.text == "| a |\n|---|\n| 0 |\n| 1 |\n| 2 |"
    assert (info.rows, info.truncated) == (3, True)
    assert info.notes == [
        "The markdown table holds the first 3 of 1,000 rows; ask for csv or ndjson to get them all."
    ]
    assert info.size_bytes == len(info.text.encode())
    assert not out.exists()  # inline: nothing is written


def test_markdown_is_cut_to_64_kib(tmp_path: Path) -> None:
    pq = parquet(tmp_path, "SELECT repeat('x', 1000) AS a FROM range(500)")
    info, _ = run(pq, "markdown")
    assert info.text is not None
    assert len(info.text.encode()) <= MAX_MARKDOWN_BYTES
    assert info.truncated
    assert info.rows == info.text.count("\n") - 1  # the header and its rule are two lines
    assert 0 < info.rows < 500


def test_markdown_of_a_small_table_is_whole(tmp_path: Path) -> None:
    info, _ = run(parquet(tmp_path, "SELECT 1 AS a, 'x|y' AS b"), "markdown")
    assert info.text == "| a | b |\n|---|---|\n| 1 | x\\|y |"
    assert (info.rows, info.truncated, info.notes) == (1, False, [])


def test_a_markdown_header_over_64_kib_is_refused(tmp_path: Path) -> None:
    names = ", ".join(f"1 AS {'c' * 60}{i}" for i in range(1200))
    with pytest.raises(InputTooLarge) as info:
        run(parquet(tmp_path, f"SELECT {names}"), "markdown")
    assert info.value.message == (
        "The table's header row alone is over the 64 KiB a markdown export holds."
    )


def test_a_markdown_table_whose_first_row_is_over_64_kib_is_refused(tmp_path: Path) -> None:
    """Before: the header alone, rows 0, truncated, and a note to ask for csv, settled as a
    success for no row of the table (review 2026-11-30). Eleven columns of Chinese text pass
    64 KiB in one row: cells are cut to max_cell_chars (2,000 characters, 3 bytes each)."""
    text = "数据清洗与转换" * 300
    answers = [f"'{text}' AS answer_{i}" for i in range(11)]
    with pytest.raises(InputTooLarge) as info:
        run(parquet(tmp_path, f"SELECT {', '.join(answers)} FROM range(20)"), "markdown")
    assert info.value.message == (
        "The table's first row alone is over the 64 KiB a markdown export holds."
    )
    assert info.value.hint == export_hint("markdown")
    assert info.value.details["limit_bytes"] == MAX_MARKDOWN_BYTES
    # Ten such columns fit one row (60 KB) and not two: a cut table, as before.
    ten = parquet(tmp_path, f"SELECT {', '.join(answers[:10])} FROM range(20)")
    fits, _ = run(ten, "markdown")
    assert (fits.rows, fits.truncated) == (1, True)


# ------------------------------------------------------------------------------ dependencies
def test_openpyxl_is_a_runtime_dependency() -> None:
    """The xlsx writer runs in production, and production images install no dev group
    (Dockerfile, modal-deploy.sh): as a dev dependency every local test passed and every
    deployed xlsx export failed."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    runtime = [d.split(">")[0].split("=")[0] for d in project["project"]["dependencies"]]
    dev = [d.split(">")[0].split("=")[0] for d in project["dependency-groups"]["dev"]]
    assert "openpyxl" in runtime
    assert "openpyxl" not in dev
    lock = (ROOT / "uv.lock").read_text()
    package = lock.split('name = "aimart-parquet"', 1)[1].split("[package.metadata]", 1)[0]
    assert '{ name = "openpyxl" }' in package.split("[package.optional-dependencies]")[0]


def test_importing_the_export_module_does_not_import_openpyxl() -> None:
    """The forkserver preloads engine modules into every child: openpyxl at import time would
    add about 24.5 MB to every job, xlsx or not."""
    probe = "import sys, aimart_parquet.engine.export; print('openpyxl' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"


def test_nested_values_from_a_callers_parquet_follow_the_rules(tmp_path: Path) -> None:
    """Shapes only a caller's Parquet brings: fixed-size lists, lists of wide integers, maps
    with integer keys, nested timestamps of another unit. ``list_min(#2)`` once failed to bind
    (DuckDB's list_min is a macro, and a macro takes no positional reference)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    work = tmp_path / "callers"
    work.mkdir()
    path = work / "out.parquet"
    table = pa.table(
        {
            "fixed": pa.array([[1.0, float("nan")], None], type=pa.list_(pa.float64(), 2)),
            "ids": pa.array([[2**60, 1], [2]], type=pa.list_(pa.int64())),
            "codes": pa.array([[(1, "a")], None], type=pa.map_(pa.int64(), pa.string())),
            "times": pa.array(
                [[dt.datetime(2025, 1, 2, 3, 4, 5)], None], pa.list_(pa.timestamp("ms"))
            ),
        }
    )
    pq.write_table(table, path)
    info, out = run(path, "json")
    assert strict(out.read_bytes()) == [
        {
            "fixed": [1.0, None],
            "ids": ["1152921504606846976", "1"],
            "codes": {"1": "a"},
            "times": ["2025-01-02T03:04:05"],
        },
        {"fixed": None, "ids": ["2"], "codes": None, "times": None},
    ]
    assert info.notes == [
        "1 NaN or infinite value in column 'fixed' at fixed[] is null: JSON has no NaN or "
        "Infinity.",
        "Column 'ids' at ids[] is written as text: it holds integers beyond "
        "+-9,007,199,254,740,991, which JSON readers round.",
    ]
    _, as_csv = run(path, "csv")
    header, first, _ = list(csv.reader(io.StringIO(as_csv.read_text(), newline="")))
    assert strict(dict(zip(header, first, strict=True))["ids"]) == ["1152921504606846976", "1"]
