"""Machine-readable self-description: how agents and directories find and understand us.

Discovery is the marketing for a product whose customers are programs. Each document here is
generated from the same pricing table and settings the paywall uses, so what we advertise is
exactly what we charge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aimart_parquet import __version__
from aimart_parquet.credit import credit_enabled
from aimart_parquet.engine.detect import SUPPORTED_EXTENSIONS
from aimart_parquet.engine.export import MAX_MARKDOWN_BYTES
from aimart_parquet.engine.models import EXPORT_FORMATS, OUTPUT_FORMATS
from aimart_parquet.mcp.server import REMOTE_CONVERT_INPUTS, REMOTE_PARQUET_INPUTS
from aimart_parquet.payments.pricing import BY_KEY, active_operations
from aimart_parquet.service import MAX_QUERY_TABLES

if TYPE_CHECKING:
    from aimart_parquet.config import Settings

DESCRIPTION = (
    "Converts messy CSV, JSON, Excel, SPSS, Stata and SAS files, and tables in digital (not "
    "scanned) PDFs, into clean, typed, schema-validated, zstd-compressed Parquet (and, on "
    "request, CSV, JSON, NDJSON, Excel or Markdown) — then inspects, previews and queries it "
    "with DuckDB SQL, including joins across converted files. "
    "Built for AI agents: no signup, pay per call in USDC via x402. Predictable cost: a fixed "
    "price per call, so a spend cap is exact, and a call that fails is not charged. Every paid "
    "call returns a receipt naming its on-chain transaction, and hosted outputs carry a signed "
    "(ML-DSA-65) provenance record."
)

# One line for indexes that show an API's purpose (OpenAPI info.x-guidance); /llms.txt has more.
GUIDANCE = (
    "Turn a messy data file into Parquet, plus CSV, JSON or Excel if asked, with POST "
    "/v1/convert (a public url, or base64 content), then inspect, preview or query it with SQL "
    "by the returned artifact_id. Each call is paid in USDC with x402, and a call that fails is "
    "not charged. Guide: /llms.txt."
)

# Ready-made code for agents that already hold a Coinbase or Circle wallet (docs/recipes).
RECIPES_URL = "https://github.com/balogvn/aimart/tree/main/docs/recipes"

# Glama (glama.ai) lets a listing be claimed through glama.json, whose schema is
# https://glama.ai/mcp/schemas/server.json (maintainers: GitHub usernames). Its documented place
# is the repository's root; Glama's crawler also asked this server for /.well-known/glama.json,
# five times on 2026-12-06, so the service serves the same document there.
# tests/integration/test_crawler_files.py keeps the two equal.
GLAMA_JSON: dict[str, Any] = {
    "$schema": "https://glama.ai/mcp/schemas/server.json",
    "maintainers": ["balogvn"],
}


def _tools(settings: Settings) -> list[str]:
    """MCP tool names, from the same table that prices them."""
    return list(dict.fromkeys(op.tool for op in active_operations(settings)))


def _mcp_inputs(settings: Settings) -> str:
    """Which inputs each remote MCP tool takes, as its parameters declare them.

    llms.txt said every tool took url, content_base64 or artifact_id, but over MCP only
    convert_to_parquet takes content_base64; an agent that sent bytes to inspect_parquet was
    refused (or, before argument_checker refused undeclared names, charged for the other input).
    """

    def takes(tool: str) -> str:
        inputs = REMOTE_CONVERT_INPUTS if tool == BY_KEY["convert"].tool else REMOTE_PARQUET_INPUTS
        names = [f"`{name}`" for name in inputs]
        return f"`{tool}` takes {', '.join(names[:-1])} or {names[-1]}"

    return (
        "- Over MCP each tool takes only its own inputs: "
        + "; ".join(takes(tool) for tool in _tools(settings))
        + ". On REST, convert, inspect, preview and query take all three."
    )


def _credit(settings: Settings) -> dict[str, Any]:
    """Prepaid credit, where this deployment sells it: for agents with no wallet of their own."""
    return {
        "for": "agents that cannot sign x402 payments",
        "how": "a person pays once on a page you show them, and you send the credit_key with each "
        "paid call; the prices are the same, and a call that fails is not charged",
        "buy": f"POST /v1/credit or the buy_credit tool, $1 to ${settings.credit_max_usd} at once",
        "check": "GET /v1/credit or the check_credit tool",
        "send_the_key": "REST: Authorization: Bearer <credit_key>; MCP: the credit_key argument",
    }


def pricing(settings: Settings, networks: list[dict[str, str]]) -> dict[str, Any]:
    sells_credit = credit_enabled(settings)
    return {
        "currency": "USDC",
        "protocol": "x402",
        "x402Version": 2,
        "networks": networks,
        "charged": "only on success (HTTP < 400 / MCP isError=false)",
        **({"prepaid_credit": _credit(settings)} if sells_credit else {}),
        "data_retention": retention_policy(settings),
        "operations": [
            {
                "operation": op.key,
                "http": op.route,
                "mcp_tool": op.tool,
                "price": op.price(settings),
                "summary": op.summary,
            }
            for op in active_operations(settings)
        ],
        "free": [
            "GET /",
            "GET /health",
            "GET /pricing",
            "GET /llms.txt",
            "GET /openapi.json",
            "GET /.well-known/x402",
            "GET /.well-known/mcp/server-card.json",
            "GET /.well-known/aimart-signing-key",
            "POST /v1/verify",
            "POST /v1/feedback and the request_capability tool",
            "GET /v1/artifacts/{id}/{filename} (signed link)",
            "MCP initialize, tools/list, verify_provenance and request_capability",
            *(
                ["POST /v1/credit, GET /v1/credit, and the buy_credit and check_credit tools"]
                if sells_credit
                else []
            ),
        ],
    }


def retention_policy(settings: Settings) -> dict[str, Any]:
    """What happens to caller data — stated once, derived from the settings that enforce it.

    Every buyer persona we asked raised data handling before price. These are facts about the
    code paths (per-request work directories, artifact TTL, log fields), not aspirations. The
    TTL makes an artifact unreachable; deletion is a later sweep, run when the service starts
    and from the request path at most once a minute (and over the bucket listing at most every
    6 h), with the bucket's 1-day lifecycle rule as the last resort. "Deleted at 60 minutes" was
    promised once and was false, and so was "normally within minutes after that" on a host that
    stops when idle, where it is the next start. The hosted service keeps one container running
    (deploy/modal_app.py MIN_CONTAINERS), so there the sweep runs about once a minute.
    """
    minutes = settings.artifact_ttl_s // 60
    outputs = (
        f"converted files become unreachable {minutes} minutes after creation and are deleted "
        "after that by a cleanup that runs when the service starts and once a minute while it "
        "runs; a host that stops the service when idle deletes a file that "
        "expired meanwhile when it next starts, which can be hours later"
    )
    if settings.gcs_bucket:
        outputs += (
            "; worst case, the storage bucket's 1-day lifecycle rule deletes them about a day "
            "after creation"
        )
    return {
        "inputs": "deleted when the call finishes (each call works in its own temporary directory)",
        "outputs": outputs,
        "logs": (
            "request method, path, status and duration, and for a job that failed unexpectedly "
            "its error type and code location; never file contents"
        ),
        **(
            {
                "credit": "for prepaid credit, for as long as the seller keeps its books: a hash "
                "of the key, each payment (with its transaction id where Moove sent one), and each "
                "charge with its time and tool; never your data"
            }
            if credit_enabled(settings)
            else {}
        ),
        "training": "your data is never used to train models",
        "sharing": "none; the payment facilitator sees the payment, never the data"
        + (
            "; Moove takes the payment for prepaid credit on its own site and never gets the data"
            if credit_enabled(settings)
            else ""
        ),
        "local_mode": "the free local server never sends files anywhere",
        "details": "https://github.com/balogvn/aimart/blob/main/docs/privacy.md",
    }


def service_index(settings: Settings) -> dict[str, Any]:
    base = settings.public_base_url
    return {
        "name": settings.service_name,
        "version": __version__,
        "description": DESCRIPTION,
        "mcp": f"{base}/mcp",
        "openapi": f"{base}/openapi.json",
        "docs": f"{base}/docs",
        "llms_txt": f"{base}/llms.txt",
        "pricing": f"{base}/pricing",
        "x402_discovery": f"{base}/.well-known/x402",
        "source": "https://github.com/balogvn/aimart",
        "formats": list(SUPPORTED_EXTENSIONS),
        "output_formats": list(OUTPUT_FORMATS),  # convert's output_format; parquet always comes
        "data_retention": retention_policy(settings),
    }


def robots_txt(settings: Settings) -> str:
    """For web crawlers, which asked for it 43 times on 2026-12-06 and got a 404: everything
    may be read except the signed, short-lived download links, and agents start at /llms.txt."""
    base = settings.public_base_url
    return (
        "# AImart Parquet: a pay-per-call API for AI agents, not a website.\n"
        f"# What it does and how to call it: {base}/llms.txt (and {base}/openapi.json).\n"
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /v1/artifacts/\n" + ("Disallow: /credit/\n" if credit_enabled(settings) else "")
    )


def llms_txt(settings: Settings) -> str:
    base = settings.public_base_url
    lines = [
        f"# {settings.service_name}",
        "",
        f"> {DESCRIPTION}",
        "",
        "Every paid call answers HTTP 402 first with a base64 `PAYMENT-REQUIRED` header (x402 v2). Sign it with an "
        "x402 client and retry with `PAYMENT-SIGNATURE`. You are charged only when the call succeeds.",
        "",
        "## Use it",
        "",
        f"- [MCP server (Streamable HTTP)]({base}/mcp): tools {', '.join(_tools(settings))}",
        f"- [OpenAPI]({base}/openapi.json): REST endpoints under /v1",
        f"- [Pricing]({base}/pricing): per-call prices in USDC",
        f"- [x402 discovery]({base}/.well-known/x402): payable resources",
        f"- [Wallet recipes]({RECIPES_URL}): pay from a Coinbase or Circle wallet in minutes; "
        "coding agents: `npx skills@1.7.5 add balogvn/aimart`",
        *(
            [
                "- No wallet? The free `buy_credit` tool (or `POST /v1/credit`) gives you a page "
                f"where a person pays once, $1 to ${settings.credit_max_usd}, and a `credit_key` "
                "to send with each paid call: the tool's `credit_key` argument, or "
                "`Authorization: Bearer <credit_key>` on REST. Same prices."
            ]
            if credit_enabled(settings)
            else []
        ),
        "",
        "## Operations",
        "",
    ]
    lines += [
        f"- `{op.route}` ({op.price(settings)}): {op.summary}" for op in active_operations(settings)
    ]
    lines += [
        "",
        "## Notes",
        "",
        "- Inputs: `url` (preferred), `content_base64` + `filename`, or `artifact_id` from an earlier convert.",
        _mcp_inputs(settings),
        "- Data handling: inputs are deleted when the call ends; "
        f"{retention_policy(settings)['outputs']}. File contents are never logged or used for "
        "training.",
        "- Missing something? Call the free `request_capability` tool (or POST /v1/feedback) with "
        "the task and what you would pay.",
        "- convert returns an `artifact_id` and a signed `download_url`; artifacts expire after "
        f"{settings.artifact_ttl_s // 60} minutes.",
        f"- convert's `output_format` ({', '.join(EXPORT_FORMATS)}) also returns the cleaned "
        "table in that format as `export`, for the same price: a second signed `download_url` "
        "that expires with the Parquet, or for markdown the table itself in `export.text` (the "
        f"first {settings.max_preview_rows} rows that fit {MAX_MARKDOWN_BYTES // 1024} KiB). An "
        f"export file may be {settings.max_export_bytes // 2**20} MB and an xlsx "
        f"{settings.max_export_xlsx_cells:,} cells; over that the call fails, unpaid. inspect, "
        "preview and query read the Parquet, `artifact_id`.",
        f"- Supported extensions: {', '.join(SUPPORTED_EXTENSIONS)} (optionally .gz/.bz2/.zip).",
        "- query accepts one read-only SELECT. Its input is table `data`; `tables` joins up to "
        f"{MAX_QUERY_TABLES - 1} more artifacts by name ({MAX_QUERY_TABLES} tables in total). "
        'REST: `"tables": {"orders": {"artifact_id": "..."}}`; '
        'MCP: `"tables": {"orders": "<artifact_id>"}`.',
        "",
        "## Optional",
        "",
        "- [Source code](https://github.com/balogvn/aimart): Apache-2.0; run it locally for free as a stdio MCP server",
    ]
    return "\n".join(lines) + "\n"


def mcp_server_card(settings: Settings) -> dict[str, Any]:
    """Static fallback card for directory scanners (Smithery reads /.well-known/mcp/server-card.json)."""
    return {
        "serverInfo": {
            "name": "aimart-parquet",
            "title": settings.service_name,
            "version": __version__,
        },
        "description": DESCRIPTION,
        "transport": {"type": "streamable-http", "url": f"{settings.public_base_url}/mcp"},
        "authentication": {
            "required": False,
            "payment": "x402 per tool call (_meta 'x402/payment')",
        },
        "tools": [
            {"name": op.tool, "description": op.summary, "price": op.price(settings)}
            for op in active_operations(settings)
            if op.key != "convert_upload"
        ],
    }
