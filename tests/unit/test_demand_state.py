"""The demand report outlives restarts and deploys: ``<artifact_dir>/.demand/state.json``.

The report lived in memory, and with one container kept running on Modal every deploy emptied
it: after the 0.3.0 deploy (2026-12-01) it showed nothing. It is now kept in a file on the
artifact store's disk (Modal's Volume), loaded at startup and saved atomically while it changes.
A capability request's text is kept 30 days; counts hold names and sanitized format values only.
An unusable file starts the report afresh with one WARNING that names the problem, never what
the file holds (agents' own words). The folder sits beside the artifacts, so the store must never
take it for one: no sweep, eviction or budget may touch it.

Every value here is synthetic.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from aimart_parquet import demand as demand_module
from aimart_parquet.artifacts import GcsArtifactStore, LocalArtifactStore, state_dir
from aimart_parquet.demand import (
    MAX_KEYS,
    OTHER,
    RETENTION_DAYS,
    STATE_FILE,
    CapabilityRequest,
    DemandSignals,
)
from fixtures.money.fake_gcs import FakeClient

SECRET = "Zoë Example 4242 synthetic"
DAY = 86_400


def state(folder: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((folder / STATE_FILE).read_text())
    return loaded


def record_one_of_each(demand: DemandSignals) -> None:
    demand.unsupported_format("deck.pptx")
    demand.unknown_arguments("mcp:convert_to_parquet", ["sheet_name"])
    demand.refused_value("rest:POST /v1/convert", "output_format", "xml")
    demand.output_format(None)
    demand.output_format("csv")
    demand.capability_request(CapabilityRequest(task="Read GeoJSON into tables"))


def warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "aimart.demand" and r.levelno >= logging.WARNING]


def test_the_report_comes_back_whole_after_a_restart(tmp_path: Path) -> None:
    first = DemandSignals(tmp_path / ".demand")
    record_one_of_each(first)
    first.flush()
    again = DemandSignals(tmp_path / ".demand")
    assert again.snapshot() == first.snapshot()
    snap = again.snapshot()
    assert snap["unknown_arguments"] == {"mcp:convert_to_parquet": {"sheet_name": 1}}
    assert snap["output_formats"] == {"csv": 1, "parquet": 1}
    assert snap["capability_requests_total"] == 1
    assert snap["kept_across_restarts"] is True


def test_since_is_when_counting_first_began(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.time()
    DemandSignals(tmp_path / ".demand")  # a first start writes the file at once
    assert abs(state(tmp_path / ".demand")["since"] - began) < 5
    later = began + 3 * DAY
    monkeypatch.setattr(demand_module.time, "time", lambda: later)
    assert abs(DemandSignals(tmp_path / ".demand").snapshot()["since"] - began) < 5


def test_the_file_is_private_and_replaced_whole(tmp_path: Path) -> None:
    demand = DemandSignals(tmp_path / ".demand")
    record_one_of_each(demand)
    demand.flush()
    folder = tmp_path / ".demand"
    assert [p.name for p in folder.iterdir()] == [STATE_FILE]  # no temporary file left
    assert (folder / STATE_FILE).stat().st_mode & 0o777 == 0o600
    assert state(folder)["version"] == demand_module.STATE_VERSION


def test_a_flush_writes_only_when_something_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    demand = DemandSignals(tmp_path / ".demand")
    writes: list[str] = []
    real = demand_module._replace
    monkeypatch.setattr(demand_module, "_replace", lambda p, t: (writes.append(t), real(p, t)))
    demand.flush()
    assert writes == []
    demand.output_format("csv")
    demand.flush()
    demand.flush()
    assert len(writes) == 1


def test_a_failed_save_keeps_the_last_file_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    demand = DemandSignals(tmp_path / ".demand")
    demand.output_format("csv")
    demand.flush()
    before = (tmp_path / ".demand" / STATE_FILE).read_text()
    demand.output_format("xlsx")

    def refused(self: Path, target: Path) -> Path:
        raise OSError(SECRET)

    with monkeypatch.context() as patch, caplog.at_level(logging.INFO, logger="aimart.demand"):
        patch.setattr(Path, "replace", refused)
        demand.flush()
        demand.flush()  # still failing: no second warning
    assert (tmp_path / ".demand" / STATE_FILE).read_text() == before
    assert [p.name for p in (tmp_path / ".demand").iterdir()] == [STATE_FILE]
    [warning] = warnings(caplog)
    assert warning.getMessage() == "demand report not saved"
    assert warning.error == "OSError"  # type: ignore[attr-defined]
    assert SECRET not in json.dumps(warning.__dict__, default=str)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.flush()
    assert state(tmp_path / ".demand")["output_formats"] == {"csv": 1, "xlsx": 1}
    assert caplog.records[-1].getMessage() == "demand report saved again"


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b'{"version": 1, "since": 1, "unknown', "it is not JSON (Unterminated string"),
        (f'["{SECRET}"]'.encode(), "it is not a JSON object"),
        (b'{"since": 1}', "it has no format version"),
        (b'{"version": true, "since": 1}', "it has no format version"),
        (b'{"version": 2, "since": 1}', "its format version is 2, and this release reads 1"),
        (f'{{"version": 1, "since": "{SECRET}"}}'.encode(), "(since)"),
        (
            json.dumps(
                {"version": 1, "since": 1, "unknown_arguments": {"mcp:x": {SECRET: SECRET}}}
            ).encode(),
            "(unknown_arguments)",
        ),
        (
            json.dumps(
                {"version": 1, "since": 1, "capability_requests": [{"id": 1, "task": SECRET}]}
            ).encode(),
            "(capability_requests)",
        ),
        (
            f"\xff\xfe{SECRET}".encode("latin-1", "replace"),
            "it cannot be read (UnicodeDecodeError)",
        ),
        (b"[" * 100_000, "it is not JSON this release reads (RecursionError)"),
    ],
    ids=[
        "cut-short",
        "not-an-object",
        "no-version",
        "bool-version",
        "newer-version",
        "wrong-type",
        "wrong-count",
        "wrong-request",
        "not-utf8",
        "too-deep",
    ],
)
def test_an_unusable_file_starts_afresh_with_one_warning_that_never_quotes_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes, problem: str
) -> None:
    folder = tmp_path / ".demand"
    folder.mkdir()
    (folder / STATE_FILE).write_bytes(content)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand = DemandSignals(folder)
    [warning] = warnings(caplog)
    assert problem in warning.getMessage()
    assert warning.problem in warning.getMessage()  # type: ignore[attr-defined]
    assert SECRET not in json.dumps(warning.__dict__, default=str)
    snap = demand.snapshot()
    assert snap["unknown_arguments"] == {}
    assert snap["capability_requests_recent"] == []
    assert abs(snap["since"] - time.time()) < 5
    saved = state(folder)  # replaced by a fresh report at once
    assert saved["version"] == demand_module.STATE_VERSION
    assert SECRET not in json.dumps(saved)


def test_a_state_folder_that_cannot_be_written_never_stops_the_service(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocked = tmp_path / ".demand"
    blocked.write_text("a file where the folder should be")
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand = DemandSignals(blocked)  # reading fails, then the first save
        demand.output_format("csv")
        demand.flush()
        demand.flush()
    assert demand.snapshot()["output_formats"] == {"csv": 1}  # counted all the same
    problems = [r.getMessage() for r in warnings(caplog)]
    assert problems[0].startswith("demand report state unusable, counting starts again: ")
    assert problems[1:] == ["demand report not saved"]  # once, not once a flush


def test_a_bug_while_loading_never_stops_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first = DemandSignals(tmp_path / ".demand")
    first.output_format("csv")
    first.flush()

    def broken(self: DemandSignals, saved: object) -> None:
        self._unknown["mcp:x"] = Counter({"half": 1})  # half applied
        raise RuntimeError(SECRET)

    monkeypatch.setattr(DemandSignals, "_restore", broken)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand = DemandSignals(tmp_path / ".demand")
    [warning] = warnings(caplog)
    assert warning.problem == "it could not be loaded (RuntimeError)"  # type: ignore[attr-defined]
    assert SECRET not in json.dumps(warning.__dict__, default=str)
    assert demand.snapshot()["unknown_arguments"] == {}  # nothing half-restored is kept


def test_requests_older_than_30_days_are_dropped_when_loaded_and_when_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ".demand"
    folder.mkdir()
    now = time.time()
    old, recent = int(now - (RETENTION_DAYS + 1) * DAY), int(now - (RETENTION_DAYS - 1) * DAY)
    saved = {
        "version": 1,
        "since": old,
        "output_formats": {"csv": 4},
        "capability_requests_total": 2,
        "capability_requests": [
            {"id": "a1", "at": old, "task": "an old synthetic request"},
            {"id": "b2", "at": recent, "task": "a recent synthetic request"},
        ],
    }
    (folder / STATE_FILE).write_text(json.dumps(saved))
    demand = DemandSignals(folder)
    assert [r["id"] for r in demand.snapshot()["capability_requests_recent"]] == ["b2"]
    assert [r["id"] for r in state(folder)["capability_requests"]] == ["b2"]  # rewritten at load
    assert state(folder)["output_formats"] == {"csv": 4}  # counts are kept
    assert state(folder)["capability_requests_total"] == 2
    monkeypatch.setattr(demand_module.time, "time", lambda: now + 2 * DAY)
    demand.flush()  # nothing new, yet the request has passed its 30 days
    assert state(folder)["capability_requests"] == []
    assert demand.snapshot()["capability_requests_recent"] == []


def test_a_loaded_file_is_bounded_and_sanitized_like_live_signals(tmp_path: Path) -> None:
    folder = tmp_path / ".demand"
    folder.mkdir()
    now = int(time.time())
    names = {f"name_{i:04}": 1 for i in range(MAX_KEYS + 50)} | {SECRET: 7}
    saved = {
        "version": 1,
        "since": now,
        "unsupported_formats": {".pptx": 2, "pptx\nforged": 1},
        "unknown_arguments": {"mcp:convert_to_parquet": names},
        "refused_values": {"output_format": {"XML": 3}, "sql": {"select": 1}},
        "capability_requests": [
            {"id": f"r{i}", "at": now - i, "task": "synthetic"} for i in range(250)
        ],
    }
    (folder / STATE_FILE).write_text(json.dumps(saved))
    snap = DemandSignals(folder).snapshot()
    unknown = snap["unknown_arguments"]["mcp:convert_to_parquet"]
    assert len(unknown) == MAX_KEYS
    assert unknown[OTHER] >= 7  # the most counted key is kept, as (other): no value survives
    assert SECRET not in json.dumps(snap)
    assert snap["unsupported_formats"] == {".pptx": 2, OTHER: 1}
    assert snap["refused_values"] == {"output_format": {"xml": 3}}  # no other field's values
    assert len(snap["capability_requests_recent"]) == 200
    assert snap["capability_requests_recent"][-1]["id"] == "r0"  # the newest kept


def test_without_a_folder_the_report_stays_in_memory(tmp_path: Path) -> None:
    demand = DemandSignals()
    record_one_of_each(demand)
    demand.flush()
    assert demand.persistent is False
    assert demand.snapshot()["kept_across_restarts"] is False
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------ beside the artifacts
def store(root: Path) -> LocalArtifactStore:
    return LocalArtifactStore(root, ttl_s=3600, max_total_bytes=4096, secret=b"k")


def test_the_state_folder_is_never_swept_evicted_or_counted(tmp_path: Path) -> None:
    # Every scan of the artifact root goes through _folders, which reads only artifact ids: a
    # sweep took the folder for a half-written artifact past its TTL and deleted it, and the
    # budget would have counted the report against the outputs.
    artifacts = store(tmp_path / "artifacts")
    folder = state_dir(artifacts, "demand")
    assert folder == artifacts.root / ".demand"
    demand = DemandSignals(folder)
    demand.output_format("csv")
    demand.flush()
    (folder / "data.parquet").write_bytes(b"x" * 10_000)  # over the whole budget by itself
    long_ago = time.time() - 30 * DAY
    for path in (folder, folder / STATE_FILE, folder / "data.parquet"):
        os.utime(path, (long_ago, long_ago))
    src = tmp_path / "out.parquet"
    src.write_bytes(b"y" * 3000)
    art = artifacts.put(src, "out.parquet")  # fits: the report is not an output
    assert artifacts.sweep() == 0
    artifacts.enforce_capacity()
    assert (folder / STATE_FILE).is_file()
    assert (artifacts.root / art.id).is_dir()
    assert DemandSignals(folder).snapshot()["output_formats"] == {"csv": 1}


def test_the_gcs_store_keeps_the_report_in_memory(tmp_path: Path) -> None:
    # On Cloud Run the local folder is a cache in the instance's memory: a file there would
    # promise a durability it does not have.
    gcs = GcsArtifactStore(
        tmp_path / "cache",
        bucket="b",
        ttl_s=60,
        max_total_bytes=4096,
        secret=b"k",
        client=FakeClient(),
    )
    assert state_dir(gcs, "demand") is None
    assert DemandSignals(state_dir(gcs, "demand")).persistent is False
    assert not (tmp_path / "cache" / ".demand").exists()


# ------------------------------------------------------------------ the published text
def test_the_docs_state_what_the_report_keeps_and_how_to_read_it() -> None:
    # Text that promised more than the code did is a bug class here (AGENTS.md): the privacy
    # page's numbers are the code's, and the deploy guide reads the report with the script.
    root = Path(__file__).resolve().parents[2]
    privacy = (root / "docs" / "privacy.md").read_text(encoding="utf-8")
    logs = privacy.split("| **Logs** |")[1].split("\n")[0]
    assert f"at most {demand_module.MAX_NAMES} a call" in logs
    assert "the *names*, never the values" in logs
    for field in sorted(demand_module.FORMAT_FIELDS):
        assert f"`{field}`" in logs
    kept = privacy.split("| **Demand report** |")[1].split("\n")[0]
    assert f"latest {demand_module._RECENT_REQUESTS} `request_capability` texts" in kept
    assert f"deleted {RETENTION_DAYS} days after it was sent" in kept
    assert f"`.demand/{STATE_FILE}`" in kept
    guide = (root / "deploy" / "README.md").read_text(encoding="utf-8")
    section = guide[guide.index("### Demand report") :].split("\n## ")[0]
    assert "python3 scripts/demand_report.py https://" in section
    assert "the report is off on this server, or the token is wrong" in section
    assert f"/artifacts/.demand/{STATE_FILE}" in section
