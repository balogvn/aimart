"""JSON logs on stdout — what free hosts capture — with no payloads and no secrets.

Every line is redacted as it is written (``aimart_parquet/redact.py``): a credential that a
facilitator quoted back reaches no log line, the x402 SDK's own included (it logs a
facilitator's EXTENSION-RESPONSES header as it came, at INFO). A transaction is written as it
came, as the payer's receipt gives it: the owner looks it up on chain to reconcile a payment,
and a Solana signature can start as a JWT does.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

from aimart_parquet.redact import redact, redact_value

_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
# Written as they came: what the owner looks up on chain to reconcile a payment.
_ON_CHAIN = frozenset({"transaction", "pending_transaction", "second_transaction"})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        body.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD})
        if record.exc_info:
            body["exc"] = self.formatException(record.exc_info)
        # Redacted before it is written as JSON, so a line is always valid JSON: each string,
        # and what str() makes of a value JSON has no form for.
        clean = {k: v if k in _ON_CHAIN else redact_value(v) for k, v in body.items()}
        return json.dumps(clean, default=_written)


def _written(value: object) -> str:
    """A value JSON has no form for, as text (``default=str``), redacted."""
    return redact(str(value))


class TextFormatter(logging.Formatter):
    """The local, non-JSON lines (``log_json=False``), redacted as the JSON ones are."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure(level: str = "INFO", *, json_logs: bool = True) -> None:
    handler = logging.StreamHandler(sys.stdout if json_logs else sys.stderr)
    handler.setFormatter(
        JsonFormatter() if json_logs else TextFormatter("%(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("uvicorn.access", "httpx", "httpcore", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
