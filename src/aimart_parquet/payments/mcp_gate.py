"""x402 for MCP tool calls, implementing the x402 v2 MCP transport on mcp 2.x.

The SDK's own ``x402.mcp`` helpers target mcp 1.x and break on 2.x (they import the removed
``mcp.server.fastmcp``), so this is a thin bridge over the core resource-server API.

Wire format (x402 specs/transports-v2/mcp.md):

* Unpaid call to a paid tool -> result ``isError: true``, ``structuredContent`` = the
  PaymentRequired object, and the same JSON as the first text block.
* The client retries with the signed payload in ``params._meta["x402/payment"]``.
* Success -> the tool's normal result plus ``_meta["x402/payment-response"]`` (the settlement).
* Settlement failure after the tool ran -> only the payment error; the tool's output is
  withheld, because it was not paid for, and any file the tool stored is deleted.

A call that carries a prepaid credit key instead (``credit/``) follows the same rule, and needs
no facilitator; one its credit cannot pay gets the PaymentRequired result, which then also says
where a person can add credit.

Order of operations is the money invariant: verify -> run tool -> settle only if the tool
returned a non-error result. Free tools, tools this deployment does not serve, and protocol
messages never touch this code; arguments that fail the tool's own validation are rejected
before a price is quoted, as the REST API rejects an invalid body before its 402.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Extension
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError
from x402 import parse_payment_payload
from x402.schemas import PaymentPayload

from aimart_parquet.artifacts import discard_withheld, outputs_of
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
from aimart_parquet.errors import AimartError, NotEnoughCredit, problems_of, shortened
from aimart_parquet.payments.pricing import active_operations, usd, usd_to_atomic

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from x402 import x402ResourceServer
    from x402.schemas import PaymentRequirements, ResourceInfo, SettleResponse

    from aimart_parquet.artifacts import ArtifactStore
    from aimart_parquet.credit.service import Credit
    from aimart_parquet.demand import DemandSignals
    from aimart_parquet.payments import Payments
    from aimart_parquet.payments.pricing import Operation

log = logging.getLogger("aimart.payments.mcp")

PAYMENT_META_KEY = "x402/payment"
PAYMENT_RESPONSE_META_KEY = "x402/payment-response"
CREDIT_META_KEY = "aimart/credit"
CREDIT_KEY = "credit_key"  # the argument of a paid tool that carries a prepaid credit key


class PaymentsUnavailable(AimartError):
    code = "payments_unavailable"
    http_status = 503


def payments_unavailable() -> PaymentsUnavailable:
    """The facilitator could not be reached to set up payments: nothing was verified or paid.

    One error for both transports: REST answers it as a 503, MCP as an ``isError`` result.
    """
    return PaymentsUnavailable(
        "The payment facilitator is unreachable.", hint="Retry shortly; you were not charged."
    )


def _result(body: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(body, separators=(",", ":")))],
        structured_content=body,
        is_error=True,
    )


def _brief(result: Any) -> Any:
    """A free tool's answer, an error's text cut to a length somebody reads (``shortened``)."""
    if isinstance(result, CallToolResult) and result.is_error:
        for block in result.content:
            if isinstance(block, TextContent):
                block.text = shortened(block.text)
    return result


def _failure(result: object) -> str | None:
    """Why a tool's result is not one to charge for, or None when it is."""
    if isinstance(result, CallToolResult) and not result.is_error:
        return None
    return _failure_code(result)


def _failure_code(result: object) -> str:
    """The code of a tool's error result ('invalid_input', as ``AimartError.to_dict`` writes
    it), else 'tool_error': the SDK's own errors are text alone."""
    body = getattr(result, "structured_content", None)
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else "tool_error"


def credit_key_of(arguments: Mapping[str, Any], headers: Mapping[str, str] | None) -> str | None:
    """The credit key a call of a paid tool carries: an argument goes before the connection's
    ``Authorization`` header. Asked by what gives a paid call its place too (``MessageLimit``)."""
    given = arguments.get(CREDIT_KEY)
    if given:
        return str(given)
    return bearer_key(headers) if headers is not None else None


class X402McpGate(Extension):
    identifier = "io.github.balogvn/x402"

    def __init__(
        self,
        payments: Payments,
        *,
        store: ArtifactStore | None = None,
        demand: DemandSignals | None = None,
        credit: Credit | None = None,
    ) -> None:
        super().__init__()
        self.payments = payments
        self._credit = credit
        self._store = store  # commits a settled call's outputs, deletes a withheld call's
        # Counts what became of each paid tool call (demand.py, ``payment``): an MCP refusal is
        # logged as "/mcp 200" like any other answer, so nothing else records it.
        self._demand = demand
        # Set once the server's tools exist (mcp.server.argument_checker): the SDK validates
        # arguments only after this gate has quoted and verified, so a call that could never
        # run was asked to pay first. Returns the error result to send, or None to go on.
        self.check_arguments: Callable[[str, dict[str, Any]], CallToolResult | None] | None = None
        # The same for a free tool, by its schema alone (mcp.server.schema_checker).
        self.check_free: Callable[[str, dict[str, Any]], CallToolResult | None] | None = None

    def _withhold(self, produced: list[str], reason: str) -> None:
        if self._store is not None and produced:
            discard_withheld(self._store, list(produced), reason=reason)

    def _count(self, tool: str, outcome: str, reason: object = None) -> None:
        """Count what became of a paid call (``demand.payment_outcome``); never raises."""
        if self._demand is not None:
            self._demand.payment(f"mcp:{tool}", payment_outcome(outcome, reason))

    def settings(self) -> dict[str, Any]:
        prices: dict[str, str] = {}
        for op in active_operations(self.payments.settings):
            prices.setdefault(op.tool, op.price(self.payments.settings))
        return {
            "x402Version": 2,
            "networks": [n for n, _ in self.payments.accepted],
            "prices": prices,
        }

    async def _payment_required(
        self, reqs: list[PaymentRequirements], resource: ResourceInfo, error: str
    ) -> CallToolResult:
        pr = await self.payments.server.create_payment_required_response(
            reqs, resource, error=error
        )
        return _result(pr.model_dump(by_alias=True, exclude_none=True))

    async def _quote(
        self,
        tool: str,
        reqs: list[PaymentRequirements],
        resource: ResourceInfo,
        short: NotEnoughCredit | None,
    ) -> CallToolResult:
        """The price, for a call that carries no x402 payment, and the other way to pay it."""
        if short is not None:  # counted already: refused, for too little credit
            quote = await self._payment_required(reqs, resource, f"{short.message} {short.hint}")
            return _result({**(quote.structured_content or {}), "credit": short.details})
        self._count(tool, QUOTED)
        how = "Payment required"
        if self._credit is not None:
            how += ": sign it with x402, or call the free buy_credit tool so that a person can pay."
        return await self._payment_required(reqs, resource, how)

    def _refused_arguments(
        self, tool: str, arguments: dict[str, Any] | None, *, paying: bool
    ) -> CallToolResult | None:
        """What the tool itself would refuse, answered before a price is quoted.

        A call with no arguments and no payment is a price probe: it gets the quote, as the
        REST API quotes an empty body. Anything else is validated before it is quoted.
        """
        if self.check_arguments is None or not (paying or arguments):
            return None
        refused = self.check_arguments(tool, arguments or {})
        # An unpaid one was never quoted: the refusal is counted where it is decided.
        if refused is not None and paying:
            self._count(tool, NOT_CHARGED, "invalid_request")
        return refused

    def _credit_key(self, params: Any, ctx: Any) -> str | None:
        """The credit key a call carries (``credit_key_of``), taken out of its arguments: no tool
        declares it to the SDK, or sees it."""
        if self._credit is None:
            return None
        arguments = dict(params.arguments or {})
        key = credit_key_of(arguments, getattr(ctx.request, "headers", None))
        arguments.pop(CREDIT_KEY, None)
        params.arguments = arguments  # what the tool is called with
        return key

    async def _on_credit(
        self, key: str | None, op: Operation, params: Any, ctx: Any, call_next: Any
    ) -> tuple[Any, NotEnoughCredit | None]:
        """A call charged to prepaid credit (``Credit.pay_for``): its result, or why its credit
        cannot pay for it, which is then quoted. Neither for a call that has no credit key."""
        if self._credit is None or key is None:
            return None, None
        price = usd_to_atomic(op.price(self.payments.settings))
        try:
            result, left = await self._credit.pay_for(
                key,
                price,
                f"mcp:{params.name}",
                self._credit.caller(ctx.request),
                lambda: call_next(ctx),
                _failure,
            )
        except NotEnoughCredit as exc:
            return None, exc
        except AimartError as exc:
            return _result(exc.to_dict()), None
        if left is not None:
            said = f"Paid {usd(price)} from prepaid credit; {usd(left)} is left."
            result.content = [*result.content, TextContent(type="text", text=said)]
            result.meta = {
                **(result.meta or {}),
                CREDIT_META_KEY: {"charged": usd(price), "credit_left": usd(left)},
            }
        return result, None

    async def _verified(
        self,
        server: x402ResourceServer,
        tool: str,
        raw: Any,
        reqs: list[PaymentRequirements],
        resource: ResourceInfo,
    ) -> tuple[PaymentPayload, PaymentRequirements] | CallToolResult:
        """The payment a paying call sent, verified by ``server``, with the requirement it
        matched; else the PaymentRequired result that refuses it, counted with its reason.

        ``server`` is the one that settles it too: a re-initialization during the verify
        replaces ``payments.server``, and a payment is settled only by its verifier."""
        try:
            payload = parse_payment_payload(raw)
        except Exception as exc:  # noqa: BLE001 - malformed client input of any shape
            self._count(tool, REFUSED, "unreadable_payment")
            why = problems_of(exc) if isinstance(exc, ValidationError) else shortened(str(exc))
            return await self._payment_required(reqs, resource, f"Invalid payment payload: {why}")
        if not isinstance(payload, PaymentPayload):
            self._count(tool, REFUSED, "x402_v1")
            return await self._payment_required(
                reqs,
                resource,
                "x402 v1 payment payloads are not accepted over MCP; send x402Version 2.",
            )
        matched = server.find_matching_requirements(reqs, payload)
        if matched is None:
            self._count(tool, REFUSED, "no_matching_requirement")
            return await self._payment_required(
                reqs,
                resource,
                "Payment does not match any accepted requirement (price, payTo, network or asset).",
            )
        try:
            verified = await server.verify_payment(payload, matched)
        except Exception as exc:  # noqa: BLE001 - any facilitator failure means "not paid"
            log.warning("verify failed", extra={"tool": tool, "error": str(exc)})
            self._count(tool, REFUSED, "verify_error")
            return await self._payment_required(
                reqs, resource, f"Payment verification failed: {exc}"
            )
        if not verified.is_valid:
            self._count(tool, REFUSED, verified.invalid_reason)
            return await self._payment_required(
                reqs, resource, f"Payment invalid: {verified.invalid_reason or 'unknown reason'}"
            )
        return payload, matched

    async def intercept_tool_call(self, params: Any, ctx: Any, call_next: Any) -> Any:
        op = self.payments.tool_operation(params.name)
        if op is None:
            refused = self.check_free and self.check_free(params.name, params.arguments or {})
            return refused or _brief(await call_next(ctx))
        raw = (params.meta or {}).get(PAYMENT_META_KEY)
        key = self._credit_key(params, ctx)
        tool = params.name
        paying = raw is not None or key is not None
        refused = self._refused_arguments(tool, params.arguments, paying=paying)
        if refused is not None:
            return refused
        # A signed x402 payment goes first: an agent that has one chose it for this call, and
        # its key may only be in the connection's settings.
        answer, short = await self._on_credit(
            key if raw is None else None, op, params, ctx, call_next
        )
        if answer is not None:
            return answer
        try:
            reqs, resource = await self.payments.mcp_requirements(op, paying=raw is not None)
        except Exception as exc:  # any facilitator failure: nothing can be quoted
            # It escaped the SDK's tool handling as a JSON-RPC -32603, with no code or hint,
            # where REST answers the same outage with a typed 503 that says "not charged".
            if not isinstance(exc, PaymentsUnavailable):  # that one is already logged
                log.exception("facilitator initialization failed", extra={"tool": tool})
            if short is not None:  # credit needs no facilitator: it can still be added
                return _result(short.to_dict())
            self._count(tool, UNAVAILABLE)
            return _result(payments_unavailable().to_dict())
        if raw is None:
            return await self._quote(tool, reqs, resource, short)
        server = self.payments.server  # matches, verifies and settles: one server
        checked = await self._verified(server, tool, raw, reqs, resource)
        if isinstance(checked, CallToolResult):
            return checked  # refused: nothing was run, nothing charged
        payload, matched = checked

        with outputs_of(self._store) as produced:
            try:
                result = await call_next(ctx)
                if not isinstance(result, CallToolResult) or result.is_error:
                    self._withhold(produced, "tool_failed")
                    self._count(tool, NOT_CHARGED, _failure_code(result))
                    return result  # failed work is never settled

                try:
                    settled = await server.settle_payment(payload, matched)
                except Exception as exc:
                    log.exception("settle raised", extra={"tool": tool})
                    self._withhold(produced, "settle_failed")
                    self._count(tool, SETTLE_FAILED, "settle_error")
                    return self._settle_failed(reqs, resource, matched.network, str(exc))
            except BaseException as exc:
                # A crash, or a cancellation (the client went away) in the tool or in the
                # settlement: no result goes out, so nobody holds the output's id. A cancelled
                # settle is no Exception and used to leave it provisional until its TTL.
                self._withhold(produced, "tool_raised")
                if isinstance(exc, Exception):  # a settle's own is answered above: not settled
                    self._count(tool, NOT_CHARGED, "internal_error")
                else:
                    self._count(tool, INTERRUPTED)
                raise
            if not settled.success:
                self._withhold(produced, "settle_failed")
                self._count(tool, SETTLE_FAILED, settled.error_reason)
                return self._settle_failed(
                    reqs, resource, matched.network, settled.error_reason or "unknown", settled
                )
            if self._store is not None and produced:
                self._store.commit(produced)
            self._count(tool, SETTLED)
        log.info(
            "payment settled",
            extra={
                "tool": params.name,
                "network": settled.network,
                "transaction": settled.transaction,
                "amount": matched.amount,
            },
        )
        result.meta = {
            **(result.meta or {}),
            PAYMENT_RESPONSE_META_KEY: settled.model_dump(by_alias=True, exclude_none=True),
        }
        return result

    @staticmethod
    def _settle_failed(
        reqs: list[PaymentRequirements],
        resource: ResourceInfo,
        network: str,
        reason: str,
        answer: SettleResponse | None = None,
    ) -> CallToolResult:
        """``answer``: the facilitator's refusal, when it gave one (none when settle raised).

        Its transaction id and message go into the receipt, as REST's PAYMENT-RESPONSE has
        them: an answer that names a transaction without saying "settled" is withheld
        (payments/settle.py), and that id is the one thing the payer can look up on chain
        before paying again. The receipt said ``"transaction": ""`` whatever was named.
        """
        receipt = {
            "success": False,
            "errorReason": reason,
            "transaction": answer.transaction if answer else "",
            "network": network,
        }
        if answer and answer.error_message:
            receipt["errorMessage"] = answer.error_message
        return _result(
            {
                "x402Version": 2,
                "error": f"Payment settlement failed: {reason}",
                "accepts": [r.model_dump(by_alias=True, exclude_none=True) for r in reqs],
                "resource": resource.model_dump(by_alias=True, exclude_none=True),
                PAYMENT_RESPONSE_META_KEY: receipt,
            }
        )
