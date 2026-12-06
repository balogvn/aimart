"""Files crawlers asked this service for and got a 404 (Modal's access log, 2026-12-06).

In those 24 hours: /robots.txt 43 times; /.well-known/glama.json 5 times (Glama's crawler;
glama.json claims a listing, https://glama.ai/mcp/schemas/server.json); and a directory's
health check asked for the MCP endpoint as /mcp&quot (an HTML-escaped quote left on the
address) every 7.5 hours, POST then GET, so it saw the service as down. /robots.txt and
glama.json are now served, and the broken address is the MCP endpoint itself, payment gate
included. /.well-known/agent-card.json (23 times) stays a 404: an A2A Agent Card's interfaces
must speak A2A (specification 1.0, section 4.4), and this service speaks MCP and REST.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import aimart_testkit as kit

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
A = "Zz" * 12
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@asynccontextmanager
async def mcp_at(app: Any, path: str) -> AsyncIterator[Any]:
    """An MCP client speaking Streamable HTTP to ``path``, as kit.mcp_over_http does to /mcp."""
    import httpx2
    import mcp
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=kit.BASE_URL
    ) as http_client:
        transport = streamable_http_client(f"{kit.BASE_URL}{path}", http_client=http_client)
        async with mcp.Client(transport) as client:
            yield client


async def test_robots_txt_lets_crawlers_read_all_but_the_download_links(
    paid_app: kit.AppHarness,
) -> None:
    r = await paid_app.http.get("/robots.txt")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    lines = r.text.splitlines()
    assert "User-agent: *" in lines
    assert "Allow: /" in lines
    assert "Disallow: /v1/artifacts/" in lines  # signed, short-lived: nothing to index
    assert f"{kit.BASE_URL}/llms.txt" in r.text


async def test_glama_json_is_served_as_the_repository_states_it(
    paid_app: kit.AppHarness,
) -> None:
    r = await paid_app.http.get("/.well-known/glama.json")
    assert r.status_code == 200
    served = r.json()
    assert served == json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
    # https://glama.ai/mcp/schemas/server.json: maintainers is required, unique GitHub names.
    assert served["$schema"] == "https://glama.ai/mcp/schemas/server.json"
    names = served["maintainers"]
    assert names
    assert len(set(names)) == len(names)
    assert all(isinstance(n, str) and n for n in names)


@pytest.mark.parametrize("path", ["/mcp&quot", "/mcp&quot;", '/mcp"'])
async def test_a_broken_mcp_address_is_the_mcp_endpoint(
    paid_app: kit.AppHarness, path: str
) -> None:
    broken = await paid_app.http.post(path, json=INITIALIZE, headers=MCP_HEADERS)
    right = await paid_app.http.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
    assert broken.status_code == right.status_code == 200
    assert broken.json()["result"]["serverInfo"] == right.json()["result"]["serverInfo"]


async def test_the_broken_mcp_address_still_asks_for_payment(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    async with mcp_at(paid_app.app, "/mcp&quot") as client:
        tools = await client.list_tools()
        result = await client.call_tool("inspect_parquet", {"artifact_id": A})
    async with kit.mcp_over_http(paid_app.app) as client:
        assert {t.name for t in (await client.list_tools()).tools} == {t.name for t in tools.tools}
    # Unpaid: the quote, as at /mcp; nothing verified, nothing settled, nothing run.
    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["accepts"]
    assert facilitator.verified == []
    assert facilitator.settled == []


async def test_an_a2a_agent_card_is_not_claimed(paid_app: kit.AppHarness) -> None:
    # A2A 1.0: every supportedInterfaces entry must implement A2A's operations; a card here
    # would send A2A clients to endpoints that do not speak A2A.
    for path in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
        assert (await paid_app.http.get(path)).status_code == 404
