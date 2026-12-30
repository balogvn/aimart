"""Command line: run the paid HTTP server, the free local MCP server, or convert a file.

aimart-parquet serve              # REST + MCP over HTTP (x402-paid)
aimart-parquet mcp                # MCP over stdio, local files, free
aimart-parquet convert data.sav   # one-off conversion, prints the report
aimart-parquet convert data.sav --output-format csv   # and data.csv beside data.parquet
aimart-parquet inspect out.parquet
aimart-parquet credit give 5      # for the operator: free credit for someone who tests it
aimart-parquet credit cancel <page address>   # stop a key that leaked, or was refunded
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import anyio

from aimart_parquet import __version__
from aimart_parquet.engine.models import OUTPUT_FORMATS


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from aimart_parquet.api.app import create_app
    from aimart_parquet.config import get_settings

    port = args.port or int(os.environ.get("PORT", "8000"))
    uvicorn.run(
        create_app(),
        host=args.host,
        port=port,
        proxy_headers=True,  # behind a TLS proxy the app must see https:// and the real host
        forwarded_allow_ips=forwarded_allow_ips(get_settings().trust_forwarded_for),
        log_config=None,
        timeout_graceful_shutdown=10,
    )
    return 0


def forwarded_allow_ips(trust_forwarded_for: bool) -> str:
    """Which peers uvicorn may believe about X-Forwarded-*.

    With "*", uvicorn rewrites the client address to the LEFTMOST X-Forwarded-For entry — the
    one the caller wrote — so a caller could pick a fresh rate-limit bucket per request. Only
    trust every peer when our own middleware reads the proxy-appended (rightmost) entries
    instead (AIMART_TRUST_FORWARDED_FOR=true); otherwise keep uvicorn's local-only default.
    """
    return os.environ.get("FORWARDED_ALLOW_IPS", "*" if trust_forwarded_for else "127.0.0.1")


def _local_service() -> object:
    from aimart_parquet.artifacts import LocalArtifactStore
    from aimart_parquet.config import Settings
    from aimart_parquet.service import Service

    settings = Settings(payments_enabled=False, log_json=False)
    store = LocalArtifactStore(
        settings.artifact_dir,
        ttl_s=settings.artifact_ttl_s,
        max_total_bytes=settings.artifact_max_total_bytes,
        secret=settings.signing_secret.get_secret_value().encode(),
    )
    return Service(settings, store, local_mode=True)


def _mcp(_: argparse.Namespace) -> int:
    from aimart_parquet.config import Settings
    from aimart_parquet.mcp.server import build_mcp

    service = _local_service()
    build_mcp(service, Settings(payments_enabled=False), local_mode=True).run("stdio")  # type: ignore[arg-type]
    return 0


def _convert(args: argparse.Namespace) -> int:
    from aimart_parquet.engine.models import ConvertOptions
    from aimart_parquet.errors import AimartError
    from aimart_parquet.service import SourceRef

    options = ConvertOptions.model_validate_json(args.options) if args.options else ConvertOptions()
    service = _local_service()

    async def run() -> object:
        return await service.convert(  # type: ignore[attr-defined]
            SourceRef(path=args.input),
            options,
            output_path=args.output,
            output_format=args.output_format,
        )

    try:
        result = anyio.run(run)
    except AimartError as exc:
        print(json.dumps(exc.to_dict(), indent=2), file=sys.stderr)
        return 2
    print(result.model_dump_json(indent=2, exclude_none=True))  # type: ignore[attr-defined]
    return 0


def _inspect(args: argparse.Namespace) -> int:
    from aimart_parquet.engine.inspect import inspect_parquet
    from aimart_parquet.errors import AimartError

    try:
        print(inspect_parquet(Path(args.file)).model_dump_json(indent=2, exclude_none=True))
    except AimartError as exc:
        print(json.dumps(exc.to_dict(), indent=2), file=sys.stderr)
        return 2
    return 0


def _key_named(pasted: str) -> str:
    """The key that what was pasted names, as ``Ledger.cancel`` takes it: the hash of a key in it,
    or the order in its page's address, however an app passed that on (in quotes, as a link, with
    a query string or '%23' for '#')."""
    from aimart_parquet.credit.keys import key_hash, key_in

    key = key_in(pasted)
    if key is not None:
        return key_hash(key)
    _, _, after = pasted.lower().rpartition("/credit/")
    order = re.search(r"(?<![0-9a-z])[0-9a-f]{32}(?![0-9a-z])", after)
    return order[0] if order else pasted


def _credit(args: argparse.Namespace) -> int:
    """The operator's side of prepaid credit, on the credit books ``AIMART_CREDIT_DB`` names."""
    import secrets
    import time

    from aimart_parquet.config import Settings, get_settings
    from aimart_parquet.credit.keys import key_hash, new_key
    from aimart_parquet.credit.ledger import Ledger
    from aimart_parquet.payments.pricing import usd

    settings = get_settings()
    if settings.credit_db is None or not settings.credit_db.exists():
        print("There are no credit books: set AIMART_CREDIT_DB to their file.", file=sys.stderr)
        return 2
    here = Settings.model_fields["public_base_url"].default
    if args.action == "give" and settings.public_base_url == here:
        print(
            "Set AIMART_PUBLIC_BASE_URL to the service's address: the link to send needs it.",
            file=sys.stderr,
        )
        return 2
    ledger, now = Ledger(settings.credit_db), int(time.time())
    try:
        if args.action == "give":
            order_id, key = secrets.token_hex(16), new_key()
            ledger.give(order_id, key_hash(key), args.dollars * 10**6, now)
            print(f"${args.dollars} of free credit. Send this link to the person privately:")
            print(f"{settings.public_base_url}/credit/{order_id}#{key}")
        else:
            left = ledger.cancel(_key_named(args.order), now)
            if left is None:
                print(
                    "There is no such order or key. Paste the payment page's address, or the key.",
                    file=sys.stderr,
                )
                return 2
            print(f"Cancelled: its key no longer works. {usd(left)} of credit was left on it.")
            print("If a payment link is still open for it, close that at Moove.")
    finally:
        ledger.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="aimart-parquet", description="Messy data in, clean Parquet out."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the HTTP server (REST + MCP, x402-paid).")
    serve.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))  # noqa: S104 - container default
    serve.add_argument("--port", type=int, default=None, help="Default: $PORT or 8000.")
    serve.set_defaults(func=_serve)

    mcp = sub.add_parser("mcp", help="Run the MCP server over stdio for local files (free).")
    mcp.set_defaults(func=_mcp)

    convert = sub.add_parser("convert", help="Convert one file and print the report.")
    convert.add_argument("input")
    convert.add_argument(
        "-o", "--output", help="Output .parquet path (default: next to the input)."
    )
    convert.add_argument(
        "--options", help='ConvertOptions as JSON, e.g. \'{"sort_by": ["date"]}\'.'
    )
    convert.add_argument(
        "--output-format",
        choices=OUTPUT_FORMATS,
        default=None,
        help="Also write the table in this format beside the Parquet (markdown: printed in the "
        "result's export.text).",
    )
    convert.set_defaults(func=_convert)

    inspect = sub.add_parser("inspect", help="Describe a Parquet file without reading rows.")
    inspect.add_argument("file")
    inspect.set_defaults(func=_inspect)

    credit = sub.add_parser("credit", help="For the operator: give credit away, or cancel a key.")
    actions = credit.add_subparsers(dest="action", required=True)
    give = actions.add_parser("give", help="Make a new key with free credit, and print its page.")
    give.add_argument("dollars", type=int, choices=range(1, 21), metavar="DOLLARS (1 to 20)")
    cancel = actions.add_parser("cancel", help="Stop the key an order belongs to.")
    cancel.add_argument(
        "order", help="Its page's address, the order id in it (/credit/<id>), or the key itself."
    )
    credit.set_defaults(func=_credit)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
