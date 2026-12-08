"""The Apify Actor (apify/): its per-input work, its charges, and the files Apify reads.

The work (``aimart_actor.core``) runs here without the Apify SDK, against the package's real
``Service`` (in-process, ``isolate=False``) and a stub of the platform that records every charge,
stored record and dataset item. The rule under test is the hosted service's: a failure is never
charged, and nothing is delivered unpaid. No network: the fetcher is replaced where the service
calls it, as in ``test_service.py``.
"""

from __future__ import annotations

import ast
import base64
import dataclasses
import hashlib
import importlib
import io
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import jsonschema
import openpyxl
import pyarrow.parquet as pq
import pytest

from aimart_parquet import service as service_module
from aimart_parquet.config import Settings
from aimart_parquet.engine.export import MEDIA_TYPES, export_hint
from aimart_parquet.engine.models import EXPORT_FORMATS, OUTPUT_FORMATS, ConvertOptions, InputFormat
from aimart_parquet.errors import InputTooLarge, InvalidRequest
from aimart_parquet.service import SourceRef
from aimart_parquet.sources import Fetched

if TYPE_CHECKING:
    from aimart_parquet.service import Service

ROOT = Path(__file__).resolve().parents[2]
ACTOR = ROOT / "apify"
PINS = ACTOR / "requirements.lock"  # not a .txt: test_dependabot_leaves_the_pins_alone
SAMPLE = ROOT / "docs" / "examples" / "sales.csv"
SAMPLE_URL = "https://raw.githubusercontent.com/balogvn/aimart/main/docs/examples/sales.csv"
if str(ACTOR) not in sys.path:
    sys.path.insert(0, str(ACTOR))
core = importlib.import_module("aimart_actor.core")

pytestmark = pytest.mark.anyio


class Killed(BaseException):
    """The process dies (a migration, a crash): nothing in the Actor catches it."""


@dataclass
class StubPlatform:
    """``core.Platform`` with a budget counted in events, recording everything it is asked.

    Its storages (records, dataset items) and charges outlive a run, as the platform's do when
    it restarts a run (a migration or a resurrection): call ``core.run`` again on the same stub.
    ``kill_after`` names steps (``charge:<event>``, ``push``, ``remember:<state>``,
    ``save:<prefix>`` and ``discard:<prefix>``, the prefix being ``parquet`` or ``export``) after
    which the process dies, once each, the step itself done. ``fail`` names ``remember:<state>``
    and ``discard:<prefix>`` steps that raise an API error instead of being done, once per
    entry. ``calls`` lists the saves, discards, charges and pushes in order.
    """

    budget: int | None = None  # events the run's maximum charge still covers; None: unlimited
    charge_answers: list[bool | Exception | None] = field(default_factory=list)
    charges: list[tuple[str, str]] = field(default_factory=list)
    saved: dict[str, bytes] = field(default_factory=dict)
    content_types: dict[str, str] = field(default_factory=dict)
    saves: list[str] = field(default_factory=list)
    discarded: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    records: dict[str, Any] = field(default_factory=dict)
    kill_after: set[str] = field(default_factory=set)
    fail: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Its own copies of what it uses up: a parametrized list is made once per process, so
        # when one process runs the suite twice (mutmut's default fork mode does), the second
        # run found it empty.
        self.charge_answers = list(self.charge_answers)
        self.kill_after = set(self.kill_after)
        self.fail = list(self.fail)

    def _step(self, name: str) -> None:
        if name in self.kill_after:
            self.kill_after.discard(name)
            raise Killed(name)

    def _api(self, name: str) -> None:
        if name in self.fail:
            self.fail.remove(name)
            msg = f"API error at {name}"
            raise OSError(msg)

    async def recall(self, key: str) -> Any:
        return json.loads(json.dumps(self.records[key])) if key in self.records else None

    async def remember(self, key: str, value: dict[str, Any]) -> None:
        self._api(f"remember:{value['state']}")
        self.records[key] = json.loads(json.dumps(value))
        self._step(f"remember:{value['state']}")

    async def last_index(self) -> int:
        return int(self.items[-1]["index"]) if self.items else 0

    def affordable(self, event: str) -> bool:
        self.asked.append(event)
        return self.budget is None or self.budget >= 1

    async def charge(self, event: str, *, key: str) -> bool | None:
        self.calls.append(f"charge:{event}")
        answer = self.charge_answers.pop(0) if self.charge_answers else True
        if isinstance(answer, Exception):
            raise answer
        if answer:
            self.charges.append((event, key))
            if self.budget is not None:
                self.budget -= 1
        self._step(f"charge:{event}")
        return answer

    async def save(self, key: str, path: Path, *, content_type: str) -> str:
        self.saved[key] = await anyio.Path(path).read_bytes()
        self.content_types[key] = content_type
        self.saves.append(key)
        self.calls.append(f"save:{key}")
        self._step(f"save:{key.split('-', 1)[0]}")
        return f"https://api.apify.test/v2/key-value-stores/s/records/{key}?signature=x"

    async def discard(self, key: str) -> None:
        self._api(f"discard:{key.split('-', 1)[0]}")
        self.discarded.append(key)
        self.calls.append(f"discard:{key}")
        self.saved.pop(key, None)
        self.content_types.pop(key, None)
        self._step(f"discard:{key.split('-', 1)[0]}")

    async def exists(self, key: str) -> bool:
        return key in self.saved

    async def push(self, item: dict[str, Any]) -> None:
        # What the platform stores: JSON. A value JSON cannot hold must fail here, as it would.
        self.calls.append("push")
        self.items.append(json.loads(json.dumps(item)))
        self._step("push")

    @property
    def events(self) -> list[str]:
        return [event for event, _ in self.charges]


@pytest.fixture
def service(tmp_path: Path) -> Service:
    built: Service = core.build_service(tmp_path, isolate=False)
    return built


@dataclass
class Net:
    """Stands in for the network: url -> the bytes its server sends; ``asked`` records fetches."""

    served: dict[str, bytes]
    asked: list[str] = field(default_factory=list)


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> Net:
    net = Net(served={SAMPLE_URL: SAMPLE.read_bytes()})

    async def fake_fetch(url: str, dest: Path, **kwargs: Any) -> Fetched:
        net.asked.append(url)
        assert kwargs["allow_private"] is False  # the guard stays on, whatever the input
        body = net.served[url]
        await anyio.Path(dest).write_bytes(body)
        return Fetched(
            path=dest, filename=url.rsplit("/", 1)[-1], content_type=None, size=len(body)
        )

    monkeypatch.setattr(service_module, "fetch_url", fake_fetch)
    return net


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def rows_of(parquet: bytes) -> int:
    return int(pq.ParquetFile(io.BytesIO(parquet)).metadata.num_rows)


# ------------------------------------------------------------------ conversions


async def test_a_url_input_is_converted_stored_and_charged_once(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    summary = await core.run({"urls": [SAMPLE_URL]}, service, platform)

    [item] = platform.items
    assert item["status"] == "converted"
    assert item["input"] == SAMPLE_URL
    assert item["fileName"] == "sales.parquet"
    assert item["rows"] == 6
    assert item["parquetKey"] == "parquet-001-sales.parquet"
    assert item["parquetUrl"].endswith("parquet-001-sales.parquet?signature=x")
    assert [c["name"] for c in item["columns"]] == [
        "order_id",
        "order_date",
        "region",
        "units",
        "unit_price",
    ]
    assert item["report"]["source_format"] == "csv"
    assert rows_of(platform.saved["parquet-001-sales.parquet"]) == 6
    assert item["sizeBytes"] == len(platform.saved["parquet-001-sales.parquet"])
    # One event, after the file was stored, under a key unique to this input.
    assert platform.charges == [("file-converted", "parquet-001-sales.parquet-convert")]
    assert item["charged"] == ["file-converted"]
    assert "query" not in item
    assert summary.converted == 1
    assert summary.charged == {"file-converted": 1, "query-run": 0}
    # Nothing is left in the service's own store: the run's key-value store holds the output.
    assert list((service.settings.artifact_dir).glob("*/*")) == []


async def test_a_base64_input_is_converted_under_its_file_name(service: Service) -> None:
    platform = StubPlatform()
    raw = {"files": [{"fileName": "orders.csv", "contentBase64": b64(SAMPLE.read_bytes())}]}
    await core.run(raw, service, platform)

    [item] = platform.items
    assert item["status"] == "converted"
    assert item["input"] == "file:orders.csv"
    assert item["fileName"] == "orders.parquet"
    assert rows_of(platform.saved["parquet-001-orders.parquet"]) == 6
    assert platform.events == ["file-converted"]


async def test_urls_come_first_then_files_one_item_each(service: Service, fetched: Net) -> None:
    platform = StubPlatform()
    raw = {"urls": [SAMPLE_URL], "files": [{"contentBase64": b64(SAMPLE.read_bytes())}]}
    await core.run(raw, service, platform)
    assert [(i["index"], i["input"], i["status"]) for i in platform.items] == [
        (1, SAMPLE_URL, "converted"),
        (2, "file:input-2", "converted"),
    ]
    assert platform.events == ["file-converted", "file-converted"]
    assert set(platform.saved) == {"parquet-001-sales.parquet", "parquet-002-data.parquet"}


async def test_options_reach_the_engine(service: Service, fetched: Net) -> None:
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL], "options": {"infer_types": False}}, service, platform)
    [item] = platform.items
    assert {c["type"] for c in item["columns"]} == {"string"}


# ------------------------------------------------------------------ refusals: never charged


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ({"files": [{"fileName": "x.csv", "contentBase64": "!!!not base64!!!"}]}, None),
        (
            {"files": [{"fileName": "x.bin", "contentBase64": b64(b"\x00\x01\x02garbage" * 50)}]},
            None,
        ),
        ({"urls": ["http://127.0.0.1/data.csv"]}, "url_not_allowed"),
        ({"urls": ["http://169.254.169.254/latest/meta-data/"]}, "url_not_allowed"),
    ],
    ids=["bad-base64", "unreadable-bytes", "loopback-url", "metadata-url"],
)
async def test_a_refused_input_is_reported_and_not_charged(
    service: Service, raw: dict[str, Any], code: str | None
) -> None:
    platform = StubPlatform()
    summary = await core.run(raw, service, platform)

    [item] = platform.items
    assert item["status"] == "failed"
    assert item["charged"] == []
    assert item["error"]["code"]
    assert item["error"]["hint"]  # every refusal says what to do next
    if code is not None:
        assert item["error"]["code"] == code
    assert platform.charges == []
    assert platform.saved == {}
    assert summary.failed == 1
    assert summary.charged == {"file-converted": 0, "query-run": 0}


async def test_a_failure_between_good_inputs_charges_only_the_good_ones(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    raw = {
        "urls": [SAMPLE_URL],
        "files": [
            {"fileName": "broken.xlsx", "contentBase64": b64(b"PK\x03\x04 not a workbook")},
            {"fileName": "ok.csv", "contentBase64": b64(SAMPLE.read_bytes())},
        ],
    }
    summary = await core.run(raw, service, platform)
    assert [i["status"] for i in platform.items] == ["converted", "failed", "converted"]
    assert platform.events == ["file-converted", "file-converted"]
    assert summary.message == "Converted 2 file(s); 1 failed (not charged)."


async def test_an_unexpected_exception_is_a_typed_unpaid_failure(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_: Any, **__: Any) -> Any:
        msg = "/secret/server/path exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr(service, "convert", boom)
    platform = StubPlatform()
    await core.run({"files": [{"contentBase64": b64(SAMPLE.read_bytes())}]}, service, platform)
    [item] = platform.items
    assert item["error"]["code"] == "internal_error"
    assert "/secret" not in json.dumps(item)  # the exception's text never reaches the caller
    assert platform.charges == []


async def test_a_storage_failure_charges_nothing(service: Service) -> None:
    class BrokenStore(StubPlatform):
        async def save(self, key: str, path: Path, *, content_type: str) -> str:
            msg = "key-value store unavailable"
            raise OSError(msg)

    platform = BrokenStore()
    await core.run({"files": [{"contentBase64": b64(SAMPLE.read_bytes())}]}, service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert platform.charges == []


# ------------------------------------------------------------------ path inputs


@pytest.mark.parametrize(
    "raw",
    [
        {"path": "/etc/passwd"},
        {"paths": ["/etc/passwd"]},
        {"urls": [SAMPLE_URL], "path": "/etc/passwd"},
        {"files": [{"path": "/etc/passwd"}]},
        {"files": [{"contentBase64": "YQ==", "filePath": "/etc/passwd"}]},
    ],
)
async def test_local_path_inputs_are_refused_before_any_work(
    service: Service, fetched: Net, raw: dict[str, Any]
) -> None:
    platform = StubPlatform()
    with pytest.raises(InvalidRequest):
        await core.run(raw, service, platform)
    assert platform.items == []
    assert platform.charges == []
    assert fetched.asked == []


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "/etc/passwd", "../../etc/passwd", "ftp://example.com/a.csv"]
)
async def test_a_url_that_names_a_local_file_is_refused_unpaid(service: Service, url: str) -> None:
    platform = StubPlatform()
    await core.run({"urls": [url]}, service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert item["error"]["code"] == "url_not_allowed"
    assert platform.charges == []
    assert platform.saved == {}


def test_the_service_runs_in_remote_mode_with_the_ssrf_guard_on(service: Service) -> None:
    assert service.local_mode is False  # remote mode refuses SourceRef(path=...)
    assert service.settings.allow_private_urls is False
    assert service.settings.max_concurrent_jobs == 1


def test_the_environment_cannot_open_the_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AIMART_ALLOW_PRIVATE_URLS", "true")
    monkeypatch.setenv("AIMART_ISOLATE_JOBS", "false")
    built = core.build_service(tmp_path)
    assert built.settings.allow_private_urls is False
    assert built.settings.isolate_jobs is True  # the default: crash isolation and the job cap
    defaults = Settings(_env_file=None)
    for limit in ("max_input_bytes", "job_memory_limit_mb", "convert_timeout_s", "max_query_rows"):
        assert getattr(built.settings, limit) == getattr(defaults, limit)


# ------------------------------------------------------------------ queries


QUERY = "SELECT region, sum(units) AS units FROM data GROUP BY region ORDER BY region"


async def test_a_query_runs_over_each_file_and_is_charged_once_each(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    raw = {"urls": [SAMPLE_URL], "sql": QUERY}
    summary = await core.run(raw, service, platform)

    [item] = platform.items
    assert item["sql"] == QUERY
    assert item["query"]["columns"] == ["region", "units"]
    totals: dict[str, int] = {}
    for line in SAMPLE.read_text().splitlines()[1:]:
        region, units = line.split(",")[2:4]
        totals[region] = totals.get(region, 0) + int(units)
    assert item["query"]["rows"] == [[region, totals[region]] for region in sorted(totals)]
    assert item["query"]["truncated"] is False
    assert platform.charges == [
        ("file-converted", "parquet-001-sales.parquet-convert"),
        ("query-run", "parquet-001-sales.parquet-query"),
    ]
    assert item["charged"] == ["file-converted", "query-run"]
    assert summary.message == "Converted 1 file(s), ran 1 query."


async def test_query_limit_caps_the_rows(service: Service, fetched: Net) -> None:
    platform = StubPlatform()
    await core.run(
        {"urls": [SAMPLE_URL], "sql": "SELECT * FROM data", "queryLimit": 2}, service, platform
    )
    [item] = platform.items
    assert len(item["query"]["rows"]) == 2
    assert item["query"]["truncated"] is True


async def test_a_failed_query_is_not_charged_and_the_conversion_still_is(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    await core.run(
        {"urls": [SAMPLE_URL], "sql": "SELECT no_such_column FROM data"}, service, platform
    )
    [item] = platform.items
    assert item["status"] == "converted"
    assert "query" not in item
    assert item["queryError"]["code"] == "query_failed"
    assert platform.events == ["file-converted"]


@pytest.mark.parametrize(
    "sql", ["DELETE FROM data", "SELECT 1; SELECT 2", "SELEC * FROM data", "COPY data TO 'x.csv'"]
)
async def test_sql_that_can_only_fail_refuses_the_run_before_any_fetch(
    service: Service, fetched: Net, sql: str
) -> None:
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL, SAMPLE_URL], "sql": sql}, service, platform)
    assert [i["status"] for i in platform.items] == ["failed", "failed"]
    assert {i["error"]["code"] for i in platform.items} == {"query_rejected"}
    assert fetched.asked == []
    assert platform.charges == []


async def test_a_query_result_too_large_for_a_dataset_item_is_not_charged(
    service: Service, fetched: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "MAX_QUERY_JSON_BYTES", 50)
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL], "sql": "SELECT * FROM data"}, service, platform)
    [item] = platform.items
    assert item["queryError"]["code"] == "input_too_large"
    assert platform.events == ["file-converted"]


# ------------------------------------------------------------------ the run's maximum charge


async def test_no_budget_means_no_work_and_no_charge(service: Service, fetched: Net) -> None:
    platform = StubPlatform(budget=0)
    summary = await core.run({"urls": [SAMPLE_URL, SAMPLE_URL]}, service, platform)
    assert [i["status"] for i in platform.items] == ["skipped", "skipped"]
    assert {i["error"]["code"] for i in platform.items} == {"charge_limit_reached"}
    assert fetched.asked == []
    assert platform.charges == []
    assert summary.skipped == 2
    assert "maximum charge was reached" in summary.message


async def test_the_run_stops_at_its_maximum_charge(service: Service, fetched: Net) -> None:
    platform = StubPlatform(budget=2)
    await core.run({"urls": [SAMPLE_URL] * 3, "sql": QUERY}, service, platform)
    first, second, third = platform.items
    # File 1 and its query fit; file 2 is converted, its query no longer fits; file 3 is not
    # even fetched.
    assert first["charged"] == ["file-converted", "query-run"]
    assert second["status"] == "skipped"
    assert third["status"] == "skipped"
    assert platform.events == ["file-converted", "query-run"]
    assert fetched.asked == [SAMPLE_URL]


async def test_a_query_that_no_longer_fits_keeps_the_conversion(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform(budget=1)
    await core.run({"urls": [SAMPLE_URL, SAMPLE_URL], "sql": QUERY}, service, platform)
    first, second = platform.items
    assert first["status"] == "converted"
    assert first["charged"] == ["file-converted"]
    assert first["queryError"]["code"] == "charge_limit_reached"
    assert "query" not in first
    assert second["status"] == "skipped"
    assert platform.events == ["file-converted"]


async def test_a_conversion_whose_charge_is_refused_is_withdrawn(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform(charge_answers=[False])
    await core.run({"urls": [SAMPLE_URL, SAMPLE_URL]}, service, platform)
    first, second = platform.items
    assert first["status"] == "skipped"
    assert "parquetUrl" not in first
    assert platform.discarded == ["parquet-001-sales.parquet"]
    assert platform.saved == {}
    assert second["status"] == "skipped"  # the run stops at the limit
    assert platform.charges == []


async def test_a_charge_that_errors_withdraws_the_output(service: Service, fetched: Net) -> None:
    platform = StubPlatform(charge_answers=[RuntimeError("API unavailable")])
    await core.run({"urls": [SAMPLE_URL]}, service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert item["error"]["code"] == "charge_failed"
    assert "parquetUrl" not in item
    assert platform.saved == {}
    assert platform.charges == []


async def test_a_query_whose_charge_is_refused_drops_its_rows(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform(charge_answers=[True, False])
    await core.run({"urls": [SAMPLE_URL], "sql": QUERY}, service, platform)
    [item] = platform.items
    assert "query" not in item
    assert item["queryError"]["code"] == "charge_limit_reached"
    assert item["charged"] == ["file-converted"]


async def test_a_run_that_is_not_pay_per_event_delivers_and_lists_no_charge(
    service: Service, fetched: Net
) -> None:
    """Before the owner sets prices a run charges nothing; its items must not claim charges."""
    platform = StubPlatform(charge_answers=[None, None])
    summary = await core.run({"urls": [SAMPLE_URL], "sql": QUERY}, service, platform)
    [item] = platform.items
    assert item["status"] == "converted"
    assert "query" in item
    assert item["charged"] == []
    assert platform.saved
    assert summary.charged == {"file-converted": 0, "query-run": 0}


# ------------------------------------------------------------------ restarts: no second charge


def two_files() -> dict[str, Any]:
    return {
        "files": [
            {"fileName": "a.csv", "contentBase64": b64(SAMPLE.read_bytes())},
            {"fileName": "b.csv", "contentBase64": b64(SAMPLE.read_bytes())},
        ],
        "sql": QUERY,
    }


ONCE_EACH = [
    ("file-converted", "parquet-001-a.parquet-convert"),
    ("query-run", "parquet-001-a.parquet-query"),
    ("file-converted", "parquet-002-b.parquet-convert"),
    ("query-run", "parquet-002-b.parquet-query"),
]


async def test_a_restarted_run_charges_nothing_twice_and_reports_each_input_once(
    service: Service,
) -> None:
    """The platform restarts a migrated or resurrected run from the start with the same
    storages; the SDK forgets an idempotency key after three minutes, so the Actor must."""
    platform = StubPlatform()
    first = await core.run(two_files(), service, platform)
    again = await core.run(two_files(), service, platform)
    assert platform.charges == ONCE_EACH
    assert [i["index"] for i in platform.items] == [1, 2]
    assert again.message == first.message == "Converted 2 file(s), ran 2 queries."
    assert again.charged == {"file-converted": 2, "query-run": 2}


@pytest.mark.parametrize(
    "step",
    [
        "remember:storing",
        "save:parquet",
        "charge:query-run",
        "remember:ready",
        "push",
        "remember:pushed",
    ],
)
async def test_a_run_killed_mid_input_resumes_without_a_second_charge_or_item(
    service: Service, step: str
) -> None:
    platform = StubPlatform(kill_after={step})
    with pytest.raises(Killed):
        await core.run(two_files(), service, platform)
    summary = await core.run(two_files(), service, platform)
    assert platform.charges == ONCE_EACH
    assert [i["index"] for i in platform.items] == [1, 2]
    assert [i["charged"] for i in platform.items] == [["file-converted", "query-run"]] * 2
    assert all("query" in i for i in platform.items)
    assert summary.charged == {"file-converted": 2, "query-run": 2}
    assert set(platform.saved) == {i["parquetKey"] for i in platform.items}


async def test_a_run_killed_while_its_conversion_was_charged_delivers_that_file(
    service: Service,
) -> None:
    """The charge went through and the process died before the item was written: the next
    attempt delivers the stored file without converting or charging it again; the query that
    never ran is reported as not run, unpaid."""
    raw = {"files": [{"fileName": "a.csv", "contentBase64": b64(SAMPLE.read_bytes())}]}
    raw["sql"] = QUERY  # type: ignore[assignment]
    platform = StubPlatform(kill_after={"charge:file-converted"})
    with pytest.raises(Killed):
        await core.run(raw, service, platform)
    calls: list[Any] = []

    async def must_not_convert(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError

    service.convert = must_not_convert  # type: ignore[method-assign]
    await core.run(raw, service, platform)
    [item] = platform.items
    assert item["status"] == "converted"
    assert item["parquetKey"] in platform.saved
    assert item["charged"] == ["file-converted"]
    assert item["queryError"]["code"] == "query_interrupted"
    assert "not charged" in item["queryError"]["hint"]
    assert platform.charges == [("file-converted", "parquet-001-a.parquet-convert")]
    assert calls == []


async def test_progress_from_another_input_is_ignored(service: Service) -> None:
    platform = StubPlatform()
    await core.run(two_files(), service, platform)
    other = two_files()
    other["sql"] = "SELECT count(*) AS n FROM data"
    await core.run(other, service, platform)
    assert len(platform.charges) == 8
    assert platform.items[2]["query"]["columns"] == ["n"]


async def test_progress_records_stay_out_of_the_file_collections(service: Service) -> None:
    """The platform checks a collection's records against its content types: a JSON progress
    record under a collection's prefix would be refused, and the run would stop."""
    platform = StubPlatform()
    await core.run(two_files() | {"outputFormat": "csv"}, service, platform)
    collections = load("key_value_store_schema.json")["collections"].values()
    prefixes = [collection["keyPrefix"] for collection in collections]
    assert platform.records
    assert not any(key.startswith(tuple(prefixes)) for key in platform.records)
    assert all(key.startswith(tuple(prefixes)) for key in platform.saved)
    # Once reported, an input's record is small: the dataset holds the item.
    assert all(len(json.dumps(r)) < 500 for r in platform.records.values())


# ------------------------------------------------------------------ the table in other formats
# Release 0.3.0 (2026-12-01) added convert's output_format: the cleaned table also as csv, json,
# ndjson, jsonl, xlsx or markdown, at the convert's price. The Actor offers it as outputFormat,
# with the hosted service's money rule: one file-converted event for the Parquet and its export,
# made after both are stored; an export that fails fails the input, unpaid, with nothing kept.

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADER = ("order_id", "order_date", "region", "units", "unit_price")


async def test_an_xlsx_export_is_stored_beside_the_parquet_and_charged_once(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    summary = await core.run({"urls": [SAMPLE_URL], "outputFormat": "xlsx"}, service, platform)

    [item] = platform.items
    export = item["export"]
    key = "export-001-sales.xlsx"
    assert export["format"] == "xlsx"
    assert export["fileName"] == "sales.xlsx"
    assert export["key"] == key
    assert export["url"].endswith(f"{key}?signature=x")
    assert export["rows"] == 6
    assert export["notes"] == []
    # Its own record, as an Excel workbook (the hosted service's type), beside the Parquet.
    assert export["mediaType"] == XLSX
    assert platform.content_types == {
        "parquet-001-sales.parquet": "application/vnd.apache.parquet",
        key: XLSX,
    }
    data = platform.saved[key]
    assert export["sizeBytes"] == len(data)
    assert export["sha256"] == hashlib.sha256(data).hexdigest()
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    rows = list(book["data"].iter_rows(values_only=True))
    book.close()
    assert rows[0] == HEADER
    assert len(rows) == 1 + 6
    assert rows[1][2] == "North"
    # One event for both files, made after both were stored, under the Parquet's key as before.
    assert platform.charges == [("file-converted", "parquet-001-sales.parquet-convert")]
    assert platform.calls == [
        "save:parquet-001-sales.parquet",
        f"save:{key}",
        "charge:file-converted",
        "push",
    ]
    assert item["charged"] == ["file-converted"]
    assert summary.charged == {"file-converted": 1, "query-run": 0}
    # The service's own copies of both files are gone: the run's key-value store holds them.
    assert list(service.settings.artifact_dir.glob("*/*")) == []


@pytest.mark.parametrize("fmt", ["csv", "json", "ndjson", "jsonl"])
async def test_every_file_export_is_stored_as_the_hosted_service_serves_it(
    service: Service, fetched: Net, fmt: str
) -> None:
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL], "outputFormat": fmt}, service, platform)
    [item] = platform.items
    key = f"export-001-sales.{fmt}"
    assert item["export"]["key"] == key
    assert platform.content_types[key] == MEDIA_TYPES[fmt] == item["export"]["mediaType"]
    text = platform.saved[key].decode()
    lines = text.splitlines()
    if fmt == "csv":
        assert lines[0] == ",".join(HEADER)
        assert len(lines) == 7
    elif fmt == "json":
        assert [list(row) for row in json.loads(text)] == [list(HEADER)] * 6
    else:
        assert [list(json.loads(line)) for line in lines] == [list(HEADER)] * 6
    assert platform.events == ["file-converted"]


async def test_a_markdown_export_is_inline_and_nothing_more_is_stored(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL], "outputFormat": "markdown"}, service, platform)
    [item] = platform.items
    export = item["export"]
    lines = export["text"].splitlines()
    assert lines[0] == "| " + " | ".join(HEADER) + " |"
    assert len(lines) == 2 + 6
    assert export["format"] == "markdown"
    assert export["rows"] == 6
    assert export["truncated"] is False
    assert not {"url", "key", "fileName"} & set(export)
    assert set(platform.saved) == {"parquet-001-sales.parquet"}
    assert platform.events == ["file-converted"]


async def test_a_markdown_export_cut_to_fit_says_so(service: Service) -> None:
    rows = "\n".join(f"{i},{i * 1.5}" for i in range(600))
    raw = {
        "files": [{"fileName": "long.csv", "contentBase64": b64(f"id,amount\n{rows}\n".encode())}],
        "outputFormat": "markdown",
    }
    platform = StubPlatform()
    await core.run(raw, service, platform)
    [item] = platform.items
    export = item["export"]
    assert item["rows"] == 600
    assert export["rows"] == service.settings.max_preview_rows == 500
    assert export["truncated"] is True
    assert "first 500 of 600 rows" in export["notes"][0]
    assert platform.events == ["file-converted"]


@pytest.mark.parametrize("extra", [{}, {"outputFormat": "parquet"}, {"outputFormat": None}])
async def test_without_an_export_the_run_is_what_it_was_before(
    service: Service, fetched: Net, extra: dict[str, Any]
) -> None:
    """outputFormat is optional and 'parquet' by default: such a run stores, reports and charges
    exactly what it did on 0.1.2, field for field."""
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL]} | extra, service, platform)
    [item] = platform.items
    assert list(item) == [
        "index",
        "input",
        "status",
        "fileName",
        "parquetKey",
        "parquetUrl",
        "sizeBytes",
        "sha256",
        "sourceFormat",
        "rows",
        "columns",
        "warnings",
        "report",
        "charged",
    ]
    assert platform.content_types == {"parquet-001-sales.parquet": "application/vnd.apache.parquet"}
    assert platform.charges == [("file-converted", "parquet-001-sales.parquet-convert")]


@pytest.mark.parametrize("cap", ["xlsx cells", "export bytes"])
async def test_an_export_that_cannot_be_written_fails_the_input_unpaid_and_stores_nothing(
    service: Service, fetched: Net, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    """As the hosted service refuses such a call: the service's 413 with its code, message and
    hint, no charge, and neither the Parquet nor a part of the export kept anywhere."""
    if cap == "xlsx cells":
        fmt = "xlsx"
        monkeypatch.setattr(service.settings, "max_export_xlsx_cells", 6 * 5 - 1)
    else:
        fmt = "csv"
        monkeypatch.setattr(
            service, "limits", dataclasses.replace(service.limits, max_export_bytes=100)
        )
    platform = StubPlatform()
    summary = await core.run({"urls": [SAMPLE_URL], "outputFormat": fmt}, service, platform)

    [item] = platform.items
    assert item["status"] == "failed"
    assert item["charged"] == []
    with pytest.raises(InputTooLarge) as hosted:
        await service.convert(
            SourceRef(content_base64=b64(SAMPLE.read_bytes())), ConvertOptions(), output_format=fmt
        )
    assert item["error"]["code"] == hosted.value.code == "input_too_large"
    assert item["error"]["message"] == hosted.value.message
    assert item["error"]["hint"] == hosted.value.hint == export_hint(fmt)
    assert platform.charges == []
    assert platform.saves == []
    assert platform.saved == {}
    assert summary.message == "Converted 0 file(s); 1 failed (not charged)."
    assert list(service.settings.artifact_dir.glob("*/*")) == []


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (False, "skipped", "charge_limit_reached"),
        (RuntimeError("API down"), "failed", "charge_failed"),
    ],
)
async def test_a_charge_that_does_not_go_through_withdraws_the_parquet_and_its_export(
    service: Service, fetched: Net, answer: bool | Exception, status: str, code: str
) -> None:
    platform = StubPlatform(charge_answers=[answer])
    await core.run({"urls": [SAMPLE_URL], "outputFormat": "csv"}, service, platform)
    [item] = platform.items
    assert item["status"] == status
    assert item["error"]["code"] == code
    assert "export" not in item
    assert "parquetUrl" not in item
    assert sorted(platform.discarded) == ["export-001-sales.csv", "parquet-001-sales.parquet"]
    assert platform.saved == {}
    assert platform.charges == []
    # Withdrawn before the item is pushed: no link in the dataset outlives its file.
    assert platform.calls.index("push") > max(
        platform.calls.index(f"discard:{key}") for key in platform.discarded
    )


async def test_an_export_the_key_value_store_refuses_withdraws_both_files_unpaid(
    service: Service, fetched: Net
) -> None:
    class RefusesExports(StubPlatform):
        async def save(self, key: str, path: Path, *, content_type: str) -> str:
            if key.startswith(core.EXPORT_PREFIX):
                msg = "content type not allowed in this collection"
                raise OSError(msg)
            return await super().save(key, path, content_type=content_type)

    platform = RefusesExports()
    await core.run({"urls": [SAMPLE_URL], "outputFormat": "xlsx"}, service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert item["error"]["code"] == "internal_error"
    assert sorted(platform.discarded) == ["export-001-sales.xlsx", "parquet-001-sales.parquet"]
    assert platform.saved == {}
    assert platform.charges == []


def one_file(fmt: str) -> dict[str, Any]:
    return {
        "files": [{"fileName": "a.csv", "contentBase64": b64(SAMPLE.read_bytes())}],
        "outputFormat": fmt,
    }


@pytest.mark.parametrize(
    "step", ["charge:file-converted", "remember:ready", "push", "remember:pushed"]
)
async def test_a_run_restarted_after_the_charge_neither_charges_nor_stores_again(
    service: Service, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The charge went through, then the process died: the next attempt delivers the stored
    Parquet and export as they are, without converting, storing or charging anything again."""
    platform = StubPlatform(kill_after={step})
    with pytest.raises(Killed):
        await core.run(one_file("xlsx"), service, platform)

    async def must_not_convert(*_: Any, **__: Any) -> Any:
        raise AssertionError

    monkeypatch.setattr(service, "convert", must_not_convert)
    await core.run(one_file("xlsx"), service, platform)
    [item] = platform.items
    assert item["status"] == "converted"
    assert item["charged"] == ["file-converted"]
    assert platform.charges == [("file-converted", "parquet-001-a.parquet-convert")]
    assert platform.saves == ["parquet-001-a.parquet", "export-001-a.xlsx"]
    assert set(platform.saved) == {item["parquetKey"], item["export"]["key"]}


@pytest.mark.parametrize("step", ["save:parquet", "save:export", "remember:storing"])
async def test_files_stored_before_a_restart_and_never_charged_leave_no_record_behind(
    service: Service, step: str
) -> None:
    """The process died after storing the Parquet or its export, before the charge: nobody paid
    for them and no item names them. A restart that can no longer convert the input (here the
    run's maximum charge is spent) deletes them; one that can, stores and charges them once."""
    platform = StubPlatform(kill_after={step})
    with pytest.raises(Killed):
        await core.run(one_file("xlsx"), service, platform)
    platform.budget = 0
    await core.run(one_file("xlsx"), service, platform)
    [item] = platform.items
    assert item["status"] == "skipped"
    assert platform.saved == {}
    assert platform.charges == []

    again = StubPlatform(kill_after={step})
    with pytest.raises(Killed):
        await core.run(one_file("xlsx"), service, again)
    await core.run(one_file("xlsx"), service, again)
    [item] = again.items
    assert again.charges == [("file-converted", "parquet-001-a.parquet-convert")]
    assert set(again.saved) == {"parquet-001-a.parquet", "export-001-a.xlsx"}


async def test_a_refused_charge_recorded_before_a_restart_is_reported_and_its_files_go(
    service: Service,
) -> None:
    """The charge was refused and the process died while the files were being deleted (the
    Parquet gone, the export not yet). The refusal was recorded first, so the restart deletes
    the export too and reports the input skipped; before, it delivered the item as charged."""
    platform = StubPlatform(charge_answers=[False], kill_after={"discard:parquet"})
    with pytest.raises(Killed):
        await core.run(one_file("csv"), service, platform)
    await core.run(one_file("csv"), service, platform)
    [item] = platform.items
    assert item["status"] == "skipped"
    assert item["error"]["code"] == "charge_limit_reached"
    assert platform.saved == {}
    assert platform.charges == []


@pytest.mark.parametrize(
    ("answer", "fail"),
    [
        (False, ["remember:ready"]),
        # The Parquet's delete failed too: its record outlives the export's.
        (RuntimeError("API down"), ["remember:ready", "discard:parquet"]),
    ],
)
async def test_a_charge_that_did_not_go_through_is_not_resurrected_as_made(
    service: Service, answer: bool | Exception, fail: list[str]
) -> None:
    """The charge was refused or failed, and writing that down ('ready') failed: the run deleted
    the files and failed, its progress record still the draft written before the charge. A
    resurrected run delivered that draft: converted and charged, both links dead, nothing
    charged. A file the draft names is gone, so the restart reports the failure instead."""
    platform = StubPlatform(charge_answers=[answer], fail=fail)
    with pytest.raises(OSError, match="remember:ready"):
        await core.run(one_file("csv"), service, platform)
    await core.run(one_file("csv"), service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert item["error"]["code"] == "charge_failed"
    assert item["charged"] == []
    assert "parquetUrl" not in item
    assert platform.saved == {}
    assert platform.charges == []


@pytest.mark.parametrize("failures", [1, 2])
async def test_an_unpaid_file_whose_delete_failed_is_deleted_again(
    service: Service, failures: int
) -> None:
    """The charge was refused and the export's delete failed. The 'pushed' record kept no list
    of it, so it stayed in the store, listed in the run's Output tab, through a restart too.
    Now the run tries again once every input is done, and a restart tries again after that."""
    platform = StubPlatform(charge_answers=[False], fail=["discard:export"] * failures)
    await core.run(one_file("csv"), service, platform)
    if failures == 2:  # the second try failed as well: the restart deletes it
        assert list(platform.saved) == ["export-001-a.csv"]
        await core.run(one_file("csv"), service, platform)
    assert platform.saved == {}
    [item] = platform.items
    assert item["status"] == "skipped"
    assert platform.charges == []


@pytest.mark.parametrize("value", ["docx", "XLSX", "", 5, ["csv"], {"format": "csv"}])
async def test_an_invalid_output_format_fails_every_input_unfetched_and_unpaid(
    service: Service, fetched: Net, value: Any
) -> None:
    """The input schema's select offers only the service's values, but the API and `apify run`
    pass anything: a value the service would refuse after the conversion is refused first."""
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL, SAMPLE_URL], "outputFormat": value}, service, platform)
    assert [i["status"] for i in platform.items] == ["failed", "failed"]
    for item in platform.items:
        assert item["error"]["code"] == "invalid_request"
        assert item["error"]["message"].startswith("outputFormat ")
        assert ", ".join(OUTPUT_FORMATS) in item["error"]["message"]
        assert "not charged" in item["error"]["hint"]
    assert fetched.asked == []
    assert platform.charges == []
    assert platform.saved == {}


async def test_time_spent_on_a_failed_export_counts_toward_the_failure_budget(
    service: Service, fetched: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The export runs after the conversion, in what the conversion left of its 120 s: an input
    whose export fails late costs the owner that time, which the failure budget must see."""

    def slow_refusal(*_: Any, **__: Any) -> Any:
        time.sleep(1.0)  # far longer than converting the sample takes in-process
        raise InputTooLarge("The csv export is too large.", hint="h")

    monkeypatch.setattr(service_module, "export_table", slow_refusal)
    monkeypatch.setattr(core, "FAILURE_BUDGET_S", 0.5)
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL] * 2, "outputFormat": "csv"}, service, platform)
    first, second = platform.items
    assert first["status"] == "failed"
    assert first["error"]["hint"] == export_hint("csv")
    assert second["status"] == "skipped"
    assert second["error"]["code"] == core.FAILURE_BUDGET_CODE
    assert platform.charges == []
    assert platform.records["progress-001"]["seconds"] >= 1.0


# ------------------------------------------------------------------ the owner's compute


async def test_failing_inputs_stop_the_run_once_they_used_the_failure_budget(
    service: Service, fetched: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure is free for the user and costs the owner compute: past a total time spent on
    failures, the remaining inputs are not started, and not charged."""
    monkeypatch.setattr(core, "FAILURE_BUDGET_S", 0.0)
    platform = StubPlatform()
    summary = await core.run(
        {"urls": ["http://127.0.0.1/x.csv", SAMPLE_URL, SAMPLE_URL]}, service, platform
    )
    assert [i["status"] for i in platform.items] == ["failed", "skipped", "skipped"]
    assert {i["error"]["code"] for i in platform.items[1:]} == {"failure_budget_reached"}
    assert all(i["error"]["hint"] for i in platform.items)
    assert fetched.asked == []
    assert platform.charges == []
    assert summary.message == (
        "Converted 0 file(s); 1 failed (not charged); 2 skipped: earlier inputs failed after "
        "using this run's time for failures (not charged)."
    )


async def test_the_failure_budget_lets_quick_failures_through(
    service: Service, fetched: Net
) -> None:
    platform = StubPlatform()
    await core.run({"urls": ["http://127.0.0.1/x.csv"] * 5 + [SAMPLE_URL]}, service, platform)
    assert [i["status"] for i in platform.items] == ["failed"] * 5 + ["converted"]
    assert service.settings.convert_timeout_s >= core.FAILURE_BUDGET_S


@pytest.mark.parametrize(
    ("prices", "problem"),
    [
        ({"file-converted": "0.02", "query-run": "0.005"}, None),
        ({"file-converted": "0.02", "query-run": "0.005", "apify-actor-start": "0.00005"}, None),
        ({"file-converted": "0.02", "query-run": "0.005", "apify-default-dataset-item": "0"}, None),
        ({"file-converted": "0.02"}, "query-run"),
        ({"file_converted": "0.02", "query-run": "0.005"}, "file-converted"),
        ({}, "file-converted, query-run"),
        (
            {"file-converted": "0.02", "query-run": "0.005", "apify-default-dataset-item": "0.001"},
            "apify-default-dataset-item",
        ),
    ],
)
def test_prices_that_would_charge_for_nothing_or_give_work_away_refuse_the_run(
    prices: dict[str, str], problem: str | None
) -> None:
    from decimal import Decimal

    found = core.pricing_problem({k: Decimal(v) for k, v in prices.items()})
    if problem is None:
        assert found is None
    else:
        assert found is not None
        assert problem in found
        assert "you were not charged" in found


# ------------------------------------------------------------------ the input as a whole


@pytest.mark.parametrize(
    "raw",
    [
        {},
        None,
        {"urls": []},
        {"urls": ["   "]},
        {"urls": "https://example.com/a.csv"},
        {"urls": [SAMPLE_URL] * 21},
        {"files": [{"contentBase64": "YQ=="}] * 11},
        {"files": [{"fileName": "a.csv"}]},
        [SAMPLE_URL],
    ],
)
async def test_an_input_naming_nothing_convertible_is_refused(service: Service, raw: Any) -> None:
    platform = StubPlatform()
    with pytest.raises(InvalidRequest) as refused:
        await core.run(raw, service, platform)
    assert refused.value.hint
    assert platform.items == []


@pytest.mark.parametrize(
    "options", [{"no_such_option": 1}, {"format": "docx"}, {"row_group_size": 5}]
)
async def test_invalid_options_fail_every_input_unpaid_and_unfetched(
    service: Service, fetched: Net, options: dict[str, Any]
) -> None:
    platform = StubPlatform()
    await core.run({"urls": [SAMPLE_URL, SAMPLE_URL], "options": options}, service, platform)
    assert [i["status"] for i in platform.items] == ["failed", "failed"]
    assert all(i["error"]["message"].startswith("options.") for i in platform.items)
    assert fetched.asked == []
    assert platform.charges == []


@pytest.mark.parametrize("limit", [0, 1001, True, "10"])
async def test_query_limit_out_of_range_fails_unpaid(service: Service, limit: Any) -> None:
    platform = StubPlatform()
    raw = {
        "files": [{"contentBase64": b64(SAMPLE.read_bytes())}],
        "sql": "SELECT 1",
        "queryLimit": limit,
    }
    await core.run(raw, service, platform)
    [item] = platform.items
    assert item["status"] == "failed"
    assert platform.charges == []


def test_record_keys_stay_in_the_key_value_store_alphabet() -> None:
    key = core.record_key(7, "données été (2026) / ünï.csv.parquet")
    assert re.fullmatch(r"[a-zA-Z0-9!\-_.'()]{1,256}", key)
    assert key.startswith("parquet-007-")
    assert core.record_key(1, ".parquet") == "parquet-001-data.parquet"
    assert len(core.record_key(999, "x" * 500 + ".parquet")) <= 256
    for fmt in core.EXPORT_CONTENT_TYPES:
        key = core.export_key(7, f"données été (2026) / ünï.{fmt}", fmt)
        assert re.fullmatch(r"[a-zA-Z0-9!\-_.'()]{1,256}", key)
        assert key.startswith("export-007-")
        assert key.endswith(f".{fmt}")
        assert len(core.export_key(999, "x" * 500 + f".{fmt}", fmt)) <= 256
    assert core.export_key(1, "sales.xlsx", "xlsx") == "export-001-sales.xlsx"


# ------------------------------------------------------------------ the files Apify reads


def load(name: str) -> Any:
    return json.loads((ACTOR / ".actor" / name).read_text())


def test_actor_json_points_at_files_that_exist() -> None:
    actor = load("actor.json")
    base = ACTOR / ".actor"
    for ref in (
        actor["dockerfile"],
        actor["readme"],
        actor["input"],
        actor["output"],
        actor["storages"]["dataset"],
        actor["storages"]["keyValueStore"],
    ):
        assert (base / ref).resolve().is_file(), ref
    assert actor["actorSpecification"] == 1
    assert re.fullmatch(r"\d+\.\d+", actor["version"])
    # The package's job cap (700 MB) plus the Actor process and the forkserver fit in 2 GB.
    assert actor["minMemoryMbytes"] >= 2048


async def test_every_dataset_item_shape_matches_the_dataset_schema(
    service: Service, fetched: Net
) -> None:
    """The platform validates each push against `fields` and discards the whole push when one
    item fails, after the input was charged."""
    schema = load("dataset_schema.json")["fields"]
    platform = StubPlatform(budget=2)
    raw = {
        "urls": ["http://127.0.0.1/x.csv", SAMPLE_URL, SAMPLE_URL, SAMPLE_URL],
        "sql": "SELECT * FROM data",
    }
    await core.run(raw, service, platform)
    items = platform.items
    for fmt in ("xlsx", "markdown", "nope"):
        exporting = StubPlatform()
        await core.run({"urls": [SAMPLE_URL], "outputFormat": fmt}, service, exporting)
        items += exporting.items
    assert {i["status"] for i in items} == {"converted", "failed", "skipped"}
    assert {i["export"]["format"] for i in items if "export" in i} == {"xlsx", "markdown"}
    described = schema["properties"]["export"]["properties"]
    for item in items:
        jsonschema.Draft7Validator(schema).validate(item)
        unknown = set(item) - set(schema["properties"])
        assert not unknown, f"fields the dataset schema does not describe: {unknown}"
        unknown = set(item.get("export", {})) - set(described)
        assert not unknown, f"export fields the dataset schema does not describe: {unknown}"


def test_dataset_views_show_fields_the_items_have() -> None:
    """A view's field the items do not have shows as 'undefined' in every row of the Output
    tab. A flattened object's fields are named '<object>.<field>' (docs.apify.com/storage/
    dataset-schema, "Flatten nested objects")."""
    schema = load("dataset_schema.json")
    properties = schema["fields"]["properties"]
    for name, view in schema["views"].items():
        flattened = view["transformation"].get("flatten", [])
        assert all(properties[parent]["type"] == "object" for parent in flattened), name
        for shown in view["transformation"]["fields"]:
            parent, _, child = shown.partition(".")
            if child:
                assert parent in flattened, (name, shown)
                assert child in properties[parent]["properties"], (name, shown)
            else:
                assert shown in properties, (name, shown)
        assert set(view["display"]["properties"]) == set(view["transformation"]["fields"]), name


def test_the_input_schema_is_what_the_code_reads() -> None:
    schema = load("input_schema.json")
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == core.INPUT_FIELDS
    assert set(schema["properties"]["files"]["items"]["properties"]) == core.FILE_FIELDS
    assert schema["properties"]["urls"]["maxItems"] == core.MAX_URLS
    assert schema["properties"]["files"]["maxItems"] == core.MAX_FILES
    defaults = Settings(_env_file=None)
    assert schema["properties"]["queryLimit"]["maximum"] == defaults.max_query_rows
    # Apify's daily test runs the Actor on its prefill: the sample must be real and convertible.
    assert schema["properties"]["urls"]["prefill"] == [SAMPLE_URL]
    assert SAMPLE_URL.endswith("/".join(SAMPLE.parts[-3:]))
    # Agents read the descriptions (mcp.apify.com shows them as the tool's arguments): the
    # options text must name every option and every format the package takes.
    options_text = schema["properties"]["options"]["description"]
    for name in ConvertOptions.model_fields:
        assert name in options_text, name
    urls_text = schema["properties"]["urls"]["description"] + options_text
    for fmt in InputFormat:
        assert fmt.value in urls_text, fmt
    # outputFormat: the service's values, in its order, Parquet only by default, a title each.
    output_format = schema["properties"]["outputFormat"]
    assert output_format["editor"] == "select"
    assert output_format["enum"] == list(OUTPUT_FORMATS)
    assert output_format["default"] == "parquet"
    assert len(output_format["enumTitles"]) == len(output_format["enum"])
    assert "same price" in output_format["description"]
    assert "never as a formula" in output_format["description"]


def test_output_and_key_value_store_schemas_name_the_keys_the_code_writes() -> None:
    collections = load("key_value_store_schema.json")["collections"]
    kvs = collections["parquet"]
    assert core.record_key(1, "x.parquet").startswith(kvs["keyPrefix"])
    assert kvs["keyPrefix"] == core.PARQUET_PREFIX
    assert kvs["contentTypes"] == [core.PARQUET_CONTENT_TYPE]
    exports = collections["exports"]
    assert exports["keyPrefix"] == core.EXPORT_PREFIX
    assert core.export_key(1, "x.csv", "csv").startswith(exports["keyPrefix"])
    # Apify refuses a record whose type the collection does not list (docs.apify.com/storage/
    # key-value-store-schema, "Validate record content"), and does not say whether it compares
    # a parameter such as '; charset=utf-8': each type the code writes is listed as written and
    # without its parameters, and nothing else is.
    written = set(core.EXPORT_CONTENT_TYPES.values())
    assert set(core.EXPORT_CONTENT_TYPES) == set(EXPORT_FORMATS) - {"markdown"}
    assert written == {MEDIA_TYPES[fmt] for fmt in core.EXPORT_CONTENT_TYPES}
    assert set(exports["contentTypes"]) == written | {t.split(";")[0] for t in written}
    output = load("output_schema.json")["properties"]
    assert output["results"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"
    assert "collection=parquet" in output["parquetFiles"]["template"]
    assert output["exportFiles"]["template"].endswith("/keys?collection=exports")


def test_the_core_does_not_import_the_apify_sdk() -> None:
    """CI has no Apify SDK; the work must stay importable and testable without it."""
    tree = ast.parse((ACTOR / "aimart_actor" / "core.py").read_text())
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert "apify" not in imported
    assert "apify" not in sys.modules or "aimart_actor.actor" in sys.modules


def test_the_entry_point_is_guarded_for_the_forkserver() -> None:
    main = (ACTOR / "aimart_actor" / "__main__.py").read_text()
    assert 'if __name__ == "__main__":' in main
    dockerfile = (ACTOR / "Dockerfile").read_text()
    assert 'CMD ["python", "-m", "aimart_actor"]' in dockerfile


def test_the_image_installs_pinned_hashed_packages() -> None:
    dockerfile = (ACTOR / "Dockerfile").read_text()
    assert "--require-hashes" in dockerfile
    assert re.search(r"^FROM apify/actor-python:3\.13@sha256:[0-9a-f]{64}$", dockerfile, re.M)
    pins = pinned()
    # 0.1.2 until 2026-12-02; 0.3.0 adds convert's output_format, which outputFormat offers.
    assert pins["aimart-parquet"] == "0.3.0"
    # The newest Apify SDK published at least 14 days before 0.3.0 (2026-12-01): 4.2.1 of
    # 2026-11-05 (4.3.0 came out on 2026-11-18). It was 4.2.0 with 0.1.2.
    assert pins["apify"] == "4.2.1"
    # AGENTS.md: re-check the multi-member gzip loss before moving DuckDB past 1.5.6.
    assert pins["duckdb"] == "1.5.6"
    # The xlsx export's writer, at 0.3.0's uv.lock: without it every xlsx export is a 500.
    assert pins["openpyxl"] == "3.1.5"
    assert pins["et-xmlfile"] == "2.0.0"
    text = PINS.read_text()
    requirements = [line for line in text.splitlines() if re.match(r"^[a-z0-9]", line)]
    assert len(requirements) == len(pins)  # every requirement is an exact pin with hashes
    assert text.count("--hash=sha256:") >= len(pins)


def pinned() -> dict[str, str]:
    text = PINS.read_text()
    return dict(re.findall(r"^([a-z0-9._-]+)==(\S+) \\$", text, re.M))


def test_dependabot_leaves_the_pins_alone() -> None:
    """Dependabot's uv updates read every .txt and .in file one folder below the root (any whose
    name says requirements, or whose lines all look like pins) and proposed rewriting these
    reviewed pins (#82, #84, #85: web3 8, pycryptodome 4, a 32-package bundle). As a .lock they
    move only by docs/apify.md's procedure; the image still installs exactly that file, and
    CI's audit job checks it for known vulnerabilities."""
    assert sorted(p.name for p in ACTOR.iterdir() if p.suffix in {".txt", ".in"}) == []
    assert f"!{PINS.name}" in (ACTOR / ".dockerignore").read_text().splitlines()
    dockerfile = (ACTOR / "Dockerfile").read_text()
    assert f"COPY {PINS.name} ./" in dockerfile
    assert f"--require-hashes --no-deps -r {PINS.name}" in dockerfile
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert f"--requirement apify/{PINS.name}" in ci


def test_the_guide_and_the_image_state_the_pinned_versions() -> None:
    """The owner checks the build log against the guide's line, and the next update starts from
    the guide's command: both, and the comments beside the pins, name what is pinned."""
    pins = pinned()
    aimart, apify = pins["aimart-parquet"], pins["apify"]
    guide = (ROOT / "docs" / "apify.md").read_text()
    assert f"`aimart-parquet {aimart} apify {apify}`" in guide  # the build log's last line
    assert f"printf 'aimart-parquet=={aimart}\\napify=={apify}\\n'" in guide
    assert f"package `aimart-parquet` {aimart} from PyPI" in guide
    dockerfile = (ACTOR / "Dockerfile").read_text()
    assert f"(aimart-parquet {aimart} from PyPI, the apify SDK {apify})" in dockerfile
    assert "print('aimart-parquet', m.version('aimart-parquet'), 'apify'" in dockerfile
    text = PINS.read_text()
    header = re.split(r"^[a-z0-9]", text, maxsplit=1, flags=re.M)[0]
    assert f"aimart-parquet {aimart} (published" in header
    assert f"apify {apify}" in " ".join(header.split())
    assert f"(apify SDK {apify})" in (ACTOR / "aimart_actor" / "actor.py").read_text()


def test_the_store_page_and_the_owner_guide_state_the_real_events_and_prices() -> None:
    """Text is interface: the README's prices are the hosted service's, the event names are the
    code's, and docs/apify.md tells the owner to type exactly those."""
    defaults = Settings(_env_file=None)
    readme = (ACTOR / "README.md").read_text()
    guide = (ROOT / "docs" / "apify.md").read_text()
    for text in (readme, guide):
        assert f"`{core.EVENT_CONVERT}`" in text
        assert f"`{core.EVENT_QUERY}`" in text
        assert defaults.price_convert in text
        assert defaults.price_query in text
    assert SAMPLE_URL in readme
    assert defaults.public_base_url not in readme
    assert "https://balogvn--aimart-parquet.us-east.modal.run" in readme
    assert core.DATASET_ITEM_EVENT in guide  # the owner removes it: it would charge failures
    assert "apify-actor-start" in guide
    # The Store page promises no fee beyond the two events: the guide must not leave the start
    # event optional, and both pages state the failure budget the code applies.
    assert "Pay per event, nothing else" in readme
    assert "**This is required**: it charges" in guide
    budget = f"more than {core.FAILURE_BUDGET_S:.0f} seconds"
    assert budget in readme
    assert budget in guide
    assert core.FAILURE_BUDGET_CODE in readme
    assert core.FAILURE_BUDGET_CODE in guide
    assert "returned rows" not in readme  # an empty result is a successful, charged query
    discovery = (ROOT / "docs" / "discovery.md").read_text()
    assert "(apify.md)" in discovery


def test_the_store_page_and_the_owner_guide_describe_the_exports() -> None:
    """outputFormat is sold on the Store page: every format it takes, at the price of the
    conversion, and the xlsx promise the engine keeps (text cells are never formulas)."""
    readme = (ACTOR / "README.md").read_text()
    guide = (ROOT / "docs" / "apify.md").read_text()
    for fmt in OUTPUT_FORMATS:
        assert f"`{fmt}`" in readme, fmt
    assert "**at the same price**" in readme
    assert "**every text cell is stored as text, never as a formula**" in readme
    assert "no extra charge" in readme
    # The owner's test run of an export, and the events table: file-converted covers it.
    assert '`"outputFormat": "xlsx"`' in guide
    assert "`export-001-sales.xlsx`" in guide
    assert "with its export when `outputFormat` asks for one (one event for both)" in guide
