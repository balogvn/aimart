"""The demand report's new recorders: names and format values only, bounded, never failing.

Until 0.4.0 the owner's report (``GET /v1/demand``) counted rejected file extensions and
``request_capability`` texts alone. What a paid call was refused for before its price was quoted
stayed invisible: the access log holds no argument names, and an MCP refusal is logged as
"/mcp 200". ``unknown_arguments``, ``refused_value`` and ``output_format`` (demand.py) count it,
keeping names and format values only: a refused field's value can be the caller's data.

Every value here is synthetic: demand data holds agents' own words.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

import aimart_testkit as kit
from aimart_parquet import demand as demand_module
from aimart_parquet.api.schemas import ConvertBody, PreviewBody, QueryBody
from aimart_parquet.demand import (
    MAX_KEYS,
    MAX_NAMES,
    OTHER,
    DemandSignals,
    argument_name,
    format_value,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

CALLER_DATA = "Zoë Example 4242 synthetic"  # stands for a caller's data: must never be recorded
ARTIFACT = "Zz" * 12
SURFACE = "rest:POST /v1/convert"


def refusal(model: type[BaseModel], body: dict[str, Any]) -> ValidationError:
    try:
        model.model_validate(body)
    except ValidationError as exc:
        return exc
    raise AssertionError("the body was valid")  # pragma: no cover - a broken test


def logged(caplog: pytest.LogCaptureFixture) -> str:
    """Every demand log line, message and fields, as one text to search."""
    return kit.logged_text(r for r in caplog.records if r.name == "aimart.demand")


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("sheet_name", "sheet_name"),
        ("options.skip_rows", "options.skip_rows"),
        ("x-y_Z.9", "x-y_Z.9"),
        ("a" * 40, "a" * 40),
        ("a" * 41, OTHER),
        ("naïve", OTHER),
        ("two words", OTHER),
        ("sheet\n", OTHER),  # `$` matches before a final line break: fullmatch does not
        ("aic_" + "a2" * 13, OTHER),  # a prepaid credit key: whoever reads one can spend it
        ("", OTHER),
        (7, OTHER),
    ],
)
def test_a_name_is_kept_only_when_it_looks_like_one(name: object, kept: str) -> None:
    assert argument_name(name) == kept


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("XLSX", "xlsx"),
        ("x-parquet+zstd", "x-parquet+zstd"),
        ("geo.json", "geo.json"),
        ("a" * 20, "a" * 20),
        ("a" * 21, OTHER),
        ("text/csv", OTHER),
        ("my table", OTHER),
        ("xml\n", OTHER),
        (CALLER_DATA, OTHER),
        (5, OTHER),
        (None, OTHER),
    ],
)
def test_a_format_value_is_lowercased_and_kept_only_when_it_looks_like_a_format(
    value: object, kept: str
) -> None:
    assert format_value(value) == kept


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("CSV", "csv (case)"),
        ("Json", "json (case)"),
        ("csv", "csv"),  # never refused, but never marked either
        ("XML", "xml"),  # not offered in any case: the demand is for xml itself
        ("C\u0130", OTHER),  # a dotted capital I lowercases to two characters
    ],
)
def test_a_value_refused_only_for_its_capitals_is_marked_so(value: str, kept: str) -> None:
    # Review 2026-12-02: the fields compare exactly, so 'CSV' is refused, and lowercased it was
    # reported as 'csv' refused, a format the service offers.
    assert format_value(value, ("parquet", "csv", "json")) == kept


def test_a_refusal_for_capitals_is_counted_apart_on_every_format_field() -> None:
    demand = DemandSignals()
    body = {"url": "https://example.test/a.csv", "output_format": "CSV"}
    both = refusal(ConvertBody, {**body, "options": {"format": "XLSX"}})
    demand.invalid_fields(SURFACE, both, ConvertBody)
    demand.invalid_fields(
        SURFACE, refusal(ConvertBody, {**body, "output_format": "XML"}), ConvertBody
    )
    preview = refusal(PreviewBody, {"artifact_id": ARTIFACT, "format": "Markdown"})
    demand.invalid_fields("rest:POST /v1/preview", preview, PreviewBody)
    assert demand.snapshot()["refused_values"] == {
        "format": {"markdown (case)": 1},
        "options.format": {"xlsx (case)": 1},
        "output_format": {"csv (case)": 1, "xml": 1},
    }


def test_a_refused_body_counts_names_and_format_values_never_other_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    demand = DemandSignals()
    error = refusal(
        ConvertBody,
        {
            "url": "https://example.test/a.csv",
            "sheet_name": CALLER_DATA,
            "output_format": "XML",
            "options": {
                "skip_rows": CALLER_DATA,
                "format": "SQLite",
                "expected_schema": [{"name": "a", "type": "int64", "comment": CALLER_DATA}],
            },
        },
    )
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.invalid_fields(SURFACE, error, ConvertBody)
    snap = demand.snapshot()
    assert snap["unknown_arguments"] == {
        SURFACE: {"options.expected_schema.comment": 1, "options.skip_rows": 1, "sheet_name": 1}
    }
    assert snap["refused_values"] == {"options.format": {"sqlite": 1}, "output_format": {"xml": 1}}
    assert CALLER_DATA not in kit.readable(snap)
    lines = logged(caplog)
    assert CALLER_DATA not in lines
    kinds = [r.kind for r in caplog.records if r.getMessage() == "demand_signal"]  # type: ignore[attr-defined]
    assert sorted(kinds) == ["refused_value", "refused_value", "unknown_arguments"]


def test_a_value_that_is_no_format_name_is_counted_as_other(
    caplog: pytest.LogCaptureFixture,
) -> None:
    demand = DemandSignals()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.invalid_fields(
            "rest:POST /v1/preview",
            refusal(PreviewBody, {"artifact_id": ARTIFACT, "format": CALLER_DATA}),
            PreviewBody,
        )
    assert demand.snapshot()["refused_values"] == {"format": {OTHER: 1}}
    assert CALLER_DATA not in logged(caplog)


def test_a_refusal_is_listed_once_and_never_when_it_is_huge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review 2026-12-02: pydantic builds the whole list of problems, every input included,
    # before one is read. A 13.9 MB body of 1,000,000 undeclared fields took 676 ms to list for
    # the 400, and recording listed it again (590 ms), on the event loop paid calls share.
    listed: list[int] = []
    real = ValidationError.errors

    def counted(self: ValidationError, **kwargs: Any) -> Any:
        listed.append(self.error_count())
        return real(self, **kwargs)

    monkeypatch.setattr(ValidationError, "errors", counted)
    error = refusal(ConvertBody, {"url": "u", "a1": 1, "a2": 2, "output_format": "XML"})
    demand = DemandSignals()
    problems = error.errors(include_url=False)  # the list REST's 400 is built from
    demand.invalid_fields(SURFACE, problems, ConvertBody)
    assert listed == [3]  # the recorder read the caller's list, not the error again
    assert demand.snapshot()["unknown_arguments"] == {SURFACE: {"a1": 1, "a2": 1}}
    monkeypatch.setattr(demand_module, "_MAX_LISTED", 2)
    demand.invalid_fields("mcp:convert_to_parquet", error, ConvertBody)  # MCP passes the error
    assert listed == [3]  # more problems than _MAX_LISTED: not listed at all
    assert "mcp:convert_to_parquet" not in demand.snapshot()["unknown_arguments"]
    monkeypatch.setattr(demand_module, "_MAX_LISTED", 3)
    demand.invalid_fields("mcp:convert_to_parquet", error, ConvertBody)
    assert listed == [3, 3]
    assert demand.snapshot()["unknown_arguments"]["mcp:convert_to_parquet"] == {"a1": 1, "a2": 1}


def test_a_table_name_the_caller_chose_is_not_kept_as_part_of_a_name() -> None:
    # tables.<name>.<field>: the table's name is the caller's, like a value; the field is not.
    demand = DemandSignals()
    body = {
        "artifact_id": ARTIFACT,
        "sql": "SELECT 1",
        "tables": {"payroll_of_zoe": {"artifact_id": ARTIFACT, "path": "x"}},
    }
    demand.invalid_fields("rest:POST /v1/query", refusal(QueryBody, body), QueryBody)
    assert demand.snapshot()["unknown_arguments"] == {"rest:POST /v1/query": {"tables.path": 1}}


def test_only_a_format_field_has_its_value_recorded(caplog: pytest.LogCaptureFixture) -> None:
    demand = DemandSignals()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.refused_value(SURFACE, "sql", "select")
        demand.refused_value(SURFACE, "options.encoding", "latin-1")
    assert demand.snapshot()["refused_values"] == {}
    assert logged(caplog) == ""


def test_at_most_ten_names_are_recorded_from_one_call(caplog: pytest.LogCaptureFixture) -> None:
    demand = DemandSignals()
    names = [f"name_{i:02}" for i in range(MAX_NAMES + 5)]
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.unknown_arguments("mcp:convert_to_parquet", names)
    assert demand.snapshot()["unknown_arguments"] == {
        "mcp:convert_to_parquet": dict.fromkeys(names[:MAX_NAMES], 1)
    }
    [line] = caplog.records
    assert line.names == names[:MAX_NAMES]  # type: ignore[attr-defined]
    assert line.omitted == 5  # type: ignore[attr-defined]


def test_no_names_record_nothing(caplog: pytest.LogCaptureFixture) -> None:
    demand = DemandSignals()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.unknown_arguments("mcp:convert_to_parquet", [])
    assert demand.snapshot()["unknown_arguments"] == {}
    assert logged(caplog) == ""


def test_a_name_repeated_in_one_call_counts_once() -> None:
    demand = DemandSignals()
    demand.unknown_arguments("mcp:inspect_parquet", ["colums", "colums", "naïve", "ünits"])
    assert demand.snapshot()["unknown_arguments"] == {
        "mcp:inspect_parquet": {"colums": 1, OTHER: 1}
    }


def test_a_conversion_without_an_export_counts_as_parquet() -> None:
    demand = DemandSignals()
    for fmt in (None, "csv", None, "xlsx", "parquet"):
        demand.output_format(fmt)
    assert demand.snapshot()["output_formats"] == {"parquet": 3, "csv": 1, "xlsx": 1}


def _unknown(demand: DemandSignals, key: str) -> None:
    demand.unknown_arguments("mcp:convert_to_parquet", [key])


def _refused(demand: DemandSignals, key: str) -> None:
    demand.refused_value(SURFACE, "output_format", key)


def _extension(demand: DemandSignals, key: str) -> None:
    demand.unsupported_format(f"file.{key}")


@pytest.mark.parametrize(
    ("record", "counter"),
    [
        (_unknown, lambda s: s["unknown_arguments"]["mcp:convert_to_parquet"]),
        (_refused, lambda s: s["refused_values"]["output_format"]),
        (_extension, lambda s: s["unsupported_formats"]),
    ],
    ids=["names", "values", "extensions"],
)
def test_a_counter_holds_at_most_500_keys_and_folds_the_rest_into_other(
    record: Callable[[DemandSignals, str], None], counter: Callable[[dict[str, Any]], Any]
) -> None:
    # A caller can send any number of distinct names: without the cap each one was a key kept
    # until the file is deleted, in memory and on the Volume.
    demand = DemandSignals()
    keys = [f"k{i:04}" for i in range(MAX_KEYS + 100)]
    for key in keys:
        record(demand, key)
    record(demand, keys[0])  # a key already counted still counts as itself
    counts = counter(demand.snapshot())
    assert len(counts) == MAX_KEYS
    assert counts[OTHER] == len(keys) - (MAX_KEYS - 1)
    first = keys[0] if record is not _extension else f".{keys[0]}"
    assert counts[first] == 2


def test_the_surfaces_are_capped_too() -> None:
    demand = DemandSignals()
    for i in range(MAX_KEYS + 3):
        demand.unknown_arguments(f"mcp:tool_{i}", ["x"])
    assert len(demand.snapshot()["unknown_arguments"]) == MAX_KEYS


def test_a_surface_that_does_not_look_like_one_is_counted_as_other() -> None:
    demand = DemandSignals()
    demand.unknown_arguments("mcp:convert\nforged", ["x"])
    assert demand.snapshot()["unknown_arguments"] == {OTHER: {"x": 1}}


class _BrokenLock:
    def __enter__(self) -> None:
        raise RuntimeError(CALLER_DATA)

    def __exit__(self, *_: object) -> None:  # pragma: no cover - never entered
        return None


def test_a_recorder_that_fails_never_raises_and_logs_no_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    demand = DemandSignals()
    demand._lock = _BrokenLock()  # type: ignore[assignment]
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.unsupported_format(f"{CALLER_DATA}.pptx")
        demand.unknown_arguments(SURFACE, [CALLER_DATA, "sheet_name"])
        demand.refused_value(SURFACE, "output_format", "xml")
        demand.output_format("csv")
        demand.invalid_fields(
            SURFACE, refusal(ConvertBody, {"url": "u", "sheet_name": CALLER_DATA}), ConvertBody
        )
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.kind for r in warnings] == [  # type: ignore[attr-defined]
        "unsupported_format",
        "unknown_arguments",
        "refused_value",
        "output_format",
        "unknown_arguments",  # invalid_fields' own call, which failed in turn
    ]
    assert {r.error for r in warnings} == {"RuntimeError"}  # type: ignore[attr-defined]
    assert {r.getMessage() for r in warnings} == {"demand signal not recorded"}
    assert CALLER_DATA not in logged(caplog)


def test_a_recorder_survives_a_failing_log_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError(CALLER_DATA)

    monkeypatch.setattr(demand_module.log, "info", broken)
    monkeypatch.setattr(demand_module.log, "warning", broken)
    DemandSignals().unknown_arguments(SURFACE, ["sheet_name"])  # neither raises
