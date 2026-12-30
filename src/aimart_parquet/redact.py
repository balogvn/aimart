"""Credentials out of text a payer or a log line gets.

What a facilitator says about a payment it refuses is passed on: a refused settle's reason and
message go into the payer's receipt (PAYMENT-RESPONSE on REST, the result on MCP), a refused
verify's reason into PAYMENT-REQUIRED, and the x402 SDK's HTTP client raises with the
facilitator's response body in the exception's message, which becomes the payer's reason. A
facilitator, or a proxy in front of it, that quoted the request it refused would hand the payer
this service's CDP credentials: the JWT it was sent (``Authorization: Bearer``, valid about
120 s for one CDP endpoint, settle's included) and the key ID that JWT names.

``redact`` takes those out of any text: "Bearer <token>", anything shaped like a JWT, whole or
cut short by a length cap, a prepaid credit key ('aic_...', a caller's own), and what
``keep_out`` was given (``CdpAuth`` gives it the key ID).
The key's secret is never sent, only signatures made with it, so no facilitator can quote it:
it is not kept anywhere to be searched for. Reason codes ("insufficient_funds") come through
unchanged: the demand report counts them. It is applied where facilitator text comes in
(``payments._Answered``, which passes every verify and settle answer and error to the SDK, and
``payments/settle.py``, before its length caps), to every log line (``logs.py``), which
also covers what the SDK logs itself, and to what an agent tells the operator in its own words
(``demand._clean``).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pydantic import BaseModel

REDACTED = "[redacted]"
SHORTEST = 16  # what keep_out keeps: a UUID is 36 characters, and shorter would match words
DEEPEST = 16  # levels of an object or array searched: a deeper one is taken out, unread

# A JWT, whole or cut short: base64url of a JSON object ('{"' encodes as 'eyJ'), then up to
# two more dot-separated parts. Nothing a payer is told needs one.
_JWT = r"eyJ[\w-]*(?:\.[\w-]+){0,2}"
# Whole (its header and its claims, both JSON), one is taken out wherever it starts, glued to
# what comes before it ('Bearer%20eyJ..', '\x1b[31meyJ..'): nothing else holds '.eyJ' after
# an 'eyJ'. Its header can hold 'eyJ' too (an object in it, or chance): up to four times here,
# which bounds how far on each start is read.
_WHOLE_JWT = r"eyJ(?:(?:(?!eyJ)[\w-])*+eyJ){0,4}(?:(?!eyJ)[\w-])*+\.eyJ[\w-]*(?:\.[\w-]+)?"
# Where any other starts: not inside a word, or after an escape that ends in a letter or a
# digit, as in a JSON body quoted as text ('\neyJ', 'éeyJ') or a URL ('%22eyJ'). 'eyJ'
# inside a word ('apiKeyJwt', 'surveyJson', a base58 signature) is not one.
_STARTS = r"(?:(?<![A-Za-z0-9])|(?<=\\[bfnrt])|(?<=\\u[0-9A-Fa-f]{4})|(?<=%[0-9A-Fa-f]{2}))"
# "Bearer <token>" as an Authorization header is quoted (its space, or a URL's '%20' or '+'),
# the scheme in any case: a JWT, or an opaque token (RFC 6750's b64token) long enough not to
# be a word ("Bearer token required").
_CREDENTIAL = re.compile(
    rf"{_WHOLE_JWT}"
    rf"|{_STARTS}(?:(?i:bearer)(?:\s+|%20|\+)(?:{_JWT}|[\w.~+/-]{{16,}}=*)|{_JWT})"
    # A prepaid credit key (credit/keys.py): whoever has it can spend what is on it.
    r"|(?i:aic_[a-z2-7]{26})",
    re.ASCII,
)

# Passed on as it came: the transfer a payer looks up on chain before paying again, and what
# the SDK keeps for its hooks and never sends (``exclude=True``).
AS_IT_CAME = frozenset({"transaction", "extension_responses"})


class _KeptOut:
    """What ``keep_out`` was given, as one pattern, longest first. Replaced whole, never
    changed in place: ``redact`` reads it from any thread."""

    values: frozenset[str] = frozenset()
    pattern: re.Pattern[str] | None = None


def keep_out(*values: str) -> None:
    """Have ``redact`` take these values out too, as GitHub's ``::add-mask::`` does in a log.

    For a credential's identifiers: CDP's key ID, whole and each UUID in it. Values under
    ``SHORTEST`` characters are ignored. A value stays kept out for the life of the process.
    """
    kept = _KeptOut.values | {v.strip() for v in values if len(v.strip()) >= SHORTEST}
    if kept == _KeptOut.values:
        return
    longest_first = sorted(kept, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(v) for v in longest_first), re.IGNORECASE)
    _KeptOut.values, _KeptOut.pattern = kept, pattern


def redact(text: str) -> str:
    """``text`` with each credential in it replaced by ``[redacted]``.

    What ``keep_out`` was given goes first: a key ID run into a JWT ('...5a6beyJhbGci') would
    otherwise hide where the JWT starts.
    """
    pattern = _KeptOut.pattern
    if pattern is not None:
        text = pattern.sub(REDACTED, text)
    return _CREDENTIAL.sub(REDACTED, text)


def redact_value(value: Any, depth: int = 0) -> Any:
    """``value`` redacted: a string, or each string in an object (its keys too), an array or a
    tuple; anything else as it is. The same object when nothing in it changed. An object, array
    or tuple more than ``DEEPEST`` levels down is taken out whole, unread: no answer or log line
    nests so, and searching one would have no end. Never raises."""
    if isinstance(value, str):
        clean = redact(value)
        return value if clean == value else clean
    if isinstance(value, (dict, list, tuple)) and depth >= DEEPEST:
        return REDACTED
    if isinstance(value, dict):
        pairs = [(redact_value(k, depth + 1), redact_value(v, depth + 1)) for k, v in value.items()]
        same = all(
            new_key is key and new is item
            for (new_key, new), (key, item) in zip(pairs, value.items(), strict=True)
        )
        return value if same else dict(pairs)
    if isinstance(value, (list, tuple)):
        listed = [redact_value(item, depth + 1) for item in value]
        if all(new is item for new, item in zip(listed, value, strict=True)):
            return value
        return tuple(listed) if isinstance(value, tuple) else listed
    return value


def clean_answer[M: BaseModel](answer: M) -> M:
    """``answer`` (a VerifyResponse or a SettleResponse) with every credential in it redacted.

    Its reason and message, and also ``payer``, ``network``, ``amount`` and the free-form
    ``extra`` and ``extensions`` objects, keys and values, which the SDK writes into
    PAYMENT-RESPONSE and MCP's receipt as they are: every field but ``AS_IT_CAME``. The same
    object when there was nothing to take out, which is every answer so far. Never raises: a
    settle answer is read after the payer's money may have moved.
    """
    update: dict[str, Any] = {}
    for name in type(answer).model_fields:
        if name in AS_IT_CAME:
            continue
        value = getattr(answer, name)
        clean = redact_value(value)
        if clean is not value:
            update[name] = clean
    return answer.model_copy(update=update) if update else answer


def redact_error(exc: BaseException) -> None:
    """``exc``'s message redacted, in place, for the caller to re-raise.

    The SDK makes ``str(exc)`` the payer's reason (PAYMENT-REQUIRED, PAYMENT-RESPONSE), the
    MCP gate puts it in the receipt, and a log line's traceback prints it. In place keeps its
    type and traceback for the code above that reads them. Every error a facilitator client
    raises takes its message from its arguments: the SDK's ValueError and
    FacilitatorResponseError, settle.py's ValueError, httpx's and anyio's errors. What it was
    raised from is left out of its traceback once it held a credential: the SDK raises its
    parse errors from pydantic's, which quote the same body.
    """
    text = str(exc)
    clean = redact(text)
    if clean != text:
        exc.args = (clean,)
        exc.__cause__ = None
        exc.__suppress_context__ = True
