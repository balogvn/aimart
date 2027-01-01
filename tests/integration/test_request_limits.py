"""What one request may hold, and how much of an answer an error may be.

A body is counted while it arrives (``BodyLimitMiddleware``), so one over a limit is a 413 that
nothing has read as JSON, quoted or charged for, over REST and MCP alike. The limits are well above
what a call needs: a convert that names 2,000 columns, with every property of each, is quoted.
"""

from __future__ import annotations

import ast
import base64
import json
import random
from typing import TYPE_CHECKING, Any

import anyio
import pytest
from mcp import MCPError

import aimart_testkit as kit
from aimart_parquet import errors
from aimart_parquet.api.app import JSON_BODY_LIMIT
from aimart_parquet.api.middleware import (
    MAX_ENVELOPE,
    MAX_ENVELOPE_VALUES,
    MAX_INT_DIGITS,
    MAX_JSON_ITEMS,
    MAX_NAME,
    MAX_TEXT,
    SMALL_BODY_LIMIT,
    BodyLimitMiddleware,
    MessageLimit,
    _ItemCounter,
)
from aimart_parquet.api.schemas import ConvertBody
from aimart_parquet.demand import CapabilityRequest
from aimart_parquet.mcp.server import argument_checker, build_mcp, schema_checker
from aimart_parquet.provenance import Signer, build_manifest, verify

if TYPE_CHECKING:
    import httpx
    from starlette.types import Message, Receive, Scope, Send

pytestmark = pytest.mark.anyio

URL = "https://example.com/a.csv"
JSON = {"content-type": "application/json"}
MCP = {**JSON, "accept": "application/json, text/event-stream"}
PAID = ("/v1/convert", "/v1/inspect", "/v1/preview", "/v1/query")
SMALL = ("/v1/verify", "/v1/feedback")
ASCII_ESCAPES = {",": r"\u002c", "[": r"\u005B", "{": r"\u007b"}


def columns(name: str = "column {}") -> list[dict[str, Any]]:
    """As many columns as expected_schema takes, each with every property it has."""
    whole = {"type": "decimal", "nullable": False, "precision": 18, "scale": 2}
    return [{"name": name.format(i), **whole} for i in range(2000)]


def listed(count: int) -> str:
    """A JSON list that holds exactly ``count`` commas and brackets."""
    return "[" + ",".join(["0"] * count) + "]"


def tool_call(name: str, arguments: str, *, beside: str = "", around: str = "") -> bytes:
    """A tool call as it is sent; ``beside`` more of its params, ``around`` more of the message."""
    params = f'{{"name":"{name}","arguments":{arguments}{beside}}}'
    message = f'"jsonrpc":"2.0","id":1,"method":"tools/call","params":{params}{around}'
    return f"{{{message}}}".encode()


async def signed(h: kit.AppHarness, path: str) -> dict[str, str]:
    """The header that pays for one call of ``path``."""
    from x402 import parse_payment_required

    quote = await h.http.post(path, json={})
    required = parse_payment_required(base64.b64decode(quote.headers["payment-required"]))
    payload = await kit.paying_client().create_payment_payload(required)
    return {"payment-signature": kit.b64(payload.model_dump_json(by_alias=True).encode())}


def refused(
    r: httpx.Response,
    message: str,
    *,
    status: int = 413,
    code: str = "input_too_large",
    rpc: int = -32600,
) -> dict[str, Any]:
    """The error of a refused body. Over MCP it is the data of a JSON-RPC error, whose text says
    it all."""
    assert r.status_code == status, r.text[:300]
    assert "payment-required" not in r.headers
    body = r.json()
    error: dict[str, Any] = body["error"]
    if r.request.url.path == "/mcp":
        assert (body["jsonrpc"], body["id"], error["code"]) == ("2.0", None, rpc)
        assert error["message"] == f"{error['data']['message']} {error['data']['hint']}"
        error = error["data"]
    assert error["code"] == code
    assert error["message"] == message
    return error


TOO_MANY = f"Request body holds more than {MAX_JSON_ITEMS:,} commas and brackets."
LONG_NAME = f"Request body holds a name longer than {MAX_NAME} characters."
TOO_MUCH_TEXT = (
    f"Request body holds more than {MAX_TEXT // 2**20} MB of text beside content_base64."
)
BESIDE_ARGUMENTS = (
    f"Request body holds more than {MAX_ENVELOPE // 1024} KB of text, or {MAX_ENVELOPE_VALUES:,} "
    "values, beside a tool's arguments."
)


# ------------------------------------------------------------------------------ how much it holds
@pytest.mark.parametrize("name", ["column {}", "Revenue, net, [USD] {}"], ids=["plain", "awkward"])
async def test_a_convert_that_names_every_column_gets_its_price(
    name: str, paid_app: kit.AppHarness
) -> None:
    options = {"expected_schema": columns(name), "null_values": ["n/a"] * 50}
    body = {"url": URL, "filename": "a.csv", "options": options, "output_format": "csv"}
    ConvertBody.model_validate(body)
    r = await paid_app.http.post("/v1/convert", json=body)
    assert r.status_code == 402, r.text[:300]
    async with kit.mcp_over_http(paid_app.app) as client:
        result = await client.call_tool("convert_to_parquet", {"url": URL, "options": options})
    assert "accepts" in (result.structured_content or {})


@pytest.mark.parametrize("path", PAID)
async def test_a_body_with_more_in_it_is_refused_unquoted(
    path: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    most = '{"a":' + listed(MAX_JSON_ITEMS - 1) + "}"
    assert sum(most.count(c) for c in ",[{") == MAX_JSON_ITEMS
    r = await paid_app.http.post(path, content=most, headers=JSON)
    assert r.status_code == 400, r.text[:300]  # read, and refused for its field
    unreadable = {"payment-signature": "e30="}
    for payment in ({}, unreadable, await signed(paid_app, path)):
        with anyio.fail_after(10):  # nobody is left waiting for more of the body
            r = await paid_app.http.post(
                path, content=most.replace("0]", "0,0]"), headers={**JSON, **payment}
            )
        hint = refused(r, TOO_MANY)["hint"]
        assert "content_base64" in hint
        assert "expected_schema" in hint  # which holds commas too, in its names
    assert facilitator.verified == []
    assert facilitator.settled == []


async def test_an_mcp_client_shows_why_its_message_was_refused(paid_app: kit.AppHarness) -> None:
    """All it shows of an answer with a status of 400 or more is a JSON-RPC error's text."""
    csv = "id,name\n" + "1,ab\n" * MAX_JSON_ITEMS  # a file sent as it is, not as base64
    calls = [
        (TOO_MANY, {"content_base64": csv, "filename": "a.csv"}),
        (LONG_NAME, {"n" * (MAX_NAME + 1): 1}),
        (TOO_MUCH_TEXT, {"content": "x" * MAX_TEXT}),
    ]
    async with kit.mcp_over_http(paid_app.app) as client:
        for reason, arguments in calls:
            with pytest.raises(MCPError) as shown:
                await client.call_tool("convert_to_parquet", arguments)
            assert str(shown.value).startswith(f"{reason} "), reason
        assert (await client.list_tools()).tools  # and the next message is answered


@pytest.mark.parametrize("path", [*PAID, "/mcp"])
async def test_a_body_cut_short_is_answered_and_costs_nothing(
    path: str,
    paid_app: kit.AppHarness,
    facilitator: kit.FakeFacilitator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A client that leaves before its body has come whole, here at a point where what has come
    could be read as a paid call. Nobody hears the answer, but without one the payment would be
    checked next, or the log would show a fault of the service."""
    if path == "/mcp":
        async with kit.mcp_over_http(paid_app.app) as client:
            quote = await client.call_tool("inspect_parquet", {"url": URL})
        meta = await kit.mcp_payment_meta(kit.paying_client(), quote.structured_content or {})
        come = tool_call(
            "inspect_parquet", json.dumps({"url": URL}), beside=f',"_meta":{json.dumps(meta)}'
        )
        headers = MCP
    else:
        sql = {"sql": "SELECT 1"} if path == "/v1/query" else {}
        come = json.dumps({"url": URL, **sql}).encode()
        headers = {**JSON, **await signed(paid_app, path)}
    messages: list[Message] = [
        {"type": "http.disconnect"},
        {"type": "http.request", "body": come, "more_body": True},
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return messages.pop() if len(messages) > 1 else messages[0]

    async def send(message: Message) -> None:
        sent.append(message)

    raw = [(k.encode(), v.encode()) for k, v in {**headers, "host": "test"}.items()]
    scope = {"type": "http", "method": "POST", "path": path, "raw_path": path.encode()}
    scope |= {"query_string": b"", "headers": raw, "scheme": "http", "http_version": "1.1"}
    scope |= {"client": ("127.0.0.1", 1), "server": ("test", 80), "root_path": ""}
    with anyio.fail_after(10), caplog.at_level("INFO"):
        await paid_app.app({**scope, "asgi": {"version": "3.0"}}, receive, send)
    assert sent[0]["status"] == 400, sent
    assert b"did not arrive whole" in sent[1]["body"]
    assert (facilitator.verified, facilitator.settled) == ([], [])
    assert "internal error" not in caplog.text


async def test_who_reads_on_after_a_refusal_hears_that_nothing_more_comes() -> None:
    """A body that came whole in one piece is followed by nothing: waiting for it never ends."""
    pieces: list[Message] = [{"type": "http.request", "body": b"x" * 11, "more_body": False}]
    heard: list[str] = []
    sent: list[Message] = []

    async def reads_on(scope: Scope, receive: Receive, send: Send) -> None:
        heard.extend([(await receive())["type"] for _ in range(3)])

    async def once() -> Message:
        if not pieces:
            await anyio.sleep_forever()
        return pieces.pop()

    async def send(message: Message) -> None:
        sent.append(message)

    app = BodyLimitMiddleware(reads_on, default_limit=10, upload_limit=10, upload_paths=())
    with anyio.fail_after(5):
        await app({"type": "http", "path": "/", "headers": []}, once, send)
    assert heard == ["http.disconnect"] * 3
    assert sent[0]["status"] == 413


@pytest.mark.parametrize("tool", ["convert_to_parquet", "query_parquet", "request_capability"])
@pytest.mark.parametrize("as_text", [False, True], ids=["list", "text"])
async def test_a_tool_call_is_counted_the_same(
    tool: str, as_text: bool, paid_app: kit.AppHarness
) -> None:
    """A list may also come as a string of JSON, which the SDK reads as the list it holds."""
    value = listed(MAX_JSON_ITEMS)
    if as_text:
        value = json.dumps(value)
        for character, escape in ASCII_ESCAPES.items():
            value = value.replace(character, escape)
    r = await paid_app.http.post(
        "/mcp", content=tool_call(tool, f'{{"tables":{value}}}'), headers=MCP
    )
    refused(r, TOO_MANY)


async def test_a_file_in_the_body_counts_for_nothing(paid_app: kit.AppHarness) -> None:
    csv = b"a,b\n" + b"1,2\n" * 200_000
    r = await paid_app.http.post(
        "/v1/convert", json={"content_base64": kit.b64(csv), "filename": "a.csv"}
    )
    assert r.status_code == 402, r.text[:300]
    paid = await paid_app.http.post("/v1/convert/upload", files={"file": ("a.csv", csv)})
    assert paid.status_code == 402, paid.text[:300]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be", "utf-32-le"])
def test_a_body_in_another_encoding_is_counted_too(encoding: str) -> None:
    """json.loads tells UTF-16 and UTF-32 apart from UTF-8 by itself, so a client may send them."""
    text = r'{"a":[1,2,"\u002c\u005B"],"b":"{\u007b"}'
    counter = _ItemCounter()
    counter.feed(text.encode(encoding))
    assert counter.items == 9


def test_the_count_does_not_depend_on_how_a_body_is_cut() -> None:
    text = r'{"a":[1,2,"\u002c\u002C\u005b\u005B\u007b\u007B é \u007d \\u002c \u00"],"b":{}}'
    body = text.encode() * 40
    plain = sum(body.count(c) for c in (b",", b"[", b"{"))
    escapes = sum(body.lower().count(e) for e in (rb"\u002c", rb"\u005b", rb"\u007b"))
    assert (plain, escapes) == (6 * 40, 7 * 40)
    cut = random.Random(7)
    for longest in (1, 2, 5, 6, 7, 64, len(body)):
        counter = _ItemCounter()
        at = 0
        while at < len(body):
            step = cut.randint(1, longest)
            counter.feed(body[at : at + step])
            at += step
        assert counter.items == plain + escapes, longest


# ------------------------------------------------------------------------------ names and texts
def named(length: int, value: str = "1") -> str:
    return f'{{"{"n" * length}":{value}}}'


@pytest.mark.parametrize("path", PAID)
async def test_a_name_has_a_most_length(
    path: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    for deeper in ("{}", '{{"options":[{}]}}', '{{"tables":{{"t":{}}}}}'):
        most, more = (deeper.format(named(n)) for n in (MAX_NAME, MAX_NAME + 1))
        r = await paid_app.http.post(path, content=most, headers=JSON)
        assert r.status_code == 400, r.text[:300]  # read, and refused for its field
        for payment in ({}, await signed(paid_app, path)):
            r = await paid_app.http.post(path, content=more, headers={**JSON, **payment})
            assert "63" in refused(r, LONG_NAME)["hint"]
    assert facilitator.verified == []


async def test_a_name_in_a_tool_call_has_the_same_most_length(paid_app: kit.AppHarness) -> None:
    def calls(name: str) -> dict[str, bytes]:
        return {
            "an argument": tool_call("query_parquet", name),
            "inside one": tool_call("query_parquet", f'{{"tables":{{"t":[{name}]}}}}'),
            "inside one sent as text": tool_call(
                "query_parquet", f'{{"tables":{json.dumps(" [" + name + "]")}}}'
            ),
            "beside the arguments": tool_call("query_parquet", "{}", beside=f',"_meta":{name}'),
            "around the call": tool_call("query_parquet", "{}", around=f',"more":{name}'),
            "in another message": f'{{"jsonrpc":"2.0","id":1,"method":"ping","params":{name}}}'.encode(),
        }

    for where, content in calls(named(MAX_NAME)).items():
        r = await paid_app.http.post("/mcp", content=content, headers=MCP)
        assert r.status_code != 413, where
    for content in calls(named(MAX_NAME + 1)).values():
        refused(await paid_app.http.post("/mcp", content=content, headers=MCP), LONG_NAME)


@pytest.mark.parametrize("path", PAID)
async def test_the_texts_beside_a_file_have_a_most_length(
    path: str, paid_app: kit.AppHarness
) -> None:
    def body(text: int) -> dict[str, str]:  # its names count too
        return {
            "x": "é" * (text - len("x" + "content_base64")),
            "content_base64": "A" * 3 * MAX_TEXT,
        }

    r = await paid_app.http.post(path, json=body(MAX_TEXT))
    assert r.status_code == 400, r.text[:300]
    r = await paid_app.http.post(path, json=body(MAX_TEXT + 1))
    hint = refused(r, TOO_MUCH_TEXT)["hint"]
    assert "top-level content_base64" in hint
    assert "expected_schema" in hint


async def test_the_texts_of_a_tool_call_have_a_most_length(paid_app: kit.AppHarness) -> None:
    """Its arguments as a REST body, and far less around them: a paid call has about 1,100
    characters there."""

    def arguments(text: int) -> str:
        return json.dumps(
            {"x": "é" * (text - len("x" + "content_base64")), "content_base64": "A" * 3 * MAX_TEXT}
        )

    async def post(content: bytes) -> httpx.Response:
        return await paid_app.http.post("/mcp", content=content, headers=MCP)

    r = await post(tool_call("convert_to_parquet", arguments(MAX_TEXT)))
    assert r.json()["result"]["structuredContent"]["error"]["code"] == "invalid_request"
    refused(await post(tool_call("convert_to_parquet", arguments(MAX_TEXT + 1))), TOO_MUCH_TEXT)
    as_text = json.dumps({"tables": json.dumps({"t": "x" * MAX_TEXT})})
    refused(await post(tool_call("query_parquet", as_text)), TOO_MUCH_TEXT)

    # What a message holds beside the arguments: its names, "2.0", the method and the tool.
    around = json.loads(tool_call("ping", "{}", beside=',"_meta":{"m":""}'))
    del around["params"]["arguments"]
    used = sum(
        map(
            len,
            (
                "jsonrpc",
                "2.0",
                "id",
                "method",
                "tools/call",
                "params",
                "name",
                "ping",
                "_meta",
                "m",
            ),
        )
    )
    for more, status in ((0, 200), (1, 413)):
        meta = f',"_meta":{{"m":"{"é" * (MAX_ENVELOPE - used + more)}"}}'
        r = await post(tool_call("ping", "{}", beside=meta))
        assert r.status_code == status, r.text[:300]
    assert "clientInfo" in refused(r, BESIDE_ARGUMENTS)["hint"]


async def test_a_text_of_json_counts_for_what_it_holds(paid_app: kit.AppHarness) -> None:
    """Some clients send an object as a text, in which JSON writes one letter as six characters."""
    names = [("名" * 90 + str(i))[-90:] for i in range(2_000)]
    options = {"expected_schema": [{"name": name, "type": "string"} for name in names]}
    texts = (json.dumps(options), json.dumps(options, ensure_ascii=False, indent=64))
    assert min(map(len, texts)) > MAX_TEXT
    for sent in (options, *texts):
        arguments = json.dumps({"url": URL, "options": sent})
        call = tool_call("convert_to_parquet", arguments)
        r = await paid_app.http.post("/mcp", content=call, headers=MCP)
        assert "accepts" in r.json()["result"]["structuredContent"], r.text[:300]
    # Together with the texts beside it, it holds no more than an object could.
    held = json.dumps({"options": json.dumps({"a": "x" * (MAX_TEXT // 2)}), "b": "x" * MAX_TEXT})
    call = tool_call("convert_to_parquet", held)
    refused(await paid_app.http.post("/mcp", content=call, headers=MCP), TOO_MUCH_TEXT)


async def test_a_file_in_a_tool_call_is_no_text_beside_it(paid_app: kit.AppHarness) -> None:
    file = f'{{"filename":"a.csv","content_base64":"{kit.b64(b"a,b" + b"1,2" * MAX_TEXT)}"}}'
    call = tool_call("convert_to_parquet", file)
    r = await paid_app.http.post("/mcp", content=call, headers=MCP)
    assert "accepts" in r.json()["result"]["structuredContent"]
    # In a message that is no whole tool call it is a text like any other.
    for whole, broken in (
        (b'"id":1', b'"id":1.5'),
        (b"tools/call", b"tools"),
        (b'"convert_to_parquet"', b"1"),
        (b'"arguments":{', b'"arguments":[{'),
    ):
        content = call.replace(whole, broken)
        if b"[{" in content:
            content = content[:-2] + b"]}}"
        r = await paid_app.http.post("/mcp", content=content, headers=MCP)
        refused(r, BESIDE_ARGUMENTS)
    # A list or an object sent as a text is not base64: the SDK reads it, and what it holds counts.
    held = json.dumps(json.dumps(["x" * MAX_TEXT, "y"]))
    call = tool_call("convert_to_parquet", f'{{"content_base64":{held}}}')
    refused(await paid_app.http.post("/mcp", content=call, headers=MCP), TOO_MUCH_TEXT)


async def test_a_refusal_quotes_the_start_of_a_long_text(paid_app: kit.AppHarness) -> None:
    twice = {"expected_schema": [{"name": "é" * 100_000, "type": "string"}] * 2}
    r = await paid_app.http.post("/v1/convert", json={"url": URL, "options": twice})
    assert r.status_code == 400
    [problem] = r.json()["error"]["details"]["problems"]
    assert "names column 'ééé" in problem["problem"]
    assert problem["problem"].endswith("[cut here: it goes on]")
    assert len(problem["problem"]) < errors._MAX_TEXT + 100


async def test_a_data_url_says_what_it_is_at_its_start(paid_app: kit.AppHarness) -> None:
    async def sent(name: str) -> httpx.Response:
        head = f"data:text/csv;name={name};base64,"
        body = {"content_base64": head + kit.b64(b"a,b\n1,2\n"), "filename": "a.csv"}
        return await paid_app.http.post("/v1/convert", json=body)

    longest = "%E3%81%82" * 255  # a file name's 255 characters, as a URL writes them
    assert (await sent(longest)).status_code == 402
    r = await sent(longest * 2)
    assert r.status_code == 400
    assert r.json()["error"]["message"] == (
        "content_base64 is a data: URL that is not base64-encoded."
    )


# ------------------------------------------------------------------------------ small bodies
@pytest.mark.parametrize("path", SMALL)
async def test_the_free_forms_take_a_small_body(path: str, paid_app: kit.AppHarness) -> None:
    head, tail = b'{"task":"', b'"}'
    fits = head + b"x" * (SMALL_BODY_LIMIT - len(head) - len(tail)) + tail
    assert (await paid_app.http.post(path, content=fits, headers=JSON)).status_code == 400
    r = await paid_app.http.post(path, content=fits + b" ", headers=JSON)
    refused(r, "Request body exceeds 64 KB.")


async def test_a_full_request_for_a_capability_is_taken(paid_app: kit.AppHarness) -> None:
    longest = {
        "task": "\N{GRINNING FACE}" * 1000,  # 12 bytes each, as JSON escapes write it
        "input_formats": ["a format named in rather more words than a format needs"] * 10,
        "desired_output": "\N{GRINNING FACE}" * 300,
        "agent": "\N{GRINNING FACE}" * 100,
    }
    CapabilityRequest.model_validate(longest)
    r = await paid_app.http.post("/v1/feedback", content=json.dumps(longest), headers=JSON)
    assert r.status_code == 200, r.text


async def test_the_other_paths_keep_their_limit(paid_app: kit.AppHarness) -> None:
    body = b'{"url":"' + b"x" * JSON_BODY_LIMIT + b'"}'
    for path in ("/v1/convert", "/mcp"):
        refused(
            await paid_app.http.post(path, content=body, headers=MCP),
            f"Request body exceeds {JSON_BODY_LIMIT // 2**20} MB.",
        )


# ------------------------------------------------------------------------------ long numbers
@pytest.mark.parametrize("sign", ["", "-"])
async def test_a_whole_number_has_a_most_digits(sign: str, paid_app: kit.AppHarness) -> None:
    def body(digits: int) -> str:
        return f'{{"url":"{URL}","limit":{sign}{"1" * digits}}}'

    r = await paid_app.http.post("/v1/preview", content=body(MAX_INT_DIGITS), headers=JSON)
    [problem] = r.json()["error"]["details"]["problems"]
    assert problem["field"] == "limit"  # read, and refused by its own limit
    r = await paid_app.http.post("/v1/preview", content=body(MAX_INT_DIGITS + 1), headers=JSON)
    assert r.status_code == 400
    [problem] = r.json()["error"]["details"]["problems"]
    assert problem == {"field": "", "problem": "JSON integer longer than 100 digits"}


@pytest.mark.parametrize("sign", ["", "-"])
async def test_a_whole_number_has_as_many_digits_over_mcp(
    sign: str, paid_app: kit.AppHarness
) -> None:
    def calls(digits: int) -> list[bytes]:
        number = f"{sign}{'1' * digits}"
        options = json.dumps(f'{{"header":{number}}}')  # a text of JSON, which the SDK reads
        return [
            tool_call("preview_parquet", f'{{"url":"{URL}","limit":{number}}}'),
            tool_call("convert_to_parquet", f'{{"url":"{URL}","options":{options}}}'),
            tool_call("request_capability", "{}", beside=f',"_meta":{{"m":{number}}}'),
        ]

    for call in calls(MAX_INT_DIGITS):
        r = await paid_app.http.post("/mcp", content=call, headers=MCP)
        assert r.json()["result"]["isError"], r.text[:300]  # read, and refused for a field
    for call in calls(MAX_INT_DIGITS + 1):
        r = await paid_app.http.post("/mcp", content=call, headers=MCP)
        message = f"JSON integer longer than {MAX_INT_DIGITS} digits."
        refused(r, message, status=400, code="invalid_request")


# ------------------------------------------------------------------------------ messages to the SDK
NO_MESSAGE = "The body is not a JSON-RPC message."
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (json.dumps({"x": [1.5] * 20_000}), NO_MESSAGE),
        (json.dumps([PING]), NO_MESSAGE),  # a batch: the SDK takes none
        (json.dumps({**PING, "jsonrpc": "1.0"}), NO_MESSAGE),
        (json.dumps({**PING, "method": ["ping"]}), NO_MESSAGE),
        (json.dumps({**PING, "params": [1]}), NO_MESSAGE),
        ("7", NO_MESSAGE),
        (json.dumps(PING)[:-1], "The body is not valid JSON."),
        ("[" * 24_000, "The body is not valid JSON."),
        (
            json.dumps({**PING, "x": "é"}, ensure_ascii=False).encode("latin-1"),
            "The body is not valid JSON.",
        ),
        ("", "The body is not valid JSON."),
    ],
)
async def test_what_is_no_message_is_not_given_to_the_sdk(
    body: str | bytes, message: str, paid_app: kit.AppHarness
) -> None:
    """The answer is ours, in words an agent can act on."""
    r = await paid_app.http.post("/mcp", content=body, headers=MCP)
    rpc = -32600 if message == NO_MESSAGE else -32700  # the protocol's "Parse error"
    refused(r, message, status=400, code="invalid_request", rpc=rpc)
    given: list[Message] = []

    async def sdk(scope: Scope, receive: Receive, send: Send) -> None:
        given.append(await receive())

    async def nothing(_: Message) -> None: ...

    raw = body.encode() if isinstance(body, str) else body
    for sent in (raw, json.dumps(PING).encode()):
        pieces: list[Message] = [{"type": "http.request", "body": sent, "more_body": False}]

        async def receive(pieces: list[Message] = pieces) -> Message:
            return pieces.pop()

        await MessageLimit(sdk)({"type": "http"}, receive, nothing)
    assert [message["body"] for message in given] == [json.dumps(PING).encode()]


async def test_a_notification_and_an_answer_are_still_taken(paid_app: kit.AppHarness) -> None:
    for message in (
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "no"}},
    ):
        r = await paid_app.http.post("/mcp", json=message, headers=MCP)
        assert r.status_code == 202, r.text


async def test_a_text_that_is_no_json_is_a_text(paid_app: kit.AppHarness) -> None:
    async with kit.mcp_over_http(paid_app.app) as client:
        for text in ("{", "[1,", "[" * 20_000):
            result = await client.call_tool("query_parquet", {"sql": "SELECT 1", "tables": text})
            assert result.is_error
            said = result.content[0].text  # type: ignore[union-attr]
            assert "tables\n  Input should be a valid dictionary" in said


async def test_an_mcp_message_holds_few_values_around_the_call(paid_app: kit.AppHarness) -> None:
    around = (
        8  # the message, its version, id, method and params, the tool's name, _meta and the list
    )
    for method, others in (("tools/call", around), ("tools/list", around - 1)):
        for more, taken in ((0, True), (1, False)):
            values = "0," * (MAX_ENVELOPE_VALUES - others + more - 1) + "0"
            call = tool_call(
                "inspect_parquet", f'{{"url":"{URL}"}}', beside=f',"_meta":{{"m":[{values}]}}'
            )
            if method != "tools/call":
                params = f'{{"_meta":{{"m":[{values}]}}}}'
                call = f'{{"jsonrpc":"2.0","id":1,"method":"{method}","params":{params}}}'.encode()
            r = await paid_app.http.post("/mcp", content=call, headers=MCP)
            if taken:
                assert r.status_code == 200, r.text[:300]
            else:
                refused(r, BESIDE_ARGUMENTS)


async def test_the_values_of_a_payment_are_not_quoted(paid_app: kit.AppHarness) -> None:
    async def why(payment: object) -> str:
        arguments = {"url": URL}
        call = tool_call(
            "inspect_parquet",
            json.dumps(arguments),
            beside=f',"_meta":{json.dumps({"x402/payment": payment})}',
        )
        r = await paid_app.http.post("/mcp", content=call, headers=MCP)
        said: str = r.json()["result"]["structuredContent"]["error"]
        return said

    said = await why({"x402Version": 2, "accepted": [1.5] * 900})
    assert said.startswith("Invalid payment payload: 2 validation errors for PaymentPayload\n")
    assert "accepted\n  Input should be an object" in said
    assert "1.5" not in said
    said = await why({"x402Version": "v" * 200_000})
    assert said.startswith("Invalid payment payload: Invalid x402Version: vvv")
    assert len(said) < errors._MAX_TEXT + 100


# ------------------------------------------------------------------------------ an upload's options
async def test_the_options_of_an_upload_hold_as_much_as_a_body(paid_app: kit.AppHarness) -> None:
    async def upload(options: str) -> httpx.Response:
        files = {"file": ("a.csv", b"a,b\n1,2\n", "text/csv")}
        return await paid_app.http.post(
            "/v1/convert/upload", files=files, data={"options": options}
        )

    columned = json.dumps({"expected_schema": columns("Revenue, net, [USD] {}")})
    assert (await upload(columned)).status_code == 402
    most = '{"a":' + listed(MAX_JSON_ITEMS - 1) + "}"
    assert (await upload(most)).status_code == 400  # read, and refused for its field
    refused(
        await upload(most.replace("0]", "0,0]")),
        f"options holds more than {MAX_JSON_ITEMS:,} commas and brackets.",
    )


async def test_the_refusal_of_an_uploads_options_stays_short(paid_app: kit.AppHarness) -> None:
    long = "x" * 100_000
    twice = {"expected_schema": [{"name": long + case, "type": "bool"} for case in "Aa"]}
    for options in (twice, {long: 1}):
        r = await paid_app.http.post(
            "/v1/convert/upload",
            files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")},
            data={"options": json.dumps(options)},
        )
        error = refused(
            r, "options is not valid ConvertOptions JSON.", status=400, code="invalid_request"
        )
        assert error["hint"].endswith("\n[cut here: it goes on]")
        assert len(r.content) < errors._MAX_TEXT + 1_000
    columns_twice = json.dumps({"expected_schema": [{"name": n, "type": "bool"} for n in "Aa"]})
    r = await paid_app.http.post(
        "/v1/convert/upload",
        files={"file": ("a.csv", b"a,b\n1,2\n", "text/csv")},
        data={"options": columns_twice},
    )
    [problem] = ast.literal_eval(r.json()["error"]["hint"])
    assert problem == {
        "type": "value_error",
        "loc": (),
        "msg": "Value error, expected_schema names column 'A' twice (as 'A' and 'a'; names are "
        "case-insensitive).",
    }


# ------------------------------------------------------------------------------ signed records
def test_only_a_record_this_service_can_have_written_is_checked() -> None:
    signer = Signer(b"s" * 32)
    key = signer.public_key_b64()
    record = build_manifest(
        artifact_id="A" * 32, sha256="0" * 64, size_bytes=2**40, filename="é" * 255, operation="x"
    )
    assert verify(key, record, signer.sign(record))
    assert not verify(key, {**record, "size_bytes": 1}, signer.sign(record))
    # Signed with the same key, to show it is their shape that refuses them.
    for odd in (
        {**record, "more": ["a", "list"]},
        {**record, "more": {"an": "object"}},
        {**record, "filename": "x" * 5_000},
        {**record, "size_bytes": 10**30},
        {**record, "x" * 5_000: 1},
        dict.fromkeys(map(str, range(65)), 1),
    ):
        assert not verify(key, odd, signer.sign(odd))


# ------------------------------------------------------------------------------ short answers
async def test_a_tool_names_the_first_arguments_it_does_not_take(paid_app: kit.AppHarness) -> None:
    names = [f"name_{i}" for i in range(1_500)]
    async with kit.mcp_over_http(paid_app.app) as client:
        result = await client.call_tool("inspect_parquet", dict.fromkeys(names, 1))
        long = await client.call_tool("inspect_parquet", {"n" * MAX_NAME: 1})
    message = (result.structured_content or {})["error"]["message"]
    assert message == f"inspect_parquet does not take {', '.join(names[:10])} and 1,490 more."
    assert (long.structured_content or {})["error"]["message"] == (
        f"inspect_parquet does not take {'n' * 64}."
    )


# The paid one was query_parquet with as many bad names in ``tables``. Since version 2.4 the SDK
# stops at the first bad item of a dict or a list (the test after this one), not of a model.
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("convert_to_parquet", {"url": URL, "options": {f"name_{i}": 0 for i in range(1_500)}}),
        ("request_capability", {"request": {f"name_{i}": 0 for i in range(1_500)}}),
    ],
    ids=["paid", "free"],
)
async def test_a_tool_error_stays_short(
    tool: str, arguments: dict[str, Any], paid_app: kit.AppHarness
) -> None:
    async with kit.mcp_over_http(paid_app.app) as client:
        result = await client.call_tool(tool, arguments)
        few = await client.call_tool("request_capability", {"request": {"name_0": 0}})
    assert result.is_error
    text = result.content[0].text  # type: ignore[union-attr]
    assert text.startswith(f"Error executing tool {tool}: ")
    count = int(text.removeprefix(f"Error executing tool {tool}: ").split()[0])
    assert f"{count} validation errors for" in text
    assert text.endswith(f"\nand {count - 30:,} more")
    # One somebody reads to its end comes whole.
    whole = few.content[0].text  # type: ignore[union-attr]
    assert whole.splitlines()[1:] == [
        "request.task",
        "  Field required [type=missing]",
        "request.name_0",
        "  Extra inputs are not permitted [type=extra_forbidden]",
    ]


async def test_many_bad_table_names_get_a_short_error(paid_app: kit.AppHarness) -> None:
    arguments = {"sql": "SELECT 1", "tables": {f"NAME {i}": 0 for i in range(1_500)}}
    async with kit.mcp_over_http(paid_app.app) as client:
        result = await client.call_tool("query_parquet", arguments)
    assert result.is_error
    lines = result.content[0].text.splitlines()  # type: ignore[union-attr]
    assert lines[1] == "tables.NAME 0.[key]"
    assert len(lines) <= 62  # a title, 30 problems of two lines, and how many more there are


@pytest.mark.parametrize("tool", ["convert_to_parquet", "request_capability"], ids=["paid", "free"])
async def test_a_tool_error_quotes_no_value(tool: str, paid_app: kit.AppHarness) -> None:
    """What a field held is the caller's data. The answer names the field."""

    class Shown(float):
        def __repr__(self) -> str:  # pragma: no cover - never called
            raise AssertionError("written out")

    service = paid_app.app.state.service
    server = build_mcp(service, paid_app.settings, local_mode=False)
    free = tool == "request_capability"
    check = schema_checker(server) if free else argument_checker(server, service)
    result = check(tool, {"request" if free else "options": [Shown(1.5)]})
    assert result is not None
    assert result.is_error
    assert "[type=" in result.content[0].text  # type: ignore[union-attr]


async def test_a_tool_error_is_cut_like_any_other(paid_app: kit.AppHarness) -> None:
    twice = {"expected_schema": [{"name": "é" * 100_000, "type": "string"}] * 2}
    async with kit.mcp_over_http(paid_app.app) as client:
        for tool, arguments, start in (
            ("n" * 100_000, {}, "Unknown tool: nnn"),
            ("convert_to_parquet", {"url": URL, "options": twice}, "Error executing tool convert_"),
        ):
            result = await client.call_tool(tool, arguments)
            text = result.content[0].text  # type: ignore[union-attr]
            assert result.is_error
            assert text.startswith(start)
            assert text.endswith("\n[cut here: it goes on]")
            assert len(text) < errors._MAX_TEXT + 200


async def test_a_format_is_read_from_the_start_of_what_was_sent(paid_app: kit.AppHarness) -> None:
    formats = ["pdf" + " " * 30_000, "\x07 xml", " " * 5_000 + "late"]
    r = await paid_app.http.post("/v1/feedback", json={"task": "read it", "input_formats": formats})
    assert r.status_code == 200, r.text
    [kept] = paid_app.app.state.service.demand.snapshot()["capability_requests_recent"]
    assert kept["input_formats"] == ["pdf", "xml"]


# ------------------------------------------------------------------------------ no event stream
@pytest.mark.parametrize("path", ["/mcp", "/mcp%0A", "/mcp&quot"])
async def test_mcp_offers_no_event_stream(path: str, paid_app: kit.AppHarness) -> None:
    """The MCP specification's answer of a server that says nothing unasked: a 405."""
    for accept in ("text/event-stream", "application/json, text/event-stream", "text/html"):
        with anyio.fail_after(10):  # a stream would never end
            r = await paid_app.http.get(path, headers={"accept": accept})
        assert r.status_code == 405, r.text
        assert r.headers["allow"] == "POST"
        error = r.json()["error"]
        assert error["code"] == "method_not_allowed"
        assert error["message"] == "This address takes POST, not GET."
        assert error["hint"].startswith("It is an MCP server without an event stream: ")
    async with kit.mcp_over_http(paid_app.app) as client:  # and it still answers one
        assert (await client.list_tools()).tools


@pytest.mark.parametrize("method", ["HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def test_every_other_method_hears_the_same(method: str, paid_app: kit.AppHarness) -> None:
    r = await paid_app.http.request(method, "/mcp")
    assert (r.status_code, r.headers["allow"]) == (405, "POST")


async def test_mcp_offers_no_stream_of_changes(paid_app: kit.AppHarness) -> None:
    """The same stream, as revision 2026-07-28 asks for it: this server's lists never change."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    params = {"notifications": {"toolsListChanged": True}, "_meta": meta}
    ask = {"jsonrpc": "2.0", "id": 1, "method": "subscriptions/listen", "params": params}
    headers = {**MCP, "mcp-protocol-version": "2026-07-28", "mcp-method": "subscriptions/listen"}
    with anyio.fail_after(10):  # a stream would never end
        r = await paid_app.http.post("/mcp", json=ask, headers=headers)
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == -32601  # the protocol's "Method not found"
