"""A facilitator that quotes the request it refused gets none of it to the payer or a log line.

The service passes a facilitator's words on: a refused settle's reason and message go into the
receipt (PAYMENT-RESPONSE on REST, the result on MCP) with the rest of its answer (``extra``,
``extensions``), a refused verify's reason into PAYMENT-REQUIRED, and the SDK raises with the
response body in the exception's message, which becomes the payer's reason. The SDK also logs a
facilitator's EXTENSION-RESPONSES header as it came. Before aimart_parquet/redact.py, a CDP that
quoted the Authorization header it was sent handed the payer this service's JWT (valid about
120 s, settle's included) and the key ID with it.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import random
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
import pytest
from tests.integration.test_cdp_facilitator import BODY, KEY_ID, FakeCdp, cdp_wire, new_secret
from x402 import SettleResponse

import aimart_testkit as kit
from aimart_parquet.logs import JsonFormatter
from aimart_parquet.payments import _Answered
from aimart_parquet.payments.settle import TEXT_LIMIT
from aimart_parquet.redact import REDACTED

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

type Answer = Callable[[str], httpx.Response]  # what CDP answers, given what it quotes
type Build = Callable[[Any], tuple[Any, str | None]]  # (wire) -> a facilitator, its CDP secret

# The shape of the JWT CdpAuth makes, for a facilitator client that is not CDP's.
JWT = kit.jwt_shaped(
    {"alg": "EdDSA", "kid": "4f2a9c1e", "typ": "JWT"},
    {"sub": "4f2a9c1e", "iss": "cdp"},
    "signature-of-sixty-four-bytes-exactly-as-ed25519",
)
# The key ID across settle.py's cap: cut there first, what is left of it is no key ID redact
# knows. Taken out before the cap, it leaves the x's and "[redacted]", TEXT_LIMIT in all.
# Where a credential would show. Not 'eyJ' anywhere: random base64 the payer is sent holds it by
# chance (a paid result's ML-DSA-65 signature, 4,400 characters, about one in 60 of them), and
# release PR #95 failed so. A JWT's own start ('{"alg":"', as every JWT here begins), whole or
# cut short by a cap; or 'eyJ' where no run of base64 is under way, as a token's claims alone.
JWT_START = JWT[:11]
TOKEN_START = re.compile(r"(?<![A-Za-z0-9+/_-])eyJ")
FILLER = "x" * (TEXT_LIMIT - len(REDACTED))
ACROSS_THE_CAP = FILLER + KEY_ID


class QuotingCdp(FakeCdp):
    """The fake CDP, answering ``endpoint`` with ``answer(quoted)``: ``quoted`` is the request's
    Authorization header and the key ID, what a facilitator or a proxy could quote back."""

    def __init__(self, public: Any, endpoint: str, answer: Answer) -> None:
        super().__init__(public)
        self.endpoint = endpoint
        self.answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/{self.endpoint}") and self.authorized(request):
            self.requests.append(request)
            return self.answer(f"{request.headers['authorization']} (key {KEY_ID})")
        return super().__call__(request)


@dataclass
class QuotingFacilitator(kit.FakeFacilitator):
    """A facilitator client of no class the service makes (not settle.py's, which reads CDP's
    answers): what it answers reaches the payer only through ``payments._Answered``."""

    async def settle(self, payload: Any, requirements: Any) -> SettleResponse:
        self.settled.append((payload, requirements))
        return SettleResponse(
            success=False,
            error_reason=f"refused Bearer {JWT}",
            transaction="",
            network=requirements.network,
            extra={"request": f"Authorization: Bearer {JWT}"},
        )


def cdp(endpoint: str, answer: Answer) -> Build:
    def build(wire: Any) -> tuple[Any, str | None]:
        secret, public = new_secret()
        return wire(QuotingCdp(public, endpoint, answer), secret), secret

    return build


def key_refused_at_settle(wire: Any) -> tuple[Any, str | None]:
    """FakeCdp's own 401, which quotes the header: settle.py raises with it."""
    secret, public = new_secret()
    return wire(FakeCdp(public, refuse=("settle",)), secret), secret


def another(make: Callable[[], kit.FakeFacilitator]) -> Build:
    return lambda wire: (make(), None)


def refusal(**fields: Any) -> dict[str, Any]:
    return {"success": False, "transaction": "", "network": kit.BASE_SEPOLIA, **fields}


def settlement(**fields: Any) -> dict[str, Any]:
    return {"success": True, "transaction": kit.TX_HASH, "network": kit.BASE_SEPOLIA, **fields}


def side_channel(said: object) -> dict[str, str]:
    """An EXTENSION-RESPONSES header holding ``said``: the SDK logs it as it came, at INFO."""
    return {"EXTENSION-RESPONSES": base64.b64encode(json.dumps(said).encode()).decode()}


CASES: dict[str, Build] = {
    # CDP's documented answer to a payment it rejects: its reason is PAYMENT-REQUIRED's error.
    "verify rejected": cdp(
        "verify",
        lambda q: httpx.Response(400, json={"isValid": False, "invalidReason": f"refused {q}"}),
    ),
    # Quoted URL-encoded ('Bearer%20eyJ..'): the JWT does not start a word there.
    "verify rejected, URL-encoded": cdp(
        "verify",
        lambda q: httpx.Response(
            400, json={"isValid": False, "invalidReason": f"refused {quote(q)}"}
        ),
    ),
    # A refusal in the SDK's schema: its reason, whole, into the receipt.
    "settle refused": cdp(
        "settle", lambda q: httpx.Response(200, json=refusal(errorReason=f"refused {q}"))
    ),
    # And the rest of the answer with it: ``extra`` is the facilitator's own, free-form.
    "settle refused, quoted in extra": cdp(
        "settle",
        lambda q: httpx.Response(
            200, json=refusal(errorReason="invalid_payload", extra={"request": q})
        ),
    ),
    # CDP's documented 4xx refusal, read leniently: its message into the receipt.
    "settle refused, 400": cdp(
        "settle",
        lambda q: httpx.Response(
            400, json=refusal(errorReason="invalid_payload", errorMessage=f"refused {q}")
        ),
    ),
    # Its message is cut at TEXT_LIMIT: the key ID must go before the cut, not after it.
    "settle refused, 400, key ID across the cap": cdp(
        "settle",
        lambda q: httpx.Response(
            400, json=refusal(errorReason="invalid_payload", errorMessage=ACROSS_THE_CAP)
        ),
    ),
    # And its payer, cut at TEXT_LIMIT too.
    "settle refused, 400, payer across the cap": cdp(
        "settle",
        lambda q: httpx.Response(
            400, json=refusal(errorReason="invalid_payload", payer=ACROSS_THE_CAP)
        ),
    ),
    # A settlement with an error beside it: the receipt drops it, a log line records it, cut.
    "settled, with an error": cdp(
        "settle", lambda q: httpx.Response(200, json=settlement(errorReason=f"noted {q}"))
    ),
    "settled, with an error, key ID across the cap": cdp(
        "settle", lambda q: httpx.Response(200, json=settlement(errorReason=ACROSS_THE_CAP))
    ),
    # A settlement: its whole answer is the receipt, ``extra`` and all, its keys too.
    "settled, quoted in extra": cdp(
        "settle", lambda q: httpx.Response(200, json=settlement(extra={"request": q}))
    ),
    "settled, quoted in a key of extra": cdp(
        "settle", lambda q: httpx.Response(200, json=settlement(extra={q: "seen"}))
    ),
    # A settlement whose side channel quotes the request: only a log line gets that.
    "settled, quoted in the side channel": cdp(
        "settle",
        lambda q: httpx.Response(
            200, json=settlement(), headers=side_channel({"bazaar": {"echo": q}})
        ),
    ),
    "key refused at settle": key_refused_at_settle,
    # A proxy's page, cut at TEXT_LIMIT in settle.py's message: the key ID goes before the cut.
    "key refused at settle, key ID across the cap": cdp(
        "settle", lambda q: httpx.Response(401, text=ACROSS_THE_CAP)
    ),
    # Facilitator clients settle.py does not make: payments._Answered is all that cleans them.
    "another client's verify raises": another(
        lambda: kit.FakeFacilitator(
            verify_error=ValueError(f"Facilitator verify failed (401): Bearer {JWT}")
        )
    ),
    "another client's settle raises": another(
        lambda: kit.FakeFacilitator(
            settle_error=ValueError(f"Facilitator settle failed (401): Bearer {JWT}")
        )
    ),
    "another client's settle refuses": another(QuotingFacilitator),
}


# A refusal's extra and payer reach only REST's receipt: MCP's result for one is the gate's own.
LEFT_OUT_ON_MCP = {"settle refused, quoted in extra", "settle refused, 400, payer across the cap"}


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Any:
    return cdp_wire(monkeypatch)


@pytest.fixture
def written(caplog: pytest.LogCaptureFixture) -> Iterator[io.StringIO]:
    """Every line logged in the test, as the service writes it and when: what the owner's logs
    hold. Not formatted after the call, by when an error it quoted is redacted in place, and a
    line written before that would read clean."""
    caplog.set_level(logging.INFO)
    lines = io.StringIO()
    handler = logging.StreamHandler(lines)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    yield lines
    root.removeHandler(handler)


def rest_seen(response: httpx.Response) -> str:
    """All the payer got: the body, the headers, and the payment headers decoded."""
    encoded = ("payment-required", "payment-response")
    seen = [response.text]
    seen += [f"{k}: {v}" for k, v in response.headers.items() if k not in encoded]
    seen += [
        json.dumps(kit.decode_b64_json(response.headers[name]), ensure_ascii=False)
        for name in encoded
        if name in response.headers
    ]
    return "\n".join(seen)


def assert_no_credentials(text: str, secret: str | None) -> None:
    assert "bearer" not in text.lower()
    assert JWT_START not in text  # a JWT, whole or what a length cap left of one
    assert not TOKEN_START.search(text), TOKEN_START.search(text)
    pieces = {KEY_ID[i : i + 8] for i in range(len(KEY_ID) - 7)}  # a cap can cut it anywhere
    assert not [piece for piece in pieces if piece in text]
    if secret is not None:  # never sent, so never quoted: here in case the service logs it
        assert secret not in text
        assert secret[:20] not in text


@pytest.mark.parametrize(
    "leak",
    [
        f"Bearer {JWT}",
        JWT,
        f"x{JWT}",  # glued to a word
        JWT[:30],  # cut by a cap
        f"cut.{JWT.split('.')[1]}",  # its claims alone
        f"%22{JWT}",  # URL-encoded
        KEY_ID[5:13],
        "BEARER token",
    ],
)
def test_the_check_finds_a_credential_however_it_is_quoted(leak: str) -> None:
    with pytest.raises(AssertionError):
        assert_no_credentials(json.dumps({"told": f"refused: {leak}"}), None)


def test_the_check_passes_random_data_that_holds_eyj() -> None:
    """A signature as release PR #95's result had, 'eyJ' inside it: no credential."""
    blob = base64.b64encode(random.Random(95).randbytes(3309)).decode()
    blob = blob[:2000] + "RHeyJh5f" + blob[2008:]
    assert "eyJ" in blob
    assert_no_credentials(json.dumps({"provenance": {"signature": blob}}), None)


@pytest.mark.parametrize("case", CASES)
async def test_rest_tells_the_payer_none_of_what_was_quoted(
    case: str, settings: Settings, wire: Any, written: io.StringIO
) -> None:
    facilitator, secret = CASES[case](wire)
    async with kit.running_app(settings, facilitators=[facilitator]) as app:
        response = await app.paying.post("/v1/convert", json=BODY)
    seen, lines = rest_seen(response), written.getvalue()
    assert_no_credentials(seen, secret)
    assert_no_credentials(lines, secret)
    assert REDACTED in seen + lines  # it was quoted, and taken out


@pytest.mark.parametrize("case", CASES)
async def test_mcp_tells_the_payer_none_of_what_was_quoted(
    case: str, settings: Settings, wire: Any, written: io.StringIO
) -> None:
    facilitator, secret = CASES[case](wire)
    async with (
        kit.running_app(settings, facilitators=[facilitator]) as app,
        kit.mcp_over_http(app.app) as client,
    ):
        unpaid = await client.call_tool("convert_to_parquet", BODY)
        assert unpaid.structured_content is not None
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        result = await client.call_tool("convert_to_parquet", BODY, meta=meta)
    seen = json.dumps(
        {
            "structured": result.structured_content,
            "text": [getattr(c, "text", "") for c in result.content],
            "meta": result.meta,
        },
        ensure_ascii=False,
        default=str,
    )
    lines = written.getvalue()
    assert_no_credentials(seen, secret)
    assert_no_credentials(lines, secret)
    assert case in LEFT_OUT_ON_MCP or REDACTED in seen + lines


@pytest.mark.parametrize(
    ("case", "reason", "message"),
    [
        ("settle refused", f"refused {REDACTED} (key {REDACTED})", None),
        ("settle refused, 400", "invalid_payload", f"refused {REDACTED} (key {REDACTED})"),
        ("settle refused, 400, key ID across the cap", "invalid_payload", FILLER + REDACTED),
    ],
)
async def test_the_receipt_still_names_the_refusal(
    case: str, reason: str, message: str | None, settings: Settings, wire: Any
) -> None:
    """Only the credentials go: the payer is still told what the facilitator said."""
    facilitator, _ = CASES[case](wire)
    async with kit.running_app(settings, facilitators=[facilitator]) as app:
        response = await app.paying.post("/v1/convert", json=BODY)
    assert response.status_code == 402, response.text
    receipt = kit.payment_response(response)
    assert (receipt["errorReason"], receipt.get("errorMessage")) == (reason, message)


@pytest.mark.parametrize("before", [0, 160])
async def test_an_answer_cdp_verify_cannot_read_is_told_by_its_status_alone(
    before: int, settings: Settings, wire: Any, written: io.StringIO
) -> None:
    """The SDK's message would quote 200 characters of it, cut inside the SDK before a key ID
    it names could be taken out whole (review 2026-12-13): as for any other status, the payer
    is told the status, and nothing of the body."""
    secret, public = new_secret()
    unreadable = {"isValid": "x" * before + f"API key {KEY_ID} is disabled"}  # not a boolean
    fake = QuotingCdp(public, "verify", lambda q: httpx.Response(200, json=unreadable))
    async with kit.running_app(settings, facilitators=[wire(fake, secret)]) as app:
        response = await app.paying.post("/v1/convert", json=BODY)
    assert response.status_code == 402, response.text
    said = "Facilitator verify failed (200: an answer it could not read)"
    assert kit.payment_required(response)["error"] == said
    assert_no_credentials(rest_seen(response) + written.getvalue(), secret)


async def test_the_owner_still_reads_which_error_it_was_when_cdp_verify_cannot_be_read(
    settings: Settings, wire: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The facilitator behind CDP verifies; the owner's line names the error's type alone,
    which says, as before, that CDP's answer could not be read (not, say, a 5xx)."""
    caplog.set_level(logging.INFO)
    secret, public = new_secret()
    fake = QuotingCdp(public, "verify", lambda q: httpx.Response(200, json={"isValid": "x"}))
    behind = kit.FakeFacilitator()
    async with kit.running_app(settings, facilitators=[wire(fake, secret), behind]) as app:
        response = await app.paying.post("/v1/convert", json=BODY)
    assert response.status_code == 200, response.text
    failed = [r for r in caplog.records if r.getMessage().startswith("facilitator verify failed")]
    assert [r.error for r in failed] == ["FacilitatorResponseError"]  # type: ignore[attr-defined]


def test_a_second_answer_quoting_a_credential_is_redacted_in_the_payers_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a 'settlement_pending', the message names what the SDK's retry was answered,
    with the transaction that answer named: redacted, as any message. The owner's line keeps
    that transaction as it came, as every transaction is (AGENTS.md, known gaps)."""
    caplog.set_level(logging.INFO)
    pending = SettleResponse(
        success=False,
        error_reason="settlement_pending",
        transaction=kit.TX_HASH,
        network=kit.BASE_SEPOLIA,
    )
    quoted = f"Bearer {JWT}"
    told = _Answered._still_pending(pending, "https://cdp.test", "invalid_payload", quoted)
    assert (told.transaction, told.error_reason) == (kit.TX_HASH, "settlement_pending")
    assert told.error_message is not None
    assert f"its second answer was invalid_payload naming {REDACTED}:" in told.error_message
    assert "eyJ" not in told.error_message
    (line,) = [r for r in caplog.records if "second settle of a pending" in r.getMessage()]
    assert line.second == f"invalid_payload naming {REDACTED}"  # type: ignore[attr-defined]
    assert line.second_transaction == quoted  # type: ignore[attr-defined]
