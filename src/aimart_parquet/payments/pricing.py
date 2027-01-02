"""The one table of what costs what.

The REST paywall, the MCP paywall, ``/pricing``, ``/.well-known/x402`` and the tool
descriptions all read prices from here, so they cannot drift apart: a route priced in one place
and free in another is a revenue leak nobody notices until they read the ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aimart_parquet.config import Settings


@dataclass(frozen=True)
class Operation:
    key: str
    tool: str
    method: str
    path: str
    price_setting: str
    summary: str
    requires: str | None = None  # optional extra the operation needs ("quantum")

    def price(self, settings: Settings) -> str:
        return str(getattr(settings, self.price_setting))

    @property
    def route(self) -> str:
        return f"{self.method} {self.path}"


OPERATIONS: tuple[Operation, ...] = (
    Operation(
        "convert",
        "convert_to_parquet",
        "POST",
        "/v1/convert",
        "price_convert",
        "Convert a messy CSV/JSON/Excel/SPSS/Stata/SAS file, or tables in a digital (not scanned) "
        "PDF, to clean Parquet, and on request also to CSV, JSON, NDJSON, Excel or Markdown "
        "(input by URL or base64; output_format, same price).",
    ),
    Operation(
        "convert_upload",
        "convert_to_parquet",
        "POST",
        "/v1/convert/upload",
        "price_convert",
        "Convert an uploaded (multipart) CSV/JSON/Excel/SPSS/Stata/SAS file, or tables in a "
        "digital (not scanned) PDF, to clean Parquet, and on request also to CSV, JSON, NDJSON, "
        "Excel or Markdown (output_format, same price).",
    ),
    Operation(
        "inspect",
        "inspect_parquet",
        "POST",
        "/v1/inspect",
        "price_inspect",
        "Describe a Parquet file's schema, null counts, ranges and labels without reading rows.",
    ),
    Operation(
        "preview",
        "preview_parquet",
        "POST",
        "/v1/preview",
        "price_preview",
        "Return a slice of Parquet rows as JSON, Markdown or CSV.",
    ),
    Operation(
        "query",
        "query_parquet",
        "POST",
        "/v1/query",
        "price_query",
        "Run one read-only DuckDB SELECT over a Parquet file (table `data`); join up to 7 more "
        "artifacts via `tables`.",
    ),
    Operation(
        "quantum_compress",
        "quantum_compress_features",
        "POST",
        "/v1/quantum/compress",
        "price_quantum_compress",
        "Premium: quantum-kernel PCA (PennyLane, simulated) with a classical PCA baseline.",
        requires="quantum",
    ),
    Operation(
        "quantum_portfolio",
        "quantum_optimize_portfolio",
        "POST",
        "/v1/quantum/portfolio",
        "price_quantum_portfolio",
        "Premium: QAOA portfolio selection (PennyLane, simulated) verified by an exact classical solver.",
        requires="quantum",
    ),
)


def quantum_enabled(settings: Settings | None) -> bool:
    """Installed, and (when settings are given) switched on for this deployment."""
    from aimart_parquet import quantum  # noqa: PLC0415 - keeps pricing import-light

    return quantum.available() and (settings is None or settings.enable_quantum)


def active_operations(settings: Settings | None = None) -> tuple[Operation, ...]:
    """Operations to advertise and charge for.

    Pass the deployment's settings to get what it serves. Without settings: every operation
    this installation COULD serve (optional extras installed) — used by tests and tooling.
    Advertising a tool the deployment does not serve would take a verification, fail the call,
    and teach agents that the listing lies.
    """
    has_quantum = quantum_enabled(settings)
    return tuple(op for op in OPERATIONS if op.requires != "quantum" or has_quantum)


BY_TOOL: dict[str, Operation] = {}
for _op in OPERATIONS:
    BY_TOOL.setdefault(_op.tool, _op)
BY_KEY: dict[str, Operation] = {op.key: op for op in OPERATIONS}


def usd_to_atomic(price: str, decimals: int = 6) -> int:
    """'$0.01' -> 10000 (USDC has 6 decimals). Exact: no floats touch money."""
    text = price.removeprefix("$")
    whole, _, frac = text.partition(".")
    if len(frac) > decimals:
        msg = f"{price} has more precision than {decimals} decimals"
        raise ValueError(msg)
    return int(int(whole or "0") * 10**decimals + int((frac or "0").ljust(decimals, "0")))


def atomic_to_usd(amount: int, decimals: int = 6) -> str:
    """4980000 -> '4.98', 5000000 -> '5', 2000 -> '0.002': ``usd_to_atomic`` the other way."""
    whole, part = divmod(amount, 10**decimals)
    frac = f"{part:0{decimals}}".rstrip("0")
    return f"{whole}.{frac}" if frac else str(whole)


def usd(amount: int) -> str:
    """An amount as people write it: 5000000 -> '$5', 4900000 -> '$4.90', 2000 -> '$0.002'."""
    whole, _, frac = atomic_to_usd(amount).partition(".")
    return f"${whole}.{frac.ljust(2, '0')}" if frac else f"${whole}"
