"""The demand report outlives restarts and deploys: ``AIMART_DEMAND_STATE_DIR/state.json``.

The report lived in memory, and with one container kept running on Modal every deploy emptied
it: after the 0.3.0 deploy (2026-12-01) it showed nothing. It is now kept in a file on Modal's
Volume (``/artifacts/.demand``), loaded at startup and saved atomically while it changes. A
capability request's text is kept 30 days; counts hold names and sanitized format values only.
An unusable file starts the report afresh with one WARNING that names the problem, never what
the file holds (agents' own words). The folder sits beside the artifacts, so the store must never
take it for one: no sweep, eviction or budget may touch it.

The review of 2026-12-02 found what the first version missed: any local store kept the file, so
Cloud Run's /tmp (the instance's memory) was reported as kept across deploys, and a setting now
decides; a save cut short by a kill left a copy of the texts that nothing deleted; and a file
of any size was parsed whole before the service answered, and was capped in memory only.

Every value here is synthetic.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from aimart_parquet import demand as demand_module
from aimart_parquet.api.app import create_app
from aimart_parquet.artifacts import LocalArtifactStore
from aimart_parquet.demand import (
    FORMAT_FIELDS,
    MAX_KEYS,
    OTHER,
    RETENTION_DAYS,
    STATE_FILE,
    CapabilityRequest,
    DemandSignals,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from aimart_parquet.config import Settings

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
    folder = artifacts.root / ".demand"  # where Modal keeps it (deploy/modal_app.py)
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


def test_without_a_state_folder_the_app_keeps_the_report_in_memory(
    make_settings: Callable[..., Settings],
) -> None:
    # On Cloud Run the local disk is the instance's memory, with a bucket or without: a file
    # there would promise a durability it does not have. This test used to check that the GCS
    # store kept no file; the local store did keep one, and Cloud Run without a bucket (a local
    # store in /tmp) reported "kept across restarts and deploys" (review 2026-12-02). The
    # deployment now says where the report outlives the instance: AIMART_DEMAND_STATE_DIR.
    settings = make_settings()
    app = create_app(settings)
    demand = app.state.service.demand
    assert demand.persistent is False
    snap = demand.snapshot()
    assert snap["kept_across_restarts"] is False
    assert snap["note"].startswith("counters reset on restart")
    assert not (settings.artifact_dir / ".demand").exists()
    kept = make_settings(demand_state_dir=settings.artifact_dir / ".demand")
    assert create_app(kept).state.service.demand.persistent is True
    assert (settings.artifact_dir / ".demand" / STATE_FILE).is_file()


@pytest.mark.parametrize(
    ("inside", "allowed"),
    [(".demand", True), (".state/demand", True), ("demand", False), ("Zz" * 12, False)],
)
def test_a_state_folder_among_the_artifacts_must_be_a_dot_folder(
    make_settings: Callable[..., Settings], tmp_path: Path, inside: str, allowed: bool
) -> None:
    # A folder there whose name could be an artifact id would be read by the store's sweep and
    # eviction (artifacts._folders); a dot-folder never is.
    folder = tmp_path / "artifacts" / inside
    if allowed:
        assert make_settings(demand_state_dir=folder).demand_state_dir == folder
    else:
        with pytest.raises(ValueError, match="must be a dot-folder"):
            make_settings(demand_state_dir=folder)
    assert make_settings(demand_state_dir=tmp_path / "elsewhere").demand_state_dir is not None


# ------------------------------------------------------------------ what a save leaves behind
TEXT = "synthetic request text that must not outlive its 30 days"


def test_a_save_cut_short_by_a_kill_leaves_no_copy_past_its_age(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A container killed between the write and the rename (out of memory at the 2 GiB limit,
    or the host's stop deadline during the shutdown save) left ``.state-XXXX.tmp``: the whole
    report, request texts included, which nothing read or deleted; 31 days later the live
    report held no request and the file still held the text (review 2026-12-02)."""
    folder = tmp_path / ".demand"
    child = (
        "import os, signal\n"
        "from pathlib import Path\n"
        "from aimart_parquet.demand import CapabilityRequest, DemandSignals\n"
        f"demand = DemandSignals(Path({str(folder)!r}))\n"
        f"demand.capability_request(CapabilityRequest(task={TEXT!r}))\n"
        "Path.replace = lambda *_: os.kill(os.getpid(), signal.SIGKILL)  # after the write\n"
        "demand.flush()\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", child], capture_output=True, text=True, check=False, timeout=120
    )
    assert done.returncode == -signal.SIGKILL, done.stderr
    [orphan] = [p for p in folder.iterdir() if p.name != STATE_FILE]
    assert TEXT in orphan.read_text(encoding="utf-8")  # what the kill left
    later = time.time() + (RETENTION_DAYS + 1) * DAY
    monkeypatch.setattr(demand_module.time, "time", lambda: later)
    DemandSignals(folder)
    assert [p.name for p in folder.iterdir()] == [STATE_FILE]
    assert TEXT not in (folder / STATE_FILE).read_text(encoding="utf-8")


def test_a_save_under_way_elsewhere_is_left_until_it_is_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # During a deploy two containers share the Volume: the other one's temporary file may be a
    # save in progress, so only one older than ORPHAN_AGE_S is deleted.
    folder = tmp_path / ".demand"
    demand = DemandSignals(folder)
    handle, name = tempfile.mkstemp(
        dir=folder, prefix=demand_module._TMP_PREFIX, suffix=demand_module._TMP_SUFFIX
    )
    os.close(handle)
    other = Path(name)
    stuck = folder / f"{demand_module._TMP_PREFIX}stuck{demand_module._TMP_SUFFIX}"
    stuck.mkdir()  # a temporary file nothing can delete
    DemandSignals(folder)
    assert other.exists()
    now = time.time()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        monkeypatch.setattr(demand_module.time, "time", lambda: now + 30)
        demand.flush()  # looked for at most every ORPHAN_CHECK_S
        assert other.exists()
        later = now + demand_module.ORPHAN_AGE_S + demand_module.ORPHAN_CHECK_S
        monkeypatch.setattr(demand_module.time, "time", lambda: later)
        demand.flush()
        assert not other.exists()
        monkeypatch.setattr(
            demand_module.time, "time", lambda: later + 2 * demand_module.ORPHAN_CHECK_S
        )
        demand.flush()
    [warning] = warnings(caplog)  # once, not once a look
    assert warning.getMessage() == "demand report: a cut-short save's file not deleted"
    assert stuck.is_dir()


# ------------------------------------------------------------------ the file's size
def test_a_file_larger_than_any_this_release_writes_is_refused_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The file was read and parsed whole before the service answered anything, at about 12
    bytes of memory a byte: 48 MB took 4.4 s and 572 MB, and one of 150 MB or more would stop
    every start at Modal's 2 GiB limit (review 2026-12-02)."""
    folder = tmp_path / ".demand"
    folder.mkdir()
    saved = {
        "version": 1,
        "since": 1,
        "capability_requests": [{"id": "a1", "at": int(time.time()), "task": SECRET}],
    }
    (folder / STATE_FILE).write_text(json.dumps(saved))
    size = (folder / STATE_FILE).stat().st_size
    monkeypatch.setattr(demand_module, "MAX_STATE_BYTES", size)
    read = DemandSignals(folder).snapshot()["capability_requests_recent"]
    assert [r["id"] for r in read] == ["a1"]  # at the cap: read
    (folder / STATE_FILE).write_text(json.dumps(saved))  # as it was (the load rewrote it whole)
    parsed: list[bytes] = []
    monkeypatch.setattr(demand_module, "_parse", parsed.append)
    monkeypatch.setattr(demand_module, "MAX_STATE_BYTES", size - 1)
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand = DemandSignals(folder)
    assert parsed == []  # refused unread
    [warning] = warnings(caplog)
    assert warning.problem == (  # type: ignore[attr-defined]
        f"it holds {size:,} bytes, more than the {size - 1:,} this release reads"
    )
    assert SECRET not in json.dumps(warning.__dict__, default=str)
    assert demand.snapshot()["capability_requests_recent"] == []
    assert SECRET not in (folder / STATE_FILE).read_text()  # replaced at once


def test_the_largest_file_this_release_writes_is_well_under_the_cap(tmp_path: Path) -> None:
    # The cap must never refuse a file the service wrote: 200 requests of the longest texts,
    # each character astral (12 bytes in JSON, the most any takes), and every counter full,
    # over more surfaces than the service names (about 22), payments included (0.5.0).
    demand = DemandSignals(tmp_path / ".demand")
    wide = "\U0001f600"
    for _ in range(demand_module._RECENT_REQUESTS):
        demand.capability_request(
            CapabilityRequest(
                task=wide * 1000,
                input_formats=[wide * 32] * 10,
                desired_output=wide * 300,
                max_price_usd=999.123456789,
                calls_per_month=99_999_999,
                agent=wide * 100,
            )
        )
    for surface in range(25):
        for i in range(MAX_KEYS):
            demand.unknown_arguments(f"query:POST /v1/surface{surface:02}", [f"{i:04}" + "n" * 36])
    for field in sorted(FORMAT_FIELDS):
        for i in range(MAX_KEYS):
            demand.refused_value("rest:POST /v1/convert", field, f"{i:04}" + "v" * 16)
    for i in range(MAX_KEYS):
        demand.unsupported_format(f"file.{i:04}abcdef")
    # What became of paid calls: every outcome a route or tool keeps, each reason as long as a
    # code can be (96 characters in words of 16), on more surfaces than take a payment (13 with
    # the quantum tier: 7 REST routes and 6 tools).
    letters = str.maketrans("0123456789", "ghijklmnop")
    for surface in range(15):
        for i in range(demand_module.MAX_OUTCOMES):
            first = f"{i:04}".translate(letters) + "z" * 12
            reason = "_".join([first, *["z" * 16] * 4, "z" * 11])
            assert demand_module.payment_reason(reason) == reason
            demand.payment(
                f"rest:POST /v1/surface{surface:02}",
                demand_module.payment_outcome(demand_module.SETTLE_FAILED, reason),
            )
    demand.flush()
    size = (tmp_path / ".demand" / STATE_FILE).stat().st_size
    assert 4_900_000 < size < demand_module.MAX_STATE_BYTES / 3, size


def test_a_counter_over_its_cap_on_disk_is_rewritten_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Capped in memory only, an oversized counter was read whole again at every start: the file
    # was rewritten only when a request had been dropped (review 2026-12-02).
    folder = tmp_path / ".demand"
    folder.mkdir()
    names = {f"name_{i:04}": 1 for i in range(MAX_KEYS + 50)}
    saved = {"version": 1, "since": 1, "unknown_arguments": {"mcp:convert_to_parquet": names}}
    (folder / STATE_FILE).write_text(json.dumps(saved))
    DemandSignals(folder)
    on_disk = state(folder)["unknown_arguments"]["mcp:convert_to_parquet"]
    assert len(on_disk) == MAX_KEYS
    assert on_disk[OTHER] == 51
    writes: list[str] = []
    real = demand_module._replace
    monkeypatch.setattr(demand_module, "_replace", lambda p, t: (writes.append(t), real(p, t)))
    DemandSignals(folder)  # a file this release wrote is not written again at a start
    assert writes == []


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
