"""Credentials out of text a payer or a log line gets (aimart_parquet/redact.py), and nothing else."""

from __future__ import annotations

import sys
import time
import traceback
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from x402 import SettleResponse
from x402.http.facilitator_client import _parse_facilitator_response
from x402.http.facilitator_client_base import FacilitatorResponseError
from x402.schemas import VerifyResponse

import aimart_testkit as kit
from aimart_parquet import redact as redaction
from aimart_parquet.payments.cdp import CdpAuth
from aimart_parquet.redact import (
    REDACTED,
    clean_answer,
    keep_out,
    redact,
    redact_error,
    redact_value,
)

KEY_ID = "4f2a9c1e-7b3d-4e8a-9f60-1c2d3e4f5a6b"
ORG = "1f2e3d4c-5b6a-4789-8abc-def012345678"
# The shape of the JWT CdpAuth makes: base64url header, claims and signature.
JWT = kit.jwt_shaped(
    {"alg": "EdDSA", "kid": "4f2a9c1e", "typ": "JWT"},
    {"sub": "4f2a9c1e", "iss": "cdp"},
    "signature-of-sixty-four-bytes-exactly-as-ed25519",
)
# One whose header holds an object: base64url writes that as a second 'eyJ' in its first part.
NESTED = kit.jwt_shaped({"ab": {"kid": 1}}, {"iss": "cdp"}, "a-signature")


def nested(times: int) -> str:
    """A JWT with that many more objects, one in the other, in its header."""
    header: dict[str, Any] = {"kid": 1}
    for _ in range(times):
        header = {"ab": header}
    return kit.jwt_shaped(header, {"iss": "cdp"}, "a-signature")


OPAQUE = "0123456789abcdefABCDEF+/~-._=="  # an opaque bearer token, as RFC 6750 allows one
# A Solana signature (base58) with 'eyJ' inside it, as about one in two thousand has.
SIGNATURE = "5VERv8NMvzbJMEkV8xnrLkEaWRtSz1CosKDeyJYjCJjBRnbJLgp8uirBgmQpjKhoR4tjF3ZpRzrFmBV6Uj"


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        (f"refused Bearer {JWT}", f"refused {REDACTED}"),
        (f'{{"authorization":"bearer {JWT}"}}', f'{{"authorization":"{REDACTED}"}}'),
        (f"Authorization:  BEARER\t{JWT}.", f"Authorization:  {REDACTED}."),
        (f"token={JWT}&next=1", f"token={REDACTED}&next=1"),
        # Cut short by a length cap: what is left still names the key.
        (f"... refused Bearer {JWT[:40]}", f"... refused {REDACTED}"),
        (f"... cut here: {JWT[:9]}", f"... cut here: {REDACTED}"),
        (f"Bearer {OPAQUE}", REDACTED),
        (f"first {JWT}, then Bearer {JWT}", f"first {REDACTED}, then {REDACTED}"),
        # In a log line, as JSON writes one: after an escaped line break or a non-ASCII letter.
        (f'"exc": "Traceback:\\n{JWT}"', f'"exc": "Traceback:\\n{REDACTED}"'),
        (f'"msg": "line\\nBearer {OPAQUE}"', f'"msg": "line\\n{REDACTED}"'),
        (f'"msg": "caf\\u00e9{JWT}"', f'"msg": "caf\\u00e9{REDACTED}"'),
        # URL-encoded: the header, and a JWT after an encoded quote, whole or cut.
        (f"auth=Bearer%20{JWT}&x=1", f"auth={REDACTED}&x=1"),
        (f"auth=Bearer+{OPAQUE}", f"auth={REDACTED}"),
        (f"token=%22{JWT}%22", f"token=%22{REDACTED}%22"),
        (f"cut: %22{JWT[:30]}", f"cut: %22{REDACTED}"),
        # Whole, glued to whatever comes before it: a letter, a colour code.
        (f"x{JWT}", f"x{REDACTED}"),
        (f"x{NESTED}", f"x{REDACTED}"),
        (f"\x1b[31m{JWT}\x1b[0m", f"\x1b[31m{REDACTED}\x1b[0m"),
    ],
)
def test_a_bearer_token_and_a_jwt_are_taken_out(text: str, clean: str) -> None:
    assert redact(text) == clean
    assert redact(clean) == clean  # nothing left to take out the second time


@pytest.mark.parametrize("times", range(5))
def test_a_header_of_objects_is_taken_out_whole(times: int) -> None:
    token = nested(times)
    assert token.partition(".")[0].count("eyJ") == times + 1
    assert redact(f"x{token} and x{token}") == f"x{REDACTED} and x{REDACTED}"


@pytest.mark.parametrize("before", ["Bearer ", "token=", '"', "%22", ""])
def test_a_token_that_starts_a_word_is_taken_out_whatever_its_header_holds(before: str) -> None:
    kept = "" if before == "Bearer " else before
    assert redact(f"{before}{nested(12)}!") == f"{kept}{REDACTED}!"


def test_the_nested_token_is_one() -> None:
    assert nested(1) == NESTED


@pytest.mark.parametrize(
    "text",
    [
        "x" + "eyJ" * 70_000,
        "xeyJa." * 35_000,
        "x" + ("a" * 5 + "eyJ") * 26_000,
        "aic_" * 50_000,
        "bearer " * 30_000,
    ],
    ids=["eyJ", "eyJ.", "words", "aic_", "bearer"],
)
def test_a_long_text_takes_time_in_step_with_its_length(text: str) -> None:
    """No part of a text is read more than a few times."""
    began = time.perf_counter()
    redact(text)
    assert time.perf_counter() - began < 1


@pytest.mark.parametrize(
    "text",
    [
        "insufficient_funds",
        "settlement_pending",
        "invalid_exact_evm_payload_authorization_valid_before",
        'Facilitator settle failed (401): {"errorType":"unauthorized","errorMessage":"Unauthorized."}',
        "Bearer token required",  # the word, and no token: nothing to take out
        "Facilitator verify failed (503)",
        # 'eyJ' inside a word is no JWT: camelCase codes the demand report counts, and words.
        "apiKeyJwtExpired",
        "surveyJson missing",
        f"broadcast as {SIGNATURE}",
        kit.TX_HASH,
        kit.PAYER,
        "",
    ],
)
def test_reason_codes_and_ordinary_text_come_through(text: str) -> None:
    """The demand report counts reason codes: they must reach it as the facilitator gave them."""
    assert redact(text) == text


def test_what_keep_out_was_given_is_taken_out_in_any_case() -> None:
    keep_out(KEY_ID, "too-short-to-be")  # 15 characters: would match words, so ignored
    said = f"API key {KEY_ID.upper()} is disabled; too-short-to-be"
    assert redact(said) == f"API key {REDACTED} is disabled; too-short-to-be"
    keep_out(KEY_ID)  # again: nothing changes
    assert redaction._KeptOut.values == {KEY_ID}


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        # Run into the key ID, a JWT does not start a word: the key ID goes first.
        (f"key {KEY_ID}{JWT}", f"key {REDACTED}{REDACTED}"),
        (f"key {KEY_ID}bearer {OPAQUE}", f"key {REDACTED}{REDACTED}"),
        (f"Bearer {JWT} (key {KEY_ID})", f"{REDACTED} (key {REDACTED})"),
    ],
)
def test_a_key_id_run_into_a_token_takes_both_out(text: str, clean: str) -> None:
    keep_out(KEY_ID)
    assert redact(text) == clean
    assert redact(clean) == clean


def test_cdp_auth_keeps_its_key_id_out_whole_and_each_uuid_in_it() -> None:
    key_id = f"organizations/{ORG}/apiKeys/{KEY_ID}"
    CdpAuth(key_id, ed25519.Ed25519PrivateKey.generate())
    assert redact(f"key {key_id} refused") == f"key {REDACTED} refused"
    assert redact(f"key {KEY_ID}, organization {ORG}") == (
        f"key {REDACTED}, organization {REDACTED}"
    )
    assert redact("organizations and apiKeys") == "organizations and apiKeys"


def test_an_answer_keeps_all_but_the_credentials_in_its_reason_and_message() -> None:
    keep_out(KEY_ID)
    verified = VerifyResponse(
        is_valid=False,
        invalid_reason=f"refused Bearer {JWT}",
        invalid_message=f"key {KEY_ID}",
        payer=kit.PAYER,
    )
    assert clean_answer(verified).model_dump(by_alias=False) == {
        **verified.model_dump(by_alias=False),
        "invalid_reason": f"refused {REDACTED}",
        "invalid_message": f"key {REDACTED}",
    }
    settled = SettleResponse(
        success=False,
        error_reason="settlement_pending",
        error_message=f"refused {JWT}",
        transaction=kit.TX_HASH,
        network=kit.BASE_SEPOLIA,
    )
    assert clean_answer(settled).model_dump(by_alias=False) == {
        **settled.model_dump(by_alias=False),
        "error_message": f"refused {REDACTED}",
    }


def test_an_answers_other_fields_lose_their_credentials_too() -> None:
    """The SDK writes the whole answer into PAYMENT-RESPONSE and MCP's receipt: extra and
    extensions are free-form, filled by the facilitator."""
    keep_out(KEY_ID)
    settled = SettleResponse(
        success=True,
        transaction=kit.TX_HASH,
        network=kit.BASE_SEPOLIA,
        payer=kit.PAYER,
        amount="20000",
        extra={"request": {"headers": [f"Authorization: Bearer {JWT}", "Accept: */*"]}},
        extensions={"bazaar": {"echo": f"key {KEY_ID}", "count": 3, "ok": True}},
    )
    clean = clean_answer(settled)
    assert clean.extra == {"request": {"headers": [f"Authorization: {REDACTED}", "Accept: */*"]}}
    assert clean.extensions == {"bazaar": {"echo": f"key {REDACTED}", "count": 3, "ok": True}}
    assert (clean.transaction, clean.payer, clean.amount) == (kit.TX_HASH, kit.PAYER, "20000")
    assert settled.extra == {
        "request": {"headers": [f"Authorization: Bearer {JWT}", "Accept: */*"]}
    }  # a copy: the facilitator's answer itself is left alone


def test_a_credential_in_a_key_is_taken_out_too() -> None:
    """``extra`` and ``extensions`` are the facilitator's own: its keys reach the payer too."""
    settled = SettleResponse(
        success=True,
        transaction=kit.TX_HASH,
        network=kit.BASE_SEPOLIA,
        extra={f"Authorization: Bearer {JWT}": "echoed", "kept": {"Bearer token": 1}},
    )
    assert clean_answer(settled).extra == {
        f"Authorization: {REDACTED}": "echoed",
        "kept": {"Bearer token": 1},
    }


def test_a_value_of_any_shape_is_redacted_and_keeps_its_shape() -> None:
    value = {"list": [f"Bearer {JWT}", 1], "tuple": (f"x {JWT}", None), 2: "two"}
    assert redact_value(value) == {
        "list": [REDACTED, 1],
        "tuple": (f"x {REDACTED}", None),
        2: "two",
    }
    clean = {"list": ["a", 1], "tuple": ("b", None), 2: "two"}
    assert redact_value(clean) is clean


def test_an_answers_transaction_is_passed_on_as_it_came() -> None:
    """The payer looks it up on chain before paying again: never changed, whatever it holds."""
    settled = SettleResponse(
        success=False,
        error_reason="settlement_pending",
        transaction=f"{JWT[:20]} {SIGNATURE}",
        network="solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
    )
    assert clean_answer(settled) is settled


def test_an_object_nested_past_the_limit_is_taken_out_whole() -> None:
    """Never raises, as a settle answer's reading must not once the money may have moved:
    searched all the way down, this one would end in a RecursionError."""
    deep: dict[str, Any] = {"token": f"Bearer {JWT}"}
    for _ in range(sys.getrecursionlimit() + 100):
        deep = {"inner": deep}
    settled = SettleResponse(
        success=False,
        error_reason="invalid_payload",
        transaction="",
        network=kit.BASE_SEPOLIA,
        extra=deep,
    )
    clean = clean_answer(settled)
    assert "eyJ" not in clean.model_dump_json()
    assert REDACTED in clean.model_dump_json()


def test_an_answer_with_nothing_to_take_out_is_the_same_object() -> None:
    answer = SettleResponse(
        success=False,
        error_reason="insufficient_funds",
        transaction="",
        network="eip155:8453",
        extra={"nested": {"list": ["a", 1, None]}},
    )
    assert clean_answer(answer) is answer


def _raised(exc: Exception) -> Exception:
    try:
        raise exc
    except Exception as raised:  # noqa: BLE001 - a raised one has its traceback
        return raised


def test_an_error_from_the_sdks_parser_is_redacted_traceback_and_all() -> None:
    """The SDK raises its parse error from pydantic's, which quotes the body again."""
    response = httpx.Response(200, json={"isValid": f"refused Bearer {JWT}"})
    with pytest.raises(FacilitatorResponseError) as raised:
        _parse_facilitator_response(response, VerifyResponse, "verify")
    exc = raised.value
    assert exc.__cause__ is not None
    assert "Bearer" in "".join(traceback.format_exception(exc))  # the case: it quotes the token
    redact_error(exc)
    assert type(exc) is FacilitatorResponseError
    assert str(exc).startswith("Facilitator verify returned invalid data: ")
    assert REDACTED in str(exc)
    printed = "".join(traceback.format_exception(exc))  # what a log line's traceback holds
    assert "Bearer" not in printed
    assert "eyJ" not in printed


@pytest.mark.parametrize(
    "exc",
    [
        ValueError(f"Facilitator settle failed (401): Bearer {JWT}"),  # settle.py's, the SDK's
        httpx.HTTPStatusError(
            f"refused Bearer {JWT}",
            request=httpx.Request("POST", "https://facilitator.test/settle"),
            response=httpx.Response(401),
        ),
    ],
)
def test_an_errors_message_is_redacted_in_place(exc: Exception) -> None:
    raised = _raised(exc)
    redact_error(raised)
    assert raised is exc  # the same error, for the code above that reads its type
    assert "Bearer" not in str(raised)
    assert REDACTED in str(raised)


def test_an_error_with_nothing_to_take_out_is_left_as_it_was() -> None:
    cause = OSError("connection reset")
    exc = ValueError("Facilitator verify failed (503)")
    exc.__cause__ = cause
    redact_error(exc)
    assert exc.args == ("Facilitator verify failed (503)",)
    assert exc.__cause__ is cause
