"""convert's output_format in the service: the second job, its deadline, its files, its records.

The export is a second isolated job inside the convert's job slot. It gets what the conversion
left of ``convert_timeout_s`` (a paid convert still spends at most one timeout in children, which
the queue wait, the payment window check and Modal's 150 s were sized from), runs after the work
directory is cleared to the Parquet (the job's cap counts its files), and every failure in it is
typed with a hint that names the export. Locally an export lands beside the Parquet and never
over a file; hosted, it is stored as an artifact of its own that expires with the Parquet.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pyarrow.parquet as pq
import pytest

import aimart_testkit as kit
from aimart_parquet import service as service_module
from aimart_parquet.artifacts import PARQUET_MIME, LocalArtifactStore, build_store
from aimart_parquet.engine import export as export_module
from aimart_parquet.engine.export import export_hint
from aimart_parquet.engine.models import ConvertOptions, ValueLabelMode
from aimart_parquet.errors import (
    InputTooLarge,
    InvalidInput,
    InvalidRequest,
    StorageUnavailable,
    Timeout,
)
from aimart_parquet.service import Service, SourceRef
from fixtures.money.fake_gcs import FakeClient

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from aimart_parquet.config import Settings

pytestmark = pytest.mark.anyio

CSV = b"region,units\nNorth,10\nSouth,5\n"


def make_service(settings: Settings, **kwargs: Any) -> Service:
    return Service(settings, build_store(settings), **kwargs)


def inline(data: bytes = CSV, name: str = "sales.csv") -> SourceRef:
    return SourceRef(content_base64=kit.b64(data), filename=name)


# ------------------------------------------------------------------------------ local mode
async def test_local_exports_land_beside_the_parquet_and_never_overwrite(
    settings: Settings, tmp_path: Path
) -> None:
    folder = tmp_path / "in"
    src = kit.write(folder / "sales.csv", CSV)
    kit.write(folder / "sales.1.csv", b"mine")  # a file the caller already has
    service = make_service(settings, local_mode=True)
    first = await service.convert(SourceRef(path=str(src)), ConvertOptions(), output_format="csv")
    assert first.artifact.path == str(folder / "sales.parquet")
    assert first.export is not None
    # sales.csv is the input and sales.1.csv the caller's: the export steps around both.
    assert first.export.path == str(folder / "sales.2.csv")
    assert first.export.filename == "sales.2.csv"
    assert first.export.expires_at == "never"
    second = await service.convert(SourceRef(path=str(src)), ConvertOptions(), output_format="csv")
    # The collision loop keeps each file's own suffix (it wrote '.parquet' for every file).
    assert second.artifact.path == str(folder / "sales.1.parquet")
    assert second.export is not None
    assert second.export.path == str(folder / "sales.1.1.csv")
    assert (folder / "sales.1.csv").read_bytes() == b"mine"
    assert (folder / "sales.csv").read_bytes() == CSV
    assert (folder / "sales.2.csv").read_bytes() == CSV  # the same table, written back


async def test_local_export_beside_a_named_output(settings: Settings, tmp_path: Path) -> None:
    src = kit.write(tmp_path / "sales.csv", CSV)
    service = make_service(settings, local_mode=True)
    out = tmp_path / "out" / "clean.parquet"
    result = await service.convert(
        SourceRef(path=str(src)), ConvertOptions(), output_path=str(out), output_format="json"
    )
    assert result.export is not None
    assert result.export.path == str(tmp_path / "out" / "clean.json")
    assert result.export.filename == "clean.json"
    assert json.loads((tmp_path / "out" / "clean.json").read_text()) == [
        {"region": "North", "units": 10},
        {"region": "South", "units": 5},
    ]


async def test_markdown_comes_back_inline_and_writes_nothing(
    settings: Settings, tmp_path: Path
) -> None:
    src = kit.write(tmp_path / "in" / "sales.csv", CSV)
    result = await make_service(settings, local_mode=True).convert(
        SourceRef(path=str(src)), ConvertOptions(), output_format="markdown"
    )
    assert result.export is not None
    assert result.export.text == "| region | units |\n|---|---|\n| North | 10 |\n| South | 5 |"
    assert result.export.path is None
    assert sorted(p.name for p in src.parent.iterdir()) == ["sales.csv", "sales.parquet"]


async def test_parquet_and_null_mean_the_parquet_alone(settings: Settings) -> None:
    service = make_service(settings)
    for fmt in (None, "parquet"):
        result = await service.convert(inline(), ConvertOptions(), output_format=fmt)
        assert result.export is None


async def test_an_unknown_format_is_a_typed_refusal(settings: Settings) -> None:
    # Every surface validates it first; a caller of the service (the CLI, the Actor) too.
    with pytest.raises(InvalidRequest) as info:
        await make_service(settings).convert(inline(), ConvertOptions(), output_format="xls")  # type: ignore[arg-type]
    assert info.value.message == (
        "output_format 'xls' is not one of: parquet, csv, json, ndjson, jsonl, xlsx, markdown."
    )


# ------------------------------------------------------------------------------ the job
async def test_the_export_job_runs_on_a_work_directory_holding_only_the_parquet(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    real = export_module.export_table

    def spy(parquet: Path, out: Path, fmt: str, **kwargs: Any) -> Any:
        seen.append(sorted(p.name for p in parquet.parent.iterdir()))
        return real(parquet, out, fmt, **kwargs)

    monkeypatch.setattr(service_module, "export_table", spy)
    # A CSV: its reader staged raw_text.parquet, and the input was decoded into the directory.
    result = await make_service(settings).convert(inline(), ConvertOptions(), output_format="csv")
    assert result.export is not None
    assert seen == [["out.parquet"]]


async def test_an_export_gets_what_the_conversion_left_of_the_deadline(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(convert_timeout_s=30)
    timeouts: list[float] = []
    real = service_module.Service._execute

    async def recording(self: Service, fn: Any, *args: Any, timeout_s: float, **kw: Any) -> Any:
        timeouts.append(timeout_s)
        return await real(self, fn, *args, timeout_s=timeout_s, **kw)

    monkeypatch.setattr(service_module.Service, "_execute", recording)
    await make_service(settings).convert(inline(), ConvertOptions(), output_format="csv")
    convert_s, export_s = timeouts
    assert convert_s == 30
    assert 29 < export_s < 30  # the conversion's own seconds are taken off


async def test_under_a_second_left_is_a_timeout_before_the_export_starts(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(convert_timeout_s=5)
    clock = iter([100.0, 104.5])  # the conversion took 4.5 of its 5 s
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    started: list[str] = []
    monkeypatch.setattr(service_module, "export_table", lambda *a, **k: started.append("x"))
    with pytest.raises(Timeout) as info:
        await make_service(settings).convert(inline(), ConvertOptions(), output_format="xlsx")
    assert started == []
    assert info.value.message == "The operation did not finish within 5 seconds."
    assert info.value.hint == export_hint("xlsx")


async def test_an_export_that_runs_out_of_time_is_a_timeout_naming_it(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(convert_timeout_s=1.5)

    def slow(*_: Any, **__: Any) -> None:
        time.sleep(1.6)

    monkeypatch.setattr(service_module, "export_table", slow)
    service = make_service(settings)
    with pytest.raises(Timeout) as info:
        await service.convert(inline(), ConvertOptions(), output_format="json")
    assert info.value.hint == export_hint("json")
    assert list(settings.artifact_dir.glob("*/meta.json")) == []  # nothing stored


async def test_the_jobs_memory_cap_keeps_its_message_and_names_the_export(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    capped = InputTooLarge(
        "The job exceeded its memory budget (700 MB) and was stopped: 650 MB in memory plus 60 "
        "MB of temporary files, which count toward the budget.",
        hint="Send a smaller file (...); you were not charged.",
        limit_bytes=1,
        memory_bytes=2,
        temp_file_bytes=3,
    )

    def over(*_: Any, **__: Any) -> None:
        raise capped

    monkeypatch.setattr(service_module, "export_table", over)
    with pytest.raises(InputTooLarge) as info:
        await make_service(settings).convert(inline(), ConvertOptions(), output_format="xlsx")
    assert info.value.message == capped.message
    assert info.value.details == capped.details
    assert info.value.hint == export_hint("xlsx")


async def test_an_xlsx_over_the_cell_cap_is_refused_before_its_job(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(max_export_xlsx_cells=3)
    started: list[str] = []
    monkeypatch.setattr(service_module, "export_table", lambda *a, **k: started.append("x"))
    with pytest.raises(InputTooLarge) as info:
        await make_service(settings).convert(inline(), ConvertOptions(), output_format="xlsx")
    assert info.value.message == (
        "The table has 4 cells (2 rows x 2 columns), over the 3-cell limit for an xlsx export."
    )
    assert started == []


async def test_labels_the_export_cannot_carry_are_noted(settings: Settings, tmp_path: Path) -> None:
    sav = kit.survey_file(tmp_path / "survey.sav", "sav")
    service = make_service(settings)
    src = SourceRef(content_base64=kit.b64(sav.read_bytes()), filename="survey.sav")
    coded = await service.convert(src, ConvertOptions(), output_format="csv")
    assert coded.export is not None
    assert coded.export.notes == [
        "Variable labels (of 'gender', 'score', 'name') are in the Parquet's metadata only: the "
        "csv export does not carry them.",
        "The csv export holds the codes of 'gender', whose value labels are in the Parquet's "
        "metadata only: pass options.value_labels 'both' (adds <col>_label columns) or 'apply' "
        "(the label text instead of the codes) to export the labels.",
    ]
    both = await service.convert(
        src, ConvertOptions(value_labels=ValueLabelMode.BOTH), output_format="csv"
    )
    assert both.export is not None
    assert not any("value labels" in note for note in both.export.notes)


# ------------------------------------------------------------------------------ records
async def test_an_export_is_its_own_artifact_expiring_with_the_parquet(settings: Settings) -> None:
    service = make_service(settings)
    result = await service.convert(inline(), ConvertOptions(), output_format="xlsx")
    assert result.export is not None
    assert result.export.provenance is None  # this service has no signer
    export_id = result.export.download_url.split("/")[-2]  # type: ignore[union-attr]
    art, path = service.store.get(export_id)
    parquet, _ = service.store.get(result.artifact.id)
    assert art.media_type == export_module.MEDIA_TYPES["xlsx"]
    assert parquet.media_type == PARQUET_MIME
    assert art.expires_at == parquet.expires_at
    assert (art.filename, art.size_bytes, art.sha256) == (
        "sales.xlsx",
        result.export.size_bytes,
        result.export.sha256,
    )
    assert path.name == "data.parquet"  # the bytes' one name, whatever the record's type
    assert result.artifact.filename == "sales.parquet"
    assert pq.read_metadata(service.store.get(result.artifact.id)[1]).num_rows == 2


async def test_an_export_that_cannot_be_stored_discards_its_parquet(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without a payment layer nothing tracks the call's outputs (outputs_of(None)): the
    # service itself must not leave the Parquet of a call that failed, as _publish does not
    # leave its own artifact. It discards only its own, so the convert discards the Parquet.
    service = make_service(settings)
    real = service.store.put

    def put(src: Path, filename: str, **kwargs: Any) -> Any:
        if kwargs.get("media_type", PARQUET_MIME) != PARQUET_MIME:
            raise StorageUnavailable("Could not store the output file.", hint="Retry.")
        return real(src, filename, **kwargs)

    monkeypatch.setattr(service.store, "put", put)
    with pytest.raises(StorageUnavailable):
        await service.convert(inline(), ConvertOptions(), output_format="csv")
    assert list(settings.artifact_dir.glob("*/meta.json")) == []


@pytest.mark.parametrize("operation", ["inspect", "preview", "query", "compress", "portfolio"])
async def test_an_export_id_is_refused_where_parquet_is_read(
    operation: str, settings: Settings
) -> None:
    service = make_service(settings)
    result = await service.convert(inline(), ConvertOptions(), output_format="csv")
    assert result.export is not None
    src = SourceRef(artifact_id=result.export.download_url.split("/")[-2])  # type: ignore[union-attr]
    from aimart_parquet.quantum.models import PortfolioOptions, QuantumCompressOptions

    calls = {
        "inspect": lambda: service.inspect(src),
        "preview": lambda: service.preview(src, columns=None, offset=0, limit=5, fmt="json"),
        "query": lambda: service.query({"data": src}, "SELECT 1", limit=5, fmt="json"),
        "compress": lambda: service.quantum_compress(src, QuantumCompressOptions()),
        "portfolio": lambda: service.quantum_portfolio(src, PortfolioOptions()),
    }
    with pytest.raises(InvalidInput) as info:
        await calls[operation]()
    assert info.value.message == "artifact_id names a csv export, not a Parquet artifact."
    assert info.value.http_status == 422
    assert "artifact.id" in (info.value.hint or "")


async def test_convert_takes_an_export_id_and_reads_it_as_its_format(settings: Settings) -> None:
    service = make_service(settings)
    first = await service.convert(inline(), ConvertOptions(), output_format="json")
    assert first.export is not None
    again = await service.convert(
        SourceRef(artifact_id=first.export.download_url.split("/")[-2]),  # type: ignore[union-attr]
        ConvertOptions(),
    )
    assert again.report.source_format == "json"
    assert again.report.rows == 2


def test_a_record_written_by_0_2_0_still_loads_as_parquet(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path, ttl_s=3600, max_total_bytes=10**9, secret=b"s" * 32)
    folder = tmp_path / ("A" * 24)
    folder.mkdir()
    (folder / "data.parquet").write_bytes(b"PAR1")
    now = time.time()
    meta = {  # exactly the keys 0.2.0 wrote
        "id": folder.name,
        "filename": "old.parquet",
        "size_bytes": 4,
        "sha256": "0" * 64,
        "created_at": now,
        "expires_at": now + 60,
    }
    (folder / "meta.json").write_text(json.dumps(meta))
    art, _ = store.get(folder.name)
    assert art.media_type == PARQUET_MIME


def test_a_parquet_record_is_written_as_0_2_0_wrote_it(tmp_path: Path) -> None:
    """The way back is Deploy to Modal on 0.2.0's tag, and 0.2.0 loads a record with
    Artifact(**meta): one unknown key and it is 'Unknown or expired artifact_id.'. With
    media_type in every meta.json, every Parquet sold in the hour before a rollback was a 404
    after it, its signed link still valid (review 2026-11-30). Only an export's record carries
    the key, and only exports are lost so (AGENTS.md, known gaps)."""
    store = LocalArtifactStore(
        tmp_path / "store", ttl_s=3600, max_total_bytes=10**9, secret=b"s" * 32
    )
    parquet = store.put(kit.write(tmp_path / "x.parquet", b"PAR1"), "x.parquet")
    export = store.put(kit.write(tmp_path / "x.csv", b"a\n"), "x.csv", media_type="text/csv")
    keys = {"id", "filename", "size_bytes", "sha256", "created_at", "expires_at"}  # 0.2.0's
    assert set(json.loads((store.root / parquet.id / "meta.json").read_text())) == keys
    exported = json.loads((store.root / export.id / "meta.json").read_text())
    assert set(exported) == {*keys, "media_type"}
    assert store.get(parquet.id)[0].media_type == PARQUET_MIME
    assert store.get(export.id)[0].media_type == "text/csv"


def test_a_gcs_blob_without_media_type_rehydrates_as_parquet(tmp_path: Path) -> None:
    from aimart_parquet.artifacts import GcsArtifactStore

    client = FakeClient()
    writer = GcsArtifactStore(
        tmp_path / "w", bucket="b", ttl_s=3600, max_total_bytes=10**9, secret=b"k", client=client
    )
    art = writer.put(kit.write(tmp_path / "x.parquet", b"PAR1"), "x.parquet")
    blob = client.the_bucket.blobs[f"artifacts/{art.id}/data.parquet"]
    assert blob.metadata is not None
    blob.metadata = {k: v for k, v in blob.metadata.items() if k != "media_type"}  # as 0.2.0
    cold = GcsArtifactStore(
        tmp_path / "c", bucket="b", ttl_s=3600, max_total_bytes=10**9, secret=b"k", client=client
    )
    got, _ = cold.get(art.id)
    assert got.media_type == PARQUET_MIME


def test_a_record_keeps_its_media_type_and_never_outlives_the_ttl(tmp_path: Path) -> None:
    client = FakeClient()
    from aimart_parquet.artifacts import GcsArtifactStore

    store = GcsArtifactStore(
        tmp_path / "w", bucket="b", ttl_s=60, max_total_bytes=10**9, secret=b"k", client=client
    )
    soon = time.time() + 30
    art = store.put(
        kit.write(tmp_path / "x.csv", b"a\n"), "x.csv", media_type="text/csv", expires_at=soon
    )
    assert art.expires_at == soon
    later = store.put(
        kit.write(tmp_path / "y.csv", b"a\n"), "y.csv", expires_at=time.time() + 10**6
    )
    assert later.expires_at <= time.time() + 60  # clamped to the TTL
    blob = client.the_bucket.blobs[f"artifacts/{art.id}/data.parquet"]
    assert blob.content_type == "text/csv"  # what GCS serves the signed link with
    assert blob.metadata is not None
    assert blob.metadata["media_type"] == "text/csv"
    cold = GcsArtifactStore(
        tmp_path / "c", bucket="b", ttl_s=60, max_total_bytes=10**9, secret=b"k", client=client
    )
    assert cold.get(art.id)[0].media_type == "text/csv"


# ------------------------------------------------------------------------------ isolated
async def test_an_export_through_the_real_forkserver_child(
    make_settings: Callable[..., Settings],
) -> None:
    """Every other test runs jobs in-process; production runs both in a forkserver child, where
    openpyxl is imported by the export job itself."""
    settings = make_settings(isolate_jobs=True)
    result = await make_service(settings).convert(inline(), ConvertOptions(), output_format="xlsx")
    assert result.export is not None
    assert result.export.rows == 2
    assert result.export.size_bytes > 0
