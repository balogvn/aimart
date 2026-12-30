"""Pure-ASGI middleware: what a host may leave out of a request, request IDs and access logs,
body-size caps, bodies taken in whole, per-client rate limits, and a look at an upload form's
small fields before the payment middleware quotes it.

Pure ASGI (not BaseHTTPMiddleware) so request bodies pass through in pieces: a 50 MB upload is
spooled to disk, never held in memory.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import logging
import math
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from tempfile import SpooledTemporaryFile
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import quote, unquote_plus

import anyio
from mcp_types import INTERNAL_ERROR, PARSE_ERROR, JSONRPCRequest, jsonrpc_message_adapter
from pydantic import ValidationError
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, QuerystringParser, parse_options_header
from starlette.datastructures import Headers, UploadFile

from aimart_parquet.engine.detect import START_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.responses import Response
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("aimart.access")
host_log = logging.getLogger("aimart.host")


async def _send_json(
    send: Send,
    status: int,
    body: dict[str, object],
    headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    payload = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
                *(headers or []),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def client_ip(scope: Scope, *, trust_forwarded_for: bool, trusted_hops: int = 1) -> str:
    """The caller's address for rate limiting.

    Behind a proxy, only the entries the proxies themselves APPENDED to X-Forwarded-For are
    trustworthy; everything to their left is whatever the client chose to send. So we count
    ``trusted_hops`` from the right. Taking the first entry (as uvicorn does with
    forwarded_allow_ips="*") let any caller dodge the limiter with a fresh fake IP per request.
    """
    if trust_forwarded_for:
        values = [v for k, v in scope.get("headers", []) if k == b"x-forwarded-for"]
        hops = [h.strip() for h in b",".join(values).decode("latin-1").split(",") if h.strip()]
        if hops:  # an address has 45 characters at most, and what is kept of a header is short
            return hops[-min(max(1, trusted_hops), len(hops))][:64]
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


# RFC 3986 path characters that stand for themselves: sub-delims, ":" and "@", and the "/" between
# segments (quote() already keeps letters, digits and "-._~").
_PATH_SAFE = "/!$&'()*+,;=:@"

# The MCP address with an HTML-escaped quote left on its end: a directory's health check sent
# /mcp&quot every 7.5 hours on 2026-12-06 (POST, then GET), and each 404 showed the service as
# down there. These are served as /mcp itself, the same endpoint and payment gate.
_BROKEN_MCP_PATHS = frozenset({"/mcp&quot", "/mcp&quot;", '/mcp"'})


class ScopeDefaultsMiddleware:
    """Fill in what the ASGI spec lets a host leave out of a request's scope.

    Modal's web endpoints pass no ``raw_path``, and x402's FastAPI middleware reads
    ``request.scope["raw_path"]`` unguarded: on the first Modal deploy every request, /health
    included, was a 500 (KeyError). uvicorn and httpx's test transport always send it, so no
    test and no container smoke run had seen it. Outermost, so nothing reads the scope first.

    A missing ``raw_path`` is rebuilt by escaping ``path``, the path Starlette routes on: for
    the paid routes (plain ASCII) it is the same bytes, and the payment gate also matches the
    decoded path, so a route that is dispatched is a route that was checked. A ``raw_path`` or
    ``query_string`` the host did pass is never touched, but for one case: a request for the
    MCP endpoint under a broken spelling of its address (``_BROKEN_MCP_PATHS``) has its
    ``path`` and ``raw_path`` set to /mcp here, before anything reads them, so the payment gate,
    the rate limit and the access log all see /mcp.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._said: set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in _BROKEN_MCP_PATHS:
            host_log.info("a broken MCP address was served as /mcp", extra={"path": scope["path"]})
            scope["path"], scope["raw_path"] = "/mcp", b"/mcp"
        if scope["type"] in ("http", "websocket"):
            filled = []
            if scope.get("raw_path") is None:
                scope["raw_path"] = quote(scope["path"], safe=_PATH_SAFE).encode("ascii")
                filled.append("raw_path")
            if scope.get("query_string") is None:
                scope["query_string"] = b""
                filled.append("query_string")
            if filled and not self._said.issuperset(filled):
                self._said.update(filled)  # once per process: a fact about the host, not a request
                host_log.info("the host leaves request details out", extra={"filled": filled})
        await self.app(scope, receive, send)


def _says_settled(receipt: bytes) -> bool:
    """Whether a PAYMENT-RESPONSE header is the receipt of a settlement that succeeded.

    The header alone is not: the 402 after a failed settlement carries one too (``success``
    false and the reason), and the access log counted those calls as settled.
    """
    try:
        said = json.loads(base64.b64decode(receipt))
    except ValueError:  # not base64, not UTF-8, not JSON: each is a ValueError
        return False
    return isinstance(said, dict) and said.get("success") is True


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = secrets.token_hex(8)
        started = time.monotonic()
        status = 500
        settled = False

        async def wrapped(message: Message) -> None:
            nonlocal status, settled
            if message["type"] == "http.response.start":
                status = int(message["status"])
                headers = list(message.get("headers", []))
                settled = any(
                    k.lower() in {b"payment-response", b"x-payment-response"} and _says_settled(v)
                    for k, v in headers
                )
                headers.append((b"x-request-id", request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            if scope.get("path") not in {"/health"}:
                log.info(
                    "request",
                    extra={
                        "request_id": request_id,
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "status": status,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "payment_settled": settled,
                    },
                )


MCP_PATH = "/mcp"
# Three times a request for a capability with every field full, its formats named in 32 characters.
SMALL_BODY_LIMIT = 64 * 1024
# The most commas and opening brackets one JSON body may hold: each starts a field or a list item.
# A convert whose expected_schema gives 2,000 columns every property holds about 12,000, the longest
# SQL there is up to 20,000, and bytes sent as base64 none.
MAX_JSON_ITEMS = 25_000
_ITEM = (b",", b"[", b"{")
# The same characters written as escapes. The MCP SDK reads a list or an object sent as a string
# ("tables": "{...}") as JSON a second time, and there an escape is the character itself.
_ESCAPED_ITEM = tuple(rf"\u00{code}".encode() for code in ("2c", "2C", "5b", "5B", "7b", "7B"))
_CUT_ESCAPE = 5  # bytes of an escape one piece of a body may end with


class _ItemCounter:
    """Counts what a JSON body holds as its pieces go by, before anything reads it as JSON."""

    def __init__(self) -> None:
        self.items = 0
        self._tail = b""

    def feed(self, piece: bytes) -> None:
        # UTF-16 or UTF-32, which json.loads reads too: ASCII between zeros. Some other letters
        # count there as well, such as U+5B57, a byte of which is "[".
        if b"\0" in piece:
            piece = piece.replace(b"\0", b"")
        self.items += sum(piece.count(mark) for mark in _ITEM)
        joined = self._tail + piece  # the tail is too short to hold a whole escape: none twice
        if b"\\u00" in joined:
            self.items += sum(joined.count(escape) for escape in _ESCAPED_ITEM)
        self._tail = joined[-_CUT_ESCAPE:]


class BodyLimitMiddleware:
    """413 any request body over the limit, whether or not it declares Content-Length.

    ``small_paths`` take a few short fields, so ``SMALL_BODY_LIMIT`` at most. Every body but an
    upload's (a form, whose file may hold anything) also holds at most ``MAX_JSON_ITEMS``.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        default_limit: int,
        upload_limit: int,
        upload_paths: tuple[str, ...],
        small_paths: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.default_limit = default_limit
        self.upload_paths = upload_paths
        self.limits = {
            **dict.fromkeys(small_paths, SMALL_BODY_LIMIT),
            **dict.fromkeys(upload_paths, upload_limit),
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        limit = self.limits.get(path, self.default_limit)
        for key, value in scope.get("headers", []):
            if key == b"content-length" and value.isdigit() and int(value) > limit:
                await _refuse_body(send, path, _too_large(limit))
                return
        received = 0
        counter = None if path in self.upload_paths else _ItemCounter()
        refused: Refusal | None = None

        async def limited() -> Message:
            nonlocal received, refused
            if refused is not None:  # asked again: the rest of a body that has come never does
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                piece = message.get("body", b"")
                received += len(piece)
                if received > limit:
                    refused = _too_large(limit)
                elif counter is not None:
                    counter.feed(piece)
                    if counter.items > MAX_JSON_ITEMS:
                        refused = _TOO_MANY_ITEMS
                if refused is not None:
                    return {"type": "http.disconnect"}
            return message

        response_started = False

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            # Once the body is over a limit, the app's reply to our disconnect (FastAPI's 400
            # "error parsing the body") is dropped and the caller gets 413 instead — unless the
            # app had already started its response, which can no longer be replaced.
            if refused is not None and not response_started:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await self.app(scope, limited, guarded_send)
        if refused is not None and not response_started:
            await _refuse_body(send, path, refused)


class Refusal(NamedTuple):
    """Why a body is refused, and what to do instead."""

    message: str
    hint: str
    code: str = "input_too_large"
    status: int = 413
    rpc: int = -32600  # what JSON-RPC calls it: a message it cannot take


def _too_large(limit: int) -> Refusal:
    whole_mb = limit >= 1024 * 1024
    size = f"{limit // (1024 * 1024)} MB" if whole_mb else f"{limit // 1024} KB"
    hint = (
        "Pass a url instead of inline content, or use /v1/convert/upload."
        if whole_mb
        else "This address takes a few short fields. Send a file to /v1/convert."
    )
    return Refusal(f"Request body exceeds {size}.", hint)


_LONG_SCHEMA = "If expected_schema is what is long, shorten its names or leave it out."
_TOO_MANY_ITEMS = Refusal(
    f"Request body holds more than {MAX_JSON_ITEMS:,} commas and brackets.",
    "Send a file as base64 in content_base64, by its url, or to /v1/convert/upload, not as JSON "
    f"or plain text. {_LONG_SCHEMA}",
)


async def _refuse_body(send: Send, path: str, refusal: Refusal) -> None:
    """Over MCP as a JSON-RPC error: of an answer with a status of 400 or more, a client shows its
    caller nothing else. It has no id: the message was not taken for one."""
    message, hint, code, status, rpc = refusal
    error: dict[str, object] = {"code": code, "message": message, "hint": hint}
    body: dict[str, object] = {"error": error}
    if path == MCP_PATH:
        shown = {"code": rpc, "message": f"{message} {hint}", "data": error}
        body = {"jsonrpc": "2.0", "id": None, "error": shown}
    await _send_json(send, status, body)


MAX_INT_DIGITS = 100  # of one whole number in a JSON body: the longest a field takes has 19


class LongNumber(ValueError):
    """A JSON body holds a whole number of more than ``MAX_INT_DIGITS`` digits."""


def whole_number(digits: str) -> int:
    """``json.loads``'s ``parse_int``, for a body from a caller."""
    if len(digits.lstrip("-")) > MAX_INT_DIGITS:
        msg = f"JSON integer longer than {MAX_INT_DIGITS} digits"
        raise LongNumber(msg)
    return int(digits)


MAX_NAME = 256  # characters of one name in a JSON body: the longest it takes, a table's, has 63
MAX_TEXT = 1024 * 1024  # characters of all its names and texts beside content_base64
# What an MCP message may hold around a tool's arguments: characters, and values (each text,
# number, list and object). A paid call has about 1,100 characters in 40 values there.
MAX_ENVELOPE = 256 * 1024
MAX_ENVELOPE_VALUES = 1_000


def text_refusal(
    value: object, *, file: object = None, around_call: bool = False
) -> Refusal | None:
    """The refusal of a body, read as JSON, that holds more text than a call needs, or None.

    ``file`` is the one text that may be as long as the body: its ``content_base64``.
    ``around_call``: ``value`` is an MCP message without its tool's arguments.
    """
    text = -len(file) if isinstance(file, str) else 0
    values = 0
    unread: list[object] = [value]
    while unread:
        held = unread.pop()
        values += 1
        if isinstance(held, str):
            text += len(held)
        elif isinstance(held, list):
            unread.extend(held)
        elif isinstance(held, dict):
            unread.extend(held.values())
            for name in held:
                if len(name) > MAX_NAME:
                    return Refusal(
                        f"Request body holds a name longer than {MAX_NAME} characters.",
                        "The longest name there is to send, a table's, has 63.",
                    )
                text += len(name)
    if around_call:
        if text <= MAX_ENVELOPE and values <= MAX_ENVELOPE_VALUES:
            return None
        return Refusal(
            f"Request body holds more than {MAX_ENVELOPE // 1024} KB of text, or "
            f"{MAX_ENVELOPE_VALUES:,} values, beside a tool's arguments.",
            "A file goes in the arguments. Leave out what the call can do without, such as an "
            "icon in clientInfo.",
        )
    if text <= MAX_TEXT:
        return None
    return Refusal(
        f"Request body holds more than {MAX_TEXT // (1024 * 1024)} MB of text beside "
        "content_base64.",
        "Send one file as base64, in the top-level content_base64, and any other by its url. "
        f"{_LONG_SCHEMA}",
    )


_NOT_WHOLE = Refusal("The body did not arrive whole.", "Send it again.", "invalid_request", 400)
_NOT_JSON = Refusal(
    "The body is not valid JSON.", "Send one JSON-RPC message in UTF-8.", "invalid_request", 400
)._replace(rpc=PARSE_ERROR)
_NO_MESSAGE = Refusal(
    "The body is not a JSON-RPC message.",
    'Send one object with "jsonrpc": "2.0", a method, params as an object, and an id if it is a '
    "request.",
    "invalid_request",
    400,
)


# What a host is told to run at once (deploy/modal_app.py) leaves room for all of these.
ARRIVE_S = 120.0  # for a body to come whole and get its place: Modal ends a request after 150 s
PROMPT_S = 1.0  # a body that is here within this is never one of the slow ones
MAX_SLOW = 32  # bodies still coming after PROMPT_S
IN_MEMORY = 64 * 1024  # of one body while it comes: the rest waits on disk
PIECE_BYTES = 1024 * 1024  # of a body given to the app at a time
LARGE_BODY = 256 * 1024
MAX_WAITING = 48  # requests that wait, whole, for a place (``places_for``)
PLACE_WAIT_S = 30.0  # what a call that brings its data has left of Modal's 150 s
PLACE = "aimart.place"  # where a request's scope holds its ``_Place``
PAYMENT_META_KEY = "x402/payment"  # payments/mcp_gate.py reads it there
_TOO_SLOW = Refusal(
    "The body took too long to arrive.",
    "Send it again, or put the file at a url and send that. You were not charged.",
    "timeout",
    408,
)
_FULL = Refusal(
    "The server is at capacity.",
    "Retry in a few seconds; you were not charged.",
    "busy",
    503,
    INTERNAL_ERROR,
)
_LEFT = Refusal(  # nobody reads it but the access log, as payments' ClientDisconnected
    "The client disconnected before the response was ready.",
    "Retry the call; you were not charged.",
    "client_disconnected",
    499,
)


def places_for(jobs: int) -> int:
    """How many large bodies and paid calls are in the app at once: what its memory is planned
    for. For each job slot a call that runs and one that is verified, settled or sent."""
    return max(4, 2 * jobs)


@dataclass(eq=False)
class _Coming:
    """A body on its way."""

    wait: anyio.CancelScope
    since: float
    received: int = 0
    let_go: bool = False


class _Place:
    """One request's claim to a place (``places_for``), kept until the request is over."""

    def __init__(self, places: anyio.CapacityLimiter, receive: Receive) -> None:
        self.since = time.monotonic()
        self._places = places
        self._receive = receive  # the host's: a BaseHTTPMiddleware's own hears nothing here
        self._heard: Message | None = None
        self._held = False

    async def take(self) -> Refusal | None:
        """Wait for a place, or say why there is none: too many wait already, none came free in
        time, or the caller has left. Over MCP nothing asks later, and it would be charged."""
        if self._held:
            return None
        if self._places.statistics().tasks_waiting >= MAX_WAITING:
            return _FULL
        with anyio.move_on_after(min(PLACE_WAIT_S, self.since + ARRIVE_S - time.monotonic())):
            async with anyio.create_task_group() as waiting:
                waiting.start_soon(self._leaves, waiting.cancel_scope)
                await self._places.acquire_on_behalf_of(self)
                self._held = True
                waiting.cancel_scope.cancel()
        if self._heard is not None and self._heard["type"] == "http.disconnect":
            return _LEFT
        return None if self._held else _FULL

    async def _leaves(self, waiting: anyio.CancelScope) -> None:
        self._heard = await self._receive()
        if self._heard["type"] == "http.disconnect":
            waiting.cancel()

    async def receive(self) -> Message:
        """What the host says next, or said while the request waited: the rest of a form."""
        if self._heard is None:
            return await self._receive()
        heard, self._heard = self._heard, None
        return heard

    def give_back(self) -> None:
        if self._held:
            self._places.release_on_behalf_of(self)


class WholeBodyMiddleware:
    """Take a request in once all of its body is here, and few at a time that hold much memory.

    The app's memory is planned for few requests (``places_for``), and a host may run many more
    at once (deploy/modal_app.py). So a body waits here until it is whole, on disk past
    ``IN_MEMORY``. ``MAX_SLOW`` bodies may take their time over it: of more than that, the one
    that comes slowest is let go. A large body then needs a place, and so does a paid call, whose
    answer (64 MB at most) is held until it is settled and sent. Over MCP a payment shows once the
    message is read, so ``MessageLimit`` takes the place. A quote for a small body needs none.

    An unpaid form for one of ``quoted_forms`` goes in with its first ``FORM_START`` bytes: the
    app reads no more of it (``FormPeekMiddleware``) before it quotes.

    ``unserved`` is told of each paid call refused here, where it came and the refusal's code, but
    for a large MCP message without a place: nobody has read it yet.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        places: int = 4,
        paying: Callable[[Scope], bool] | None = None,
        quoted_forms: tuple[str, ...] = (),
        unserved: Callable[[str, str], None] | None = None,
    ) -> None:
        self.app = app
        self.paying = paying or (lambda _scope: False)
        self.quoted_forms = quoted_forms
        self.unserved = unserved
        self._slow: set[_Coming] = set()
        self._places = anyio.CapacityLimiter(places)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":  # nothing reads another's body
            await self.app(scope, receive, send)
            return
        place = scope[PLACE] = _Place(self._places, receive)
        paying = self.paying(scope)
        quoted = not paying and scope["path"] in self.quoted_forms
        try:
            with SpooledTemporaryFile(max_size=IN_MEMORY) as spool:
                body = UploadFile(spool, size=0)  # type: ignore[arg-type]  # as Starlette calls it
                enough = FORM_START if quoted else math.inf
                refusal, more = await self._collect(receive, body, place.since, enough)
                size = body.size or 0
                if refusal is None and (paying or size > LARGE_BODY):
                    refusal = await place.take()
                if refusal is None:
                    await body.seek(0)
                    await self.app(scope, _replay(body, size, place.receive, more=more), send)
                else:
                    if paying and self.unserved is not None:
                        self.unserved(f"rest:POST {scope['path']}", refusal.code)
                    # Nobody may be left to read it, or BodyLimitMiddleware puts its own refusal
                    # in its place: a request is answered all the same.
                    await _refuse_body(send, scope["path"], refusal)
        finally:
            place.give_back()

    async def _collect(
        self, receive: Receive, body: UploadFile, since: float, enough: float
    ) -> tuple[Refusal | None, bool]:
        """Read ``enough`` of the request's body into ``body``, or say why it is not here, and
        whether more of it is to come."""
        with anyio.move_on_after(ARRIVE_S) as wait:
            coming = _Coming(wait, since)
            timer = asyncio.get_running_loop().call_later(PROMPT_S, self._not_prompt, coming)
            try:
                more = True
                while more and coming.received < enough:
                    message = await receive()
                    if message["type"] != "http.request":
                        return _NOT_WHOLE, False
                    piece = message.get("body", b"")
                    coming.received += len(piece)
                    await body.write(piece)
                    more = message.get("more_body", False)
                return None, more
            finally:
                timer.cancel()
                self._slow.discard(coming)
        return _FULL if coming.let_go else _TOO_SLOW, False

    def _not_prompt(self, coming: _Coming) -> None:
        """``coming`` is one of the slow ones from here on. One too many, and the slowest goes."""
        self._slow.add(coming)
        if len(self._slow) > MAX_SLOW:
            now = time.monotonic()
            slowest = min(self._slow, key=lambda one: one.received / (now - one.since))
            self._slow.discard(slowest)
            slowest.let_go = True
            slowest.wait.cancel()


def _replay(body: UploadFile, size: int, receive: Receive, *, more: bool) -> Receive:
    """``receive`` for the app: the body, then what comes after it."""
    left: int | None = size

    async def replay() -> Message:
        nonlocal left
        if left is None:
            return await receive()
        piece = await body.read(PIECE_BYTES)
        left = left - len(piece) or None
        if left is None:  # given out: on a host whose disk is memory it would be held twice
            await body.close()
        return {"type": "http.request", "body": piece, "more_body": more or left is not None}

    return replay


def _read_message(
    raw: bytes, by_credit: Callable[[str, dict[str, Any]], bool] = lambda _tool, _arguments: False
) -> tuple[Refusal | None, str | None]:
    """Why an MCP message is not given to the SDK, or None, and the tool it pays for, or None:
    with the payment in its ``_meta``, or ``by_credit``, which is asked of a tool's arguments.

    It is no message, holds a number longer than any field takes, or too much text
    (``text_refusal``). A tool call's arguments may hold what a REST body may, their
    content_base64 being the file. Of a list or an object sent as a text of JSON, what it holds
    counts, as the SDK reads it.
    """
    try:
        message = json.loads(raw, parse_int=whole_number)
        read = jsonrpc_message_adapter.validate_python(message, by_name=False)
    except LongNumber as exc:
        return _long_number(exc), None
    except ValidationError:
        return _NO_MESSAGE, None
    except (ValueError, RecursionError):
        return _NOT_JSON, None
    arguments: object = None
    pays_for: str | None = None
    if isinstance(read, JSONRPCRequest) and read.method == "tools/call" and read.params:
        params = dict(read.params)
        tool, meta = params.get("name"), params.get("_meta")
        if isinstance(tool, str) and isinstance(params.get("arguments"), dict):
            arguments = params.pop("arguments")
            message = {**message, "params": params}
        signed = isinstance(meta, dict) and meta.get(PAYMENT_META_KEY)
        given = arguments if isinstance(arguments, dict) else {}
        if isinstance(tool, str) and (signed or by_credit(tool, given)):
            pays_for = tool
    refusal = text_refusal(message, around_call=True)
    if refusal is not None or not isinstance(arguments, dict):
        return refusal, pays_for
    for name, held in arguments.items():
        if isinstance(held, str) and held.lstrip().startswith(("{", "[")):
            try:
                arguments[name] = json.loads(held, parse_int=whole_number)
            except LongNumber as exc:
                return _long_number(exc), pays_for
            except (ValueError, RecursionError):
                pass  # a text to the SDK too
    return text_refusal(arguments, file=arguments.get("content_base64")), pays_for


def _long_number(exc: LongNumber) -> Refusal:
    return Refusal(f"{exc}.", "Send it as a text, if a field takes one.", "invalid_request", 400)


class MessageLimit:
    """Refuse an MCP message the SDK should not be given (``_read_message``), or that pays and
    gets no place (``WholeBodyMiddleware``).

    ``by_credit`` says whether a request calls a tool, with these arguments, on prepaid credit."""

    def __init__(
        self,
        app: ASGIApp,
        unserved: Callable[[str, str], None] | None = None,
        by_credit: Callable[[Scope, str, dict[str, Any]], bool] | None = None,
    ) -> None:
        self.app = app
        self.unserved = unserved
        self.by_credit = by_credit or (lambda _scope, _tool, _arguments: False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        pieces: list[bytes] = []
        more = True
        while more:
            message = await receive()
            pieces.append(message.get("body", b""))
            more = message.get("more_body", False)
        raw = b"".join(pieces)
        pieces.clear()
        refusal, pays_for = _read_message(raw, functools.partial(self.by_credit, scope))
        place: _Place | None = scope.get(PLACE)
        if refusal is None and pays_for and place is not None:
            refusal = await place.take()
        if refusal is not None:
            if pays_for and self.unserved is not None:
                self.unserved(f"mcp:{pays_for}", refusal.code)
            await _refuse_body(send, MCP_PATH, refusal)
            return
        whole: list[Message] = [{"type": "http.request", "body": raw, "more_body": False}]
        del raw

        async def replay() -> Message:
            return whole.pop() if whole else await receive()

        await self.app(scope, replay, send)


class RateLimitMiddleware:
    """Token bucket per client IP, held in a bounded LRU so a flood of IPs cannot grow memory."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        per_minute: int,
        trust_forwarded_for: bool,
        trusted_hops: int = 1,
        exempt: tuple[str, ...] = ("/health",),
        max_clients: int = 50_000,
    ) -> None:
        self.app = app
        self.capacity = float(max(1, per_minute))
        self.rate = self.capacity / 60.0
        self.trust = trust_forwarded_for
        self.trusted_hops = trusted_hops
        self.exempt = exempt
        self.max_clients = max_clients
        self.buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def allow(self, key: str, now: float) -> tuple[bool, float]:
        tokens, last = self.buckets.pop(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate)
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self.buckets[key] = (tokens, now)
        if len(self.buckets) > self.max_clients:
            self.buckets.popitem(last=False)
        retry = 0.0 if allowed else (1.0 - tokens) / self.rate
        return allowed, retry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (
            # Only as a health check asks for it: a POST is taken in whole before its 405.
            scope.get("path") in self.exempt and scope.get("method") in ("GET", "HEAD")
        ):
            await self.app(scope, receive, send)
            return
        allowed, retry = self.allow(
            client_ip(scope, trust_forwarded_for=self.trust, trusted_hops=self.trusted_hops),
            time.monotonic(),
        )
        if not allowed:
            await _send_json(
                send,
                429,
                {
                    "error": {
                        "code": "rate_limited",
                        "message": "Too many requests.",
                        "hint": f"Retry after {math.ceil(retry)} s.",
                    }
                },
                headers=[(b"retry-after", str(math.ceil(retry)).encode())],
            )
            return
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------------- form peek
FORM_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded")
# What Starlette's form parser refuses (``Request.form()``'s defaults, as FastAPI calls it):
# its 400 {"detail": "Part exceeded maximum size of 1024KB."} had no code or hint, and came
# after the payment middleware had quoted the upload and, paid, verified it.
MAX_FIELD_BYTES = 1024 * 1024
PEEK_BYTES = 1024 * 1024  # what FormPeekMiddleware reads of a form
# All it can read: a field still open there goes on for MAX_FIELD_BYTES at most.
FORM_START = PEEK_BYTES + MAX_FIELD_BYTES + 64 * 1024
MAX_FIELDS = 1000
MAX_FILES = 1000


class _Refused(Exception):
    """Raised from a parser callback: the form breaks one of Starlette's limits."""


@dataclass
class FormPeek:
    """What the start of a form body says, read before any route or payment middleware."""

    fields: dict[str, str] = field(default_factory=dict)  # non-file parts; the last one wins
    files: set[str] = field(default_factory=set)  # names of finished parts with a filename
    # The filename of each file part whose headers were read, by part name (the last one):
    # what the route's UploadFile.filename will be, which names the upload's format.
    filenames: dict[str, str] = field(default_factory=dict)
    # Names whose last finished file part held no bytes: an empty upload, which can only fail.
    empty_files: set[str] = field(default_factory=set)
    # The first START_BYTES of each file part read (the last one by name), and the names whose
    # last part ended within them: what the engine decides the file's format by, before the
    # name (``Service.check_options``). By the name alone, an xlsx uploaded as data.csv with
    # encoding 'auto' was refused before the quote; 07fa450 converted and settled it.
    starts: dict[str, bytes] = field(default_factory=dict)
    whole_files: set[str] = field(default_factory=set)
    complete: bool = False  # the whole body was read: no other part follows
    error: str | None = None  # not a well-formed form: the route could only answer 400


# The charsets a form may name for its text. Starlette decodes a form with whatever codec its
# caller names, so the route would too: one this list does not hold is refused here.
FORM_CHARSETS = frozenset(
    {
        *("utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "iso8859-1", "latin-1", "latin1"),
        *("windows-1252", "cp1252"),
    }
)


def _decode(raw: bytes | bytearray, charset: str) -> str:
    """As Starlette decodes multipart names and values."""
    try:
        return raw.decode(charset)
    except UnicodeDecodeError:
        return raw.decode("latin-1")


class _FormReader:
    """Feeds a form body to python-multipart (Starlette's own parser) and records what it sees.

    File parts are noted by name and whether they held any bytes, their data skipped; field
    values are kept, as Starlette keeps them, and refused past Starlette's limits. Only ever
    sees the start of a body (see ``FormPeekMiddleware``).
    """

    def __init__(self, content_type: str) -> None:
        self.peek = FormPeek()
        kind, params = parse_options_header(content_type)
        self._charset = params.get(b"charset", b"utf-8").decode("latin-1").strip().lower()
        self._header_name = b""
        self._header_text = b""
        self._disposition = b""
        self._name: bytes | bytearray = b""
        self._value = bytearray()
        self._is_file = False
        self._file_bytes = 0  # of the file part being read
        self._start = bytearray()  # its first START_BYTES
        self._in_field = False  # reading a field's value (not a file's, not headers)
        self._parts = 0
        self._fields = 0
        self._files = 0
        self._multipart = kind == b"multipart/form-data"
        self._parser: MultipartParser | QuerystringParser | None = None
        if self._multipart:
            if self._charset.replace("_", "-") not in FORM_CHARSETS:  # to Python, the same names
                self.peek.error = "The form's charset is not one this service reads: use utf-8."
                return
            boundary = params.get(b"boundary")
            if not boundary:
                return  # an error once there is a body; an empty one is still a price probe
            self._parser = MultipartParser(
                boundary,
                {
                    "on_part_begin": self._part_begin,
                    "on_header_field": self._header_field,
                    "on_header_value": self._header_value,
                    "on_header_end": self._header_end,
                    "on_headers_finished": self._headers_finished,
                    "on_part_data": self._data,
                    "on_part_end": self._part_end,
                },
            )
        else:
            self._parser = QuerystringParser(
                {
                    "on_field_start": self._part_begin,
                    "on_field_name": self._field_name,
                    "on_field_data": self._data,
                    "on_field_end": self._field_end,
                }
            )

    def feed(self, chunk: bytes) -> None:
        if not chunk or self.peek.error is not None:
            return
        if self._parser is None:
            self.peek.error = "Missing boundary in multipart."
            return
        try:
            self._parser.write(chunk)
        except _Refused as exc:
            self.peek.error = str(exc)
        except FormParserError as exc:
            self.peek.error = str(exc) or "The form body is malformed."

    def finish(self) -> None:
        if self._parser is not None and self.peek.error is None:
            try:
                self._parser.finalize()
            except _Refused as exc:
                self.peek.error = str(exc)
            except FormParserError as exc:
                self.peek.error = str(exc) or "The form body is malformed."
        self.peek.complete = self.peek.error is None

    @property
    def open_field(self) -> int | None:
        """The number of the field whose value is being read, if one is."""
        return self._parts if self._in_field and self.peek.error is None else None

    # ---------------------------------------------------------------- parser callbacks
    def _part_begin(self) -> None:
        self._header_name = b""
        self._header_text = b""
        self._disposition = b""
        self._name = bytearray()
        self._value = bytearray()
        self._is_file = False
        self._file_bytes = 0
        self._start = bytearray()
        self._parts += 1
        self._in_field = not self._multipart  # a multipart part is a field once its headers say

    def _header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_name += data[start:end]

    def _header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_text += data[start:end]

    def _header_end(self) -> None:
        if self._header_name.lower() == b"content-disposition":
            self._disposition = self._header_text
        self._header_name = b""
        self._header_text = b""

    def _headers_finished(self) -> None:
        _, options = parse_options_header(self._disposition)
        if b"name" not in options:
            # Starlette refuses such a part ("name" must be provided): a 400 either way.
            self.peek.error = 'The Content-Disposition header field "name" must be provided.'
            return
        self._name = options[b"name"]
        self._is_file = b"filename" in options
        if self._is_file:
            self._files += 1
            if self._files > MAX_FILES:
                raise _Refused(f"The form has more than {MAX_FILES} files.")
            name = _decode(self._name, self._charset)
            self.peek.filenames[name] = _decode(options[b"filename"], self._charset)
            self.peek.starts[name] = b""
            self.peek.whole_files.discard(name)
        else:
            self._fields += 1
            if self._fields > MAX_FIELDS:
                raise _Refused(f"The form has more than {MAX_FIELDS} fields.")
            self._in_field = True

    def _data(self, data: bytes, start: int, end: int) -> None:
        if self._is_file:
            self._file_bytes += end - start
            if len(self._start) < START_BYTES:
                self._start += data[start:end][: START_BYTES - len(self._start)]
                self.peek.starts[_decode(self._name, self._charset)] = bytes(self._start)
            return
        self._value += data[start:end]
        self._check_size()

    def _check_size(self) -> None:
        # As Starlette counts: a multipart field's value; a urlencoded field's name and value.
        size = len(self._value) + (0 if self._multipart else len(self._name))
        if size > MAX_FIELD_BYTES:
            name = (
                _decode(self._name, self._charset)
                if self._multipart
                else unquote_plus(self._name[:256].decode("latin-1"))
            )
            raise _Refused(
                f"Form field {name[:64]!r} is larger than {MAX_FIELD_BYTES // 1024} KB, the most "
                "one field may hold."
            )

    def _part_end(self) -> None:
        self._in_field = False
        if self.peek.error is not None:
            return
        name = _decode(self._name, self._charset)
        if self._is_file:
            self.peek.files.add(name)
            if self._file_bytes == len(self._start):
                self.peek.whole_files.add(name)
            if self._file_bytes:  # the last part of a name is the one the route reads
                self.peek.empty_files.discard(name)
            else:
                self.peek.empty_files.add(name)
        else:
            self.peek.fields[name] = _decode(bytes(self._value), self._charset)

    def _field_name(self, data: bytes, start: int, end: int) -> None:
        self._name += data[start:end]  # a bytearray (_part_begin): in place, piece by piece
        self._check_size()

    def _field_end(self) -> None:
        self._in_field = False
        self._fields += 1
        if self._fields > MAX_FIELDS:
            raise _Refused(f"The form has more than {MAX_FIELDS} fields.")
        name = unquote_plus(self._name.decode("latin-1"))
        self.peek.fields[name] = unquote_plus(bytes(self._value).decode("latin-1"))


class FormPeekMiddleware:
    """Show ``check`` the small fields of a form POST before the app (and its payment
    middleware) sees the request; ``check`` may answer it instead.

    The payment middleware quotes and verifies the upload route before FastAPI parses its form,
    so an upload that could only fail (invalid ``options``, no ``file`` part) got a 402, and its
    paid retry a facilitator verify, before the route's 400. This reads the body until it ends
    or ``peek_bytes`` have arrived (clients send fields before the file, so ``options`` comes
    early), then replays every message it read, unchanged, to the app: the file still streams.
    A field still open at ``peek_bytes`` is read to its end, at most ``MAX_FIELD_BYTES`` more:
    cut off there, an ``options`` over Starlette's 1 MiB was quoted and only then refused.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        paths: tuple[str, ...],
        check: Callable[[Scope, FormPeek], Response | None],
        peek_bytes: int = PEEK_BYTES,
    ) -> None:
        self.app = app
        self.paths = paths
        self.check = check
        self.peek_bytes = peek_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope["path"] not in self.paths
        ):
            await self.app(scope, receive, send)
            return
        content_type = Headers(scope=scope).get("content-type", "")
        if not content_type.startswith(FORM_TYPES):
            await self.app(scope, receive, send)
            return
        reader = _FormReader(content_type)
        buffered: deque[Message] = deque()
        read = 0
        disconnected = False
        last: int | None = None  # the field open when peek_bytes had been read
        while reader.peek.error is None:
            if read >= self.peek_bytes:
                last = reader.open_field if last is None else last
                if last is None or reader.open_field != last:
                    break
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                disconnected = True  # gone, or over the body limit: the app answers that
                break
            chunk = message.get("body", b"")
            read += len(chunk)
            reader.feed(chunk)
            if not message.get("more_body", False):
                reader.finish()
                break
        answer = None if disconnected else self.check(scope, reader.peek)
        if answer is not None:
            await answer(scope, receive, send)
            return

        async def replay() -> Message:
            return buffered.popleft() if buffered else await receive()

        await self.app(scope, replay, send)
