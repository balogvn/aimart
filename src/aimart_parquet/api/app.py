"""The HTTP application: REST API + MCP Streamable HTTP + discovery, in one ASGI app.

Layering, outermost first:

    AccessLog -> RateLimit -> BodyLimit -> InternalError (typed 500 for any other exception)
      -> WholeBody (a POST once its body is here, large ones and paid calls a few at a time)
      -> FormPeek (upload form fields, read and replayed)
      -> x402 payment middleware (REST /v1 routes only)
      -> FastAPI routes | MCP app for whatever no route takes (/mcp, paid per tool via extension)

The x402 HTTP middleware is deliberately NOT in front of /mcp: initialize and tools/list must
stay free so directories and agents can discover the tools. MCP charges per tools/call instead.

A paid request's body is validated before the x402 middleware quotes a price (``_body_check``):
FastAPI only validates inside the route, after the 402, so an agent signed a payment for a
request that could only fail. After the schema, the body's ``precheck`` asks the service what
it would refuse from the body alone (``Service.check_input`` / ``check_query``). MCP does the
same through ``argument_checker``. The upload form's small fields are read for the same check
by ``FormPeekMiddleware`` (``_form_check``), which sits outside the payment middleware and
hands the file on to the route in pieces.

Those refusals are what agents asked for and could not get, so each one is counted in the
owner's demand report (``demand.py``): the names refused, and a refused format value, never
another value. The report is kept in ``AIMART_DEMAND_STATE_DIR`` when the deployment names one
(on Modal, the Volume), and saved by the lifespan.
"""

from __future__ import annotations

import contextlib
import email.message
import hmac
import json
import logging
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

import anyio
import anyio.to_thread
from fastapi import BackgroundTasks, FastAPI, File, Form, Query, Request, UploadFile
from fastapi import params as fastapi_params
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)
from fastapi.routing import APIRoute
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Send

from aimart_parquet import __version__
from aimart_parquet.api import discovery
from aimart_parquet.api.middleware import (
    FORM_TYPES,
    MAX_JSON_ITEMS,
    MCP_PATH,
    AccessLogMiddleware,
    BodyLimitMiddleware,
    FormPeek,
    FormPeekMiddleware,
    LongNumber,
    MessageLimit,
    RateLimitMiddleware,
    ScopeDefaultsMiddleware,
    WholeBodyMiddleware,
    places_for,
    text_refusal,
    whole_number,
)
from aimart_parquet.api.schemas import (
    ConvertBody,
    InspectBody,
    PortfolioBody,
    PreviewBody,
    QuantumCompressBody,
    QueryBody,
    VerifyBody,
)
from aimart_parquet.artifacts import ArtifactStore, build_store
from aimart_parquet.config import Settings, get_settings
from aimart_parquet.credit import credit_enabled, why_off
from aimart_parquet.credit.keys import bearer_key
from aimart_parquet.credit.page import missing_page, order_page
from aimart_parquet.credit.service import Credit, CreditOffer, CreditOrder, CreditStatus
from aimart_parquet.demand import (
    NOT_CHARGED,
    SAVE_INTERVAL_S,
    CapabilityAck,
    CapabilityRequest,
    DemandSignals,
    payment_outcome,
)
from aimart_parquet.engine.models import (
    OUTPUT_FORMAT_DESCRIPTION,
    OUTPUT_FORMATS,
    ConvertOptions,
    ConvertResult,
    ExportFormat,
    InspectResult,
    TabularResult,
    export_format,
)
from aimart_parquet.errors import (
    AimartError,
    ArtifactNotFound,
    InputTooLarge,
    InvalidRequest,
    MethodNotAllowed,
    shortened,
)
from aimart_parquet.logs import configure as configure_logging
from aimart_parquet.mcp.server import argument_checker, build_mcp, schema_checker
from aimart_parquet.payments.pricing import BY_KEY, active_operations, quantum_enabled
from aimart_parquet.provenance import Signer
from aimart_parquet.quantum.models import PortfolioResult, QuantumCompressResult
from aimart_parquet.service import Service, empty_upload, internal_error

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping

    from starlette.types import Scope

    from aimart_parquet.credit.moove import Moove
    from aimart_parquet.payments import Payments

log = logging.getLogger("aimart")

MCP_BODY_LIMIT = 16 * 1024 * 1024
JSON_BODY_LIMIT = 16 * 1024 * 1024
SWEEP_INTERVAL_S = 60
DEMAND_PATH = "/v1/demand"
MOOVE_PATH = "/v1/credit/moove"  # the webhook address to register at Moove


def _transport_security(settings: Settings) -> TransportSecuritySettings:
    host = urlsplit(settings.public_base_url).netloc
    hosts = {host, f"{host.split(':')[0]}:*", "localhost:*", "127.0.0.1:*", "[::1]:*"}
    origins = {settings.public_base_url, "http://localhost:*", "http://127.0.0.1:*"}
    return TransportSecuritySettings(allowed_hosts=sorted(hosts), allowed_origins=sorted(origins))


def _invalid_body(errors: Iterable[Mapping[str, Any]]) -> JSONResponse:
    """The one 400 for a body that fails validation, before payment or inside the route."""
    problems = [
        {
            "field": ".".join(str(p) for p in e.get("loc", ()) if p != "body"),
            "problem": shortened(str(e.get("msg"))),
        }
        for e in list(errors)[:20]
    ]
    err = InvalidRequest(
        "The request body is invalid.", hint="Fix the listed fields.", problems=problems
    )
    return JSONResponse(err.to_dict(), status_code=400)


def _wrong_method(method: str, allow: str, base_url: str, *, about: str = "") -> JSONResponse:
    """The 405 of an address that exists but takes another method: which one, and what to read.

    A paid route opened in a browser or by a crawler is a GET, and it was the bare 404 of a page
    that does not exist (254 times in a day, 2026-12-21). Not a 402: a GET cannot be paid for.
    """
    methods = sorted(allow.split(", "))  # a set in the router, so its order changes by process
    takes = " or ".join(methods)
    err = MethodNotAllowed(
        f"This address takes {takes}, not {method}.",
        # Not "how to call it is at": the free pages (/, /health, /llms.txt) are in neither.
        hint=f"{about or f'Send {takes} instead.'} The API is described at {base_url}/docs, and "
        f"for a program at {base_url}/openapi.json. Prices: {base_url}/pricing.",
    )
    return JSONResponse(
        err.to_dict(), status_code=err.http_status, headers={"Allow": ", ".join(methods)}
    )


def _mcp_entry(
    mcp_app: ASGIApp,
    base_url: str,
    unserved: Callable[[str, str], None] | None,
    by_credit: Callable[[Scope, str, dict[str, Any]], bool] | None,
) -> ASGIApp:
    """The MCP app, which takes a POST of its address (``MessageLimit``), and no other method.

    A client may GET the address to hear what a server says unasked. This one says nothing
    unasked: it keeps no session, and answers each call in plain JSON. The MCP specification has
    such a server answer 405, and its clients then carry on without the stream; the SDK opened
    one all the same, silent until the client or the host's time limit ended it.
    """
    posted = MessageLimit(mcp_app, unserved, by_credit)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        # rstrip: the MCP app's route also matches the address with a line break after it.
        if scope["type"] != "http" or scope["path"].rstrip("\n") != MCP_PATH:
            await mcp_app(scope, receive, send)
        elif scope["method"] == "POST":
            await posted(scope, receive, send)
        else:
            about = "It is an MCP server without an event stream: point an MCP client at it."
            refusal = _wrong_method(scope["method"], "POST", base_url, about=about)
            await refusal(scope, receive, send)

    return app


def _read_json(raw: bytes) -> tuple[Any, JSONResponse | None]:
    """A paid route's body read as JSON, or the refusal of one that cannot be, or that holds more
    text than any route takes (``text_refusal``)."""
    try:
        value = json.loads(raw, parse_int=whole_number)
    except json.JSONDecodeError as exc:
        return None, _invalid_body([{"loc": (exc.pos,), "msg": "JSON decode error"}])
    except RecursionError:
        # 200,000 '[' (400 KB, under the body limit) escaped as a bare 500.
        return None, _invalid_body([{"loc": (), "msg": "JSON nested too deeply"}])
    # Both used to be let through to the quote; paid, they were verified and then got
    # FastAPI's untyped 400 {"detail": "There was an error parsing the body"}.
    except UnicodeDecodeError:  # a latin-1 'café', say
        return None, _invalid_body([{"loc": (), "msg": "JSON body is not valid UTF-8"}])
    except LongNumber as exc:
        return None, _invalid_body([{"loc": (), "msg": str(exc)}])
    file = value.get("content_base64") if isinstance(value, dict) else None
    refusal = text_refusal(value, file=file)
    if refusal is None:
        return value, None
    error = InputTooLarge(refusal.message, hint=refusal.hint)
    return None, JSONResponse(error.to_dict(), status_code=error.http_status)


def _is_json(content_type: str) -> bool:
    message = email.message.Message()  # parsed exactly as FastAPI decides to read JSON
    message["content-type"] = content_type
    subtype = message.get_content_subtype()
    return message.get_content_maintype() == "application" and (
        subtype == "json" or subtype.endswith("+json")
    )


def _price_probe(raw: bytes) -> bool:
    """No input at all: how x402scan's crawler and `make smoke` ask a paid route for its price.
    Answering it 400 instead of 402 would silently drop the route from discovery."""
    return raw.strip() in {b"", b"{}"}


def _form_routes(app: FastAPI) -> dict[tuple[str, str], list[tuple[str, bool]]]:
    """(method, path) of every form route -> its required parts as (name, is a file)."""
    forms: dict[tuple[str, str], list[tuple[str, bool]]] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.body_field is None:
            continue
        body_params = route.dependant.body_params
        if not any(isinstance(p.field_info, fastapi_params.Form) for p in body_params):
            continue
        required = [
            (p.alias, isinstance(p.field_info, fastapi_params.File))
            for p in body_params
            if p.field_info.is_required()
        ]
        for method in route.methods or ():
            forms[(method, route.path)] = required
    return forms


# Where a refusal before the quote was decided, as the demand report counts it (demand.py).
_UPLOAD_FORM = f"form:POST {BY_KEY['convert_upload'].path}"


def _convert_options(options: str | None, *, demand: DemandSignals | None = None) -> ConvertOptions:
    """The upload form's ``options`` field, as the route parses it (and the check before it,
    which passes ``demand`` to count the option names and the format value it refuses)."""
    if options and sum(map(options.count, ",[{")) > MAX_JSON_ITEMS:  # as in any JSON body
        raise InputTooLarge(
            f"options holds more than {MAX_JSON_ITEMS:,} commas and brackets.",
            hint="An expected_schema of 2,000 columns, the most there are, holds about 12,000, "
            "and more only if their names do: shorten them or leave it out.",
        )
    try:
        return ConvertOptions.model_validate_json(options) if options else ConvertOptions()
    except ValidationError as exc:
        problems = exc.errors(include_url=False)  # listed once: pydantic lists every problem
        if demand is not None:
            demand.invalid_fields(_UPLOAD_FORM, problems, ConvertOptions, prefix=("options",))
        # Without the input: a field's whole value used to come back in the hint (100 KB of an
        # encoding name), and it can be the caller's data. The message says what ctx does.
        shown = [{k: p[k] for k in ("type", "loc", "msg")} for p in problems[:3]]
        raise InvalidRequest(
            "options is not valid ConvertOptions JSON.", hint=shortened(str(shown))
        ) from exc


def _output_format(
    value: str | None, *, demand: DemandSignals | None = None
) -> ExportFormat | None:
    """The upload form's ``output_format`` field, as the route parses it (and the check before
    it, which counts a refused value): plain text to FastAPI, so its values are checked here.
    Empty is omitted."""
    try:
        return export_format(value or None)
    except InvalidRequest:
        if demand is not None:
            demand.refused_value(_UPLOAD_FORM, "output_format", value, OUTPUT_FORMATS)
        raise


# The parts /v1/convert/upload reads. Any other was charged for and ignored: a probe that sent
# sheet= and output_format= as form fields (before output_format existed) settled and got the
# first sheet back as Parquet.
UPLOAD_PARTS = ("file", "options", "output_format")


def _undeclared(
    names: Iterable[str], *, demand: DemandSignals | None = None
) -> InvalidRequest | None:
    unknown = sorted(set(names) - set(UPLOAD_PARTS))
    if not unknown:
        return None
    if demand is not None:
        demand.unknown_arguments(_UPLOAD_FORM, unknown)
    shown = ", ".join(name[:64] for name in unknown[:10])
    return InvalidRequest(
        f"/v1/convert/upload does not take {shown}.",
        hint=f"Its form fields are: {', '.join(UPLOAD_PARTS)}; you were not charged.",
    )


def _upload_check(peek: FormPeek, demand: DemandSignals) -> None:
    """The upload route's form parts as it reads them: only the ones it declares, its
    ``output_format`` and ``options`` as it parses them, then what the reader of the upload's
    format (``options.format``, else what the start of its file and its filename make it)
    would refuse about them. Only what starts in the first 1 MiB is seen here (FormPeek): the
    route refuses the rest itself, after the verify, unpaid.

    Undeclared parts are refused only beside a ``file`` part. A form without one is how
    catalogs ask for the price (with a dummy file part of another name, as multipart needs a
    file), and its paid retry is refused for the missing file before the verify anyway.

    ``demand`` counts the names of undeclared parts and options, and a refused format value."""
    if "file" in peek.filenames or "file" in peek.files:
        refusal = _undeclared([*peek.fields, *peek.files, *peek.filenames], demand=demand)
        if refusal is not None:
            raise refusal
        # A text field sent as a file part (with a filename) reaches the route as an
        # UploadFile, which its Form(str) refuses after the verify: quoted and verified for a
        # call that could only fail (review 2026-11-30).
        as_files = sorted({"options", "output_format"} & {*peek.files, *peek.filenames})
        if as_files:
            one = len(as_files) == 1
            raise InvalidRequest(
                f"{' and '.join(as_files)} must be "
                f"{'a text field, not a file part' if one else 'text fields, not file parts'}.",
                hint=f"Send {'it as a plain form field' if one else 'them as plain form fields'}, "
                "without a filename; you were not charged.",
            )
    _output_format(peek.fields.get("output_format"), demand=demand)
    options = _convert_options(peek.fields.get("options"), demand=demand)
    Service.check_options(
        options,
        peek.starts.get("file"),
        peek.filenames.get("file"),
        whole="file" in peek.whole_files,
    )


# What a form route would refuse from its fields (to FastAPI they are plain strings), by path.
_FORM_CHECKS: dict[str, Callable[[FormPeek, DemandSignals], None]] = {
    BY_KEY["convert_upload"].path: _upload_check,
}


def _count_unserved(settings: Settings, demand: DemandSignals) -> Callable[[str, str], None]:
    """What counts a paid call refused before the payment middleware, or the MCP gate, saw it."""
    ops = active_operations(settings)
    sold = {f"rest:{op.route}" for op in ops} | {f"mcp:{op.tool}" for op in ops}

    def unserved(surface: str, reason: str) -> None:
        if surface in sold:  # else no route's or tool's, only as its caller wrote it
            demand.payment(surface, payment_outcome(NOT_CHARGED, reason))

    return unserved


def _by_credit(settings: Settings) -> Callable[[Scope, str, dict[str, Any]], bool]:
    """Whether a tool call is one to charge to prepaid credit, as the MCP gate will find it."""
    from aimart_parquet.payments.mcp_gate import credit_key_of  # noqa: PLC0415 - as below

    sold = {op.tool for op in active_operations(settings)}

    def by_credit(scope: Scope, tool: str, arguments: dict[str, Any]) -> bool:
        return tool in sold and credit_key_of(arguments, Request(scope).headers) is not None

    return by_credit


def _form_check(
    app: FastAPI, paying: Callable[[Scope], bool], demand: DemandSignals
) -> tuple[tuple[str, ...], Callable[[Scope, FormPeek], JSONResponse | None]]:
    """The form paths, and what their routes would refuse, decided from ``FormPeekMiddleware``.

    Without it every upload reached the payment middleware unread: invalid ``options`` or no
    ``file`` part was quoted (402), and the paid retry verified, before the route's 400. An
    invalid field, a malformed body or a finished file part with no bytes in it (as an empty
    ``content_base64`` is) is refused for anyone. A missing part only for a paid request whose
    whole body was read: an unpaid form without its file is how catalogs replay the advertised
    example to learn the price, so it still gets its 402.

    A paying request it refuses is counted in ``demand`` as not charged, as the payment
    middleware counts the JSON routes' refusals: this check runs before that middleware.
    """
    forms = _form_routes(app)

    def counted(scope: Scope, peek: FormPeek) -> JSONResponse | None:
        refused = check(scope, peek)
        if refused is not None and paying(scope):
            demand.payment(
                f"rest:{scope['method']} {scope['path']}",
                payment_outcome(NOT_CHARGED, "invalid_request"),
            )
        return refused

    def check(scope: Scope, peek: FormPeek) -> JSONResponse | None:
        if peek.error is not None:
            return _invalid_body([{"loc": (), "msg": peek.error}])
        field_check = _FORM_CHECKS.get(scope["path"])
        if field_check is not None:
            try:
                field_check(peek, demand)
            except AimartError as exc:
                return JSONResponse(exc.to_dict(), status_code=exc.http_status)
        parts = forms.get((scope["method"], scope["path"]), [])
        if any(is_file and name in peek.empty_files for name, is_file in parts):
            error = empty_upload()
            return JSONResponse(error.to_dict(), status_code=error.http_status)
        missing = [
            name for name, is_file in parts if name not in (peek.files if is_file else peek.fields)
        ]
        if missing and peek.complete and paying(scope):
            return _invalid_body({"loc": (name,), "msg": "Field required"} for name in missing)
        return None

    return tuple(sorted({path for method, path in forms if method == "POST"})), counted


def _body_check(
    app: FastAPI, service: Service
) -> Callable[[Request, bool], Awaitable[JSONResponse | None]]:
    """Validate a request body against its route's own model, before the payment middleware.

    The models come from the routes as declared, so this cannot drift from what the route will
    accept; the route still validates again, so this only ever rejects earlier what the route
    would reject anyway. Mirrors FastAPI's reading of the body (JSON only for a JSON or absent
    content type; an empty body is a missing one). An unpaid price probe is let through to its
    402. A form body is not read here: ``_form_check`` saw it already, before this middleware.
    A body that passes its schema is then ``precheck``-ed: what the service would refuse from
    the body alone (one input, a fetchable URL, a SELECT), as the same typed error.

    The demand report (``service.demand``) counts the names of fields refused in the body or
    in the query string, and a refused format value, never another field's value.
    """
    models: dict[tuple[str, str], type[BaseModel]] = {}
    forms = {key: [name for name, _ in parts] for key, parts in _form_routes(app).items()}
    # What each route reads from its body (or form), and where: the names a query string must
    # not carry. FastAPI drops a query parameter a route does not declare, so
    # POST /v1/convert?output_format=csv was quoted, settled and answered without its export
    # (review 2026-11-30); no paid route declares a query parameter.
    fields: dict[tuple[str, str], tuple[frozenset[str], str]] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.body_field is None:
            continue
        body_params = route.dependant.body_params
        for method in route.methods or ():
            key = (method, route.path)
            annotation = route.body_field.field_info.annotation
            if key in forms:
                fields[key] = (frozenset(p.alias for p in body_params), "form")
            elif (
                len(body_params) == 1
                and isinstance(annotation, type)
                and issubclass(annotation, BaseModel)
            ):
                models[key] = annotation
                names = {n for name, f in annotation.model_fields.items() for n in (name, f.alias)}
                fields[key] = (frozenset(n for n in names if n), "JSON body")

    async def check(request: Request, paying: bool) -> JSONResponse | None:
        key = (request.method, request.url.path)
        names, where = fields.get(key, (frozenset(), ""))
        misplaced = sorted(names.intersection(request.query_params))
        if misplaced:
            service.demand.unknown_arguments(
                f"query:{request.method} {request.url.path}", misplaced
            )
            shown = " and ".join(misplaced[:10])
            refusal = InvalidRequest(
                f"{request.url.path} reads {shown} from its {where}, not from the query string.",
                hint=f"Send {'it' if len(misplaced) == 1 else 'them'} in the {where}; you were "
                "not charged.",
            )
            return JSONResponse(refusal.to_dict(), status_code=refusal.http_status)
        if key in forms:
            if request.headers.get("content-type", "").startswith(FORM_TYPES):
                return None
            length = request.headers.get("content-length")
            if length is None:
                # Neither Content-Length nor chunked: HTTP/1.1 has no body (RFC 9112 6.3), as
                # in `curl -X POST <route>`. Treated as a large body, that probe got a 400.
                tiny = "transfer-encoding" not in request.headers
            else:
                tiny = length.isdigit() and int(length) <= 16  # never buffer a real upload here
            if not paying and tiny and _price_probe(await request.body()):
                return None
            return _invalid_body({"loc": (name,), "msg": "Field required"} for name in forms[key])
        model = models.get(key)
        if model is None:
            return None
        raw = await request.body()  # whole (WholeBodyMiddleware); Starlette replays it to the route
        if not paying and _price_probe(raw):
            return None
        if not raw:
            return _invalid_body([{"loc": (), "msg": "Field required"}])
        value: Any = raw
        declared = request.headers.get("content-type")
        if declared is None or _is_json(declared):
            value, unread = _read_json(raw)
            if unread is not None:
                return unread
        try:
            body = model.model_validate(value, from_attributes=True)
        except ValidationError as exc:
            # Listed once, for the 400 and the report: pydantic builds every problem, inputs
            # included, before one is read (a 13.9 MB body of 1,000,000 undeclared fields: 676
            # ms, on the event loop; the report used to list them again, 590 ms more).
            problems = cast("list[Mapping[str, Any]]", exc.errors(include_url=False))
            service.demand.invalid_fields(
                f"rest:{request.method} {request.url.path}", problems, model
            )
            return _invalid_body(problems)
        if isinstance(body, Prechecked):
            try:
                body.precheck(service)
            except AimartError as exc:
                return JSONResponse(exc.to_dict(), status_code=exc.http_status)
        return None

    return check


@runtime_checkable
class Prechecked(Protocol):
    """A paid body that can say, from itself alone, what the service would refuse."""

    def precheck(self, service: Service) -> None: ...


class InternalErrorMiddleware:
    """Any exception that is not an ``AimartError`` becomes the typed 500, never a bare one.

    Such an exception used to reach the server as "Internal Server Error", with no code or
    hint, on paid routes too. It is raised inside the payment middleware, which therefore never
    settles it, and inside BodyLimit, whose 413 still wins for an oversized body. The text can
    carry server paths or the caller's data: only its type goes out (``internal_error``).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracked(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, tracked)
        except Exception as exc:  # noqa: BLE001 - the backstop: every other error is typed
            error = internal_error(exc, path=scope.get("path"))
            if started:  # too late for a status: end the response, as the server would
                return
            await JSONResponse(error.to_dict(), status_code=error.http_status)(scope, receive, send)


def _credit_routes(app: FastAPI, credit: Credit, settings: Settings) -> None:
    """Prepaid credit (``credit/``): buying it, what is left, the page a person reads before
    paying, and the address Moove's webhooks come to. On REST the key is a bearer token."""
    free: dict[str, Any] = {"security": []}
    private = {"Cache-Control": "no-store"}  # these answers hold the key

    @app.post(
        "/v1/credit",
        summary="Buy prepaid credit, for agents that cannot sign x402 payments (free to call)",
        description="Opens a page where a person pays once, through a Moove payment link, and "
        "returns it with a secret `credit_key`. Send that key as `Authorization: Bearer "
        "<credit_key>` with each paid call instead of an x402 payment: the price is taken from "
        "the credit, only when the call succeeds. Sent here, it adds to the same credit.",
        openapi_extra=free,
    )
    async def buy_credit(body: CreditOrder, request: Request, response: Response) -> CreditOffer:
        response.headers.update(private)
        return await credit.buy(
            body.amount_usd, key=bearer_key(request.headers), caller=credit.caller(request)
        )

    @app.get(
        "/v1/credit",
        summary="What is left of prepaid credit (free)",
        description="Send the key as `Authorization: Bearer <credit_key>`.",
        openapi_extra=free,
    )
    async def check_credit(request: Request, response: Response) -> CreditStatus:
        response.headers.update(private)
        return await credit.check(bearer_key(request.headers) or "")

    @app.get("/credit/{order_id}", include_in_schema=False, response_class=HTMLResponse)
    async def credit_page(order_id: str) -> HTMLResponse:
        order = await credit.order(order_id)
        if order is None:
            html, headers = missing_page(settings)
            return HTMLResponse(html, status_code=404, headers=headers)
        html, headers = order_page(settings, order, credit.now())
        return HTMLResponse(html, headers=headers)

    @app.post(MOOVE_PATH, include_in_schema=False)
    async def moove_webhook(request: Request, afterwards: BackgroundTasks) -> dict[str, bool]:
        raw = await request.body()  # as it came: Moove signs the bytes, not the JSON in them
        headers = request.headers
        if not await credit.hear(
            raw, headers.get("moove-signature"), headers.get("moove-timestamp")
        ):
            raise InvalidRequest("Moove did not sign this in the last 5 minutes.")
        afterwards.add_task(credit.work)
        return {"received": True}


def create_app(
    settings: Settings | None = None,
    *,
    payments: Payments | Literal[False] | None = None,
    moove: Moove | None = None,
) -> FastAPI:
    """Build the app. ``payments=None`` builds them from settings, ``False`` disables them.
    ``moove`` replaces the client of Moove's API, where the settings turn prepaid credit on."""
    settings = settings or get_settings()
    configure_logging(settings.log_level, json_logs=settings.log_json)
    store = build_store(settings)
    signer = Signer.from_b64(
        settings.signing_key_mldsa.get_secret_value() if settings.signing_key_mldsa else None
    )
    # Kept on disk only where the deployment says the folder outlives the instance (Modal's
    # Volume, from RUNTIME_ENV), so a deploy no longer empties the report. The store's type
    # cannot tell: Cloud Run's local disk is the instance's memory, with a bucket or without.
    demand = DemandSignals(settings.demand_state_dir)
    service = Service(settings, store, local_mode=False, signer=signer, demand=demand)

    def paid(key: str) -> dict[str, Any]:
        """OpenAPI x-payment-info: how x402scan and agents learn the price from the schema."""
        price = BY_KEY[key].price(settings).removeprefix("$")
        return {
            "x-payment-info": {
                "price": {"mode": "fixed", "currency": "USD", "amount": price},
                "protocols": [{"x402": {"version": 2}}],
            },
            "responses": {
                "402": {"description": "Payment Required: see the PAYMENT-REQUIRED header."}
            },
        }

    free: dict[str, Any] = {"security": []}

    pay: Payments | None = None
    if payments is None and settings.payments_enabled:
        from aimart_parquet.payments import Payments as _Payments  # noqa: PLC0415 - x402 is heavy; skip when unpaid

        pay = _Payments.from_settings(settings)
    elif payments:
        pay = payments

    credit: Credit | None = None
    if pay is not None and credit_enabled(settings):
        credit = Credit.from_settings(settings, store=store, demand=demand, moove=moove)
    elif (reason := why_off(settings)) is not None:
        log.error("prepaid credit is configured in part, so it is off", extra={"reason": reason})

    gate = pay.mcp_extension(store=store, demand=demand, credit=credit) if pay else None
    mcp = build_mcp(
        service, settings, local_mode=False, extensions=[gate] if gate else [], credit=credit
    )
    if gate is not None:
        gate.check_arguments = argument_checker(mcp, service)
        gate.check_free = schema_checker(mcp)
    mcp_app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=_transport_security(settings),
        max_request_body_size=MCP_BODY_LIMIT,
    )

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            async with mcp.session_manager.run(), anyio.create_task_group() as tg:
                tg.start_soon(_sweeper, store)
                if demand.persistent:
                    tg.start_soon(_demand_saver, demand)
                if credit is not None:
                    tg.start_soon(credit.run)
                log.info(
                    "started",
                    extra={
                        "version": __version__,
                        "network_mode": settings.network_mode.value,
                        "payments": bool(pay),
                        "base_url": settings.public_base_url,
                    },
                )
                yield
                tg.cancel_scope.cancel()
        finally:
            demand.flush()  # what this container counted last, before a deploy replaces it
        if credit is not None:
            await credit.aclose()
        if pay is not None:
            await pay.aclose()

    app = FastAPI(
        title=settings.service_name,
        version=__version__,
        summary="Messy data in, clean Parquet out. Paid per call by AI agents via x402.",
        description=discovery.DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
        # x402's SDK quotes "/v1/convert/" as it does "/v1/convert". A redirect to the second is
        # below 400, so a paid call to the first would be settled for a 307 and nothing else.
        redirect_slashes=False,
    )
    app.state.settings = settings
    app.state.service = service
    app.state.payments = pay
    app.state.credit = credit
    app.openapi = _openapi_with_guidance(app, settings)  # type: ignore[method-assign]

    # ------------------------------------------------------------------ errors
    @app.exception_handler(AimartError)
    async def _aimart_error(_: Request, exc: AimartError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=exc.http_status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _invalid_body(exc.errors())

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 405 and exc.headers:  # the router's: a route, but not this method
            # The route, not the path's text: the router's "$" also matches "/v1/demand%0A".
            if getattr(request.scope.get("route"), "path", None) != DEMAND_PATH:
                return _wrong_method(request.method, exc.headers["Allow"], settings.public_base_url)
            exc = HTTPException(status_code=404)  # as a GET without the token: not advertised
        if exc.status_code != 400:
            return await http_exception_handler(request, exc)
        # A body the framework could not parse: Starlette's form parser past one of its limits,
        # or FastAPI's "There was an error parsing the body". It came as {"detail": ...} with no
        # code or hint; FormPeek refuses what it can before the quote, this types the rest.
        return _invalid_body([{"loc": (), "msg": str(exc.detail)}])

    # ------------------------------------------------------------------ free routes
    networks = pay.networks() if pay else []

    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, Any]:
        return discovery.service_index(settings)

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # Free, so `security: []`: without it x402scan probed /pricing for a 402 and listed it as a
    # failed endpoint when the service was registered there (2026-11-16).
    @app.get("/pricing", summary="Per-call prices (free)", openapi_extra=free)
    async def pricing() -> dict[str, Any]:
        return discovery.pricing(settings, networks)

    @app.get("/llms.txt", include_in_schema=False, response_class=PlainTextResponse)
    async def llms() -> str:
        return discovery.llms_txt(settings)

    # For crawlers that asked for them and got a 404 (tests/integration/test_crawler_files.py).
    # /.well-known/agent-card.json stays a 404: an A2A Agent Card's interfaces must speak A2A.
    @app.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
    async def robots() -> str:
        return discovery.robots_txt(settings)

    @app.get("/.well-known/glama.json", include_in_schema=False)
    async def glama() -> dict[str, Any]:
        return discovery.GLAMA_JSON

    @app.get("/.well-known/x402", include_in_schema=False)
    async def well_known_x402() -> dict[str, Any]:
        return pay.discovery_document() if pay else {"x402Version": 2, "resources": []}

    @app.get("/.well-known/mcp/server-card.json", include_in_schema=False)
    async def server_card() -> dict[str, Any]:
        return discovery.mcp_server_card(settings)

    @app.get(
        "/.well-known/aimart-signing-key",
        summary="Post-quantum (ML-DSA-65) public key for artifact provenance (free)",
        openapi_extra=free,
    )
    async def signing_key() -> dict[str, Any]:
        return signer.public_document(settings.public_base_url)

    @app.post(
        "/v1/verify", summary="Verify an artifact's provenance signature (free)", openapi_extra=free
    )
    async def verify(body: VerifyBody) -> dict[str, Any]:
        return await service.verify_provenance(
            body.manifest, body.signature, artifact_id=body.artifact_id
        )

    @app.get(
        "/v1/artifacts/{artifact_id}/{filename}",
        summary="Download a converted file: the Parquet or its export (free, signed link)",
        response_class=FileResponse,
        openapi_extra=free,
    )
    async def download(
        artifact_id: str,
        filename: str,
        exp: Annotated[int, Query()],
        sig: Annotated[str, Query(max_length=64)],
    ) -> FileResponse:
        if not store.verify(artifact_id, exp, sig):
            raise ArtifactNotFound(
                "This download link is invalid or has expired.", hint="Convert the file again."
            )
        art, path = store.get(artifact_id)
        # The record's type: a convert's export is served as CSV, JSON, xlsx; nosniff keeps a
        # browser from reading a caller's text as HTML.
        return FileResponse(
            path,
            media_type=art.media_type,
            filename=art.filename,
            headers={"X-Content-Type-Options": "nosniff"},
        )

    # ------------------------------------------------------------------ paid routes
    @app.post(
        "/v1/convert",
        summary="Convert a file (URL or base64) to Parquet, and on request CSV, JSON, Excel or "
        "Markdown",
        response_model=ConvertResult,
        openapi_extra=paid("convert"),
    )
    async def convert(body: ConvertBody) -> ConvertResult:
        return await service.convert(body.source(), body.options, output_format=body.output_format)

    @app.post(
        "/v1/convert/upload",
        summary="Convert an uploaded file to Parquet, and on request CSV, JSON, Excel or Markdown",
        response_model=ConvertResult,
        openapi_extra=paid("convert_upload"),
    )
    async def convert_upload(
        request: Request,
        file: Annotated[UploadFile, File(description="The data file.")],
        options: Annotated[str | None, Form(description="ConvertOptions as a JSON string.")] = None,
        output_format: Annotated[
            str | None,
            Form(
                description=f"{OUTPUT_FORMAT_DESCRIPTION} Send it before the file: only the "
                "fields in the first 1 MiB of the form are checked before the price is quoted."
            ),
        ] = None,
    ) -> ConvertResult:
        # A part FormPeek did not see (after 1 MiB of file) is refused here, after the verify
        # and unpaid; FastAPI has parsed the whole form by now.
        refusal = _undeclared((await request.form()).keys())
        if refusal is not None:
            raise refusal
        fmt = _output_format(output_format)
        return await service.convert_upload(
            file.read, file.filename, _convert_options(options), output_format=fmt
        )

    @app.post(
        "/v1/inspect",
        summary="Describe a Parquet file without reading rows",
        response_model=InspectResult,
        openapi_extra=paid("inspect"),
    )
    async def inspect(body: InspectBody) -> InspectResult:
        return await service.inspect(body.source())

    @app.post(
        "/v1/preview",
        summary="Return a slice of Parquet rows",
        response_model=TabularResult,
        openapi_extra=paid("preview"),
    )
    async def preview(body: PreviewBody) -> TabularResult:
        return await service.preview(
            body.source(),
            columns=body.columns,
            offset=body.offset,
            limit=body.limit,
            fmt=body.format,
        )

    @app.post(
        "/v1/query",
        summary="Run one read-only SQL SELECT over a Parquet file",
        response_model=TabularResult,
        openapi_extra=paid("query"),
    )
    async def query(body: QueryBody) -> TabularResult:
        return await service.query(
            body.table_sources(), body.sql, limit=body.limit, fmt=body.format
        )

    @app.post(
        "/v1/feedback",
        summary="Tell us what you needed and would pay for (free)",
        openapi_extra=free,
    )
    async def feedback(body: CapabilityRequest) -> CapabilityAck:
        return demand.capability_request(body)

    @app.get(DEMAND_PATH, include_in_schema=False)
    async def demand_report(request: Request) -> dict[str, Any]:
        token = settings.admin_token.get_secret_value() if settings.admin_token else ""
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        # Off unless a token is configured; constant-time compare; 404 either way on failure,
        # so the endpoint's existence is not advertised.
        if not token or not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=404, detail="Not Found")
        return demand.snapshot()

    if credit is not None:
        _credit_routes(app, credit, settings)

    if quantum_enabled(settings):  # keep in step with pricing.active_operations()

        @app.post(
            "/v1/quantum/compress",
            summary="Premium: quantum-kernel PCA with a classical PCA baseline (simulated)",
            response_model=QuantumCompressResult,
            openapi_extra=paid("quantum_compress"),
        )
        async def quantum_compress(body: QuantumCompressBody) -> QuantumCompressResult:
            return await service.quantum_compress(body.source(), body.options)

        @app.post(
            "/v1/quantum/portfolio",
            summary="Premium: QAOA portfolio selection verified by an exact classical solver (simulated)",
            response_model=PortfolioResult,
            openapi_extra=paid("quantum_portfolio"),
        )
        async def quantum_portfolio(body: PortfolioBody) -> PortfolioResult:
            return await service.quantum_portfolio(body.source(), body.options)

    # After every paid route: _body_check and _form_check read app.routes here. One declared later
    # is served and paywalled, but quoted for a body that can only fail.
    paying: Callable[[Scope], bool] | None = None
    unserved: Callable[[str, str], None] | None = None
    form_paths: tuple[str, ...] = ()
    if pay is not None:
        unserved = _count_unserved(settings, demand)
        from aimart_parquet.payments import carries_payment  # noqa: PLC0415 - loaded with pay

        def paying(scope: Scope) -> bool:
            request = Request(scope)
            # Over MCP a key comes with each message of a connection, whatever it asks:
            # MessageLimit tells which of them it pays for.
            keyed = credit is not None and scope["path"] != MCP_PATH
            return carries_payment(request) or (keyed and bearer_key(request.headers) is not None)

        app.middleware("http")(
            pay.http_middleware(
                prevalidate=_body_check(app, service), store=store, demand=demand, credit=credit
            )
        )
        form_paths, form_check = _form_check(app, paying, demand)
        # Added after the payment middleware, so it runs before it (and inside BodyLimit).
        app.add_middleware(FormPeekMiddleware, paths=form_paths, check=form_check)

    # What no route takes: /mcp, and a 404 for the rest. It was a mount at "/", which matches
    # every path in full, so a route asked for with the wrong method was that 404 too, and the
    # router never got to its 405.
    by_credit = _by_credit(settings) if credit is not None else None
    app.router.default = _mcp_entry(mcp_app, settings.public_base_url, unserved, by_credit)

    # Inside BodyLimit, whose 413 needs no whole body.
    app.add_middleware(
        WholeBodyMiddleware,
        places=places_for(settings.max_concurrent_jobs),
        paying=paying,
        quoted_forms=form_paths,
        unserved=unserved,
    )
    app.add_middleware(InternalErrorMiddleware)
    app.add_middleware(
        BodyLimitMiddleware,
        default_limit=JSON_BODY_LIMIT,
        upload_limit=settings.max_input_bytes + 1024 * 1024,
        upload_paths=("/v1/convert/upload",),
        small_paths=("/v1/verify", "/v1/feedback", "/v1/credit"),
    )
    app.add_middleware(
        RateLimitMiddleware,
        per_minute=settings.rate_limit_per_minute,
        trust_forwarded_for=settings.trust_forwarded_for,
        trusted_hops=settings.trusted_proxy_hops,
    )
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(ScopeDefaultsMiddleware)  # outermost: before anything reads the scope
    return app


def _openapi_with_guidance(app: FastAPI, settings: Settings) -> Callable[[], dict[str, Any]]:
    """The OpenAPI document with the hints x402 indexes read for agents.

    x402scan, x402gle and other tools built on the agentcash discovery profile read
    `info.x-guidance` (what the API is for, in a line) and `x-agentcash-guidance.llmsTxtUrl`
    (where the longer guide is) from /openapi.json.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = build()
            schema["info"]["x-guidance"] = discovery.GUIDANCE
            schema["x-agentcash-guidance"] = {"llmsTxtUrl": f"{settings.public_base_url}/llms.txt"}
            app.openapi_schema = schema
        return app.openapi_schema

    return openapi


async def _demand_saver(demand: DemandSignals) -> None:
    """Save the demand report while it changes, at most every ``SAVE_INTERVAL_S``: a container
    that stops without its shutdown (killed for memory, a host failure) loses only those
    seconds, and the request path never waits on the file."""
    while True:
        await anyio.sleep(SAVE_INTERVAL_S)
        await anyio.to_thread.run_sync(demand.flush)


async def _sweeper(store: ArtifactStore) -> None:
    """Delete expired artifacts when the service starts, then once a minute.

    The first sweep does not wait: a host that stops an idle instance (Modal, 60 s after the last
    request) may never let a sweep that sleeps a minute first run, and where outputs are on
    storage that outlives the instance (Modal's Volume) an expired file would then stay stored,
    unreachable but not deleted, until a busier day.
    """
    while True:
        try:
            removed = await anyio.to_thread.run_sync(store.sweep)
            if removed:
                log.info("artifacts swept", extra={"removed": removed})
        except Exception:  # the sweeper must outlive any single bad directory
            log.exception("artifact sweep failed")
        await anyio.sleep(SWEEP_INTERVAL_S)
