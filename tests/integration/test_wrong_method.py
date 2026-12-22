"""An address that exists says so when it is asked for with the wrong method.

A GET of /v1/convert, as a browser, a link checker or a crawler sends it, was the bare text 404 of
a page that does not exist: 254 times in a day on the paid routes (Modal's access log,
2026-12-21). The MCP app was mounted at "/", which matches every path in full, so the router never
got to its own 405. It is the router's default now.

Without the mount the router would also redirect "/v1/convert/" to "/v1/convert". x402's SDK
quotes both, and settles whatever is below 400: a paid call would have been charged for a 307.
"/v1/convert%0A/" was: the mount's pattern does not match a line break, so the router got to it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
from starlette.routing import Route

import aimart_testkit as kit
from aimart_parquet.api.app import _wrong_method
from aimart_parquet.payments.pricing import OPERATIONS, Operation

if TYPE_CHECKING:
    from collections.abc import Callable

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

# Written out, not read from the app: the method an address takes is what the answer must say.
TAKES = {
    "/v1/convert": "POST",
    "/v1/convert/upload": "POST",
    "/v1/inspect": "POST",
    "/v1/preview": "POST",
    "/v1/query": "POST",
    "/v1/verify": "POST",
    "/v1/feedback": "POST",
    "/": "GET",
    "/health": "GET",
    "/pricing": "GET",
    "/llms.txt": "GET",
    "/.well-known/x402": "GET",
    "/v1/artifacts/abc/x.parquet": "GET",
}
OTHER = {"POST": "GET", "GET": "POST"}
PAID = ("/v1/convert", "/v1/inspect", "/v1/preview", "/v1/query")
CSV = {"content_base64": kit.b64(b"a,b\n1,2\n")}


@pytest.mark.parametrize("path", TAKES)
async def test_a_wrong_method_is_told_which_one_the_address_takes(
    path: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    takes = TAKES[path]
    for method in (OTHER[takes], "PUT"):
        # A payment it may carry is not looked at: there is nothing here to pay for.
        r = await paid_app.http.request(method, path, headers={"payment-signature": "e30="})
        assert r.status_code == 405, r.text  # before: 404, "Not Found" as plain text
        assert r.headers["allow"] == takes
        assert "payment-required" not in r.headers
        error = r.json()["error"]
        assert error["code"] == "method_not_allowed"
        assert error["message"] == f"This address takes {takes}, not {method}."
        assert error["hint"].startswith(f"Send {takes} instead. ")
    assert facilitator.verified == []
    assert facilitator.settled == []


async def test_the_addresses_the_hint_names_answer(paid_app: kit.AppHarness) -> None:
    hint = (await paid_app.http.get("/v1/convert")).json()["error"]["hint"]
    links = re.findall(rf"{kit.BASE_URL}[\w/.]*\w", hint)
    assert links == [f"{kit.BASE_URL}/{p}" for p in ("docs", "openapi.json", "pricing")]
    for link in links:
        assert (await paid_app.http.get(link)).status_code == 200, link


async def test_no_route_is_hidden_behind_a_404(paid_app: kit.AppHarness) -> None:
    """Every route, the ones added after this test too, but the demand report (below)."""
    asked = set()
    for route in paid_app.app.routes:
        assert isinstance(route, Route), f"{route!r} may match every path, and hide the 405s"
        if route.path == "/v1/demand":
            continue
        assert route.methods
        r = await paid_app.http.delete(route.path.format(artifact_id="abc", filename="x.parquet"))
        assert r.status_code == 405, route.path
        assert set(r.headers["allow"].split(", ")) == route.methods, route.path
        asked.add(route.path)
    assert {p for p in TAKES if "artifacts" not in p} < asked


async def test_the_methods_come_in_one_order(paid_app: kit.AppHarness) -> None:
    """The router joins a set: "HEAD, GET" in one process, "GET, HEAD" in the next. Each is given
    here, as this process has only one of them."""
    served = await paid_app.http.post("/docs")
    given = [_wrong_method("POST", allow, kit.BASE_URL) for allow in ("GET, HEAD", "HEAD, GET")]
    for r in (served, *given):
        assert r.headers["allow"] == "GET, HEAD"
    message = "This address takes GET or HEAD, not POST."
    assert served.json()["error"]["message"] == message
    assert all(message.encode() in r.body for r in given)


async def test_the_answer_is_the_same_without_payments(free_app: kit.AppHarness) -> None:
    r = await free_app.http.get("/v1/convert")
    assert (r.status_code, r.headers["allow"]) == (405, "POST")
    assert r.json()["error"]["code"] == "method_not_allowed"


@pytest.mark.parametrize("end", ["/", "%0A/"], ids=["slash", "newline-slash"])
@pytest.mark.parametrize("path", PAID)
async def test_a_paid_call_to_a_trailing_slash_is_never_charged(
    path: str, end: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # Only a real paid path starts the payment layer; before that, this spelling is a 500.
    assert (await paid_app.http.post(path, json={})).status_code == 402
    r = await paid_app.paying.post(path + end, json=CSV)
    assert r.status_code == 404, r.text  # a redirect here would be settled
    assert len(facilitator.verified) == 1  # it did pay: the SDK quoted this spelling
    assert facilitator.settled == []


@pytest.mark.parametrize("token", [None, "owner-token"], ids=["off", "on"])
async def test_the_demand_report_still_does_not_say_it_is_there(
    token: str | None, make_settings: Callable[..., Settings]
) -> None:
    settings: dict[str, Any] = {} if token is None else {"admin_token": token}
    async with kit.running_app(make_settings(**settings)) as h:
        without_token = await h.http.get("/v1/demand")
        assert (without_token.status_code, without_token.json()) == (404, {"detail": "Not Found"})
        # "%0A" is a line break, which the router's pattern lets a path end in.
        for path in ("/v1/demand", "/v1/demand%0A", "/v1/%64emand"):
            for method in ("POST", "PUT", "DELETE", "OPTIONS"):
                r = await h.http.request(method, path)
                assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), (method, path)
                assert "allow" not in r.headers, (method, path)


@pytest.mark.parametrize("op", OPERATIONS, ids=lambda op: op.key)
async def test_every_paid_route_is_checked_before_its_price_is_quoted(
    op: Operation, paid_app: kit.AppHarness
) -> None:
    """A paid route declared after the payment middleware is added is served and paywalled, but
    the body checks never read it. The mount made such a route a 404, which nobody could miss."""
    unknown: dict[str, Any] = {"json": {"nope": 1}}
    if op.path.endswith("/upload"):
        unknown = {"data": {"nope": "1"}, "files": {"file": ("a.csv", b"a,b\n1,2\n")}}
    r = await paid_app.http.request(op.method, op.path, **unknown)
    assert r.status_code == 400, r.text  # 402 where no check knows the route
    assert r.json()["error"]["code"] == "invalid_request"


async def test_what_no_route_takes_still_goes_to_the_mcp_app(paid_app: kit.AppHarness) -> None:
    for method in ("GET", "POST"):
        missing = await paid_app.http.request(method, "/nope")
        assert (missing.status_code, missing.text) == (404, "Not Found"), method
    moved = await paid_app.http.post("/mcp/", json={})
    assert (moved.status_code, moved.headers["location"]) == (307, f"{kit.BASE_URL}/mcp")
    async with kit.mcp_over_http(paid_app.app) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert "convert_to_parquet" in names
