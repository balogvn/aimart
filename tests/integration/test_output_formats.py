"""convert's output_format on the wire: what a paying agent receives, what stays, what is paid.

An export is a second output of a paid call. Each test here asserts what a real client gets
(the body, the download's headers and bytes, the 402, the receipt) and what the store holds
afterwards: an export nobody paid for must not stay (invariant 8), a call that can only fail is
not quoted (invariant 7), and the Parquet, its link and its manifest are what they were.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import openpyxl
import pytest
from x402 import parse_payment_required

import aimart_testkit as kit
from aimart_parquet import artifacts
from aimart_parquet.api.discovery import DESCRIPTION, GUIDANCE, llms_txt
from aimart_parquet.artifacts import PARQUET_MIME
from aimart_parquet.engine.export import EXTENSIONS, MEDIA_TYPES
from aimart_parquet.engine.models import EXPORT_FORMATS, OUTPUT_FORMATS
from aimart_parquet.errors import StorageUnavailable
from aimart_parquet.payments.bazaar import EXAMPLES
from aimart_parquet.payments.pricing import BY_KEY

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import httpx

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
CSV = b"region,units,note\nNorth,10,=SUM(A1)\nSouth,5,ok\n"
ROWS = [
    {"region": "North", "units": 10, "note": "=SUM(A1)"},
    {"region": "South", "units": 5, "note": "ok"},
]
FILES = [f for f in EXPORT_FORMATS if f != "markdown"]


def body(fmt: str | None = None, data: bytes = CSV) -> dict[str, Any]:
    payload: dict[str, Any] = {"content_base64": kit.b64(data), "filename": "sales.csv"}
    if fmt is not None:
        payload["output_format"] = fmt
    return payload


def link(url: str) -> str:
    return url.removeprefix(kit.BASE_URL)


def stored(settings: Settings) -> set[str]:
    root = settings.artifact_dir
    return {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}


def rows_of(fmt: str, raw: bytes) -> list[dict[str, Any]]:
    """The export's rows, decoded as strictly as each format's readers decode it."""

    def no_constant(name: str) -> Any:
        raise ValueError(name)

    if fmt == "csv":
        found = list(csv.DictReader(io.StringIO(raw.decode(), newline="")))
        return [{**r, "units": int(r["units"])} for r in found]
    if fmt == "json":
        return list(json.loads(raw, parse_constant=no_constant))
    if fmt in {"ndjson", "jsonl"}:
        return [json.loads(line, parse_constant=no_constant) for line in raw.splitlines()]
    sheet = openpyxl.load_workbook(io.BytesIO(raw))["data"]
    header, *values = (list(r) for r in sheet.iter_rows(values_only=True))
    return [dict(zip(header, r, strict=True)) for r in values]


async def payment_header(h: kit.AppHarness, path: str, **request: Any) -> dict[str, str]:
    """A valid payment for ``path``, signed from the quote a valid request gets."""
    quote = await h.http.post(path, **request)
    required = parse_payment_required(base64.b64decode(quote.headers["payment-required"]))
    payload = await kit.paying_client().create_payment_payload(required)
    signature = base64.b64encode(
        json.dumps(payload.model_dump(by_alias=True, exclude_none=True)).encode()
    ).decode()
    return {"payment-signature": signature}


# ------------------------------------------------------------------------------ delivered
@pytest.mark.parametrize("fmt", FILES)
async def test_a_paid_convert_returns_its_export_beside_the_unchanged_parquet(
    fmt: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    r = await paid_app.paying.post("/v1/convert", json=body(fmt))
    assert r.status_code == 200, r.text
    assert kit.payment_response(r)["success"] is True
    assert len(facilitator.settled) == 1
    artifact, export = r.json()["artifact"], r.json()["export"]

    # The Parquet is what it was: the artifact clients, inspect and the Bazaar replay read.
    assert artifact["filename"] == "sales.parquet"
    assert artifact["download_url"].startswith(f"{kit.BASE_URL}/v1/artifacts/{artifact['id']}/")
    parquet = await paid_app.http.get(link(artifact["download_url"]))
    assert parquet.headers["content-type"] == PARQUET_MIME
    assert hashlib.sha256(parquet.content).hexdigest() == artifact["sha256"]
    parquet_manifest = artifact["provenance"]["manifest"]
    assert parquet_manifest["artifact_id"] == artifact["id"]
    assert parquet_manifest["filename"] == "sales.parquet"

    # The export: its own file, its own type, its own signature, the Parquet's expiry.
    assert "id" not in export  # a download, never an input for inspect, preview or query
    assert export["format"] == fmt
    assert export["filename"] == f"sales.{EXTENSIONS[fmt]}"
    assert export["media_type"] == MEDIA_TYPES[fmt]
    assert export["rows"] == 2
    assert export["expires_at"] == artifact["expires_at"]
    got = await paid_app.http.get(link(export["download_url"]))
    assert got.status_code == 200
    assert got.headers["content-type"] == MEDIA_TYPES[fmt]
    assert got.headers["x-content-type-options"] == "nosniff"
    assert f'filename="sales.{EXTENSIONS[fmt]}"' in got.headers["content-disposition"]
    assert len(got.content) == export["size_bytes"]
    assert hashlib.sha256(got.content).hexdigest() == export["sha256"]
    assert rows_of(fmt, got.content) == ROWS
    manifest = export["provenance"]["manifest"]
    assert set(manifest) == set(parquet_manifest)  # the same eight keys
    assert manifest["artifact_id"] != artifact["id"]
    assert (manifest["sha256"], manifest["size_bytes"], manifest["filename"]) == (
        export["sha256"],
        export["size_bytes"],
        export["filename"],
    )
    assert manifest["operation"] == "convert"
    verified = await paid_app.http.post(
        "/v1/verify",
        json={
            "manifest": manifest,
            "signature": export["provenance"]["signature"],
            "artifact_id": manifest["artifact_id"],
        },
    )
    assert verified.json() == {
        "valid": True,
        "signature_valid": True,
        "file_matches": True,
        "algorithm": "ML-DSA-65",
        "problems": [],
    }
    assert stored(paid_app.settings) == {artifact["id"], manifest["artifact_id"]}


async def test_a_parquet_only_convert_says_so(paid_app: kit.AppHarness) -> None:
    for fmt in (None, "parquet"):
        payload = body() if fmt is None else {**body(), "output_format": fmt}
        r = await paid_app.paying.post("/v1/convert", json=payload)
        assert r.status_code == 200, r.text
        assert r.json()["export"] is None
        assert r.json()["artifact"]["filename"] == "sales.parquet"


async def test_the_price_is_the_same_whatever_the_format(paid_app: kit.AppHarness) -> None:
    amounts = set()
    for fmt in OUTPUT_FORMATS:
        quote = kit.payment_required(await paid_app.http.post("/v1/convert", json=body(fmt)))
        amounts.add(quote["accepts"][0]["amount"])
    assert amounts == {"20000"}


async def test_a_markdown_export_comes_inline_and_stores_nothing_more(
    paid_app: kit.AppHarness,
) -> None:
    r = await paid_app.paying.post("/v1/convert", json=body("markdown"))
    assert r.status_code == 200, r.text
    export = r.json()["export"]
    assert export["text"] == (
        "| region | units | note |\n|---|---|---|\n| North | 10 | =SUM(A1) |\n| South | 5 | ok |"
    )
    assert export["media_type"] == "text/markdown; charset=utf-8"
    assert (export["rows"], export["truncated"]) == (2, False)
    assert export["download_url"] is None
    assert export["provenance"] is None  # inline markdown is not signed
    assert export["sha256"] == hashlib.sha256(export["text"].encode()).hexdigest()
    assert stored(paid_app.settings) == {r.json()["artifact"]["id"]}


async def test_the_upload_form_takes_output_format(paid_app: kit.AppHarness) -> None:
    r = await paid_app.paying.post(
        "/v1/convert/upload",
        data={"output_format": "ndjson"},  # httpx sends fields before the file
        files={"file": ("sales.csv", CSV, "text/csv")},
    )
    assert r.status_code == 200, r.text
    export = r.json()["export"]
    got = await paid_app.http.get(link(export["download_url"]))
    assert rows_of("ndjson", got.content) == ROWS


@pytest.mark.parametrize("fmt", FILES)
async def test_a_paid_mcp_convert_links_the_export_after_the_parquet(
    fmt: str, paid_app: kit.AppHarness
) -> None:
    args = {"content_base64": kit.b64(CSV), "filename": "sales.csv", "output_format": fmt}
    async with kit.mcp_over_http(paid_app.app) as client:
        unpaid = await client.call_tool("convert_to_parquet", args)
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        paid = await client.call_tool("convert_to_parquet", args, meta=meta)
    assert not paid.is_error, paid.structured_content
    assert paid.meta["x402/payment-response"]["success"] is True
    export = paid.structured_content["export"]
    links = [c for c in paid.content if c.type == "resource_link"]
    assert [str(x.uri) for x in links] == [
        paid.structured_content["artifact"]["download_url"],  # links[0] is still the Parquet
        export["download_url"],
    ]
    assert links[0].mime_type == PARQUET_MIME
    assert links[1].mime_type == MEDIA_TYPES[fmt]
    assert links[1].name == f"sales.{EXTENSIONS[fmt]}"
    assert links[1].size == export["size_bytes"]
    got = await paid_app.http.get(link(export["download_url"]))
    assert hashlib.sha256(got.content).hexdigest() == export["sha256"]
    assert rows_of(fmt, got.content) == ROWS


# ------------------------------------------------------------------------------ withheld
async def test_a_failed_rest_settlement_deletes_both_files(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    facilitator.settle_ok = False
    r = await paid_app.paying.post("/v1/convert", json=body("csv"))
    assert r.status_code == 402
    assert "export" not in r.text
    assert len(facilitator.settled) == 1
    assert stored(paid_app.settings) == set()  # the Parquet and its export


@pytest.mark.parametrize(
    "setup",
    [{"settle_ok": False}, {"settle_error": RuntimeError("nonce reused")}],
    ids=["settle-false", "settle-raises"],
)
async def test_a_failed_mcp_settlement_deletes_both_files(
    setup: dict[str, Any], paid_app: kit.AppHarness
) -> None:
    args = {"content_base64": kit.b64(CSV), "filename": "x.csv", "output_format": "json"}
    async with kit.mcp_over_http(paid_app.app) as client:
        unpaid = await client.call_tool("convert_to_parquet", args)
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        for name, value in setup.items():
            setattr(paid_app.facilitator, name, value)
        result = await client.call_tool("convert_to_parquet", args, meta=meta)
    assert result.is_error
    assert result.structured_content["error"].startswith("Payment settlement failed")
    assert stored(paid_app.settings) == set()


async def test_an_export_that_cannot_be_stored_takes_the_parquet_with_it(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = paid_app.app.state.service.store
    real = store.put

    def put(src: Path, filename: str, **kwargs: Any) -> Any:
        if kwargs.get("media_type", PARQUET_MIME) != PARQUET_MIME:
            raise StorageUnavailable("Could not store the output file.", hint="Retry.")
        return real(src, filename, **kwargs)

    monkeypatch.setattr(store, "put", put)
    r = await paid_app.paying.post("/v1/convert", json=body("csv"))
    assert r.status_code == 503, r.text
    assert r.json()["error"]["code"] == "storage_unavailable"
    assert facilitator.settled == []
    assert stored(paid_app.settings) == set()  # _publish discards only its own artifact


async def test_an_export_whose_link_fails_takes_the_parquet_with_it(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = paid_app.app.state.service.store
    real = store.download_url

    def signed(base: str, art: Any) -> str:
        if art.media_type != PARQUET_MIME:
            raise StorageUnavailable("Could not create the download link.", hint="Retry.")
        return str(real(base, art))

    monkeypatch.setattr(store, "download_url", signed)
    r = await paid_app.paying.post("/v1/convert", json=body("xlsx"))
    assert r.status_code == 503, r.text
    assert facilitator.settled == []
    assert stored(paid_app.settings) == set()


async def test_an_export_over_its_cap_is_a_413_with_nothing_stored_or_settled(
    make_settings: Callable[..., Settings],
) -> None:
    fake = kit.FakeFacilitator()
    async with kit.running_app(make_settings(max_export_bytes=40), facilitator=fake) as h:
        r = await h.paying.post("/v1/convert", json=body("csv"))
        assert r.status_code == 413, r.text
        error = r.json()["error"]
        assert error["code"] == "input_too_large"
        assert (
            error["message"] == "The csv export is 47 bytes, over the 40 bytes limit for an export."
        )
        assert "omit output_format" in error["hint"].lower()
        assert "not charged" in error["hint"]
        assert len(fake.verified) == 1
        assert fake.settled == []
        assert stored(h.settings) == set()


async def test_an_xlsx_over_the_cell_cap_is_a_413_with_nothing_stored_or_settled(
    make_settings: Callable[..., Settings],
) -> None:
    fake = kit.FakeFacilitator()
    async with kit.running_app(make_settings(max_export_xlsx_cells=5), facilitator=fake) as h:
        r = await h.paying.post("/v1/convert", json=body("xlsx"))
        assert r.status_code == 413, r.text
        assert r.json()["error"]["message"] == (
            "The table has 6 cells (2 rows x 3 columns), over the 5-cell limit for an xlsx export."
        )
        assert r.json()["error"]["hint"].startswith("Ask for csv or ndjson instead")
        assert fake.settled == []
        assert stored(h.settings) == set()


async def test_a_markdown_export_with_no_row_that_fits_is_a_413_unpaid(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # Before: 200 and settled for $0.02, with export.text the header alone, rows 0, and a note
    # to ask for csv or ndjson, a second paid call (review 2026-11-30). Long text cells do it:
    # eleven columns of 2,100 Chinese characters, cut to 2,000 (3 bytes each), pass 64 KiB.
    text = "数据清洗与转换" * 300
    data = ",".join(f"answer_{i}" for i in range(11)) + "\n"
    data += "".join(",".join([text] * 11) + "\n" for _ in range(3))
    r = await paid_app.paying.post("/v1/convert", json=body("markdown", data.encode()))
    assert r.status_code == 413, r.text
    error = r.json()["error"]
    assert error["code"] == "input_too_large"
    assert error["message"] == (
        "The table's first row alone is over the 64 KiB a markdown export holds."
    )
    assert error["hint"].startswith("Ask for csv or ndjson instead")
    assert "not charged" in error["hint"]
    assert len(facilitator.verified) == 1
    assert facilitator.settled == []
    assert stored(paid_app.settings) == set()


# ------------------------------------------------------------------------------ budget, expiry
async def test_the_budget_counts_the_export(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    async with kit.running_app(make_settings(), facilitator=kit.FakeFacilitator()) as h:
        sizes = (await h.paying.post("/v1/convert", json=body("csv"))).json()
    both = sizes["artifact"]["size_bytes"] + sizes["export"]["size_bytes"]
    fake = kit.FakeFacilitator()
    tight = make_settings(artifact_dir=tmp_path / "tight", artifact_max_total_bytes=both - 1)
    async with kit.running_app(tight, facilitator=fake) as h:
        r = await h.paying.post("/v1/convert", json=body("csv"))
        assert r.status_code == 503, r.text  # the Parquet fits alone; with its export it does not
        assert r.json()["error"]["code"] == "busy"
        assert fake.settled == []
        assert stored(h.settings) == set()
        alone = await h.paying.post("/v1/convert", json=body())
        assert alone.status_code == 200, alone.text


async def test_both_links_die_the_same_second(
    paid_app: kit.AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = await paid_app.paying.post("/v1/convert", json=body("csv"))
    artifact, export = r.json()["artifact"], r.json()["export"]
    store = paid_app.app.state.service.store
    parquet_record, _ = store.get(artifact["id"])
    export_record, _ = store.get(export["provenance"]["manifest"]["artifact_id"])
    assert export_record.expires_at == parquet_record.expires_at
    urls = [link(artifact["download_url"]), link(export["download_url"])]
    assert [(await paid_app.http.get(u)).status_code for u in urls] == [200, 200]
    later = parquet_record.expires_at + 1
    monkeypatch.setattr(
        artifacts, "time", SimpleNamespace(time=lambda: later, monotonic=time.monotonic)
    )
    assert [(await paid_app.http.get(u)).status_code for u in urls] == [404, 404]


# ------------------------------------------------------------------------------ before the quote
async def _refused_unquoted(r: httpx.Response, facilitator: kit.FakeFacilitator) -> dict[str, Any]:
    assert r.status_code == 400, r.text
    assert "payment-required" not in r.headers
    assert facilitator.verified == []
    assert facilitator.settled == []
    error: dict[str, Any] = r.json()["error"]
    assert error["code"] == "invalid_request"
    return error


async def test_an_unknown_format_on_rest_is_refused_paid_or_not_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    headers = await payment_header(paid_app, "/v1/convert", json=body())
    for extra in ({}, headers):
        r = await paid_app.http.post("/v1/convert", json=body("xls"), headers=extra)
        error = await _refused_unquoted(r, facilitator)
        assert error["message"] == "The request body is invalid."
        assert error["details"]["problems"] == [
            {
                "field": "output_format",
                "problem": "Input should be 'parquet', 'csv', 'json', 'ndjson', 'jsonl', "
                "'xlsx' or 'markdown'",
            }
        ]


async def test_an_unknown_format_on_the_form_is_refused_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    headers = await payment_header(
        paid_app, "/v1/convert/upload", files={"file": ("a.csv", CSV, "text/csv")}
    )
    r = await paid_app.http.post(
        "/v1/convert/upload",
        data={"output_format": "XLSX"},
        files={"file": ("a.csv", CSV, "text/csv")},
        headers=headers,
    )
    error = await _refused_unquoted(r, facilitator)
    assert error["message"] == (
        "output_format 'XLSX' is not one of: parquet, csv, json, ndjson, jsonl, xlsx, markdown."
    )


async def test_a_form_part_the_route_does_not_take_is_refused_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # Before: a probe sent sheet= as a form field; the call settled and the first sheet came
    # back as Parquet, the field ignored.
    headers = await payment_header(
        paid_app, "/v1/convert/upload", files={"file": ("a.csv", CSV, "text/csv")}
    )
    r = await paid_app.http.post(
        "/v1/convert/upload",
        data={"sheet": "Totals"},
        files={"file": ("a.csv", CSV, "text/csv")},
        headers=headers,
    )
    error = await _refused_unquoted(r, facilitator)
    assert error["message"] == "/v1/convert/upload does not take sheet."
    assert (
        error["hint"] == "Its form fields are: file, options, output_format; you were not charged."
    )


async def test_a_text_field_sent_as_a_file_part_is_refused_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # Before: quoted (402), and the paid retry verified, then FastAPI's untyped "The request
    # body is invalid.": the route's Form(str) got an UploadFile (review 2026-11-30).
    headers = await payment_header(
        paid_app, "/v1/convert/upload", files={"file": ("a.csv", CSV, "text/csv")}
    )
    for part in ("output_format", "options"):
        value = b"csv" if part == "output_format" else b"{}"
        for extra in ({}, headers):
            r = await paid_app.http.post(
                "/v1/convert/upload",
                files={
                    part: ("value.txt", value, "text/plain"),
                    "file": ("a.csv", CSV, "text/csv"),
                },
                headers=extra,
            )
            error = await _refused_unquoted(r, facilitator)
            assert error["message"] == f"{part} must be a text field, not a file part."
            assert error["hint"] == (
                "Send it as a plain form field, without a filename; you were not charged."
            )
    both = {
        "options": ("o.json", b"{}", "application/json"),
        "output_format": ("f.txt", b"csv", "text/plain"),
        "file": ("a.csv", CSV, "text/csv"),
    }
    r = await paid_app.http.post("/v1/convert/upload", files=both, headers=headers)
    error = await _refused_unquoted(r, facilitator)
    assert error["message"] == "options and output_format must be text fields, not file parts."
    assert error["hint"] == (
        "Send them as plain form fields, without a filename; you were not charged."
    )


async def test_a_body_field_in_the_query_string_is_refused_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # Before: quoted, verified, settled for $0.02 and answered with export null, on both
    # routes: FastAPI drops a query parameter a route does not declare (review 2026-11-30).
    headers = await payment_header(paid_app, "/v1/convert", json=body())
    for extra in ({}, headers):
        r = await paid_app.http.post("/v1/convert?output_format=csv", json=body(), headers=extra)
        error = await _refused_unquoted(r, facilitator)
        assert error["message"] == (
            "/v1/convert reads output_format from its JSON body, not from the query string."
        )
        assert error["hint"] == "Send it in the JSON body; you were not charged."
    upload = {"files": {"file": ("a.csv", CSV, "text/csv")}}
    headers = await payment_header(paid_app, "/v1/convert/upload", **upload)
    for extra in ({}, headers):
        r = await paid_app.http.post(
            "/v1/convert/upload?options=%7B%7D&output_format=csv", headers=extra, **upload
        )
        error = await _refused_unquoted(r, facilitator)
        assert error["message"] == (
            "/v1/convert/upload reads options and output_format from its form, not from the "
            "query string."
        )
        assert error["hint"] == "Send them in the form; you were not charged."
    # A query parameter no route reads is not one the caller meant for it: still quoted.
    probe = await paid_app.http.post("/v1/convert?utm_source=x", json=body("csv"))
    assert probe.status_code == 402


async def test_a_part_after_a_large_file_is_refused_by_the_route_unpaid(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    # FormPeek reads the first 1 MiB: a part after a larger file is only seen by the route,
    # after the verify. It is still refused, and never settled.
    big = b"a,b\n" + b"1,2\n" * 400_000  # 1.6 MB
    boundary = "aimartboundary"
    form = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="b.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        + big
        + (
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="sheet"\r\n\r\n1\r\n'
            f"--{boundary}--\r\n"
        ).encode()
    )
    headers = await payment_header(
        paid_app, "/v1/convert/upload", files={"file": ("a.csv", CSV, "text/csv")}
    )

    async def streamed() -> AsyncIterator[bytes]:  # in 64 KiB messages, as an upload arrives
        for start in range(0, len(form), 64 * 1024):
            yield form[start : start + 64 * 1024]

    r = await paid_app.http.post(
        "/v1/convert/upload",
        content=streamed(),
        headers={**headers, "content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert r.status_code == 400, r.text
    assert r.json()["error"]["message"] == "/v1/convert/upload does not take sheet."
    assert len(facilitator.verified) == 1
    assert facilitator.settled == []
    assert stored(paid_app.settings) == set()


async def test_an_unknown_format_over_mcp_is_refused_before_any_verify(
    paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    good = {"content_base64": kit.b64(CSV), "filename": "x.csv"}
    bad = {**good, "output_format": "pdf"}
    async with kit.mcp_over_http(paid_app.app) as client:
        unpaid = await client.call_tool("convert_to_parquet", good)
        meta = await kit.mcp_payment_meta(kit.paying_client(), unpaid.structured_content)
        for extra in ({}, {"meta": meta}):
            result = await client.call_tool("convert_to_parquet", bad, **extra)
            assert result.is_error
            text = result.content[0].text  # type: ignore[union-attr]
            assert text.startswith("Error executing tool convert_to_parquet: ")
            assert "output_format" in text
            assert "x402Version" not in text  # never a PaymentRequired
    assert facilitator.verified == []


@pytest.mark.parametrize("path", ["/v1/inspect", "/v1/preview", "/v1/query"])
async def test_an_export_id_where_parquet_is_read_is_a_typed_422_unpaid(
    path: str, paid_app: kit.AppHarness, facilitator: kit.FakeFacilitator
) -> None:
    converted = (await paid_app.paying.post("/v1/convert", json=body("csv"))).json()
    export_id = converted["export"]["provenance"]["manifest"]["artifact_id"]
    payload: dict[str, Any] = {"artifact_id": export_id}
    if path == "/v1/query":
        payload["sql"] = "SELECT count(*) FROM data"
    r = await paid_app.paying.post(path, json=payload)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == {
        "code": "invalid_input",
        "message": "artifact_id names a csv export, not a Parquet artifact.",
        "hint": "Pass artifact.id from the convert result: these tools read the Parquet, and an "
        "export is a download; you were not charged.",
    }
    assert len(facilitator.settled) == 1  # the convert's
    assert len(facilitator.verified) == 2  # quoted and verified, as an expired id is


# ------------------------------------------------------------------------------ discovery text
async def test_every_published_description_names_the_output_formats(
    paid_app: kit.AppHarness,
) -> None:
    for text in (DESCRIPTION, BY_KEY["convert"].summary, BY_KEY["convert_upload"].summary):
        for name in ("CSV", "JSON", "NDJSON", "Excel", "Markdown"):
            assert name in text, (name, text)
    assert "CSV, JSON or Excel" in GUIDANCE
    assert len(GUIDANCE) < 300
    llms = llms_txt(paid_app.settings)
    [line] = [x for x in llms.splitlines() if "`output_format`" in x]
    assert ", ".join(EXPORT_FORMATS) in line
    assert "64 MB" in line
    assert "500,000 cells" in line
    server = json.loads((ROOT / "server.json").read_text())
    assert "CSV, JSON or Excel" in server["description"]
    skill = (ROOT / "skills" / "aimart-parquet" / "SKILL.md").read_text()
    assert "CSV, JSON, NDJSON, Excel or Markdown" in skill.split("---")[1]
    index = (await paid_app.http.get("/")).json()
    assert index["output_formats"] == list(OUTPUT_FORMATS)
    async with kit.mcp_over_http(paid_app.app) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    convert = tools["convert_to_parquet"]
    assert "output_format" in convert.description
    assert "500,000 cells" in convert.description
    schema = json.dumps(convert.input_schema["properties"]["output_format"])
    for fmt in OUTPUT_FORMATS:
        assert f'"{fmt}"' in schema  # the enum at the top level, where agents read it


async def test_the_openapi_and_bazaar_schemas_offer_output_format(
    paid_app: kit.AppHarness,
) -> None:
    spec = (await paid_app.http.get("/openapi.json")).json()
    convert_body = spec["components"]["schemas"]["ConvertBody"]["properties"]
    assert convert_body["output_format"]["anyOf"][0]["enum"] == list(OUTPUT_FORMATS)
    options = spec["components"]["schemas"]["ConvertOptions"]["properties"]
    assert "output_format" not in options  # beside options, never inside (the Actor pins them)
    assert "INPUT" in options["format"]["description"]
    upload = spec["components"]["schemas"]["Body_convert_upload_v1_convert_upload_post"]
    assert "output_format" in upload["properties"]
    props = EXAMPLES["convert"]["input_schema"]["properties"]
    assert props["output_format"]["enum"] == list(OUTPUT_FORMATS)
    upload_props = EXAMPLES["convert_upload"]["input_schema"]["properties"]
    assert upload_props["output_format"]["type"] == "string"
    quote = kit.payment_required(await paid_app.http.post("/v1/convert", json={}))
    bazaar = quote["extensions"]["bazaar"]
    assert "output_format" in json.dumps(bazaar)
