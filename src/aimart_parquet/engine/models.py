"""Pydantic models shared by the engine, the REST API and the MCP tools.

These are the public contract: field descriptions become OpenAPI and MCP JSON Schema text that
LLMs read to decide how to call us, so they are written for that reader.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Any, Literal, cast, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from aimart_parquet.engine.text import encoding_refusal
from aimart_parquet.errors import InvalidRequest


class InputFormat(StrEnum):
    CSV = "csv"
    TSV = "tsv"
    JSON = "json"
    NDJSON = "ndjson"
    XLSX = "xlsx"
    XLS = "xls"
    ODS = "ods"
    SAV = "sav"
    ZSAV = "zsav"
    POR = "por"
    DTA = "dta"
    SAS7BDAT = "sas7bdat"
    XPT = "xpt"
    PARQUET = "parquet"
    PDF = "pdf"


class DateOrder(StrEnum):
    AUTO = "auto"
    DMY = "dmy"
    MDY = "mdy"
    YMD = "ymd"


class ValueLabelMode(StrEnum):
    METADATA = "metadata"
    APPLY = "apply"
    BOTH = "both"


ColumnType = Literal[
    "string", "int64", "float64", "bool", "date", "timestamp", "timestamptz", "decimal"
]

# What convert can return besides the Parquet. One type for REST, the upload form, MCP and the
# CLI, so every surface shows agents the same enum. jsonl is ndjson's bytes under its own name.
ExportFormat = Literal["csv", "json", "ndjson", "jsonl", "xlsx", "markdown"]
# output_format's values: 'parquet' (or null, or omitted) is today's answer, the Parquet only.
OutputFormatName = Literal["parquet", "csv", "json", "ndjson", "jsonl", "xlsx", "markdown"]
EXPORT_FORMATS: tuple[str, ...] = get_args(ExportFormat)
OUTPUT_FORMATS: tuple[str, ...] = get_args(OutputFormatName)
OUTPUT_FORMAT_DESCRIPTION = (
    "Also return the cleaned table in this format, beside the Parquet, for the same price: csv, "
    "json (one array of row objects), ndjson or jsonl (one object per line), xlsx (one sheet), "
    "or markdown (a table inline in export.text, cut to fit; export.truncated says so). A file "
    "comes back as export.download_url (in local mode, export.path beside the Parquet). Omit it "
    "(or pass parquet) for the Parquet only; inspect, preview and query read the Parquet, "
    "artifact.id."
)


def export_format(value: str | None) -> ExportFormat | None:
    """``output_format`` as convert serves it: None for the Parquet alone ('parquet', null or
    omitted), else the export's format. The upload form's field is plain text to FastAPI, so a
    value no surface offers is refused here, typed, as REST's schema and MCP's refuse it."""
    if value is None or value == "parquet":
        return None
    if value not in EXPORT_FORMATS:
        shown = value if len(value) <= 40 else value[:40] + "..."
        raise InvalidRequest(
            f"output_format {shown!r} is not one of: {', '.join(OUTPUT_FORMATS)}.",
            hint="Pass one of them, or omit output_format for the Parquet alone; you were not "
            "charged.",
        )
    return cast("ExportFormat", value)


def _duck_text(value: str) -> str:
    # DuckDB reads the SQL it is given as a C string: a NUL ends it. In a name or a null token
    # that cut the statement short inside a quote (a bare 500 after payment); in a query it
    # silently dropped everything after it ("SELECT * FROM data\0 WHERE ..." ran unfiltered).
    if "\x00" in value:
        msg = "must not contain a NUL character (\\x00)"
        raise ValueError(msg)
    # A lone surrogate ('\ud800' is a valid JSON escape) has no UTF-8 form, so DuckDB cannot be
    # given it: as a null token it raised UnicodeEncodeError, a 500 after payment, and in SQL
    # the parser's TypeError.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        msg = "must be valid Unicode text; it holds a lone surrogate (such as \\ud800)"
        raise ValueError(msg) from None
    return value


DuckText = AfterValidator(_duck_text)
"""For text that reaches DuckDB: refused when it holds a NUL (DuckDB reads it as the end of the
text) or a lone surrogate (it has no UTF-8 form)."""

# Values ``delimiter`` can never take: csv.reader refuses the quote character and line breaks
# (a ValueError, a bare 500 after payment), and a NUL ends the SQL literal DuckDB is given.
_UNUSABLE_DELIMITERS = {
    '"': "the quote character",
    "\n": "a line break",
    "\r": "a line break",
    "\x00": "NUL",
}
# The formats whose readers read ``encoding`` (through text.to_utf8) and ``delimiter``.
# SPSS/Stata/SAS pass ``encoding`` to pyreadstat, which names codecs as iconv does, not Python.
_TEXT = frozenset({InputFormat.CSV, InputFormat.TSV, InputFormat.JSON, InputFormat.NDJSON})
_DELIMITED = frozenset({InputFormat.CSV, InputFormat.TSV})
# One part of pdf_pages, as the PDF reader parses it: '3' or '1-5', spaces allowed.
_PAGE_RANGE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$")


def pdf_page_ranges(spec: str) -> list[tuple[int, int]]:
    """'1-3,7' -> [(1, 3), (7, 7)]; ValueError for a part no PDF has, decided from the text alone.

    How many pages a range selects depends on the document, so that is the reader's to check.
    """
    ranges: list[tuple[int, int]] = []
    for part in spec.split(","):
        match = _PAGE_RANGE.match(part)
        if not match:
            msg = f"pdf_pages {spec!r} is not a page list. Use a form like '1-3,7'."
            raise ValueError(msg)
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start < 1 or end < start:
            msg = (
                f"pdf_pages range {part.strip()!r} is invalid: pages start at 1, and a range "
                "runs low to high."
            )
            raise ValueError(msg)
        ranges.append((start, end))
    return ranges


def pages_refusal(spec: str) -> InvalidRequest | None:
    """The error the PDF reader raises for ``pdf_pages`` no PDF has, or None."""
    try:
        pdf_page_ranges(spec)
    except ValueError as exc:
        return InvalidRequest(str(exc), hint="Use a form like '1-3,7'; pages start at 1.")
    return None


def delimiter_refusal(delimiter: str) -> InvalidRequest | None:
    """The error the delimited reader raises for a ``delimiter`` that cannot separate fields."""
    why = _UNUSABLE_DELIMITERS.get(delimiter)
    if why is None:
        return None
    return InvalidRequest(
        f"delimiter {delimiter!r} cannot separate fields: it is {why}. Omit delimiter to "
        "detect it.",
        hint="Pass the one character between fields, such as ',', ';', '|' or a tab.",
    )


class ExpectedColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, DuckText] = Field(
        min_length=1, description="Column name after normalization (snake_case by default)."
    )
    type: ColumnType
    nullable: bool = True
    precision: int | None = Field(
        default=None, ge=1, le=38, description="decimal only: total digits. Default 18."
    )
    scale: int | None = Field(
        default=None,
        ge=0,
        le=38,
        description=(
            "decimal only: digits after the point, at most precision. Default 2; 0 for whole "
            "numbers. A value that would round to fit is a counted reject, never rounded."
        ),
    )

    @model_validator(mode="after")
    def _scale_fits(self) -> ExpectedColumn:
        # Checked here so the request schema refuses it before any work (or any payment);
        # convert repeats the check for callers that build the model without validation.
        if self.type == "decimal":
            precision = 18 if self.precision is None else self.precision
            scale = 2 if self.scale is None else self.scale
            if scale > precision:
                default = " (the default)" if self.scale is None else ""
                msg = f"decimal scale {scale}{default} exceeds precision {precision}"
                raise ValueError(msg)
        return self


class ConvertOptions(BaseModel):
    """How to read the input and shape the Parquet output. Every field is optional."""

    model_config = ConfigDict(extra="forbid")

    # A probe that set format 'csv' on a JSON file to get CSV back was charged for a 200 of 0
    # rows: the field reads the input, and output_format (beside options) picks what comes back.
    format: InputFormat | None = Field(
        default=None,
        description=(
            "Force the INPUT format (how to read the file). Omit to auto-detect. It never "
            "changes the output: for CSV, JSON or Excel back, set output_format."
        ),
    )
    sheet: str | int | None = Field(
        default=None,
        description="Excel/ODS sheet name or 0-based index. Default: first non-empty sheet.",
    )
    delimiter: str | None = Field(
        default=None, min_length=1, max_length=1, description="CSV delimiter. Omit to sniff."
    )
    header: bool | None = Field(
        default=None, description="Whether the first row is a header. Omit to auto-detect."
    )
    # max_length holds for every format, before any codec lookup (``refusal``, the readers):
    # codecs.lookup caches every unknown name for good, so unpaid requests with megabyte-long
    # names grew the API process by their size (and each took ~1 s of the event loop). The
    # longest stdlib codec name has 24 characters on 3.13, 21 on 3.12.
    encoding: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "Text encoding as a Python codec name, e.g. 'latin-1', 'cp1252' or 'utf-16-le'. "
            "Omit to auto-detect."
        ),
    )
    null_values: list[Annotated[str, DuckText]] = Field(
        default_factory=list,
        max_length=50,
        description="Extra tokens to treat as null, in addition to '', NA, N/A, null, None, -.",
    )
    normalize_column_names: bool = Field(
        default=True, description="Rewrite column names to unique snake_case."
    )
    infer_types: bool = Field(
        default=True,
        description="Infer int/float/bool/date/timestamp columns from text. False keeps text.",
    )
    date_order: DateOrder = Field(
        default=DateOrder.AUTO,
        description="Order for ambiguous dates like 03/04/2025. auto assumes day-first.",
    )
    pdf_pages: str | None = Field(
        default=None,
        max_length=200,
        pattern=r"^[0-9 ,\-]+$",
        description="PDF only: pages to read, e.g. '1-3,7'. Default: all (up to 300).",
    )
    pdf_table: int | None = Field(
        default=None,
        ge=0,
        description="PDF only: which detected table to convert (see available_sheets). Default: the largest.",
    )
    json_records_path: str | None = Field(
        default=None,
        max_length=200,
        description="Dot path to the array of records inside a JSON document, e.g. 'data.items'.",
    )
    flatten_nested: bool = Field(
        default=False,
        description="Flatten nested JSON objects into parent__child columns; lists become JSON.",
    )
    value_labels: ValueLabelMode = Field(
        default=ValueLabelMode.METADATA,
        description=(
            "SPSS/Stata/SAS value labels: 'metadata' keeps codes and stores labels in Parquet "
            "metadata; 'apply' replaces codes with label text; 'both' adds <col>_label columns."
        ),
    )
    expected_schema: list[ExpectedColumn] | None = Field(
        default=None,
        max_length=2000,
        description="Validate and cast to this schema. Unknown columns are kept unless strict.",
    )
    strict: bool = Field(
        default=False,
        description="With expected_schema: fail on any value that does not fit, or extra columns.",
    )
    sort_by: list[Annotated[str, DuckText]] | None = Field(
        default=None,
        max_length=8,
        description="Sort rows by these columns so Parquet min/max stats prune well.",
    )
    compression: Literal["zstd", "snappy", "gzip", "none"] = "zstd"
    row_group_size: int = Field(default=122_880, ge=1_000, le=10_000_000)

    def refusal(self, fmt: InputFormat | None) -> InvalidRequest | None:
        """The error the reader of ``fmt`` raises for an option value it can never use.

        REST, the upload form and MCP raise it before the quote, with ``fmt`` the format the
        engine will read the input as, where that is known then (``Service.check_options``:
        ``options.format``, else the inline bytes or the upload's start, and the name); each
        was found only after the payment was verified, and some crashed into a bare 500
        ('rot13', '"'). Only an option that format reads: the PDF reader reads ``pdf_pages``,
        the text readers ``encoding``, the delimited reader ``delimiter``. These were field
        validators, so they refused every format, and a CSV with pdf_pages '0', or an xlsx with
        encoding 'binary', which converted and settled at 07fa450, became a 400: a lost sale on
        a value that format never reads. With ``fmt`` None, nothing is refused here; the reader
        that reads the value refuses it, unpaid.
        """
        if fmt in _DELIMITED and self.delimiter is not None:
            refusal = delimiter_refusal(self.delimiter)
            if refusal is not None:
                return refusal
        if fmt in _TEXT and self.encoding is not None:
            refusal = encoding_refusal(self.encoding)
            if refusal is not None:
                return refusal
        if fmt is InputFormat.PDF and self.pdf_pages is not None:
            return pages_refusal(self.pdf_pages)
        return None

    @model_validator(mode="after")
    def _unique_expected_names(self) -> ConvertOptions:
        # Two declarations of one column (DuckDB names are case-insensitive) each became an
        # output: DuckDB renamed the second ('a_1'), the report described the first twice, and
        # 'a' with 'A' crashed the report (KeyError: 'A'), all after the payment was verified.
        seen: dict[str, str] = {}
        for col in self.expected_schema or ():
            key = col.name.lower()  # the key _apply_expected_schema matches input columns by
            if key in seen:
                first = seen[key]
                case = (
                    ""
                    if first == col.name
                    else f" (as {first!r} and {col.name!r}; names are case-insensitive)"
                )
                msg = f"expected_schema names column {first!r} twice{case}."
                raise ValueError(msg)
            seen[key] = col.name
        return self


class ColumnReport(BaseModel):
    name: str
    original_name: str
    type: str = Field(description="Arrow type of the column in the output file.")
    nullable: bool
    null_count: int
    inferred_from_text: bool = Field(
        default=False, description="True when the type was inferred from text values."
    )
    rejected_count: int = Field(
        default=0, description="Values that did not fit the chosen type and were set to null."
    )
    rejected_examples: list[str] = Field(default_factory=list, max_length=3)
    label: str | None = Field(default=None, description="Variable label (SPSS/Stata/SAS).")
    value_labels: dict[str, str] | None = None
    notes: list[str] = Field(default_factory=list)


class ConversionReport(BaseModel):
    source_format: InputFormat
    source_bytes: int
    output_bytes: int
    rows: int
    columns: list[ColumnReport]
    encoding: str | None = None
    delimiter: str | None = None
    sheet: str | None = None
    available_sheets: list[str] | None = None
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int
    estimated_tokens_raw: int = Field(
        description="Rough LLM tokens to read the input as text (bytes / 4)."
    )
    estimated_tokens_schema: int = Field(
        description=(
            "Rough LLM tokens for a name/type/null-count digest of the output schema (bytes / 4). "
            "The full report you are reading is larger."
        )
    )


class Provenance(BaseModel):
    algorithm: str = Field(description="ML-DSA-65 (NIST FIPS 204), a post-quantum signature.")
    manifest: dict[str, Any] = Field(
        description="Signed facts: sha256, size, operation, time, service version."
    )
    signature: str = Field(description="Base64 signature over the canonical JSON of the manifest.")
    public_key_url: str = Field(description="Where to fetch the verification key.")


class ArtifactRef(BaseModel):
    id: str = Field(description="Pass as artifact_id to inspect/preview/query without re-upload.")
    filename: str
    size_bytes: int
    sha256: str
    expires_at: str = Field(
        description=(
            "RFC 3339 UTC time after which the artifact and its download link are unreachable "
            "(deletion follows; see data_retention in /pricing)."
        )
    )
    download_url: str | None = Field(
        default=None, description="Signed HTTPS link to the Parquet file, valid until expiry."
    )
    path: str | None = Field(default=None, description="Local file path (local mode only).")
    provenance: Provenance | None = Field(
        default=None,
        description="Post-quantum signature proving this file came unaltered from this service.",
    )


class ExportRef(BaseModel):
    """The cleaned table in the format ``output_format`` asked for, beside the Parquet.

    A file export is stored as an artifact of its own in the same paid call, so it is withheld,
    expires and counts against the storage budget exactly as the Parquet does, and it is signed
    with its own manifest. It has no ``id`` to pass on: inspect, preview and query read the
    Parquet (``artifact.id``), and an export is a download.
    """

    format: ExportFormat = Field(description="The output_format asked for.")
    media_type: str = Field(description="The file's content type (markdown: the text's).")
    rows: int = Field(
        description="Rows in the export: all of the table's, except in a truncated markdown table."
    )
    filename: str = Field(description="The Parquet's name with the export's extension.")
    size_bytes: int
    sha256: str
    expires_at: str | None = Field(
        default=None,
        description=(
            "RFC 3339 UTC time after which the export and its download link are unreachable, "
            "the same second as the Parquet artifact's (deletion follows; see data_retention in "
            "/pricing). Absent for markdown, which comes inline."
        ),
    )
    download_url: str | None = Field(
        default=None, description="Signed HTTPS link to the export file, valid until expiry."
    )
    path: str | None = Field(default=None, description="Local file path (local mode only).")
    provenance: Provenance | None = Field(
        default=None,
        description=(
            "Post-quantum signature over this file, separate from the Parquet's. Inline "
            "markdown is not signed."
        ),
    )
    text: str | None = Field(default=None, description="markdown only: the table itself.")
    truncated: bool | None = Field(
        default=None,
        description=(
            "markdown only: true when the table holds fewer rows than the Parquet (it is cut "
            "to fit a row limit and 64 KiB)."
        ),
    )
    notes: list[str] = Field(
        default_factory=list,
        description=(
            "What the export writes differently from the Parquet (NaN as null in JSON, large "
            "integers as text, labels it does not carry, ...)."
        ),
    )


class ConvertResult(BaseModel):
    artifact: ArtifactRef  # always the Parquet: clients and tests read it as one
    report: ConversionReport
    export: ExportRef | None = Field(
        default=None,
        description=(
            "The table in output_format, when one was asked for. artifact is still the Parquet, "
            "which inspect, preview and query read."
        ),
    )
    hint: str | None = Field(
        default=None, description="Pointer to premium features (local mode only)."
    )


class ColumnStats(BaseModel):
    name: str
    type: str
    nullable: bool
    null_count: int | None = None
    min: Any = None
    max: Any = None
    label: str | None = None
    value_labels: dict[str, str] | None = None


class InspectResult(BaseModel):
    rows: int
    row_groups: int
    columns: list[ColumnStats]
    size_bytes: int
    created_by: str | None = None
    key_value_metadata: dict[str, str] = Field(
        default_factory=dict, description="File-level metadata, long values truncated."
    )


class TabularResult(BaseModel):
    columns: list[str]
    types: list[str]
    rows: list[list[Any]] | None = Field(default=None, description="Present when format=json.")
    text: str | None = Field(default=None, description="Present when format=markdown or csv.")
    row_count: int
    truncated: bool = Field(description="True when more rows matched than were returned.")
    total_rows: int | None = None
