"""JSON logs: one object per line, structured extras kept, standard noise dropped."""

from __future__ import annotations

import json
import logging
import sys
from typing import TYPE_CHECKING

import pytest

import aimart_testkit as kit
from aimart_parquet.logs import JsonFormatter, TextFormatter, configure
from aimart_parquet.redact import REDACTED, keep_out

if TYPE_CHECKING:
    from collections.abc import Iterator

KEY_ID = "4f2a9c1e-7b3d-4e8a-9f60-1c2d3e4f5a6b"
JWT = kit.jwt_shaped({"alg": "EdDSA"}, {"sub": "4f2a9c1e"}, "signature-signature")


@pytest.fixture
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    noisy = {n: logging.getLogger(n).level for n in ("uvicorn.access", "httpx", "httpcore", "mcp")}
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, lvl in noisy.items():
        logging.getLogger(name).setLevel(lvl)


def record(msg: str, **extra: object) -> logging.LogRecord:
    rec = logging.LogRecord("aimart.test", logging.WARNING, __file__, 1, msg, (), None)
    rec.__dict__.update(extra)
    return rec


def test_json_formatter_keeps_extras_and_drops_standard_fields() -> None:
    body = json.loads(JsonFormatter().format(record("paid %s", operation="convert", amount=10000)))
    assert body["level"] == "warning"
    assert body["logger"] == "aimart.test"
    assert body["msg"] == "paid %s"
    assert body["operation"] == "convert"
    assert body["amount"] == 10000
    assert "pathname" not in body
    assert "args" not in body
    assert "ts" in body


def test_json_formatter_serialises_odd_values_and_exceptions() -> None:
    try:
        raise RuntimeError("kaboom")
    except RuntimeError:
        rec = record("failed", path=object())
        rec.exc_info = sys.exc_info()
    body = json.loads(JsonFormatter().format(rec))
    assert "RuntimeError: kaboom" in body["exc"]
    assert body["path"].startswith("<object")


@pytest.mark.usefixtures("restore_root_logger")
def test_configure_installs_one_handler_and_quiets_chatty_loggers() -> None:
    configure("debug", json_logs=True)
    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)
    assert root.handlers[0].stream is sys.stdout  # type: ignore[attr-defined]
    assert root.level == logging.DEBUG
    assert logging.getLogger("httpx").level == logging.WARNING

    configure("info", json_logs=False)
    assert isinstance(root.handlers[0].formatter, TextFormatter)
    assert root.handlers[0].stream is sys.stderr  # type: ignore[attr-defined]


def test_no_line_holds_a_credential_whichever_part_quoted_it() -> None:
    """A facilitator's words reach a line by its message, an extra, a traceback, or the x402
    SDK's own line of its EXTENSION-RESPONSES header: each line is redacted as it is written."""
    keep_out(KEY_ID)
    said = f"Facilitator settle failed (401): refused Bearer {JWT}"
    try:
        raise ValueError(said)  # a traceback prints this line: it must not spell a token out
    except ValueError:
        rec = record("[x402] extension responses: %s", reason=f"key {KEY_ID} refused")
        rec.args = (json.dumps({"bazaar": {"echo": f"Authorization: Bearer {JWT}"}}),)
        rec.exc_info = sys.exc_info()
    line = JsonFormatter().format(rec)
    assert "Bearer" not in line
    assert "eyJ" not in line
    assert KEY_ID not in line
    body = json.loads(line)  # still one JSON object
    assert body["msg"] == (
        '[x402] extension responses: {"bazaar": {"echo": "Authorization: [redacted]"}}'
    )
    assert body["reason"] == f"key {REDACTED} refused"
    assert body["exc"].endswith(f"ValueError: Facilitator settle failed (401): refused {REDACTED}")


class _Quoting:
    """A value JSON has no form for: written as str() makes it (``default=str``)."""

    def __str__(self) -> str:
        return f"Quoting(Bearer {JWT})"


def test_a_credential_in_any_shape_of_value_is_taken_out() -> None:
    rec = record(
        "x",
        echoed=(f"Bearer {JWT}", 1),
        nested={f"key {JWT}": [f"Bearer {JWT}"], 7: "seven"},
        odd=_Quoting(),
    )
    line = JsonFormatter().format(rec)
    assert "eyJ" not in line
    body = json.loads(line)
    assert body["echoed"] == [REDACTED, 1]
    assert body["nested"] == {f"key {REDACTED}": [REDACTED], "7": "seven"}
    assert body["odd"] == f"Quoting({REDACTED})"


@pytest.mark.parametrize(
    # As JSON, a backspace is written '\b' and a form feed '\f': redacted as JSON text, the
    # escape's letter would start 'bearer' or a key ID kept out, and the line would break.
    "value",
    ["\x08earer abcdefghijklmnopqrstuvwxyz", "\x08" + KEY_ID[1:], "\x0c" + KEY_ID[1:]],
)
def test_a_line_is_valid_json_whatever_it_redacts(value: str) -> None:
    """Redacted before it is written as JSON: a match can never take half of an escape."""
    keep_out("b" + KEY_ID[1:], "f" + KEY_ID[1:], KEY_ID)
    rec = record("facilitator said: %s", where=value)
    rec.args = (value,)
    rec.__dict__[1] = value  # an extra whose key is no string: JSON writes "1"
    body = json.loads(JsonFormatter().format(rec))
    assert body["1"] == body["where"]


def test_a_text_line_holds_no_credential_either() -> None:
    line = TextFormatter("%(levelname)s %(name)s: %(message)s").format(
        record(f"refused Bearer {JWT}")
    )
    assert line == f"WARNING aimart.test: refused {REDACTED}"


def test_a_transaction_is_written_as_it_came() -> None:
    """The owner reconciles a payment from it on chain: a Solana signature that starts as a
    JWT does (one in about 200,000) stays whole, as in the payer's receipt."""
    signature = "eyJ8mNvzbJMEkV8xnrLkEaWRtSz1CosKDYjCJjBRnbJLgp8uirBgmQpjKhoR4tjF3ZpRzrFmBV6UjK"
    rec = record(
        f"refused Bearer {JWT}",
        transaction=signature,
        pending_transaction=signature,
        second_transaction=signature,
    )
    body = json.loads(JsonFormatter().format(rec))
    written = (body["transaction"], body["pending_transaction"], body["second_transaction"])
    assert written == (signature, signature, signature)
    assert body["msg"] == f"refused {REDACTED}"


def test_a_line_is_what_json_writes() -> None:
    rec = record("paid", operation="convert", amount=10000, odd=object(), path=["a", ("b", 1)])
    line = JsonFormatter().format(rec)
    body = json.loads(line)
    assert line == json.dumps(body)  # the separators json.dumps writes, nothing else
    assert body["path"] == ["a", ["b", 1]]
    assert body["odd"].startswith("<object")


def test_a_line_with_nothing_to_take_out_is_written_as_it_was() -> None:
    rec = record(
        "paid", operation="convert", transaction="0x" + "ab" * 32, reason="apiKeyJwtExpired"
    )
    assert json.loads(JsonFormatter().format(rec))["reason"] == "apiKeyJwtExpired"
