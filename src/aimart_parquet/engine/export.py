"""Write a converted table out again in the format an agent asked for, beside its Parquet.

convert's ``output_format`` (csv, json, ndjson, jsonl, xlsx or markdown) is served from the
Parquet the conversion has just written, never from a second reading of the input: the export
holds exactly the rows and types the report describes. ``Service._export`` runs it as a second
isolated job inside the convert's job slot, on a DuckDB connection of its own with one thread
(an ordered COPY on two threads held 400-650 MB, see convert.py), within what is left of the
convert's deadline. A job of its own rather than code inside ``convert_file``: the parent knows
which of the two failed, and says so in the hint.

Every difference between an export and its Parquet is a note, decided per column (per path,
inside nested values) from one aggregate pass before anything is written:

* csv: RFC 4180, a header row, UTF-8 without a BOM, LF line ends; NULL is an empty field and
  '' is written ``""`` (in a table of one column a NULL is so an empty line, which many
  readers skip: a note counts them). Values are exact and are never formula-escaped (exact
  values are the product, and xlsx is safe by construction): cells that a spreadsheet would
  run as formulas are counted in a note instead. Nested values are JSON text, under the JSON
  rules.
* json (one array), ndjson and jsonl (one object per line, the same bytes): strict RFC 8259.
  DuckDB writes NaN and Infinity bare, which no strict parser reads, so they are null; an
  integer column past +-(2^53 - 1) is text, as JavaScript readers round it (AGENTS.md:
  "Integer SUM() is HUGEINT"); a decimal of more than 15 significant digits is text of its
  exact digits, and any other decimal a JSON number.
* xlsx: one sheet, 'data', written by openpyxl in write-only mode from 2,048-row Arrow batches.
  Every text cell and header is an inline string, never a formula, whatever it starts with
  (openpyxl reads '=...' as a formula and '#N/A' as an error unless told), and a text cell
  starting with = + - @, a tab or CR also carries Excel's quote prefix. Excel holds 15 digits
  and dates from 1900 to 9999: columns past those are text, with a note.
* markdown: preview's Markdown table (``tabular.render`` escapes it), cut to the rows that fit
  64 KiB, inline in the result and never stored; a table whose first row alone is over that
  is refused (413), as no row of it could be delivered.

openpyxl is imported inside the xlsx writer: the forkserver preloads engine.tabular and
engine.convert into every child (engine/isolate.py), and a top-level import here, if this
module were ever preloaded, would add about 24.5 MB to each job.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import duckdb
import pyarrow.parquet as pq
from duckdb.sqltypes import DuckDBPyType

from aimart_parquet.engine.duck import connect, ident, literal
from aimart_parquet.engine.tabular import preview
from aimart_parquet.errors import InputTooLarge, InvalidInput, without_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from aimart_parquet.engine.limits import Limits

MEDIA_TYPES: dict[str, str] = {
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "ndjson": "application/x-ndjson",
    "jsonl": "application/x-ndjson",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "markdown": "text/markdown; charset=utf-8",
}
EXTENSIONS: dict[str, str] = {
    "csv": "csv",
    "json": "json",
    "ndjson": "ndjson",
    "jsonl": "jsonl",
    "xlsx": "xlsx",
    "markdown": "md",
}
_JSON_FORMATS = frozenset({"json", "ndjson", "jsonl"})
MAX_MARKDOWN_BYTES = 64 * 1024
# Nesting deeper than this is refused (422) rather than rebuilt: the expressions grow with each
# level, and tabular's cut stops at the same depth.
MAX_DEPTH = 16
XLSX_MAX_ROWS = 1_048_575  # Excel's 1,048,576 rows, less the header
XLSX_MAX_COLUMNS = 16_384
XLSX_MAX_UNITS = 32_767  # UTF-16 code units in one cell
_BATCH_ROWS = 2048
_JSON_SAFE_INT = 2**53 - 1
_XLSX_DIGITS = 15  # what an Excel number (a double) keeps
_DOUBLE_DIGITS = 15  # significant digits any decimal keeps through a double
_MIB = 1024 * 1024

_SMALL_INTS = frozenset({"tinyint", "smallint", "integer", "utinyint", "usmallint", "uinteger"})
_WIDE_INTS = frozenset({"bigint", "ubigint", "hugeint", "uhugeint"})
_FLOATS = frozenset({"float", "double"})
_NESTED = frozenset({"list", "array", "struct", "map"})
_ISO_TIMESTAMPS = {"timestamp": "", "timestamp with time zone": "+00:00"}
_CAST_TIMESTAMPS = frozenset({"timestamp_ns", "timestamp_ms", "timestamp_s"})
_DATES = frozenset({"date", *_ISO_TIMESTAMPS, *_CAST_TIMESTAMPS})

# What a spreadsheet may run as a formula when it opens a CSV, unless the cell is a plain number.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_SQL = "['=', '+', '-', '@', chr(9), chr(13)]"
_NUMBER = r"([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][+-]?[0-9]+)?"
_PLAIN_NUMBER = f"[+-]?{_NUMBER}"
_SIGNED_NUMBER = f"[+-]{_NUMBER}"  # the plain numbers that start like a formula ('-5')
# DuckDB plans one SELECT in time quadratic in its expressions for some shapes: a conjunction
# (OR, AND NOT) or a CASE in each. One aggregate per column took 8.4 s for 4,000 float columns
# of one row, and a CSV of 2,000 text columns 29 s (review 2026-11-30): a 504 nobody paid for,
# holding a job slot all the while. The aggregates hold no conjunction, and are asked in
# SELECTs of at most this many, which bounds what is left (csv's text of a timestamp is a
# CASE): 0.2 s for 4,000 float columns.
_AGGREGATES_PER_SELECT = 256
# XML 1.0 has no form for these; openpyxl refuses the controls (IllegalCharacterError, a 500).
# The C0 controls but tab, LF and CR, and U+FFFE and U+FFFF. Written as all C0 controls less
# those three (the lookbehind): CodeQL reads a range such as 0x0E-0x1F as a likely typo, and
# a range from 0x00 as meant (py/overly-large-range), as in sources.py.
_XML_ILLEGAL = re.compile(r"[\x00-\x1f￾￿](?<![\t\n\r])")


@dataclass(frozen=True)
class ExportInfo:
    """What the export job reports back to the service: never a path."""

    rows: int
    size_bytes: int
    sha256: str
    notes: list[str] = field(default_factory=list)
    text: str | None = None  # markdown only
    truncated: bool | None = None  # markdown only


def export_hint(fmt: str) -> str:
    """What a caller whose export failed can change, in this call's own terms."""
    # xlsx and markdown have limits of their own (cells, sheet size, 64 KiB inline) that a
    # csv or ndjson file of the same table does not.
    first = (
        "Ask for csv or ndjson instead, or omit output_format and query the Parquet"
        if fmt in {"xlsx", "markdown"}
        else "Omit output_format and query the Parquet"
    )
    return f"{first}, or send fewer rows or columns; you were not charged."


def xlsx_refusal(rows: int, columns: int, max_cells: int) -> InputTooLarge | None:
    """Why a table of ``rows`` x ``columns`` cannot be an xlsx export, or None.

    The service asks before the export job starts, from the report; the job asks again.
    """
    hint = export_hint("xlsx")
    cells = rows * columns
    if cells > max_cells:
        return InputTooLarge(
            f"The table has {cells:,} cells ({rows:,} rows x {columns:,} columns), over the "
            f"{max_cells:,}-cell limit for an xlsx export.",
            hint=hint,
            cells=cells,
            limit_cells=max_cells,
        )
    if columns > XLSX_MAX_COLUMNS:
        return InputTooLarge(
            f"The table has {columns:,} columns, over the {XLSX_MAX_COLUMNS:,} an xlsx sheet "
            "holds.",
            hint=hint,
            columns=columns,
            limit_columns=XLSX_MAX_COLUMNS,
        )
    if rows > XLSX_MAX_ROWS:
        return InputTooLarge(
            f"The table has {rows:,} rows, over the {XLSX_MAX_ROWS:,} an xlsx sheet holds "
            "below its header.",
            hint=hint,
            rows=rows,
            limit_rows=XLSX_MAX_ROWS,
        )
    return None


def export_table(
    parquet: Path,
    out: Path,
    fmt: str,
    *,
    workdir: Path,
    limits: Limits,
    max_cell_chars: int,
    markdown_rows: int,
) -> ExportInfo:
    """Write ``parquet`` as ``fmt`` to ``out`` (markdown: return it as text, writing nothing).

    ``workdir`` holds both files and is the only directory DuckDB may touch. Every failure a
    caller can cause is typed: a cap (413), nesting too deep or a value the format cannot hold
    (422); DuckDB running out of memory is a 413.
    """
    if fmt == "markdown":
        return _markdown(parquet, rows=markdown_rows, max_chars=max_cell_chars)
    if fmt not in MEDIA_TYPES:
        msg = f"unknown export format {fmt!r}"
        raise ValueError(msg)
    tmp = workdir / "duck_tmp"
    tmp.mkdir(exist_ok=True)
    con = connect(
        memory_limit=limits.duckdb_memory_limit,
        threads=1,
        allowed_dirs=[workdir],
        temp_dir=tmp,
        max_temp_size=limits.duckdb_max_temp_size,
    )
    try:
        source = f"read_parquet({literal(str(parquet))})"
        rel = con.sql(f"SELECT * FROM {source}")
        # Columns are named, never #n: DuckDB's list_min and list_max are macros, and a macro
        # refuses a positional reference ('list_min(#2)' does not bind). convert's Parquet has
        # unique names, letter case aside (make_unique; DuckDB writes 'A_1' beside 'a').
        columns = list(zip(rel.columns, rel.types, strict=True))
        rows = pq.read_metadata(parquet).num_rows
        if fmt == "xlsx":
            refusal = xlsx_refusal(rows, len(columns), limits.max_export_xlsx_cells)
            if refusal is not None:
                raise refusal
        for name, kind in columns:
            if _depth(kind) > MAX_DEPTH:
                raise InvalidInput(
                    f"Column {name!r} nests values more than {MAX_DEPTH} levels deep, deeper "
                    f"than a {fmt} export writes.",
                    hint=export_hint(fmt),
                )
        rules = _Rules.decide(con, source, columns, fmt)
        if fmt == "xlsx":
            notes = [*rules.notes, *_write_xlsx(con, source, columns, rules, out)]
        else:
            exprs = []
            for i, (name, kind) in enumerate(columns, start=1):
                expr = ident(name)
                sql = (
                    _csv(expr, kind, i, rules)
                    if fmt == "csv"
                    else _json(expr, kind, i, (), 0, rules)
                )
                exprs.append(f"{sql or expr} AS {ident(name)}")
            options = {
                "csv": "FORMAT csv, HEADER true, DELIMITER ','",
                "json": "FORMAT json, ARRAY true",
            }.get(fmt, "FORMAT json")
            con.execute(
                f"COPY (SELECT {', '.join(exprs)} FROM {source}) TO {literal(str(out))} ({options})"
            )
            notes = rules.notes
    except duckdb.OutOfMemoryException as exc:
        raise InputTooLarge(
            f"The {fmt} export needs more memory than this server allows.",
            hint=export_hint(fmt),
        ) from exc
    except (duckdb.ConversionException, duckdb.InvalidInputException) as exc:
        raise InvalidInput(
            f"The table holds values a {fmt} export cannot write: {without_paths(exc, workdir)}",
            hint=export_hint(fmt),
        ) from exc
    finally:
        con.close()
    size = out.stat().st_size
    if size > limits.max_export_bytes:
        out.unlink(missing_ok=True)  # the job's files count toward its memory cap
        raise InputTooLarge(
            f"The {fmt} export is {_size(size)}, over the {_size(limits.max_export_bytes)} limit "
            "for an export.",
            hint=export_hint(fmt),
            export_bytes=size,
            limit_bytes=limits.max_export_bytes,
        )
    return ExportInfo(rows=rows, size_bytes=size, sha256=_sha256(out), notes=notes)


# ---------------------------------------------------------------------- one aggregate pass
@dataclass
class _Rules:
    """What the aggregate pass decided: values written as text or as null, and the notes.

    Keys are (1-based column, path inside the value): ``()`` is the column itself, and a path
    is made of '[]' (list items), '.name' (struct fields) and '{}' (map values).
    """

    fmt: str
    as_text: set[tuple[int, tuple[str, ...]]] = field(default_factory=set)
    non_finite: set[tuple[int, tuple[str, ...]]] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)

    @classmethod
    def decide(
        cls,
        con: duckdb.DuckDBPyConnection,
        source: str,
        columns: list[tuple[str, DuckDBPyType]],
        fmt: str,
    ) -> _Rules:
        rules = cls(fmt)
        aggregates: list[str] = []
        checks: list[Callable[[list[Any]], None]] = []

        def ask(*sql: str) -> list[int]:
            aggregates.extend(sql)
            return list(range(len(aggregates) - len(sql), len(aggregates)))

        formulas: list[tuple[str, int]] = []
        for i, (name, kind) in enumerate(columns, start=1):
            expr = ident(name)
            if fmt in _JSON_FORMATS or kind.id in _NESTED:
                for path, leaf, sql, listed in _leaves(expr, kind, (), 0, listed=False):
                    checks.append(rules._json_leaf(i, name, path, leaf, sql, listed, ask))
            elif fmt == "xlsx":
                checks.append(rules._xlsx_column(i, name, kind, ask))
            if fmt == "csv" and _is_text(kind):
                text = _text(expr, kind)
                # The cells that start like a formula, less the signed numbers among them: the
                # same count as 'starts like one AND NOT a plain number', without the AND NOT.
                [at] = ask(
                    f"count_if(list_contains({_FORMULA_SQL}, left({text}, 1))) - "
                    f"count_if(regexp_full_match({text}, {literal(_SIGNED_NUMBER)}))"
                )
                formulas.append((name, at))
        # A null in a table of one column is a row with nothing on it: pandas, pyarrow and
        # Python's csv.DictReader skip blank lines, so they read fewer rows than export.rows.
        blank: list[int] = []
        if fmt == "csv" and len(columns) == 1:
            blank = ask(f"count(*) - count({ident(columns[0][0])})")
        values: list[Any] = []
        for start in range(0, len(aggregates), _AGGREGATES_PER_SELECT):
            part = aggregates[start : start + _AGGREGATES_PER_SELECT]
            row = con.execute(f"SELECT {', '.join(part)} FROM {source}").fetchone()
            values.extend(row if row is not None else [None] * len(part))
        for check in checks:
            check(values)
        if fmt == "csv":
            rules._formula_note(
                [(name, int(values[at] or 0)) for name, at in formulas],
                sum(1 for name, _ in columns if _looks_like_formula(name)),
            )
            if blank and (count := int(values[blank[0]] or 0)):
                rules.notes.append(
                    f"{_n(count, 'row')} {_be(count)} null in the table's only column and "
                    f"written as {'an empty line' if count == 1 else 'empty lines'}, which "
                    "readers that skip blank lines (pandas, pyarrow, Python's csv.DictReader) "
                    "drop; ask for ndjson to keep every row."
                )
        return rules

    def _json_leaf(
        self,
        col: int,
        name: str,
        path: tuple[str, ...],
        kind: DuckDBPyType,
        values: str,
        listed: bool,
        ask: Callable[..., list[int]],
    ) -> Callable[[list[Any]], None]:
        """The aggregates one JSON leaf needs, and the decision they make, as a callback."""
        where = f"column {name!r}" + (f" at {name}{''.join(path)}" if path else "")
        key = (col, path)
        kid = kind.id
        if kid in _FLOATS:
            [at] = ask(
                f"sum(len(list_filter({values}, lambda aimart_x: NOT isfinite(aimart_x))))"
                if listed
                else f"count_if(NOT isfinite({values}))"
            )

            def floats(got: list[Any]) -> None:
                if count := int(got[at] or 0):
                    self.non_finite.add(key)
                    self.notes.append(
                        f"{_n(count, 'NaN or infinite value')} in {where} "
                        f"{_be(count)} null: JSON has no NaN or Infinity."
                    )

            return floats
        if kid in _WIDE_INTS:
            low, high = ask(
                *(
                    (f"min(list_min({values}))", f"max(list_max({values}))")
                    if listed
                    else (f"min({values})", f"max({values})")
                )
            )

            def wide(got: list[Any]) -> None:
                if (got[low] is not None and got[low] < -_JSON_SAFE_INT) or (
                    got[high] is not None and got[high] > _JSON_SAFE_INT
                ):
                    self.as_text.add(key)
                    self.notes.append(
                        f"{where[:1].upper()}{where[1:]} is written as text: it holds integers beyond "
                        f"+-{_JSON_SAFE_INT:,}, which JSON readers round."
                    )

            return wide
        digits = _digits_sql("aimart_x" if listed else values)
        [at] = ask(
            f"max(list_max(list_transform({values}, lambda aimart_x: {digits})))"
            if listed
            else f"max({digits})"
        )

        def decimals(got: list[Any]) -> None:
            if int(got[at] or 0) > _DOUBLE_DIGITS:
                self.as_text.add(key)
                self.notes.append(
                    f"{where[:1].upper()}{where[1:]} is written as text of its exact digits: it holds "
                    f"decimals of more than {_DOUBLE_DIGITS} significant digits, which JSON "
                    "numbers round."
                )

        return decimals

    def _xlsx_column(
        self, col: int, name: str, kind: DuckDBPyType, ask: Callable[..., list[int]]
    ) -> Callable[[list[Any]], None]:
        """The aggregates a top-level xlsx column needs, and what they decide."""
        expr, key, kid = ident(name), (col, ()), kind.id
        if kid in _WIDE_INTS:
            low, high = ask(f"min({expr})", f"max({expr})")
            big = 10**_XLSX_DIGITS

            def wide(got: list[Any]) -> None:
                if (got[low] is not None and got[low] <= -big) or (
                    got[high] is not None and got[high] >= big
                ):
                    self.as_text.add(key)
                    self.notes.append(
                        f"Column {name!r} is written as text: it holds integers of 16 digits "
                        "or more, which Excel rounds to 15."
                    )

            return wide
        if kid == "decimal":
            [at] = ask(f"max({_digits_sql(expr)})")

            def decimals(got: list[Any]) -> None:
                if int(got[at] or 0) > _XLSX_DIGITS:
                    self.as_text.add(key)
                    self.notes.append(
                        f"Column {name!r} is written as text of its exact digits: it holds "
                        f"decimals of more than {_XLSX_DIGITS} significant digits, which Excel "
                        "rounds."
                    )

            return decimals
        if kid in _FLOATS:
            [at] = ask(f"count_if(NOT isfinite({expr}))")

            def floats(got: list[Any]) -> None:
                if count := int(got[at] or 0):
                    self.notes.append(
                        f"{_n(count, 'NaN or infinite value')} in column {name!r} {_be(count)} "
                        "written as the text nan, inf or -inf: Excel numbers have none."
                    )

            return floats
        if kid in _DATES:
            as_ts = expr if kid == "date" else f"CAST({expr} AS TIMESTAMP)"
            first, last = (
                ("DATE '1900-01-01'", "DATE '9999-12-31'")
                if kid == "date"
                else ("TIMESTAMP '1900-01-01'", "TIMESTAMP '9999-12-31 23:59:59.999999'")
            )
            outside, finer = ask(
                # An infinite date is past both ends, so it is counted here too.
                f"count_if({as_ts} < {first}) + count_if({as_ts} > {last})",
                # Excel keeps times to the millisecond; nanoseconds go when cast to TIMESTAMP.
                # Both functions give sub-minute digits, and null for an infinite value.
                "0"
                if kid == "date"
                else f"count_if(nanosecond({expr}) % 1000000 <> 0)"
                if kid == "timestamp_ns"
                else f"count_if(microsecond({as_ts}) % 1000 <> 0)",
            )

            def dates(got: list[Any]) -> None:
                if int(got[outside] or 0):
                    self.as_text.add(key)
                    self.notes.append(
                        f"Column {name!r} is written as text: it holds dates outside 1900-01-01 "
                        "to 9999-12-31 (or infinite ones), which Excel cannot show as dates."
                    )
                    return
                if kid == "timestamp with time zone":
                    self.notes.append(
                        f"Column {name!r} is written as UTC wall time: Excel times have no zone."
                    )
                self._finer(name, int(got[finer] or 0))

            return dates
        if kid == "time":
            # DuckDB's TIME runs to 24:00:00, which no Python (or Excel) time is.
            midnight, finer = ask(
                f"count_if({expr} >= TIME '24:00:00')",
                f"count_if(microsecond({expr}) % 1000 <> 0)",
            )

            def times(got: list[Any]) -> None:
                if int(got[midnight] or 0):
                    self.as_text.add(key)
                    self.notes.append(
                        f"Column {name!r} is written as text: it holds 24:00:00, which Excel "
                        "cannot show as a time."
                    )
                    return
                self._finer(name, int(got[finer] or 0))

            return times
        return lambda got: None

    def _finer(self, name: str, count: int) -> None:
        if count:
            self.notes.append(
                f"{_n(count, 'value')} in column {name!r} {_have(count)} digits finer than a "
                "millisecond, which Excel does not keep."
            )

    def _formula_note(self, cells: list[tuple[str, int]], headers: int) -> None:
        """The CSV note for cells (and column names) a spreadsheet may run as formulas."""
        hit = [(name, n) for name, n in cells if n]
        count = sum(n for _, n in hit)
        parts = []
        if hit:
            names = ", ".join(repr(name) for name, _ in hit[:5]) + (", ..." if len(hit) > 5 else "")
            parts.append(f"{_n(count, 'value')} in column{'s' if len(hit) > 1 else ''} {names}")
        if headers:
            parts.append(_n(headers, "column name"))
        if parts:
            verb = "starts" if count + headers == 1 else "start"
            self.notes.append(
                f"{' and '.join(parts)} {verb} with =, +, - or @ (or a tab or carriage return): "
                "a spreadsheet may run them as formulas; for Excel ask for xlsx."
            )


def _leaves(
    expr: str, kind: DuckDBPyType, path: tuple[str, ...], level: int, *, listed: bool
) -> Iterator[tuple[tuple[str, ...], DuckDBPyType, str, bool]]:
    """The values JSON writes with a rule (floats, wide integers, decimals) inside ``expr``.

    Yields (path, type, SQL, listed): with ``listed`` the SQL is, per row, a list of every value
    at that path (lists flattened, struct fields extracted item by item, map values taken).
    """
    kid = kind.id
    if kid in _FLOATS or kid in _WIDE_INTS or kid == "decimal":
        yield path, kind, expr, listed
        return
    if kid in {"list", "array"}:
        inner = f"flatten({expr})" if listed else expr
        yield from _leaves(inner, _children(kind)[0][1], (*path, "[]"), level + 1, listed=True)
    elif kid == "struct":
        var = f"aimart_s{level}"
        for name, child in _children(kind):
            part = (
                f"list_transform({expr}, lambda {var}: struct_extract({var}, {literal(name)}))"
                if listed
                else f"struct_extract({expr}, {literal(name)})"
            )
            yield from _leaves(part, child, (*path, f".{name}"), level + 1, listed=listed)
    elif kid == "map":
        var = f"aimart_m{level}"
        inner = (
            f"flatten(list_transform({expr}, lambda {var}: map_values({var})))"
            if listed
            else f"map_values({expr})"
        )
        yield from _leaves(inner, _children(kind)[1][1], (*path, "{}"), level + 1, listed=True)


def _digits_sql(value: str) -> str:
    """Significant digits of a decimal value: no sign, point, or leading and trailing zeros."""
    return f"length(trim(replace(replace(CAST({value} AS VARCHAR), '-', ''), '.', ''), '0'))"


def _looks_like_formula(text: str) -> bool:
    return text.startswith(FORMULA_STARTS) and re.fullmatch(_PLAIN_NUMBER, text) is None


# ---------------------------------------------------------------------- rendering
def _children(kind: DuckDBPyType) -> list[tuple[str, DuckDBPyType]]:
    return [(name, t) for name, t in kind.children if isinstance(t, DuckDBPyType)]


def _depth(kind: DuckDBPyType) -> int:
    if kind.id not in _NESTED:
        return 0
    return 1 + max((_depth(t) for _, t in _children(kind)), default=0)


def _is_text(kind: DuckDBPyType) -> bool:
    """Whether CSV writes this column as text (``_text``) rather than a number or JSON."""
    kid = kind.id
    return not (
        kid in _NESTED
        or kid in _SMALL_INTS
        or kid in _WIDE_INTS
        or kid in _FLOATS
        or kid in {"decimal", "boolean"}
    )


def _text(expr: str, kind: DuckDBPyType) -> str:
    """A scalar as text: times as preview's isoformat writes them, BLOB as lowercase hex.

    Connections run in UTC (engine/duck.py), so an instant is written in UTC.
    """
    kid = kind.id
    if kid in _ISO_TIMESTAMPS:
        zone = _ISO_TIMESTAMPS[kid]
        return (
            f"CASE WHEN isinf({expr}) THEN CAST({expr} AS VARCHAR) "
            f"WHEN epoch_us({expr}) % 1000000 = 0 THEN strftime({expr}, '%Y-%m-%dT%H:%M:%S{zone}') "
            f"ELSE strftime({expr}, '%Y-%m-%dT%H:%M:%S.%f{zone}') END"
        )
    if kid in _CAST_TIMESTAMPS:
        return f"replace(CAST({expr} AS VARCHAR), ' ', 'T')"
    if kid == "blob":
        return f"lower(hex({expr}))"
    if kid == "time":
        # DuckDB drops a fraction's trailing zeros ('12:30:00.0005'); isoformat keeps six.
        text = f"CAST({expr} AS VARCHAR)"
        return f"CASE WHEN contains({text}, '.') THEN rpad({text}, 15, '0') ELSE {text} END"
    if kid == "varchar" and str(kind) == "VARCHAR":
        return expr
    return f"CAST({expr} AS VARCHAR)"


def _json(
    expr: str, kind: DuckDBPyType, col: int, path: tuple[str, ...], level: int, rules: _Rules
) -> str | None:
    """``expr`` as DuckDB must hold it for its JSON to be strict and follow ``rules``, or None
    when DuckDB writes it so already. Nested values are rebuilt with their own types (lists by
    ``list_transform``, structs by ``struct_pack``, maps with text keys), as tabular's cut is."""
    kid, key = kind.id, (col, path)
    if kid == "varchar":
        # A JSON column is written as the text it holds: embedded raw, invalid JSON text from a
        # caller's Parquet would make the whole file invalid.
        return None if str(kind) == "VARCHAR" else f"CAST({expr} AS VARCHAR)"
    if kid == "boolean" or kid in _SMALL_INTS:
        return None
    if kid in _WIDE_INTS:
        return f"CAST({expr} AS VARCHAR)" if key in rules.as_text else None
    if kid in _FLOATS:
        if key not in rules.non_finite:
            return None
        # Null when NaN or infinite. Not a CASE: the planner pays for a CASE (and an OR) in each
        # column quadratically (see _AGGREGATES_PER_SELECT): 'CASE WHEN isfinite(x) THEN x END'
        # took 4.95 s for 8,000 such columns of one row, this 1.19 s, and 25% more than the
        # CASE to write 2 million rows of 4.
        return f"list_filter([{expr}], lambda aimart_f: isfinite(aimart_f))[1]"
    if kid == "decimal":
        return f"CAST({expr} AS {'VARCHAR' if key in rules.as_text else 'DOUBLE'})"
    if kid in {"list", "array"}:
        var = f"aimart_v{level}"
        inner = _json(var, _children(kind)[0][1], col, (*path, "[]"), level + 1, rules)
        return None if inner is None else f"list_transform({expr}, lambda {var}: {inner})"
    if kid == "struct":
        fields = _children(kind)
        if not fields or any(not name for name, _ in fields):
            return f"to_json({expr})"  # unnamed fields cannot be packed; Parquet has none
        parts, changed = [], False
        for name, child in fields:
            part = f"struct_extract({expr}, {literal(name)})"
            inner = _json(part, child, col, (*path, f".{name}"), level + 1, rules)
            changed = changed or inner is not None
            parts.append(f"{ident(name)} := {inner or part}")
        if not changed:
            return None
        return f"CASE WHEN {expr} IS NULL THEN NULL ELSE struct_pack({', '.join(parts)}) END"
    if kid == "map":
        (_, key_kind), (_, value_kind) = _children(kind)[:2]
        kvar, vvar = f"aimart_k{level}", f"aimart_v{level}"
        # JSON object keys are text: a key is written as it would be as a value, never null.
        keys = (
            None
            if key_kind.id == "varchar" and str(key_kind) == "VARCHAR"
            else f"list_transform(map_keys({expr}), lambda {kvar}: {_text(kvar, key_kind)})"
        )
        inner = _json(vvar, value_kind, col, (*path, "{}"), level + 1, rules)
        if keys is None and inner is None:
            return None
        values = (
            f"map_values({expr})"
            if inner is None
            else f"list_transform(map_values({expr}), lambda {vvar}: {inner})"
        )
        return f"map({keys or f'map_keys({expr})'}, {values})"
    return _text(expr, kind)


def _csv(expr: str, kind: DuckDBPyType, col: int, rules: _Rules) -> str:
    """A top-level column as CSV writes it: numbers and text as they are, the rest as text."""
    if kind.id in _NESTED:
        return f"to_json({_json(expr, kind, col, (), 0, rules) or expr})"
    return _text(expr, kind) if _is_text(kind) else expr


# ---------------------------------------------------------------------- xlsx
def _write_xlsx(
    con: duckdb.DuckDBPyConnection,
    source: str,
    columns: list[tuple[str, DuckDBPyType]],
    rules: _Rules,
    out: Path,
) -> list[str]:
    """Write the sheet; the notes its cells needed (characters replaced, text cut)."""
    from openpyxl import Workbook  # noqa: PLC0415 - see the module docstring
    from openpyxl.cell import WriteOnlyCell  # noqa: PLC0415

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("data")
    text = _XlsxText(lambda value: WriteOnlyCell(ws, value=value))
    exprs, kinds = [], []
    for i, (name, kind) in enumerate(columns, start=1):
        sql, how = _xlsx(ident(name), kind, i, rules)
        exprs.append(f"{sql} AS {ident(name)}")
        kinds.append(how)
    ws.append([text.cell(name) for name, _ in columns])
    reader = con.execute(f"SELECT {', '.join(exprs)} FROM {source}").to_arrow_reader(_BATCH_ROWS)
    convert = [
        text.cell if how == "text" else text.number if how == "float" else None for how in kinds
    ]
    for batch in reader:
        values = [batch.column(j).to_pylist() for j in range(batch.num_columns)]
        for row in zip(*values, strict=True):
            ws.append(
                [
                    v if v is None or to is None else to(v)
                    for v, to in zip(row, convert, strict=True)
                ]
            )
    wb.save(str(out))
    return text.notes()


def _xlsx(expr: str, kind: DuckDBPyType, col: int, rules: _Rules) -> tuple[str, str]:
    """(SQL, how Python writes it) for a top-level column: 'text', 'float' or 'value'.

    Types are decided here, per column; text is handled per cell (``_XlsxText``).
    """
    kid = kind.id
    if (col, ()) in rules.as_text:
        return _text(expr, kind), "text"
    if kid in _NESTED:
        return f"to_json({_json(expr, kind, col, (), 0, rules) or expr})", "text"
    if kid == "boolean":
        return expr, "value"
    if kid in _SMALL_INTS or kid in _WIDE_INTS:
        return f"CAST({expr} AS BIGINT)", "value"
    if kid in _FLOATS:
        return f"CAST({expr} AS DOUBLE)", "float"
    if kid == "decimal":
        return f"CAST({expr} AS DOUBLE)", "value"
    if kid in {"date", "time"}:
        return expr, "value"
    if kid in _DATES:
        # An instant as its UTC wall time (connections run in UTC); nanoseconds cut to micro.
        return f"CAST({expr} AS TIMESTAMP)", "value"
    return _text(expr, kind), "text"


class _XlsxText:
    """Text cells: XML-safe, within Excel's 32,767 UTF-16 units, never a formula."""

    def __init__(self, make: Callable[[str], Any]) -> None:
        self._make = make
        self.replaced = self.cut = self.empty = 0

    def cell(self, value: str) -> Any:
        if not value:
            self.empty += 1  # openpyxl writes '' as an empty cell, as it writes null
            return None
        if _XML_ILLEGAL.search(value):
            value = _XML_ILLEGAL.sub("�", value)
            self.replaced += 1
        if len(value) > XLSX_MAX_UNITS // 2 and (shorter := _cut_units(value)) is not None:
            value = shorter
            self.cut += 1
        cell = self._make(value)
        cell.data_type = "s"  # openpyxl types '=1+1' as a formula and '#N/A' as an error
        if value.startswith(FORMULA_STARTS):
            cell.quotePrefix = True
        return cell

    def number(self, value: float) -> Any:
        """A double, or for NaN and infinity (no Excel number is either) their text."""
        if not math.isfinite(value):
            cell = self._make("nan" if math.isnan(value) else "inf" if value > 0 else "-inf")
            cell.data_type = "s"
            return cell
        return value

    def notes(self) -> list[str]:
        notes = []
        if self.replaced:
            notes.append(
                f"{_n(self.replaced, 'text cell')} held characters XML cannot carry (control "
                "characters, U+FFFE or U+FFFF); each became U+FFFD."
            )
        if self.cut:
            notes.append(
                f"{_n(self.cut, 'text cell')} {'was' if self.cut == 1 else 'were'} longer than "
                f"Excel's {XLSX_MAX_UNITS:,} characters and {'was' if self.cut == 1 else 'were'} "
                "cut, ending with '…'."
            )
        if self.empty:
            notes.append(
                f"{_n(self.empty, 'empty text value')} {_be(self.empty)} written as "
                f"{'an empty cell' if self.empty == 1 else 'empty cells'}, as missing values "
                "are: an xlsx sheet cannot tell them apart."
            )
        return notes


def _cut_units(text: str) -> str | None:
    """``text`` cut to ``XLSX_MAX_UNITS`` UTF-16 code units with a final '…'; None if it fits.

    Excel counts UTF-16 units, so a character outside the BMP (an emoji) counts two.
    """
    if len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF) <= XLSX_MAX_UNITS:
        return None
    used, end = 0, 0
    for ch in text:
        width = 2 if ord(ch) > 0xFFFF else 1
        if used + width > XLSX_MAX_UNITS - 1:  # room for the '…'
            break
        used += width
        end += 1
    return text[:end] + "…"


# ---------------------------------------------------------------------- markdown
def _markdown(parquet: Path, *, rows: int, max_chars: int) -> ExportInfo:
    """Preview's Markdown table of the first ``rows`` rows, cut to what fits 64 KiB."""
    result = preview(
        parquet, columns=None, offset=0, limit=rows, fmt="markdown", max_chars=max_chars
    )
    lines = (result.text or "").split("\n")  # render() turns every line break in a cell to a space
    head, body = lines[:2], lines[2:]
    size = len("\n".join(head).encode())
    if size > MAX_MARKDOWN_BYTES:
        raise InputTooLarge(
            f"The table's header row alone is over the {MAX_MARKDOWN_BYTES // 1024} KiB a "
            "markdown export holds.",
            hint=export_hint("markdown"),
            limit_bytes=MAX_MARKDOWN_BYTES,
        )
    kept = 0
    for line in body:
        need = len(line.encode()) + 1
        if size + need > MAX_MARKDOWN_BYTES:
            break
        size += need
        kept += 1
    if body and not kept:
        # Before: a header and no row, settled as a success (a table of 11 long Chinese text
        # columns passes 64 KiB in its first row, as cells are cut at max_cell_chars and only
        # then escaped). A call that can deliver no row of the table is not one to charge for.
        raise InputTooLarge(
            f"The table's first row alone is over the {MAX_MARKDOWN_BYTES // 1024} KiB a "
            "markdown export holds.",
            hint=export_hint("markdown"),
            limit_bytes=MAX_MARKDOWN_BYTES,
        )
    text = "\n".join(head + body[:kept])
    truncated = result.truncated or kept < len(body)
    total = result.total_rows if result.total_rows is not None else kept
    notes = (
        [
            f"The markdown table holds the first {kept:,} of {total:,} rows; ask for csv or "
            "ndjson to get them all."
        ]
        if truncated
        else []
    )
    data = text.encode()
    return ExportInfo(
        rows=kept,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        notes=notes,
        text=text,
        truncated=truncated,
    )


# ---------------------------------------------------------------------- helpers
def _n(count: int, noun: str) -> str:
    """'1 value', '2,000 values'."""
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def _be(count: int) -> str:
    return "is" if count == 1 else "are"


def _have(count: int) -> str:
    return "has" if count == 1 else "have"


def _size(n: int) -> str:
    if n % _MIB == 0:
        return f"{n // _MIB} MB"
    return f"{n / _MIB:.1f} MB" if n >= _MIB else f"{n:,} bytes"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
