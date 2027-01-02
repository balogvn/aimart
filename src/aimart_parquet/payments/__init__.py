"""x402 payments: one resource server shared by the REST paywall and the MCP paywall.

Money flow per paid call: the caller signs a USDC transfer authorization for the quoted price
to our payTo address; we ask the facilitator to *verify* it before doing any work; we run the
operation; only if it succeeded do we ask the facilitator to *settle* (move the funds). A
failed operation is never settled, so a caller is never charged for an error.

Two rules on either side of that: a request that cannot succeed (an invalid body or tool
arguments, a tool this deployment does not serve) is refused before any price is quoted, and
an output whose result is withheld (settlement failed, or the call failed after storing it)
is deleted, because nobody paid for it and it would otherwise evict paying customers' files.

The server holds no private key. A facilitator submits the transfer and pays the gas.

A call can carry a prepaid credit key instead of a signed payment, on deployments that sell
credit (``credit/``): the same order, with the price set aside for the verify and charged for
the settle, in ``Credit.pay_for``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, NamedTuple

import anyio
import anyio.to_thread
from fastapi.responses import JSONResponse, Response
from x402 import x402ResourceServer
from x402.extensions.bazaar import OutputConfig, declare_discovery_extension
from x402.http import FacilitatorConfig
from x402.http.middleware.fastapi import payment_middleware
from x402.http.types import PaymentOption, RouteConfig
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.mechanisms.svm import SOLANA_DEVNET_CAIP2, SOLANA_MAINNET_CAIP2
from x402.mechanisms.svm.exact import ExactSvmServerScheme
from x402.schemas import ResourceInfo
from x402.schemas.config import ResourceConfig
from x402.server_base import is_retryable_settlement_pending

from aimart_parquet.artifacts import discard_withheld, outputs_of
from aimart_parquet.config import PAYMENT_WINDOW_S, SETTLE_MARGIN_S, NetworkMode, Settings
from aimart_parquet.credit.keys import bearer_key
from aimart_parquet.demand import (
    INTERRUPTED,
    NOT_CHARGED,
    QUOTED,
    REFUSED,
    SETTLE_FAILED,
    SETTLED,
    UNAVAILABLE,
    payment_outcome,
)
from aimart_parquet.errors import AimartError, NotEnoughCredit
from aimart_parquet.payments import cdp
from aimart_parquet.payments.bazaar import EXAMPLES, example_output
from aimart_parquet.payments.mcp_gate import (
    PaymentsUnavailable,
    X402McpGate,
    payments_unavailable,
)
from aimart_parquet.payments.pricing import Operation, active_operations, usd, usd_to_atomic
from aimart_parquet.payments.settle import TEXT_LIMIT, LenientSettleClient
from aimart_parquet.redact import clean_answer, redact, redact_error

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from fastapi import Request
    from x402 import FacilitatorClient, SettleResponse, SupportedResponse, VerifyResponse
    from x402.schemas import PaymentPayload, PaymentRequirements

    from aimart_parquet.artifacts import ArtifactStore
    from aimart_parquet.credit.service import Credit
    from aimart_parquet.demand import DemandSignals

log = logging.getLogger("aimart.payments")

BASE_MAINNET = "eip155:8453"
BASE_SEPOLIA = "eip155:84532"

NETWORKS: dict[NetworkMode, dict[str, str]] = {
    NetworkMode.TESTNET: {"evm": BASE_SEPOLIA, "svm": SOLANA_DEVNET_CAIP2},
    NetworkMode.MAINNET: {"evm": BASE_MAINNET, "svm": SOLANA_MAINNET_CAIP2},
}

# Free, keyless facilitators. Mainnet order matters: the first facilitator that answered GET
# /supported and lists a (network, scheme) serves it. xpay, then Primer, settle USDC on Base
# with standard EIP-3009 transfers (the payer signs one authorization: no approval, no ETH);
# neither lists Solana, so Dexter, last, settles it. Dexter also lists Base, but as Permit2,
# which is not what a 402 here asks a payer to sign: that kind is ignored (``_Answered``), so
# with both others down Base is refused (503, unpaid), not handed to Dexter. Heurist (first
# until 2026-11-15) answered /supported with a 502 at every probe from 11-12 to 11-15. See
# docs/adr/0003, the amendments.
DEFAULT_FACILITATORS: dict[NetworkMode, tuple[str, ...]] = {
    NetworkMode.TESTNET: ("https://x402.org/facilitator",),
    NetworkMode.MAINNET: (
        "https://facilitator.xpay.sh",
        "https://x402.primer.systems",
        "https://x402.dexter.cash",
    ),
}

# One facilitator's GET /supported. The SDK's HTTP client waits 90 s (one timeout for
# /supported, verify and settle): a host that accepts the connection and never answers would
# hold the first paid request of every cold start that long, and two of them past the 150 s
# a request may last on Modal, which is a dropped connection, not the typed 503.
SUPPORTED_TIMEOUT_S = 10.0
# How long a facilitator that failed /supported, or an accepted network nobody offered, is
# left alone before a quote starts another round, which asks every facilitator again in the
# background (see ``Payments.ensure_initialized``).
RETRY_SKIPPED_S = 300.0
# A round cannot last longer than SUPPORTED_TIMEOUT_S, so one that outlasts it by this much ran
# in a process that was stopped meanwhile (Cloud Run gives a container its CPU only while a
# request is in flight): its silences are the host's, not the facilitators'.
ROUND_STOPPED_S = 5.0
# How many of those rounds in a row a facilitator that answered before may fail /supported and
# keep its place, with its last answer: its verify and settle can work while /supported does
# not, and one 502 must not move a network to the next in the list. After them (15 minutes)
# it is dropped until it answers again, so a host that died is not quoted until a restart.
KEPT_ROUNDS = 3
# How long a facilitator whose verify or settle failed (a non-200, a timeout: not an answer that
# the payment is invalid or refused) is passed over for verify while another facilitator offers
# the network: CDP failing verify mid-run used to make every Base call a 402 while xpay stood
# behind it, and a timeout would otherwise cost each call ``facilitator_timeout_s`` before the
# next. A failed settle rests it too (review of 2026-11-26): a CDP whose verify worked and whose
# settle failed got every later Base call, each run and then refused at settle.
VERIFY_REST_S = 60.0
# The most payments remembered between verify and settle (``_Failover``): far above what the
# job queue lets run at once. One pushed out settles with the facilitator first in line, which
# did not verify it: that settle fails, and the call is unpaid, never charged twice.
SETTLERS_KEPT = 1024
# Settle refusals that may be CDP's own failure (cdp-sdk openapi.yaml, ``x402SettleErrorReason``,
# and ``cdp.CDP_FAILURES``, which CDP also gives at settle): they rest CDP, as a settle that
# raised does. Stated as refusals, CDP's node failures used to keep every later Base call on
# CDP, each run and refused at settle (review 2026-11-26). Resting moves no money, so the list
# leans generous; the payer's own reasons (insufficient funds, a used nonce, an expired
# authorization) are not in it. Not a confirmation that timed out: it names a transfer already
# broadcast, a slow chain more often than CDP's fault.
SETTLE_FAULTS = frozenset(
    {
        "settle_exact_node_failure",
        "invalid_exact_evm_failed_to_execute_transfer",
        *cdp.CDP_FAILURES,
    }
)

# Where a paying client puts its signed payload (v2, then v1): what the SDK middleware reads.
PAYMENT_HEADERS = ("payment-signature", "x-payment")

SERVICE_NAME = "AImart Parquet"  # <= 32 ASCII chars, or facilitator catalogs drop it
TAGS = ["data", "parquet", "etl", "csv", "mcp"]  # <= 5 tags


def carries_payment(request: Request) -> bool:
    return any(request.headers.get(name) for name in PAYMENT_HEADERS)


# What the SDK's 402 says (x402/http/x402_http_server_base.py) when it read no payment from the
# request, and when the payment matched none of the quoted requirements.
_NO_PAYMENT = "Payment required"
_NO_MATCH = "No matching payment requirements"
# A paid REST request's facilitator failures: ``_Answered`` adds "verify_error" or
# "settle_error" when a verify or a settle raised (no answer, a 5xx, a body that is no answer).
# The SDK passes the exception's own words on as the payment's reason ('All connection attempts
# failed'), which would read as a refusal of the payment, not the facilitator's failure.
_FAILED: ContextVar[list[str] | None] = ContextVar("aimart_facilitator_failed", default=None)


def _note_failure(code: str) -> None:
    noted = _FAILED.get()
    if noted is not None:
        noted.append(code)


def _header_json(value: str | None) -> dict[str, Any] | None:
    """A base64 JSON header (PAYMENT-REQUIRED, PAYMENT-RESPONSE) as an object, or None."""
    if not value:
        return None
    try:
        data = json.loads(base64.b64decode(value))
    except (ValueError, RecursionError):  # not base64, not UTF-8, not JSON, nested too deep
        return None
    return data if isinstance(data, dict) else None


def rest_payment_outcome(
    request: Request, response: Response, failed: Sequence[str] = ()
) -> str | None:
    """What became of a request to a paid REST route, as the demand report counts it
    (``demand.payment_outcome``), read from what the SDK answered it; ``failed`` is what
    ``_Answered`` noted while it ran.

    None when it is no payment event: an unpaid request answered other than with a quote. A
    paying client's first, unpaid request is a quote of its own.
    """
    paying = carries_payment(request)
    receipt = _header_json(response.headers.get("payment-response"))
    if receipt is not None:  # a settlement was asked for: the receipt says how it went
        if receipt.get("success") is True:
            return SETTLED
        if "settle_error" in failed:
            return payment_outcome(SETTLE_FAILED, "settle_error")
        return payment_outcome(SETTLE_FAILED, receipt.get("errorReason"))
    if response.status_code == 402:
        if not paying:
            return QUOTED
        if "verify_error" in failed:
            return payment_outcome(REFUSED, "verify_error")
        required = _header_json(response.headers.get("payment-required")) or {}
        return payment_outcome(REFUSED, _refusal(request, required.get("error")))
    if not paying:
        return None
    sent = _header_json(request.headers.get(PAYMENT_HEADERS[0])) or {}
    if response.status_code == 500 and sent.get("x402Version") == 1:
        # The SDK reads a v1 payload sent as PAYMENT-SIGNATURE, then fails on it before any
        # verify (its 500): refused as MCP refuses it, not a call that failed.
        return payment_outcome(REFUSED, "x402_v1")
    # Verified or not, the call failed before a settlement: nothing was charged.
    return payment_outcome(NOT_CHARGED, f"http_{response.status_code}")


def _refusal(request: Request, error: object) -> object:
    """Why the SDK refused the payment a request carried, from its 402's ``error``: the
    facilitator's reason as it came, or the SDK's own refusal named as a code."""
    if error == _NO_PAYMENT:  # it read none: v1's X-PAYMENT alone, or a v2 one it cannot parse
        if request.headers.get(PAYMENT_HEADERS[0]):
            return "unreadable_payment"
        return "x402_v1_header"
    if error == _NO_MATCH:
        return "no_matching_requirement"
    return error


def _raised_outcome(exc: BaseException) -> str:
    """What became of a paid REST request whose handling raised ``exc``.

    An Exception came from the route: the SDK settles only after it, and turns any Exception
    while settling into its own answer, so nothing was settled. A cancellation (the caller
    left) can come during the settlement: whether one had begun is not known here.
    """
    if isinstance(exc, Exception):
        return payment_outcome(NOT_CHARGED, "internal_error")
    return INTERRUPTED


def _count_payment(
    demand: DemandSignals | None, request: Request, outcome: Callable[[], str | None]
) -> None:
    """Count in ``demand`` what became of a request to a paid route (``outcome()``, a
    ``payment_outcome`` key or None). Never raises: a failure is logged by its type alone."""
    if demand is None:
        return
    try:
        key = outcome()
    except Exception as exc:  # noqa: BLE001 - counting must never change a response
        log.warning("payment outcome not counted", extra={"error": type(exc).__name__})
        return
    if key is not None:
        demand.payment(f"rest:{request.method} {request.url.path}", key)


def facilitator_urls(settings: Settings) -> list[str]:
    """The facilitators, in order. CDP first when its key is configured on mainnet (cdp.py).

    An explicit ``AIMART_FACILITATOR_URLS`` is the whole list, as it always was: CDP is in it
    only where the operator put it, and gets the key there.
    """
    if settings.facilitator_urls:
        return [u.strip() for u in settings.facilitator_urls.split(",") if u.strip()]
    defaults = list(DEFAULT_FACILITATORS[settings.network_mode])
    if settings.network_mode is NetworkMode.MAINNET and cdp.credentials(settings) is not None:
        return [cdp.CDP_FACILITATOR_URL, *defaults]
    return defaults


class ClientDisconnected(AimartError):
    """The caller hung up before its response was ready: nobody receives it, so it is unpaid.

    499 is nginx's "client closed request"; no standard status says it, and nobody reads it
    but the access log.
    """

    code = "client_disconnected"
    http_status = 499


def _while_connected(
    call_next: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """``call_next``, whose answer is a 499 when nobody is there to read it: never settled."""

    async def served(req: Request) -> Response:
        response = await call_next(req)
        if response.status_code < 400 and await req.is_disconnected():
            gone = ClientDisconnected(
                "The client disconnected before the response was ready.",
                hint="Retry the call; you were not charged.",
            )
            log.warning("paid response withheld: the client disconnected")
            return JSONResponse(gone.to_dict(), status_code=gone.http_status)
        return response

    return served


def _withhold(store: ArtifactStore | None, produced: list[str], reason: str) -> None:
    if store is not None and produced:
        discard_withheld(store, list(produced), reason=reason)


async def _whole(response: Response) -> Response:
    """A route's answer read to its end, as the SDK reads one before it settles: until then the
    work can still fail."""
    if response.status_code >= 400:
        return response
    chunks = [chunk async for chunk in response.body_iterator]  # type: ignore[attr-defined]
    return Response(
        content=b"".join(chunks),
        status_code=response.status_code,
        headers=dict(response.headers),
        media_type=response.media_type,
    )


def _http_failure(response: Response) -> str | None:
    return f"http_{response.status_code}" if response.status_code >= 400 else None


def _quote_with_credit(quote: Response, short: NotEnoughCredit) -> JSONResponse:
    """The SDK's 402, whose price is in its headers, with what is wrong with the credit and
    where a person can add more as its body (the SDK's is empty)."""
    kept = {k: v for k, v in quote.headers.items() if k not in {"content-length", "content-type"}}
    return JSONResponse(short.to_dict(), status_code=quote.status_code, headers=kept)


def _same_units(stated: str, quoted: str) -> bool:
    """Whether a facilitator's amount is the quoted number of atomic units ("020000" is)."""
    # No int(): Python refuses a digit string over 4300 characters, and this runs after the
    # money has moved, where nothing may raise.
    whole = stated.isascii() and stated.isdigit() and quoted.isascii() and quoted.isdigit()
    return stated.lstrip("0") == quoted.lstrip("0") if whole else stated == quoted


def _refused(client: Any) -> bool:
    """Whether a facilitator refused this service's key (CDP: a 401 or 403, ``cdp.py``)."""
    return bool(getattr(client, "refused", False))


def _payment_key(payload: Any) -> str:
    """What identifies one payment between its verify and its settle: its signed part."""
    inner = getattr(payload, "payload", None)
    try:
        return json.dumps(inner, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(inner)


class _Failover:
    """Per paid call: verify may fall through to the next facilitator; settle never does.

    The SDK gives a network to one facilitator for the life of an initialization. When that
    one's verify fails (raises: a non-200, a timeout, a refused key), the next facilitator that
    offers the network is asked instead, once. Verify moves no money, so asking another is
    safe; the facilitator that verified a payment is remembered and settles it, so a payment is
    never settled by one that did not verify it, and a settle that fails is never repeated
    elsewhere (the call is then unpaid, as always). A facilitator whose verify or settle failed
    is passed over for ``VERIFY_REST_S`` (a refused key: for the life of the process) while
    another can take the network.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._resting: dict[int, float] = {}  # id(client) -> when it may verify again
        self._settlers: dict[str, Any] = {}  # payment -> the client that verified it
        self._pending: dict[str, SettleResponse] = {}  # payment -> its 'settlement_pending'

    def usable(self, client: Any) -> bool:
        return not _refused(client) and self._clock() >= self._resting.get(id(client), 0.0)

    def rest(self, client: Any) -> None:
        self._resting[id(client)] = self._clock() + VERIFY_REST_S

    def remember(self, payload: Any, client: Any) -> None:
        self._settlers[_payment_key(payload)] = client
        while len(self._settlers) > SETTLERS_KEPT:
            del self._settlers[next(iter(self._settlers))]

    def settler(self, payload: Any) -> Any | None:
        return self._settlers.get(_payment_key(payload))

    def keep_pending(self, payload: Any, answer: SettleResponse) -> None:
        """A 'settlement_pending' answer, kept for the SDK's one retry of it."""
        self._pending[_payment_key(payload)] = answer
        while len(self._pending) > SETTLERS_KEPT:
            del self._pending[next(iter(self._pending))]

    def pending(self, payload: Any) -> SettleResponse | None:
        return self._pending.get(_payment_key(payload))

    def forget(self, payload: Any) -> None:
        key = _payment_key(payload)
        self._settlers.pop(key, None)
        self._pending.pop(key, None)


class _Answered:
    """A facilitator, with the answer its GET /supported gave this initialization.

    The SDK's ``initialize()`` asks each client itself, in order, and stops at the first that
    raises: on 2026-11-12 one 502 from the first mainnet default made every paid call a 503
    while the second answered. The SDK is handed these instead: only the facilitators that
    answered, each repeating its answer. Verify and settle go to the client untouched.

    What comes back is passed on without credentials (aimart_parquet/redact.py): every field
    of an answer but its transaction, and an exception's message, which the SDK makes the
    payer's reason. A facilitator that quoted the request it refused would otherwise have
    handed the payer this service's CDP token.
    """

    def __init__(
        self,
        client: FacilitatorClient,
        supported: SupportedResponse,
        methods: dict[str, str],
        failover: _Failover | None = None,
    ) -> None:
        """``methods``: per accepted network, the assetTransferMethod a 402 on it names.

        An 'exact' kind that names another one is left out, so this facilitator counts as not
        offering that network: Dexter lists Base as Permit2 while the SDK quotes USDC on Base
        as EIP-3009, and it was never shown to verify or settle what such a quote makes a
        payer sign. A kind that names no method means the scheme's default, as in a quote.
        """
        self.client = client
        self.url = str(getattr(client, "url", type(client).__name__))
        kinds = []
        for kind in supported.kinds:
            stated = (kind.extra or {}).get("assetTransferMethod")
            quoted = methods.get(kind.network)
            if kind.scheme == "exact" and quoted and stated and stated != quoted:
                log.info(
                    "facilitator's kind ignored: it settles with another transfer method",
                    extra={"facilitator": self.url, "network": kind.network, "method": stated},
                )
                continue
            kinds.append(kind)
        self.supported = supported.model_copy(update={"kinds": kinds})
        self.failover = failover or _Failover(time.monotonic)
        self.behind: list[_Answered] = []  # the facilitators after it, in order (``Payments``)

    def get_supported(self) -> SupportedResponse:
        return self.supported

    async def verify(
        self, payload: PaymentPayload, requirements: PaymentRequirements
    ) -> VerifyResponse:
        try:
            return clean_answer(await self._verify(payload, requirements))
        except Exception as exc:
            redact_error(exc)
            _note_failure("verify_error")
            raise

    async def _verify(
        self, payload: PaymentPayload, requirements: PaymentRequirements
    ) -> VerifyResponse:
        network = getattr(requirements, "network", None)
        after = next((a for a in self.behind if network and a.offers(network)), None)
        if after is None or self.failover.usable(self.client):
            try:
                return await self.client.verify(payload, requirements)
            except Exception as exc:
                if after is None:
                    raise
                if not _refused(self.client):
                    self.failover.rest(self.client)
                # The type only: the SDK puts the facilitator's body in the message.
                log.warning(
                    "facilitator verify failed: the next facilitator verifies and settles",
                    extra={
                        "facilitator": self.url,
                        "next": after.url,
                        "network": network,
                        "error": type(exc).__name__,
                    },
                )
        verified = await after.client.verify(payload, requirements)
        self.failover.remember(payload, after.client)
        return verified

    def _rest_after_failed_settle(
        self, client: Any, requirements: PaymentRequirements, why: str
    ) -> None:
        """A settle that raised, or a refusal stating the facilitator's own failure
        (``SETTLE_FAULTS``), rests the facilitator first in line, as a verify that raised does.

        This call stays unpaid: settle never falls through. The calls after it are verified and
        settled by the next facilitator offering the network, for ``VERIFY_REST_S``, then this
        one is asked again. Without it, a CDP whose verify works and whose settle fails (its
        documented 402 ``payment_method_required`` once the free settlements are used up, a
        settle-only 429 or 5xx, a timeout, its node failing) got every later Base call, each
        verified, run and then refused at settle, while xpay stood behind it (review of
        2026-11-26). Any other stated refusal (``"success": false``) does not rest it: that is
        its answer about this payment, often the payer's doing.

        Only CDP is rested this way. xpay, first when CDP is not, keeps its place after a failed
        settle as before: resting it would hand Base to Primer, whose settle answer has never
        been seen (AGENTS.md, Known gaps).
        """
        if client is not self.client:  # the one behind, settling what it verified
            return
        if not isinstance(client, cdp.CdpFacilitatorClient):
            return
        network = getattr(requirements, "network", None)
        after = next((a for a in self.behind if network and a.offers(network)), None)
        if after is None:
            return
        if not _refused(client):
            self.failover.rest(client)
        # An exception's type or a stated reason only: the SDK and settle.py put the
        # facilitator's body in an exception's message.
        log.warning(
            "facilitator settle failed: the next facilitator verifies and settles the calls "
            "after this one",
            extra={
                "facilitator": self.url,
                "next": after.url,
                "network": network,
                "error": why[:TEXT_LIMIT],
            },
        )

    @staticmethod
    def _still_pending(
        pending: SettleResponse, url: str, second: str, other: str = ""
    ) -> SettleResponse:
        """The first, 'settlement_pending' answer, as what the payer is told.

        The SDK settles once more after it, and used to pass on whatever that second call gave:
        an exception (a receipt naming no transaction), a refusal naming none, or another one
        (``other``). The transaction the first answer named was broadcast and may still land,
        so it is the one the payer must look up before paying again (review of 2026-11-26).
        The other is named in the message, redacted as any message is, and logged as it came.
        """
        said = redact(f"{second} naming {other}" if other else second)
        log.warning(
            "facilitator's second settle of a pending payment did not settle it: the receipt "
            "names the pending transaction; check it on chain",
            extra={
                "facilitator": url,
                "transaction": pending.transaction[:TEXT_LIMIT],
                "second": said[:TEXT_LIMIT],
                "second_transaction": other[:TEXT_LIMIT],
            },
        )
        message = (
            "The facilitator broadcast this transaction without confirming it, and its second "
            f"answer was {said}: look the transaction up before paying again."
        )
        return pending.model_copy(update={"error_message": message[: 2 * TEXT_LIMIT]})

    async def settle(
        self, payload: PaymentPayload, requirements: PaymentRequirements
    ) -> SettleResponse:
        # Whoever verified it, never another: a settle is not repeated elsewhere.
        client = self.failover.settler(payload) or self.client
        url = str(getattr(client, "url", type(client).__name__))
        # The SDK settles once more after a 'settlement_pending' that names a transaction
        # (x402.server_base.settle_with_pending_retry_async): this call is that one when the
        # first answer is kept.
        pending = self.failover.pending(payload)
        try:
            settled = await client.settle(payload, requirements)
        except Exception as exc:
            redact_error(exc)
            self.failover.forget(payload)
            self._rest_after_failed_settle(client, requirements, type(exc).__name__)
            if pending is None:
                _note_failure("settle_error")
                raise
            return self._still_pending(pending, url, f"an error ({type(exc).__name__})")
        settled = clean_answer(settled)  # never raises: the money may have moved
        if pending is None and is_retryable_settlement_pending(settled):
            # Kept for the SDK's one retry of a pending settlement, which must go there too.
            self.failover.keep_pending(payload, settled)
        else:
            self.failover.forget(payload)
        if not settled.success and settled.error_reason in SETTLE_FAULTS:
            self._rest_after_failed_settle(client, requirements, settled.error_reason or "")
        if (
            pending is not None
            and not settled.success
            and settled.transaction != pending.transaction
        ):
            settled = self._still_pending(
                pending, url, settled.error_reason or "a refusal", settled.transaction
            )
        if pending is not None and settled.success:
            # The first answer left a 'named a transaction: check it on chain' line, which the
            # owner reconciles and refunds from: this one says that payment settled and was
            # delivered, so nothing is owed (review of 2026-11-26).
            log.warning(
                "facilitator settled a pending payment on its second try: no refund is due "
                "for this transaction",
                extra={
                    "facilitator": url,
                    "transaction": settled.transaction[:TEXT_LIMIT],
                    "pending_transaction": pending.transaction[:TEXT_LIMIT],
                },
            )
        # x402 v2 makes the amount optional and xpay leaves it out: the first receipts on
        # mainnet named a transaction and no amount, and the example client crashed on them.
        # Under 'exact' the payer signed a transfer of exactly the quoted amount, so that is
        # what a settlement that succeeded moved, and what the receipt (PAYMENT-RESPONSE on
        # REST, _meta on MCP) states: also when the facilitator states "19999", "2e4" or ""
        # (a stated amount was once passed on as it came, a receipt misstating what was
        # paid). The money has moved by now: nothing here may raise (getattr: a v1
        # requirement has no ``amount``, and then the receipt stays as it came).
        quoted = getattr(requirements, "amount", None)
        if settled.success and quoted and getattr(requirements, "scheme", None) == "exact":
            quoted = str(quoted)
            stated = "" if settled.amount is None else str(settled.amount).strip()
            if stated and not _same_units(stated, quoted):
                # For the owner: a facilitator that disagrees about the amount is one to ask.
                log.warning(
                    "facilitator's receipt states another amount than was quoted: "
                    "the receipt names the quoted amount",
                    extra={
                        "facilitator": url,
                        "stated_amount": stated[:80],
                        "quoted_amount": quoted,
                    },
                )
            if settled.amount != quoted:
                settled = settled.model_copy(update={"amount": quoted})
        return settled

    def offers(self, network: str) -> bool | None:
        """Whether it lists x402 v2 'exact' on ``network``; None when it lists no 'exact' there."""
        versions = {
            kind.x402_version
            for kind in self.supported.kinds
            if kind.network == network and kind.scheme == "exact"
        }
        return (2 in versions) if versions else None

    def price_floor(self, network: str) -> int | None:
        """The least it settles on ``network``, in atomic units; None when it names none."""
        for kind in self.supported.kinds:
            if (kind.x402_version, kind.network, kind.scheme) != (2, network, "exact"):
                continue
            floor = (kind.extra or {}).get("minPaymentAmountAtomic")
            if floor is None or floor == "":
                return None
            try:
                return int(str(floor))
            except ValueError:
                # "0.78", 1e3, true: int() raised here, after the new SDK server was swapped
                # in and before it counted as initialized, so every paid call was a 503.
                # Not the value: logs hold no third party's content.
                log.warning(
                    "facilitator's price floor ignored: not a whole number of atomic units",
                    extra={"facilitator": self.url, "network": network},
                )
                return None
        return None


class _Round(NamedTuple):
    """What asking every facilitator for GET /supported brought. It changes nothing by itself:
    a request takes it in (``Payments._take_in``)."""

    answers: dict[int, SupportedResponse]  # by the facilitator's place in the list
    silent: bool  # somebody it asked did not answer
    stopped: bool  # the host stopped the process meanwhile (ROUND_STOPPED_S)
    waited_for: bool  # by the request that started it, for as long as its caller stayed


def _quoted_method(scheme: Any, network: str) -> str:
    """The assetTransferMethod a quote on ``network`` names: the SDK's asset table decides."""
    extra = scheme.parse_price("$1", network).extra or {}
    return str(extra.get("assetTransferMethod") or scheme.default_asset_transfer_method)


class Payments:
    def __init__(self, settings: Settings, facilitators: list[FacilitatorClient]) -> None:
        self.settings = settings
        self._facilitators = facilitators
        nets = NETWORKS[settings.network_mode]
        self.accepted: list[tuple[str, str]] = []
        self._schemes: dict[str, Any] = {}  # per accepted network, what builds its quotes
        if settings.pay_to_evm:
            self.accepted.append((nets["evm"], settings.pay_to_evm))
            # The SDK's own Protocol annotations disagree with its scheme classes (payment_flows).
            self._schemes[nets["evm"]] = ExactEvmServerScheme()  # type: ignore[no-untyped-call]
        if settings.pay_to_svm:
            self.accepted.append((nets["svm"], settings.pay_to_svm))
            self._schemes[nets["svm"]] = ExactSvmServerScheme()
        self._methods = {n: _quoted_method(scheme, n) for n, scheme in self._schemes.items()}
        # Each facilitator's last answer to GET /supported, by its place in the list, and how
        # many rounds in a row it has failed since.
        self._answers: dict[int, SupportedResponse] = {}
        self._misses: dict[int, int] = {}
        # Replaced by each initialization that serves something: until the first, it exists
        # so the routes can be checked when the app is built.
        self.server = self._new_server(facilitators)
        # The accepted networks a facilitator can verify and settle: what a 402 quotes.
        self.served: list[tuple[str, str]] = []
        if not self.accepted:
            # Paid routes with nobody to pay would either crash or, worse, serve work for free.
            msg = (
                "payments are enabled but no payee is configured: set AIMART_PAY_TO_EVM and/or "
                "AIMART_PAY_TO_SVM (or AIMART_PAYMENTS_ENABLED=false for a free deployment)"
            )
            raise ValueError(msg)
        self._check_payment_window()
        self._initialized = False
        self._round: asyncio.Task[_Round] | None = None  # running, or finished and not taken in
        self._ask_again = False  # the host stopped the last round, and nobody waited for it
        self._nobody_untold = False  # the last round left nobody to serve; no line says so yet
        self._retry_at: float | None = None  # when to ask again; None when nothing was skipped
        self._clock = time.monotonic
        self._failover = _Failover(self._now)  # tests move _clock: read it per call
        self._mcp_requirements: dict[str, list[PaymentRequirements]] = {}
        # Only what this deployment serves: the quantum tools (off by default) used to be
        # quoted at $0.50/$1.00 and verified, and only then answered "Unknown tool".
        self._by_tool: dict[str, Operation] = {}
        for op in active_operations(settings):
            self._by_tool.setdefault(op.tool, op)

    def _check_payment_window(self) -> None:
        """Refuse to start when a paid call could outlast its own payment authorization.

        ``queue_wait_s`` was never read, and a call queued behind 4 x 180 s of jobs ran its work
        after the authorization expired: unsettleable, so served for free. ``fetch_timeout_s``
        counts once because it bounds all of a call's downloads together
        (``sources.downloads_deadline``, opened by ``Service._job``): a query over `data` and 7
        URL tables used to get one each, 480 s at the defaults. Unset, the queue wait is what
        the window leaves each operation (``Settings.queue_wait_for``), so only the job
        timeouts and the download allowance can fail this; set, it must fit the longest job.
        """
        s = self.settings
        longest = max(
            s.convert_timeout_s,
            s.query_timeout_s + 5,  # Service.query's outer deadline
            s.quantum_timeout_s if s.enable_quantum else 0.0,
        )
        needed = s.queue_wait_for(longest) + s.fetch_timeout_s + longest
        if needed + SETTLE_MARGIN_S > PAYMENT_WINDOW_S:
            msg = (
                f"queue_wait_s + fetch_timeout_s + the longest operation timeout is {needed:g} s; "
                f"with {SETTLE_MARGIN_S} s to verify and settle it exceeds the {PAYMENT_WINDOW_S} s "
                "a payment authorization is valid for, so paid calls could not settle. Lower "
                "AIMART_QUEUE_WAIT_S, AIMART_FETCH_TIMEOUT_S or the operation timeouts."
            )
            raise ValueError(msg)

    @classmethod
    def from_settings(cls, settings: Settings) -> Payments:
        # Not the SDK's client as it is: that one reads a settle answer it cannot parse, or
        # a 201, as "not settled" after the money has moved (payments/settle.py).
        clients: list[FacilitatorClient] = []
        if cdp.half_configured(settings):
            log.error("CDP facilitator not used: set both %s, or neither", cdp.SETTINGS_NAMES)
        for url in facilitator_urls(settings):
            if url.rstrip("/") == cdp.CDP_FACILITATOR_URL:
                # Its subclass: the same reading, plus the key. A key that cannot be read
                # leaves CDP out (one error line), as a facilitator that fails /supported is.
                client = cdp.cdp_client(settings)
                if client is not None:
                    clients.append(client)
                continue
            clients.append(
                LenientSettleClient(
                    FacilitatorConfig(url=url, timeout=settings.facilitator_timeout_s)
                )
            )
        return cls(settings, clients)

    def _new_server(self, facilitators: list[Any]) -> x402ResourceServer:
        server = x402ResourceServer(facilitators)
        for network, scheme in self._schemes.items():
            server.register(network, scheme)
        return server

    # ------------------------------------------------------------------ lifecycle
    async def ensure_initialized(self, *, paying: bool = False) -> None:
        """Fetch facilitator capabilities lazily, and again when some were missing.

        Not at boot: a scale-to-zero host cold-starts on the first request, and a facilitator
        blip at that moment must cost one failed (unpaid) request, not a crash-looping server.

        A facilitator whose GET /supported fails is skipped, and the others serve in the
        configured order. While one is skipped, or an accepted network has nobody to settle it,
        a round every ``RETRY_SKIPPED_S`` asks them all again, so a preferred facilitator that
        comes back serves again without a restart and a dead host is not called on every request.

        The quote that starts such a round does not wait for it: it is answered from what is
        known, and the first quote after the round takes its answers in. That quote used to
        wait for the slowest facilitator, needed or not: on 2026-12-30, with the one serving
        Base up all day, two backups made 12 of 3,755 quotes take 10 s, and 218 others 0.4 s
        or more. ``_must_wait`` names the cases in which a quote does wait.

        While somebody is known to serve, a request that carries a payment (``paying``) neither
        starts a round nor takes one in. Its authorization is already running out, and the quote
        it answers is often the one that started the round: on Solana a quote names the fee
        payer its facilitator gave, which the payment must match. In a process that knows nobody
        yet it waits as a quote does: its quote came from the process before.

        In such a round a facilitator that answered before and fails now keeps its place with
        its last answer (``KEPT_ROUNDS`` rounds in a row, then it is dropped until it answers):
        a network moves only on an answer, never on one failed GET.

        Raises ``PaymentsUnavailable`` (typed, unpaid) while no accepted network can be served;
        the next request then asks again.
        """
        if not (paying and self._initialized):
            try:
                finished = self._finished_round()
                if finished is not None:
                    self._take_in(finished)
            except Exception:
                # This request did not ask for that round, and what was serving still serves.
                log.exception("facilitator initialization failed")
        if paying and self._initialized:  # by the round it has just taken in, perhaps
            return
        if not self._must_wait():
            if self._retry_at is not None and self._clock() >= self._retry_at:
                self._start_round(waited_for=False)
            return
        # Not cancelled with the request: one that leaves used to take the round with it, and
        # the next in line began another.
        await asyncio.wait({self._start_round(waited_for=True)})
        waited = self._finished_round()
        if waited is not None:  # None: another request took it in
            self._take_in(waited)
        if not self._initialized:
            # Whoever waited behind a round that failed: each used to repeat it, one after the
            # other, against the hosts that had just failed.
            if self._nobody_untold:  # one line for all that a round's outcome refuses
                self._nobody_untold = False
                log.error(
                    "no facilitator offers x402 v2 'exact' on an accepted network: paid calls "
                    "are refused (503, unpaid) until one does",
                    extra={"networks": [n for n, _ in self.accepted]},
                )
            raise payments_unavailable()

    def _now(self) -> float:
        return self._clock()

    def _must_wait(self) -> bool:
        """Whether this quote waits for a round.

        * Nobody is known to serve.
        * A facilitator refused this service's key since the last round (CDP, mid-call): no
          quote is built on it again. Its paid calls fall through to the next meanwhile.
        * The host stopped the last round, which nobody waited for, and would stop the next one
          too. A quote that waits keeps the process running, for as long as its caller stays.
          One is enough: the others go out, and whatever comes of that round, nobody waits
          again before the next is due.
        """
        return (
            not self._initialized
            or any(_refused(self._facilitators[i]) for i in self._answers)
            or (self._ask_again and self._round is None)
        )

    def _start_round(self, *, waited_for: bool) -> asyncio.Task[_Round]:
        """The round that is running, or a new one: never two at once."""
        if self._round is None:
            # Whatever comes of it, the next is due a cool-down after this one started.
            self._retry_at = self._clock() + RETRY_SKIPPED_S
            # asyncio's, not anyio's: it outlives the request that starts it.
            self._round = asyncio.create_task(self._ask(waited_for=waited_for))
        return self._round

    def _finished_round(self) -> _Round | None:
        """The round that has finished, given once: whoever gets it takes it in."""
        if self._round is None or not self._round.done():
            return None
        done, self._round = self._round, None
        return None if done.cancelled() else done.result()

    async def _ask(self, *, waited_for: bool) -> _Round:
        """GET /supported from every facilitator, at once; one warning for each that has no
        answer."""
        started = self._clock()
        answers: dict[int, SupportedResponse] = {}
        failed: list[dict[str, str]] = []

        async def ask(index: int, client: FacilitatorClient) -> None:
            try:
                with anyio.fail_after(SUPPORTED_TIMEOUT_S):
                    # Abandoned at the deadline: the SDK's blocking GET cannot be cancelled, and
                    # ends by itself at its own 90 s timeout.
                    answers[index] = await anyio.to_thread.run_sync(
                        client.get_supported, abandon_on_cancel=True
                    )
            except Exception as exc:  # noqa: BLE001 - HTTP status, timeout, DNS, TLS, not JSON: skip
                # The type only. The SDK puts the response body in the message, and on
                # 2026-11-12 that body was a Cloudflare error page.
                url = getattr(client, "url", type(client).__name__)
                failed.append({"facilitator": url, "error": type(exc).__name__})

        async with anyio.create_task_group() as tg:
            for index, client in enumerate(self._facilitators):
                # One that refused this service's key is not asked again: the key is only
                # changed by a redeploy, which starts a new process.
                if not _refused(client):
                    tg.start_soon(ask, index, client)
        stopped = self._clock() - started > SUPPORTED_TIMEOUT_S + ROUND_STOPPED_S
        for extra in failed:
            if stopped:  # no warning that blames a facilitator for it
                log.info(
                    "GET /supported failed in a round that outlasted its deadline", extra=extra
                )
            else:
                log.warning("facilitator skipped: GET /supported failed", extra=extra)
        return _Round(answers, bool(failed), stopped, waited_for)

    def _take_in(self, done: _Round) -> None:
        """Quote and settle by what a round brought: all in one go, so that no request ever
        sees half of it."""
        self._ask_again = done.silent and done.stopped and not done.waited_for
        for index, client in enumerate(self._facilitators):
            if index in done.answers and not _refused(client):
                self._answers[index], self._misses[index] = done.answers[index], 0
            elif index in self._answers and _refused(client):
                # Not KEPT_ROUNDS: a refused key does not come back by itself.
                del self._answers[index]
                log.warning(
                    "facilitator dropped: %s",
                    getattr(client, "refusal", "it refused this service's key"),
                    extra={"facilitator": getattr(client, "url", type(client).__name__)},
                )
            elif index in self._answers and not done.stopped:
                # One failed GET moved Base from the facilitator serving it to the next that
                # answered, for 300 s or more: its last answer stands, for a while.
                self._misses[index] += 1
                if self._misses[index] > KEPT_ROUNDS:
                    del self._answers[index]
                    log.warning(
                        "facilitator dropped: GET /supported has failed for too long",
                        extra={"facilitator": getattr(client, "url", type(client).__name__)},
                    )
        answered = [
            _Answered(self._facilitators[i], self._answers[i], self._methods, self._failover)
            for i in sorted(self._answers)
        ]
        for place, facilitator in enumerate(answered):
            facilitator.behind = answered[place + 1 :]
        routes = {n: self._serving(answered, n) for n, _ in self.accepted}
        served = [(n, pay_to) for n, pay_to in self.accepted if routes[n] is not None]
        if not served:
            # Also when it was serving until now: a quote nobody can settle can only fail.
            self._initialized, self._nobody_untold = False, True
            return
        server = self._new_server(answered)
        server.initialize()  # no network: each _Answered repeats the answer it already gave
        self._check_price_floors(routes)
        self.server, self.served = server, served
        self._mcp_requirements.clear()
        self._initialized = True
        for network in sorted({n for n, _ in self.accepted} - {n for n, _ in served}):
            log.warning(
                "network left out of quotes: no facilitator offers x402 v2 'exact' on it",
                extra={"network": network},
            )
        if not done.silent and len(served) == len(self.accepted):
            self._retry_at = None

    @staticmethod
    def _serving(answered: list[_Answered], network: str) -> _Answered | None:
        """Who the SDK, given ``answered``, has verify and settle v2 'exact' on ``network``.

        The SDK gives a (network, scheme) to the first facilitator that lists it, in any x402
        version, so that one decides: a later facilitator's v2 offer is never used.
        """
        for facilitator in answered:
            offers = facilitator.offers(network)
            if offers is not None:
                return facilitator if offers else None
        return None

    def _check_price_floors(self, routes: dict[str, _Answered | None]) -> None:
        for network, facilitator in routes.items():
            floor = facilitator.price_floor(network) if facilitator else None
            if floor is None:
                continue
            for op in active_operations(self.settings):
                atomic = usd_to_atomic(op.price(self.settings))
                if atomic < floor:
                    log.error(
                        "price below facilitator minimum: these payments will be rejected",
                        extra={
                            "operation": op.key,
                            "network": network,
                            "price_atomic": atomic,
                            "floor_atomic": floor,
                        },
                    )

    def is_initialized(self) -> bool:
        return self._initialized

    async def aclose(self) -> None:
        if self._round is not None:  # nobody is left to take it in
            asking, self._round = self._round, None
            asking.cancel()
            await asyncio.wait({asking})
        for client in self._facilitators:
            close = getattr(client, "aclose", None)
            if close is not None:
                await close()

    # ------------------------------------------------------------------ shared config
    def networks(self) -> list[dict[str, str]]:
        return [
            {"network": n, "asset": "USDC", "payTo": a, "scheme": "exact"} for n, a in self.accepted
        ]

    def _extra(self) -> dict[str, str] | None:
        return {"tag": self.settings.bazaar_tag} if self.settings.bazaar_tag else None

    def resource_url(self, op: Operation, *, mcp: bool = False) -> str:
        base = self.settings.public_base_url
        return f"{base}/mcp#{op.tool}" if mcp else f"{base}{op.path}"

    # ------------------------------------------------------------------ REST paywall
    def routes(self) -> dict[str, RouteConfig]:
        routes: dict[str, RouteConfig] = {}
        for op in active_operations(self.settings):
            example = EXAMPLES[op.key]
            routes[op.route] = RouteConfig(
                accepts=[
                    PaymentOption(
                        scheme="exact",
                        price=op.price(self.settings),
                        network=network,
                        pay_to=pay_to,
                        max_timeout_seconds=PAYMENT_WINDOW_S,
                        extra=self._extra(),
                    )
                    for network, pay_to in (self.served if self._initialized else self.accepted)
                ],
                resource=self.resource_url(op),
                description=op.summary,
                mime_type="application/json",
                service_name=SERVICE_NAME,
                tags=TAGS,
                extensions=declare_discovery_extension(
                    input=example["input"],
                    input_schema=example["input_schema"],
                    body_type="form-data" if op.key == "convert_upload" else "json",
                    output=OutputConfig(
                        example=example_output(op.key, self.settings.public_base_url)
                    ),
                ),
            )
        return routes

    def http_middleware(
        self,
        *,
        prevalidate: Callable[[Request, bool], Awaitable[Response | None]] | None = None,
        store: ArtifactStore | None = None,
        demand: DemandSignals | None = None,
        credit: Credit | None = None,
    ) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
        """The SDK middleware, built once, behind our lazy initialization.

        The SDK verifies before the route and settles after a < 400 response. With
        ``sync_facilitator_on_start=False`` it never initializes the resource server itself, so
        paid paths initialize here first; a facilitator outage becomes a 503 (nothing charged).
        The SDK middleware is rebuilt after each initialization, for the networks that one can
        settle: it quoted every accepted network, and one no facilitator offered was a bare
        500 (the SDK's SchemeNotFoundError) on every paid route.

        ``prevalidate(request, paying)`` answers a request that can never succeed (an invalid
        body) before the SDK quotes a price for it or verifies its payment. Artifacts a paid
        request stores are committed to ``store`` when its final status is < 400, and deleted
        otherwise: a failed settlement turns the route's 200 into a 402 and withholds the body,
        so that output was never paid for and must not stay, or have evicted anyone, in the
        artifact budget.

        A paid response whose client has disconnected becomes a 499 before the SDK settles it:
        the SDK settled every response below 400, so a caller that hung up while its call ran
        (its own timeout, or the front end's 504 at Cloud Run's request timeout) was charged
        for a response it never received. A disconnect during the settlement itself still
        settles; the request timeout is the payment window, past which nothing can.

        What became of each request to a paid route is counted in ``demand``
        (``rest_payment_outcome``): quoted, refused and why, not charged, settled. Before, a
        refused payment was a 402 like any quote, in the logs and everywhere else. Counting
        never changes the response, and a failure to count is logged by its type alone.

        With ``credit``, a request with a prepaid credit key and no x402 payment is charged to
        its credit, before any facilitator is asked for: credit works while they are all down.
        One its credit cannot pay is quoted like any other, and told where to add credit.
        """
        # Built here too, before any facilitator has answered: a route the SDK refuses must
        # stop the app from starting, not the first paid request.
        inner = payment_middleware(self.routes(), self.server, sync_facilitator_on_start=False)
        inner_server = self.server
        paid = {(op.method, op.path): op for op in active_operations(self.settings)}

        async def middleware(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            nonlocal inner, inner_server
            op = paid.get((request.method, request.url.path))
            if op is None:
                return await inner(request, call_next)
            signed = carries_payment(request)
            paying = signed or (credit is not None and bearer_key(request.headers) is not None)
            if prevalidate is not None:
                rejected = await prevalidate(request, paying)
                if rejected is not None:
                    # An unpaid one was never quoted: the refusal is counted where it is decided.
                    if paying:
                        _count_payment(
                            demand, request, lambda: payment_outcome(NOT_CHARGED, "invalid_request")
                        )
                    return rejected
            served = _while_connected(call_next)
            answer, short = await self._on_credit(credit, op, request, served)
            if answer is not None:
                return answer
            try:
                await self.ensure_initialized(paying=signed)
                if inner_server is not self.server:
                    inner_server = self.server
                    inner = payment_middleware(
                        self.routes(), inner_server, sync_facilitator_on_start=False
                    )
            except Exception as exc:
                if not isinstance(exc, PaymentsUnavailable):  # that one is already logged
                    log.exception("facilitator initialization failed")
                if short is not None:  # credit needs no facilitator: it can still be added
                    return JSONResponse(short.to_dict(), status_code=short.http_status)
                _count_payment(demand, request, lambda: UNAVAILABLE)
                unavailable = payments_unavailable()
                return JSONResponse(unavailable.to_dict(), status_code=unavailable.http_status)

            failed: list[str] = []
            noting = _FAILED.set(failed)
            with outputs_of(store) as produced:
                try:
                    response = await inner(request, served)
                except BaseException as exc:
                    _withhold(store, produced, "handler_raised")
                    if signed:
                        outcome = _raised_outcome(exc)
                        _count_payment(demand, request, lambda: outcome)
                    raise
                finally:
                    _FAILED.reset(noting)
            if response.status_code >= 400:
                _withhold(store, produced, f"http_{response.status_code}")
            elif store is not None and produced:
                store.commit(produced)
            if short is not None:  # counted already: refused, for too little credit
                return _quote_with_credit(response, short)
            _count_payment(demand, request, lambda: rest_payment_outcome(request, response, failed))
            return response

        return middleware

    async def _on_credit(
        self,
        credit: Credit | None,
        op: Operation,
        request: Request,
        served: Callable[[Request], Awaitable[Response]],
    ) -> tuple[Response | None, NotEnoughCredit | None]:
        """A request charged to prepaid credit (``Credit.pay_for``): its answer, or why its
        credit cannot pay for it, which is then quoted. Neither for one that has no credit key,
        or has an x402 payment too: an agent that signed one chose it for this call."""
        key = bearer_key(request.headers)
        if credit is None or key is None or carries_payment(request):
            return None, None

        async def work() -> Response:
            return await _whole(await served(request))

        price = usd_to_atomic(op.price(self.settings))
        try:
            response, left = await credit.pay_for(
                key, price, f"rest:{op.route}", credit.caller(request), work, _http_failure
            )
        except NotEnoughCredit as exc:
            return None, exc
        except AimartError as exc:
            return JSONResponse(exc.to_dict(), status_code=exc.http_status), None
        if left is not None:
            response.headers["AImart-Credit-Charged"] = usd(price)
            response.headers["AImart-Credit-Left"] = usd(left)
        return response, None

    # ------------------------------------------------------------------ MCP paywall
    async def mcp_requirements(
        self, op: Operation, *, paying: bool = False
    ) -> tuple[list[PaymentRequirements], ResourceInfo]:
        await self.ensure_initialized(paying=paying)
        reqs = self._mcp_requirements.get(op.tool)
        if reqs is None:
            reqs = []
            for network, pay_to in self.served:
                reqs += self.server.build_payment_requirements(
                    ResourceConfig(
                        scheme="exact",
                        network=network,
                        pay_to=pay_to,
                        price=op.price(self.settings),
                        max_timeout_seconds=PAYMENT_WINDOW_S,
                        extra=self._extra(),
                    )
                )
            self._mcp_requirements[op.tool] = reqs
        resource = ResourceInfo(
            url=self.resource_url(op, mcp=True),
            description=op.summary,
            mime_type="application/json",
        )
        return reqs, resource

    def mcp_extension(
        self,
        *,
        store: ArtifactStore | None = None,
        demand: DemandSignals | None = None,
        credit: Credit | None = None,
    ) -> X402McpGate:
        return X402McpGate(self, store=store, demand=demand, credit=credit)

    def tool_operation(self, tool: str) -> Operation | None:
        """The paid operation behind an MCP tool, if this deployment serves it."""
        return self._by_tool.get(tool)

    # ------------------------------------------------------------------ discovery
    def discovery_document(self) -> dict[str, Any]:
        """x402scan's /.well-known/x402 compatibility format (not part of the x402 spec)."""
        return {
            "version": 1,
            "resources": [self.resource_url(op) for op in active_operations(self.settings)],
            "instructions": (
                "POST JSON (see /openapi.json). Unpaid requests get HTTP 402 with a base64 "
                "PAYMENT-REQUIRED header; retry with PAYMENT-SIGNATURE. MCP: /mcp, pay per tool "
                "call via _meta['x402/payment']."
            ),
        }
