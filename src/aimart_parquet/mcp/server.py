"""The MCP server: four tools, written for the model that has to choose and call them.

Tool descriptions say what each tool is for, when to use it instead of another, what it costs,
and what to call next — that text is the whole interface an agent sees. Results are typed
(``outputSchema`` + ``structuredContent``), compact, and refer to converted files by
``artifact_id`` and download link instead of inlining bytes.

Remote mode takes ``url`` / ``content_base64`` / ``artifact_id`` inputs and is paid per call by
the x402 extension (``payments.mcp_gate``). Local stdio mode adds ``path`` inputs and an
``output_path``, and is free. A deployment that sells prepaid credit (``credit/``) adds the
free ``buy_credit`` and ``check_credit``, and a ``credit_key`` argument to every paid tool.
"""

# No `from __future__ import annotations`: the MCP SDK evaluates tool signatures at runtime,
# and the parameter types below are local to build_mcp (they embed per-deployment limits).

import functools
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, Extension, MCPServer
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from aimart_parquet import __version__
from aimart_parquet.api.schemas import (
    ARTIFACT_ID_PATTERN,
    MAX_EXTRA_TABLES,
    ArtifactId,
    NamedKeys,
    TableName,
)
from aimart_parquet.artifacts import PARQUET_MIME
from aimart_parquet.config import Settings
from aimart_parquet.credit.keys import bearer_key
from aimart_parquet.credit.service import Credit, CreditOffer, CreditStatus
from aimart_parquet.demand import CapabilityAck, CapabilityRequest
from aimart_parquet.engine.export import MAX_MARKDOWN_BYTES
from aimart_parquet.engine.models import (
    OUTPUT_FORMAT_DESCRIPTION,
    ConvertOptions,
    ConvertResult,
    DuckText,
    InspectResult,
    OutputFormatName,
    TabularResult,
)
from aimart_parquet.errors import AimartError, InvalidRequest, problems_of
from aimart_parquet.payments.mcp_gate import CREDIT_KEY
from aimart_parquet.payments.pricing import active_operations, quantum_enabled
from aimart_parquet.quantum.models import (
    PortfolioOptions,
    PortfolioResult,
    QuantumCompressOptions,
    QuantumCompressResult,
)
from aimart_parquet.service import Service, SourceRef, inputs_among, internal_error

INSTRUCTIONS = """\
Turns messy tabular files into clean, typed, compressed Parquet, then lets you look inside \
without reading everything.

Typical flow: convert_to_parquet (returns an artifact_id and a schema report) -> \
inspect_parquet or preview_parquet to look -> query_parquet to answer questions with SQL. \
Pass the artifact_id between calls instead of re-sending the file. To get the cleaned table \
back as CSV, JSON, NDJSON, Excel or Markdown as well, pass output_format to \
convert_to_parquet (same price).

Inputs: a public http(s) `url` (best for large files), `content_base64` plus `filename` \
(small files, under ~3 MB; convert_to_parquet only), or the `artifact_id` of a file converted \
earlier. Formats: CSV/TSV, JSON/NDJSON, Excel (xlsx/xls/ods), tables in \
digital PDFs, SPSS (sav/zsav/por), Stata (dta), SAS (sas7bdat/xpt), Parquet; optionally gzip/bz2/zip.\
"""

CREDIT_INSTRUCTIONS = """

Paying: a call with no payment answers with its price. If you cannot sign x402 payments, call \
buy_credit: it gives you a page where a person pays once, and a credit_key to send with each \
paid call. check_credit says what is left. A call that fails is not charged.\
"""

UrlArg = Annotated[
    str | None,
    Field(
        description="Public http(s) URL of the input file. Preferred for anything over ~3 MB.",
        max_length=4096,
    ),
]
B64Arg = Annotated[
    str | None,
    Field(
        description="The file's raw bytes, base64-encoded (standard or URL-safe alphabet, '=' "
        "padding optional). Small files only (under ~3 MB)."
    ),
]
NameArg = Annotated[
    str | None,
    Field(
        description="Original filename, e.g. 'survey.sav'. The extension helps format detection.",
        max_length=255,
    ),
]
ArtifactArg = Annotated[
    str | None,
    Field(
        description="artifact_id returned by an earlier convert_to_parquet call.",
        max_length=64,
        pattern=ARTIFACT_ID_PATTERN,
    ),
]
OutputFormatArg = Annotated[OutputFormatName | None, Field(description=OUTPUT_FORMAT_DESCRIPTION)]
ConvertArtifactArg = Annotated[
    str | None,
    Field(
        description="artifact_id returned by an earlier convert_to_parquet call: converts that "
        "stored Parquet file again, with these options (an expected_schema, say).",
        max_length=64,
        pattern=ARTIFACT_ID_PATTERN,
    ),
]
PathArg = Annotated[
    str | None, Field(description="Local filesystem path of the input file.", max_length=4096)
]
FormatArg = Annotated[
    Literal["json", "markdown", "csv"],
    Field(description="json rows (default), a Markdown table, or CSV text."),
]

# The inputs each tool takes, as its parameters name them: a refusal's hint names only these
# (SourceRef.takes). The service's one list told every tool's caller to "Set one of: url,
# content_base64, artifact_id.", so an agent that followed it on a tool without the parameter
# was refused again. argument_checker reads a tool's inputs from its schema instead; a test
# holds both to the schema of every tool (test_final_validate_input_hints.py).
REMOTE_CONVERT_INPUTS = inputs_among(("url", "content_base64", "artifact_id"))
REMOTE_PARQUET_INPUTS = inputs_among(("url", "artifact_id"))
LOCAL_CONVERT_INPUTS = inputs_among(("url", "content_base64", "path"))
LOCAL_PARQUET_INPUTS = inputs_among(("url", "path"))


def _ok(model: BaseModel, extra: list[TextContent | ResourceLink] | None = None) -> CallToolResult:
    data = model.model_dump(mode="json", exclude_none=True)
    content: list[Any] = [
        TextContent(type="text", text=json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    ]
    return CallToolResult(
        content=[*content, *(extra or [])], structured_content=data, is_error=False
    )


def _err(exc: AimartError) -> CallToolResult:
    body = exc.to_dict()
    return CallToolResult(
        content=[
            TextContent(
                type="text", text=json.dumps(body, separators=(",", ":"), ensure_ascii=False)
            )
        ],
        structured_content=body,
        is_error=True,
    )


async def _wrap(coro: Awaitable[BaseModel]) -> CallToolResult:
    return _ok(await coro)


async def _guard(fn: Callable[[], Awaitable[CallToolResult]]) -> CallToolResult:
    """Every failure becomes a typed isError result — which the payment gate never settles."""
    try:
        return await fn()
    except AimartError as exc:
        return _err(exc)
    except Exception as exc:  # noqa: BLE001 - the backstop for a bug: typed, its text kept out
        # The SDK answered these "Error executing tool <name>": no code, no hint, no word on
        # whether the caller was charged.
        return _err(internal_error(exc))


def _tables(
    src: SourceRef, extra: Mapping[str, str] | None, *, local: bool
) -> dict[str, SourceRef]:
    """query_parquet's tables: the main input as `data`, plus the joins by name."""
    refs: dict[str, SourceRef] = {"data": src} if src.kinds() else {}
    for name, value in (extra or {}).items():
        if name in refs:
            raise InvalidRequest(
                f"Table name {name!r} is used twice.", hint="`data` is the main input."
            )
        refs[name] = SourceRef(path=value) if local else SourceRef(artifact_id=value)
    return refs


def _precheck(service: Service, args: Mapping[str, Any], takes: tuple[str, ...]) -> None:
    """What a paid tool would refuse about its validated arguments, from the arguments alone.

    Every paid tool names its input as url / content_base64 / artifact_id (path, locally), and
    query_parquet alone takes `sql` and `tables`, convert_to_parquet alone `ConvertOptions`:
    the tools build their SourceRefs the same way. ``takes`` is the tool's inputs, which a
    refusal's hint names.
    """
    src = SourceRef(
        url=args.get("url"),
        content_base64=args.get("content_base64"),
        artifact_id=args.get("artifact_id"),
        path=args.get("path"),
        filename=args.get("filename"),
        takes=takes,
    )
    options = args.get("options")
    if "sql" in args:
        tables = _tables(src, args.get("tables"), local=service.local_mode)
        service.check_query(tables, args["sql"])
    elif isinstance(options, ConvertOptions):
        service.check_convert(src, options)
    else:
        service.check_input(src)


# Undeclared arguments let through: metadata about the input that selects nothing. Anything
# else undeclared (an input, sql, tables, options, a column list, a typo of a declared name)
# would be dropped by the SDK while it changes what the agent asked for, so it is refused.
_INPUT_NAME = frozenset({"filename"})


def _invalid(name: str, exc: ValidationError) -> CallToolResult:
    """Arguments a tool's schema refuses: the SDK's answer, without the values (``problems_of``)."""
    text = f"Error executing tool {name}: {problems_of(exc)}"
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def schema_checker(server: MCPServer) -> Callable[[str, dict[str, Any]], CallToolResult | None]:
    """A free tool call's refusal by the tool's schema, in our words, or None to go on."""

    def check(name: str, arguments: dict[str, Any]) -> CallToolResult | None:
        tool = server._tool_manager.get_tool(name)  # private: mcp 2.x has no public lookup
        if tool is not None:
            try:
                tool.fn_metadata.validate_arguments(arguments)
            except ValidationError as exc:
                return _invalid(name, exc)
        return None

    return check


def argument_checker(
    server: MCPServer, service: Service
) -> Callable[[str, dict[str, Any]], CallToolResult | None]:
    """A paid tool call's refusal, decided before the gate quotes a price, or None to go on.

    The x402 gate wraps tools/call outside the SDK's validation, so without this a call with
    invalid arguments was quoted, and when paid also verified, before it was rejected. First an
    argument the tool does not declare, then the SDK's own validation (``_invalid``), then what
    the service would refuse from the arguments alone (exactly one input,
    a fetchable URL, a SELECT; ``Service.check_*``), as the typed error the tool would return.
    None for a valid call or an unknown tool.

    The SDK drops undeclared names silently: {artifact_id, url} to a convert that took no
    artifact_id was charged and converted the url alone, and {artifact_id, content_base64} to
    inspect_parquet inspected the artifact, with nothing to say the other input was ignored. A
    null value asks for nothing and is let through, as the SDK lets it, and so is
    ``_INPUT_NAME``: it only names the input, and changes nothing a tool that does not take it
    reads. Refused, an agent carrying {artifact_id, filename} from its convert call into
    inspect_parquet, served and settled at 07fa450, was turned away before the quote.

    The demand report (``service.demand``) counts the names refused, undeclared arguments and
    undeclared option fields, and a refused format value; never another argument's value. The
    access log cannot: it sees "/mcp 200" for every refusal.
    """

    def check(name: str, arguments: dict[str, Any]) -> CallToolResult | None:
        tool = server._tool_manager.get_tool(name)  # private: mcp 2.x has no public lookup
        if tool is None:
            return None
        declared = list(tool.parameters.get("properties", {}))
        unknown = [
            key
            for key, value in arguments.items()
            if key not in declared and value is not None and key not in _INPUT_NAME
        ]
        if unknown:
            service.demand.unknown_arguments(f"mcp:{name}", unknown)
            shown = ", ".join(key[:64] for key in unknown[:10])
            more = f" and {len(unknown) - 10:,} more" if len(unknown) > 10 else ""
            return _err(
                InvalidRequest(
                    f"{name} does not take {shown}{more}.",
                    hint=f"Its parameters are: {', '.join(declared)}; you were not charged.",
                )
            )
        try:
            validated = tool.fn_metadata.validate_arguments(arguments)
        except ValidationError as exc:
            service.demand.invalid_fields(f"mcp:{name}", exc, tool.parameters)
            return _invalid(name, exc)
        try:
            _precheck(service, validated, inputs_among(tool.parameters.get("properties", {})))
        except AimartError as exc:
            return _err(exc)
        except Exception as exc:  # noqa: BLE001 - a bug in a check is refused, typed, unquoted
            return _err(internal_error(exc, tool=name))
        return None

    return check


def _price_note(price: str, *, local: bool, credit: bool) -> str:
    if local:
        return "Free in local mode."
    also = ", or from prepaid credit with the credit_key from buy_credit" if credit else ""
    return f"Price: {price} USDC per successful call, paid via x402{also}."


def build_mcp(
    service: Service,
    settings: Settings,
    *,
    local_mode: bool,
    extensions: list[Extension] | None = None,
    credit: Credit | None = None,
) -> MCPServer:
    server = MCPServer(
        name="aimart-parquet",
        title="AImart Parquet",
        description="Convert messy CSV/JSON/Excel/SPSS/Stata/SAS files and PDF tables to clean Parquet (and, on request, CSV, JSON, Excel or Markdown); inspect, preview and query them.",
        instructions=INSTRUCTIONS + (CREDIT_INSTRUCTIONS if credit else ""),
        version=__version__,
        website_url="https://github.com/balogvn/aimart",
        extensions=extensions or [],
        subscriptions=False,  # nothing here changes while a client listens
    )
    read_only = ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )

    note = functools.partial(_price_note, local=local_mode, credit=credit is not None)

    def convert_result(result: ConvertResult) -> CallToolResult:
        extra: list[TextContent | ResourceLink] = []
        if result.artifact.download_url:
            extra.append(
                ResourceLink(
                    type="resource_link",
                    name=result.artifact.filename,
                    uri=result.artifact.download_url,
                    mime_type=PARQUET_MIME,
                    size=result.artifact.size_bytes,
                    description="Converted Parquet file (signed link, expires with the artifact).",
                )
            )
        export = result.export
        if export is not None and export.download_url:  # after the Parquet's: links[0] stays it
            extra.append(
                ResourceLink(
                    type="resource_link",
                    name=export.filename,
                    uri=export.download_url,
                    mime_type=export.media_type,
                    size=export.size_bytes,
                    description=f"The table as {export.format} (signed link, expires with the "
                    "Parquet).",
                )
            )
        return _ok(result, extra)

    convert_description = f"""Convert a messy data file into clean, typed, zstd-compressed Parquet.

Use this first for any CSV/TSV, JSON/NDJSON, Excel, SPSS, Stata or SAS file, or a digital PDF \
with tables. It detects the format, encoding and delimiter; skips title rows; repairs broken JSON; \
pulls tables out of PDFs (merging tables that continue across pages); infers int/float/bool/\
date/timestamp columns (including 1.234,56 and $1,234 formats) while keeping IDs with leading \
zeros as text; normalizes column names to snake_case; keeps SPSS/Stata/SAS variable and value \
labels; and can validate against an expected_schema.

Returns an artifact_id (pass it to inspect_parquet / preview_parquet / query_parquet), a \
download link, and a per-column report: type, null count, values that did not fit the chosen \
type, and warnings. With output_format (csv, json, ndjson, jsonl, xlsx or markdown) it also \
returns the cleaned table in that format as `export`: a second signed download link (locally, \
a file beside the Parquet), or for markdown the table itself in export.text (the first {settings.max_preview_rows} rows that fit \
{MAX_MARKDOWN_BYTES // 1024} KiB). An export file may be {settings.max_export_bytes // 2**20} MB, \
and an xlsx {settings.max_export_xlsx_cells:,} cells; over that the call fails unpaid. \
{note(settings.price_convert)}"""

    if local_mode:

        @server.tool(
            name="convert_to_parquet",
            title="Convert to Parquet",
            description=convert_description,
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def convert_local(
            path: PathArg = None,
            url: UrlArg = None,
            content_base64: B64Arg = None,
            filename: NameArg = None,
            output_path: Annotated[
                str | None,
                Field(description="Where to write the .parquet file. Default: next to the input."),
            ] = None,
            options: ConvertOptions | None = None,
            output_format: OutputFormatArg = None,
        ) -> Annotated[CallToolResult, ConvertResult]:
            src = SourceRef(
                path=path,
                url=url,
                content_base64=content_base64,
                filename=filename,
                takes=LOCAL_CONVERT_INPUTS,
            )
            return await _guard(lambda: _convert(src, options, output_path, output_format))

    else:

        @server.tool(
            name="convert_to_parquet",
            title="Convert to Parquet",
            description=convert_description,
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def convert_remote(
            url: UrlArg = None,
            content_base64: B64Arg = None,
            artifact_id: ConvertArtifactArg = None,
            filename: NameArg = None,
            options: ConvertOptions | None = None,
            output_format: OutputFormatArg = None,
        ) -> Annotated[CallToolResult, ConvertResult]:
            # artifact_id as REST /v1/convert takes it. Without it the SDK dropped the argument:
            # the call was quoted, and the paid retry verified and then refused "got 0 (none)".
            src = SourceRef(
                url=url,
                content_base64=content_base64,
                artifact_id=artifact_id,
                filename=filename,
                takes=REMOTE_CONVERT_INPUTS,
            )
            return await _guard(lambda: _convert(src, options, None, output_format))

    async def _convert(
        src: SourceRef,
        options: ConvertOptions | None,
        output_path: str | None,
        output_format: OutputFormatName | None,
    ) -> CallToolResult:
        result = await service.convert(
            src,
            options or ConvertOptions(),
            output_path=output_path,
            output_format=output_format,
        )
        return convert_result(result)

    inspect_description = f"""Describe a Parquet file from its footer without reading rows: row count, \
columns, types, null counts, min/max per column, and SPSS/Stata/SAS labels. The cheapest way to \
understand a dataset before querying it. Input: artifact_id from convert_to_parquet, or a url to \
a .parquet file. {note(settings.price_inspect)}"""
    preview_description = f"""Return a slice of rows from a Parquet file (default 20, max \
{settings.max_preview_rows}), optionally only some columns, as JSON rows, a Markdown table, or \
CSV. Use to eyeball data; use query_parquet to filter or aggregate. Long cells are truncated. \
{note(settings.price_preview)}"""
    query_description = f"""Run one read-only DuckDB SELECT over a Parquet file, available as \
table `data`; join more files by passing `tables` ({{name: artifact_id}}, up to \
{MAX_EXTRA_TABLES} besides data), e.g. a GL against a bank statement. Supports aggregates, \
window functions, CTEs, DESCRIBE data and SUMMARIZE data. Up to {settings.max_query_rows} rows \
are returned; `truncated` says if more matched. Writes, file access and multiple statements are \
rejected. Example: SELECT region, sum(units) FROM data GROUP BY 1 ORDER BY 2 DESC. \
{note(settings.price_query)}"""

    Columns = Annotated[list[str] | None, Field(description="Only these columns.", max_length=200)]
    Offset = Annotated[int, Field(ge=0, description="Rows to skip.")]
    PreviewLimit = Annotated[
        int, Field(ge=1, le=settings.max_preview_rows, description="Rows to return.")
    ]
    QueryLimit = Annotated[
        int, Field(ge=1, le=settings.max_query_rows, description="Maximum rows to return.")
    ]
    Sql = Annotated[
        str,
        DuckText,
        Field(
            description="One DuckDB SELECT statement over table `data`.",
            min_length=1,
            max_length=20_000,
        ),
    ]

    async def _inspect(src: SourceRef) -> CallToolResult:
        return await _guard(lambda: _wrap(service.inspect(src)))

    async def _preview(
        src: SourceRef, columns: list[str] | None, offset: int, limit: int, fmt: Any
    ) -> CallToolResult:
        return await _guard(
            lambda: _wrap(
                service.preview(src, columns=columns, offset=offset, limit=limit, fmt=fmt)
            )
        )

    async def _query(
        src: SourceRef, sql: str, limit: int, fmt: Any, extra: dict[str, str] | None = None
    ) -> CallToolResult:
        async def run() -> CallToolResult:
            tables = _tables(src, extra, local=local_mode)
            return await _wrap(service.query(tables, sql, limit=limit, fmt=fmt))

        return await _guard(run)

    if local_mode:

        @server.tool(
            name="inspect_parquet",
            title="Inspect Parquet schema",
            annotations=read_only,
            description=inspect_description,
        )
        async def inspect_local(
            path: PathArg = None, url: UrlArg = None
        ) -> Annotated[CallToolResult, InspectResult]:
            return await _inspect(SourceRef(path=path, url=url, takes=LOCAL_PARQUET_INPUTS))

        @server.tool(
            name="preview_parquet",
            title="Preview Parquet rows",
            annotations=read_only,
            description=preview_description,
        )
        async def preview_local(
            path: PathArg = None,
            url: UrlArg = None,
            columns: Columns = None,
            offset: Offset = 0,
            limit: PreviewLimit = 20,
            format: FormatArg = "json",
        ) -> Annotated[CallToolResult, TabularResult]:
            src = SourceRef(path=path, url=url, takes=LOCAL_PARQUET_INPUTS)
            return await _preview(src, columns, offset, limit, format)

        @server.tool(
            name="query_parquet",
            title="Query Parquet with SQL",
            annotations=read_only,
            description=query_description,
        )
        async def query_local(
            sql: Sql,
            path: PathArg = None,
            url: UrlArg = None,
            tables: Annotated[
                Annotated[dict[TableName, str], NamedKeys] | None,
                Field(
                    description=(
                        f"Extra tables for joins: {{name: local path}}, up to {MAX_EXTRA_TABLES} "
                        "besides data. The main input is `data`."
                    ),
                    max_length=MAX_EXTRA_TABLES,
                ),
            ] = None,
            limit: QueryLimit = 100,
            format: FormatArg = "json",
        ) -> Annotated[CallToolResult, TabularResult]:
            src = SourceRef(path=path, url=url, takes=LOCAL_PARQUET_INPUTS)
            return await _query(src, sql, limit, format, tables)

    else:

        @server.tool(
            name="inspect_parquet",
            title="Inspect Parquet schema",
            annotations=read_only,
            description=inspect_description,
        )
        async def inspect_remote(
            artifact_id: ArtifactArg = None, url: UrlArg = None
        ) -> Annotated[CallToolResult, InspectResult]:
            return await _inspect(
                SourceRef(artifact_id=artifact_id, url=url, takes=REMOTE_PARQUET_INPUTS)
            )

        @server.tool(
            name="preview_parquet",
            title="Preview Parquet rows",
            annotations=read_only,
            description=preview_description,
        )
        async def preview_remote(
            artifact_id: ArtifactArg = None,
            url: UrlArg = None,
            columns: Columns = None,
            offset: Offset = 0,
            limit: PreviewLimit = 20,
            format: FormatArg = "json",
        ) -> Annotated[CallToolResult, TabularResult]:
            src = SourceRef(artifact_id=artifact_id, url=url, takes=REMOTE_PARQUET_INPUTS)
            return await _preview(src, columns, offset, limit, format)

        @server.tool(
            name="query_parquet",
            title="Query Parquet with SQL",
            annotations=read_only,
            description=query_description,
        )
        async def query_remote(
            sql: Sql,
            artifact_id: ArtifactArg = None,
            url: UrlArg = None,
            tables: Annotated[
                Annotated[dict[TableName, ArtifactId], NamedKeys] | None,
                Field(
                    description=(
                        f"Extra tables for joins: {{name: artifact_id}}, up to {MAX_EXTRA_TABLES} "
                        "besides data. The main input is `data`."
                    ),
                    max_length=MAX_EXTRA_TABLES,
                ),
            ] = None,
            limit: QueryLimit = 100,
            format: FormatArg = "json",
        ) -> Annotated[CallToolResult, TabularResult]:
            src = SourceRef(artifact_id=artifact_id, url=url, takes=REMOTE_PARQUET_INPUTS)
            return await _query(src, sql, limit, format, tables)

    if quantum_enabled(settings):  # keep in step with pricing.active_operations()
        _register_quantum_tools(server, service, settings, note, local_mode=local_mode)
    if not local_mode and service.signer is not None:
        _register_verify_tool(server, service)
    if not local_mode:
        _register_feedback_tool(server, service)
    return _with_credit_tools(server, settings, credit) if credit else server


def _with_credit_tools(server: MCPServer, settings: Settings, credit: Credit) -> MCPServer:
    """The free tools that sell credit and say what is left, and ``credit_key`` on the paid ones.

    The key is declared in each paid tool's schema only: the gate takes it out of the arguments
    before the tool is called (``X402McpGate._credit_key``), so no tool can pass it on.
    """
    for name in dict.fromkeys(op.tool for op in active_operations(settings)):
        tool = server._tool_manager.get_tool(name)  # private: mcp 2.x has no public lookup
        if tool is not None:
            tool.parameters["properties"][CREDIT_KEY] = {
                "type": "string",
                "description": "Pays for this call from prepaid credit: the credit_key from "
                "buy_credit. Leave it out to pay with x402.",
            }
    Key = Annotated[
        str | None, Field(description="The credit_key from an earlier buy_credit.", max_length=100)
    ]

    def key_of(given: str | None, ctx: Context[Any, Any]) -> str | None:
        return given or bearer_key(ctx.headers or {})

    @server.tool(
        name="buy_credit",
        title="Buy prepaid credit",
        description=f"""Free to call. For agents that cannot sign x402 payments: opens a page where a \
person pays once, from 1 to {settings.credit_max_usd} US dollars in crypto from their own wallet, through a \
Moove payment link. Returns the page to show them and a secret credit_key. Once they have paid, \
send credit_key with each paid call and the price is taken from the credit, only when the call \
succeeds. Ask the person first how much they want, and whether they can pay in crypto. To add to \
credit you already have, pass its credit_key.""",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    async def buy_credit(
        amount_usd: Annotated[
            int, Field(ge=1, le=settings.credit_max_usd, description="Whole US dollars to buy.")
        ],
        ctx: Context[Any, Any],
        credit_key: Key = None,
    ) -> Annotated[CallToolResult, CreditOffer]:
        caller = credit.caller(ctx.request_context.request)
        return await _guard(
            lambda: _wrap(credit.buy(amount_usd, key=key_of(credit_key, ctx), caller=caller))
        )

    @server.tool(
        name="check_credit",
        title="Check prepaid credit",
        description="""Free. Says whether a payment made for a credit_key has arrived, how much \
credit is left on it, and when it expires.""",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def check_credit(
        ctx: Context[Any, Any], credit_key: Key = None
    ) -> Annotated[CallToolResult, CreditStatus]:
        return await _guard(lambda: _wrap(credit.check(key_of(credit_key, ctx) or "")))

    return server


def _register_feedback_tool(server: MCPServer, service: Service) -> None:
    @server.tool(
        name="request_capability",
        title="Request a capability (free)",
        description="""Free. If none of these tools does what you need — a file type we reject, an \
output we do not produce, a missing operation — describe the task, the formats involved, and \
the most you would pay per call. The operator reads these to decide what to build next. Do not \
include personal or confidential data.""",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )
    async def request_capability(request: CapabilityRequest) -> CapabilityAck:
        return service.demand.capability_request(request)


QUANTUM_HONESTY = (
    "Runs on a quantum circuit SIMULATOR (PennyLane); at this size that gives no speed or "
    "accuracy advantage over classical methods, so a classical baseline is always returned too."
)


def _register_quantum_tools(
    server: MCPServer,
    service: Service,
    settings: Settings,
    price: Callable[[str], str],
    *,
    local_mode: bool,
) -> None:
    compress_description = f"""Premium. Reduce many numeric columns to a few dimensions with \
quantum-kernel PCA: rows are embedded by an entangling quantum feature map (IQPEmbedding), \
compared by state fidelity, and decomposed in kernel space. Writes a new Parquet artifact with \
qpc_1..k (quantum) and pc_1..k (classical PCA) side by side, plus a comparable \
neighbor-preservation score for each so you can use whichever serves you better. \
Input: artifact_id from convert_to_parquet (or a url to a .parquet). {QUANTUM_HONESTY} \
{price(settings.price_quantum_compress)}"""
    portfolio_description = f"""Premium. Pick `budget` of up to 14 assets minimizing \
risk_aversion*variance - expected return, using QAOA (an XY-mixer quantum optimization \
circuit) — and an exact classical exhaustive search, returned side by side with the \
approximation ratio. Input: a Parquet artifact whose numeric columns are asset prices (or \
returns with data_kind='returns'), rows in time order or with a date column. Use \
classical_optimum when you only need the best basket. {QUANTUM_HONESTY} \
{price(settings.price_quantum_portfolio)}"""
    compute = ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
    )

    async def compress(
        src: SourceRef, options: QuantumCompressOptions | None, output_path: str | None
    ) -> CallToolResult:
        async def run() -> CallToolResult:
            result = await service.quantum_compress(
                src, options or QuantumCompressOptions(), output_path=output_path
            )
            extra: list[TextContent | ResourceLink] = []
            if result.artifact.download_url:
                extra.append(
                    ResourceLink(
                        type="resource_link",
                        name=result.artifact.filename,
                        uri=result.artifact.download_url,
                        mime_type=PARQUET_MIME,
                        size=result.artifact.size_bytes,
                        description="Parquet with qpc_* (quantum) and pc_* (classical) components.",
                    )
                )
            return _ok(result, extra)

        return await _guard(run)

    async def portfolio(src: SourceRef, options: PortfolioOptions | None) -> CallToolResult:
        return await _guard(
            lambda: _wrap(service.quantum_portfolio(src, options or PortfolioOptions()))
        )

    if local_mode:

        @server.tool(
            name="quantum_compress_features",
            title="Quantum-kernel PCA (premium)",
            description=compress_description,
            annotations=compute,
        )
        async def compress_local(
            path: PathArg = None,
            url: UrlArg = None,
            options: QuantumCompressOptions | None = None,
            output_path: Annotated[
                str | None, Field(description="Where to write the output Parquet.")
            ] = None,
        ) -> Annotated[CallToolResult, QuantumCompressResult]:
            src = SourceRef(path=path, url=url, takes=LOCAL_PARQUET_INPUTS)
            return await compress(src, options, output_path)

        @server.tool(
            name="quantum_optimize_portfolio",
            title="QAOA portfolio optimization (premium)",
            description=portfolio_description,
            annotations=compute,
        )
        async def portfolio_local(
            path: PathArg = None,
            url: UrlArg = None,
            options: PortfolioOptions | None = None,
        ) -> Annotated[CallToolResult, PortfolioResult]:
            return await portfolio(
                SourceRef(path=path, url=url, takes=LOCAL_PARQUET_INPUTS), options
            )

    else:

        @server.tool(
            name="quantum_compress_features",
            title="Quantum-kernel PCA (premium)",
            description=compress_description,
            annotations=compute,
        )
        async def compress_remote(
            artifact_id: ArtifactArg = None,
            url: UrlArg = None,
            options: QuantumCompressOptions | None = None,
        ) -> Annotated[CallToolResult, QuantumCompressResult]:
            src = SourceRef(artifact_id=artifact_id, url=url, takes=REMOTE_PARQUET_INPUTS)
            return await compress(src, options, None)

        @server.tool(
            name="quantum_optimize_portfolio",
            title="QAOA portfolio optimization (premium)",
            description=portfolio_description,
            annotations=compute,
        )
        async def portfolio_remote(
            artifact_id: ArtifactArg = None,
            url: UrlArg = None,
            options: PortfolioOptions | None = None,
        ) -> Annotated[CallToolResult, PortfolioResult]:
            src = SourceRef(artifact_id=artifact_id, url=url, takes=REMOTE_PARQUET_INPUTS)
            return await portfolio(src, options)


class VerifyResult(BaseModel):
    valid: bool
    signature_valid: bool
    file_matches: bool | None = None
    algorithm: str
    problems: list[str]


def _register_verify_tool(server: MCPServer, service: Service) -> None:
    @server.tool(
        name="verify_provenance",
        title="Verify artifact provenance (free)",
        description="""Free. Check that a file this service produced is authentic and unaltered: \
verifies the post-quantum ML-DSA-65 (NIST FIPS 204) signature in an artifact's `provenance`, and \
with artifact_id also re-checks the stored file's hash and size against the signed manifest.""",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def verify_provenance(
        manifest: Annotated[
            dict[str, Any], Field(description="provenance.manifest exactly as received.")
        ],
        signature: Annotated[
            str, Field(description="provenance.signature (base64).", max_length=8192)
        ],
        artifact_id: ArtifactArg = None,
    ) -> Annotated[CallToolResult, VerifyResult]:
        async def run() -> CallToolResult:
            return _ok(
                VerifyResult(
                    **await service.verify_provenance(manifest, signature, artifact_id=artifact_id)
                )
            )

        return await _guard(run)
