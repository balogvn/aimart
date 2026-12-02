"""What agents ask for reaches the owner's demand report, over the wire, and changes nothing else.

Incident: after the 0.3.0 deploy (2026-12-01) ``GET /v1/demand`` showed nothing. It counted only
rejected file extensions and ``request_capability`` texts, in memory, so every deploy emptied it;
and what a paid call was refused for before its price was quoted (an argument the service does
not take, an export format it does not offer) was never recorded anywhere: the access log holds
no argument names, and an MCP refusal is logged as "/mcp 200".

0.4.0 records those refusals where they are decided, all before the quote (MCP's
``argument_checker``, REST's ``_body_check`` for the body's schema and for a field sent in the
query string, the upload form's check), and what each successful conversion returned. Names and
format values only. The report is kept in ``<artifact_dir>/.demand`` across restarts. Recording
must never change a refusal (status, body, "you were not charged"), quote a price, or fail a
conversion.

Every value here is synthetic: demand data holds agents' own words.
"""

from __future__ import annotations

import itertools
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import anyio
import pytest

import aimart_testkit as kit
from aimart_parquet.api import app as app_module
from aimart_parquet.demand import MAX_KEYS, STATE_FILE

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

TOKEN = "synthetic-admin-token-0123456789abcdef"
SECRET = "Zoë Example 4242 synthetic"  # stands for a caller's data: must never be recorded
CSV = b"region,units\nNorth,10\nSouth,5\n"
ARTIFACT = "Zz" * 12
UPLOAD = {"file": ("sales.csv", CSV, "text/csv")}


def body(**extra: Any) -> dict[str, Any]:
    return {"content_base64": kit.b64(CSV), "filename": "sales.csv", **extra}


@pytest.fixture
async def h(
    make_settings: Callable[..., Settings], facilitator: kit.FakeFacilitator
) -> AsyncIterator[kit.AppHarness]:
    settings = make_settings(admin_token=TOKEN)
    async with kit.running_app(settings, facilitator=facilitator) as harness:
        yield harness


async def report(h: kit.AppHarness) -> dict[str, Any]:
    r = await h.http.get("/v1/demand", headers={"authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200, r.text
    got: dict[str, Any] = r.json()
    return got


async def rest(h: kit.AppHarness, path: str, **request: Any) -> tuple[Any, ...]:
    r = await h.http.post(path, **request)
    return r.status_code, r.json()


async def mcp(h: kit.AppHarness, tool: str, args: dict[str, Any]) -> tuple[Any, ...]:
    async with kit.mcp_over_http(h.app) as client:
        result = await client.call_tool(tool, args)
    texts = [c.text for c in result.content if c.type == "text"]
    return result.is_error, texts, result.structured_content


@dataclass(frozen=True)
class Refusal:
    """A call refused before the quote, and what the report gains from it."""

    send: Callable[[kit.AppHarness], Awaitable[tuple[Any, ...]]]
    unknown: dict[str, dict[str, int]]
    refused: dict[str, dict[str, int]]


REFUSALS = {
    "rest-unknown-field": Refusal(
        lambda h: rest(h, "/v1/convert", json=body(sheet_name=SECRET)),
        {"rest:POST /v1/convert": {"sheet_name": 1}},
        {},
    ),
    "rest-output-format": Refusal(
        lambda h: rest(h, "/v1/convert", json=body(output_format="XML")),
        {},
        {"output_format": {"xml": 1}},
    ),
    "rest-options": Refusal(
        lambda h: rest(
            h, "/v1/convert", json=body(options={"format": "SQLite", "skip_rows": SECRET})
        ),
        {"rest:POST /v1/convert": {"options.skip_rows": 1}},
        {"options.format": {"sqlite": 1}},
    ),
    "rest-preview-format": Refusal(
        lambda h: rest(h, "/v1/preview", json={"artifact_id": ARTIFACT, "format": SECRET}),
        {},
        {"format": {"(other)": 1}},
    ),
    "query-string-field": Refusal(
        lambda h: rest(h, f"/v1/convert?output_format={quote(SECRET)}", json=body()),
        {"query:POST /v1/convert": {"output_format": 1}},
        {},
    ),
    "form-undeclared-part": Refusal(
        lambda h: rest(h, "/v1/convert/upload", data={"sheet": SECRET}, files=UPLOAD),
        {"form:POST /v1/convert/upload": {"sheet": 1}},
        {},
    ),
    "form-output-format": Refusal(
        lambda h: rest(h, "/v1/convert/upload", data={"output_format": "XLSX2"}, files=UPLOAD),
        {},
        {"output_format": {"xlsx2": 1}},
    ),
    "form-options": Refusal(
        lambda h: rest(
            h,
            "/v1/convert/upload",
            data={"options": json.dumps({"format": "SQLite", "skip_rows": SECRET})},
            files=UPLOAD,
        ),
        {"form:POST /v1/convert/upload": {"options.skip_rows": 1}},
        {"options.format": {"sqlite": 1}},
    ),
    "mcp-unknown-argument": Refusal(
        lambda h: mcp(h, "inspect_parquet", {"artifact_id": ARTIFACT, "colums": SECRET}),
        {"mcp:inspect_parquet": {"colums": 1}},
        {},
    ),
    "mcp-validation": Refusal(
        lambda h: mcp(
            h, "convert_to_parquet", body(output_format="PDF", options={"skip_rows": SECRET})
        ),
        {"mcp:convert_to_parquet": {"options.skip_rows": 1}},
        {"output_format": {"pdf": 1}},
    ),
}


@pytest.mark.parametrize("name", REFUSALS)
async def test_a_refusal_before_the_quote_is_counted_by_name(
    name: str, h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    refusal = REFUSALS[name]
    got = await refusal.send(h)
    assert got[0] in {400, True}, got  # a 400, or an MCP isError: refused, never quoted
    assert facilitator.verified == []
    demand = await report(h)
    assert demand["unknown_arguments"] == refusal.unknown
    assert demand["refused_values"] == refusal.refused
    assert demand["output_formats"] == {}


async def test_values_never_reach_the_log_or_the_report(
    h: kit.AppHarness, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        for refusal in REFUSALS.values():
            await refusal.send(h)
    lines = [
        json.dumps({**r.__dict__, "msg": r.getMessage()}, default=str)
        for r in caplog.records
        if r.name.startswith("aimart")
    ]
    assert sum('"msg": "demand_signal"' in line for line in lines) >= len(REFUSALS)
    assert not [line for line in lines if SECRET in line]
    assert SECRET not in json.dumps(await report(h), ensure_ascii=False)


class _BrokenLock:
    def __enter__(self) -> None:
        raise RuntimeError(SECRET)

    def __exit__(self, *_: object) -> None:  # pragma: no cover - never entered
        return None


@pytest.mark.parametrize("name", REFUSALS)
async def test_recording_never_changes_a_refusal(
    name: str,
    h: kit.AppHarness,
    facilitator: kit.FakeFacilitator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    send = REFUSALS[name].send
    expected = await send(h)
    h.app.state.service.demand._lock = _BrokenLock()  # every recorder now fails
    with caplog.at_level(logging.WARNING, logger="aimart.demand"):
        got = await send(h)
    assert got == expected  # the same status and body, "you were not charged" included
    assert facilitator.verified == []
    failed = [r for r in caplog.records if r.getMessage() == "demand signal not recorded"]
    assert failed, "the recorder did not fail: the test proves nothing"
    assert SECRET not in json.dumps([r.__dict__ for r in failed], default=str)


async def test_each_conversion_counts_what_it_returned(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    for extra in ({}, {"output_format": "csv"}, {"output_format": "parquet"}):
        r = await h.paying.post("/v1/convert", json=body(**extra))
        assert r.status_code == 200, r.text
    r = await h.paying.post("/v1/convert/upload", data={"output_format": "xlsx"}, files=UPLOAD)
    assert r.status_code == 200, r.text
    args = body(output_format="markdown")
    async with kit.mcp_over_http(h.app) as client:
        unpaid = await client.call_tool("convert_to_parquet", args)
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        paid = await client.call_tool("convert_to_parquet", args, meta=meta)
    assert not paid.is_error, paid.structured_content
    assert len(facilitator.settled) == 5
    demand = await report(h)
    assert demand["output_formats"] == {"parquet": 2, "csv": 1, "markdown": 1, "xlsx": 1}
    assert demand["unknown_arguments"] == {}
    assert demand["refused_values"] == {}


async def test_a_conversion_still_succeeds_and_settles_when_recording_fails(
    h: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    h.app.state.service.demand._lock = _BrokenLock()
    r = await h.paying.post("/v1/convert", json=body(output_format="csv"))
    assert r.status_code == 200, r.text
    assert r.json()["export"]["format"] == "csv"
    assert len(facilitator.settled) == 1


async def test_the_report_shows_every_counter_and_its_bounds(h: kit.AppHarness) -> None:
    demand = await report(h)
    assert set(demand) == {
        "since",
        "unsupported_formats",
        "unknown_arguments",
        "refused_values",
        "output_formats",
        "capability_requests_total",
        "capability_requests_recent",
        "recent_limit",
        "request_retention_days",
        "key_limit",
        "kept_across_restarts",
        "note",
    }
    assert demand["key_limit"] == MAX_KEYS
    assert demand["kept_across_restarts"] is True
    assert "kept across restarts and deploys" in demand["note"]


async def test_the_report_survives_a_restart_on_the_same_volume(
    make_settings: Callable[..., Settings], facilitator: kit.FakeFacilitator
) -> None:
    # A deploy starts a new container on the same Volume: the report used to start empty.
    settings = make_settings(admin_token=TOKEN)
    async with kit.running_app(settings, facilitator=facilitator) as first:
        for refusal in REFUSALS.values():
            await refusal.send(first)
        r = await first.paying.post("/v1/convert", json=body(output_format="csv"))
        assert r.status_code == 200, r.text
        r = await first.http.post(
            "/v1/feedback", json={"task": "Read GeoJSON files", "input_formats": ["geojson"]}
        )
        assert r.status_code == 200, r.text
        before = await report(first)
    async with kit.running_app(settings, facilitator=facilitator) as second:
        after = await report(second)
    assert after == before
    assert after["output_formats"] == {"csv": 1}
    assert after["capability_requests_total"] == 1
    assert after["unknown_arguments"]["mcp:inspect_parquet"] == {"colums": 1}


async def test_the_report_is_saved_while_the_service_runs(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A container killed without its shutdown (for memory, or by the host) loses at most the
    # last SAVE_INTERVAL_S: the lifespan saves what changed in the background.
    monkeypatch.setattr(app_module, "SAVE_INTERVAL_S", 0.05)
    settings = make_settings(admin_token=TOKEN)
    path = settings.artifact_dir / ".demand" / STATE_FILE
    async with kit.running_app(settings) as h:
        await REFUSALS["rest-unknown-field"].send(h)
        with anyio.fail_after(10):
            for _ in itertools.count():
                saved = json.loads(path.read_text())
                if saved["unknown_arguments"]:
                    break
                await anyio.sleep(0.02)
    assert saved["unknown_arguments"] == {"rest:POST /v1/convert": {"sheet_name": 1}}
