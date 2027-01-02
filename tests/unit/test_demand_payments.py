"""The demand report's ``payment`` signal: what became of each paid call, as codes only.

A reason is what a facilitator or the service names it ('insufficient_funds', 'http_404'),
else "(other)": a facilitator's own wording can quote its whole answer, the payer's payload or
an address, and an exception's can quote anything. Counted per surface, capped as every other
counter, kept across restarts; a file an older release wrote has none, and loads.

Every value here is synthetic.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import pytest

from aimart_parquet.demand import (
    CREDIT,
    INTERRUPTED,
    MAX_OUTCOMES,
    NOT_CHARGED,
    OTHER,
    OUTCOMES,
    QUOTED,
    REFUSED,
    SETTLE_FAILED,
    SETTLED,
    STATE_FILE,
    UNAVAILABLE,
    DemandSignals,
    payment_outcome,
    payment_reason,
)

if TYPE_CHECKING:
    from pathlib import Path

ADDRESS = "0x" + "cd" * 20  # stands for a payer's: must never be recorded
TX = "0x" + "ef" * 32


# x402's longest codes (x402/mechanisms/svm/constants.py), and its codes with the most digits.
LONGEST = "invalid_exact_svm_payload_transaction_instructions_compute_price_instruction_too_high"
FEE_PAYER = "invalid_exact_svm_payload_transaction_fee_payer_transferring_funds"
ERC3009 = "invalid_batch_settlement_evm_erc3009_authorization_required"
BASE58 = "DRpbCBMxVnDK7maPM5tGv6MvB3v1sRMC86PZ8okm21hy"  # shaped like a Solana key


@pytest.mark.parametrize(
    ("reason", "kept"),
    [
        ("insufficient_funds", "insufficient_funds"),
        ("invalid_exact_evm_payload_signature", "invalid_exact_evm_payload_signature"),
        (LONGEST, LONGEST),  # 85 characters: the 64 first allowed made it "(other)"
        (FEE_PAYER, FEE_PAYER),
        (ERC3009, ERC3009),  # 4 digits in a word, 'c3009' a run of 5 hex digits
        ("eip6492_factory_not_allowed", "eip6492_factory_not_allowed"),
        ("cap_exceeded", "cap_exceeded"),  # 'ceeded' is 6 hex letters: a word, not an address
        ("permit2_2612_amount_mismatch", "permit2_2612_amount_mismatch"),  # 4 digits alone
        ("pay_7d5d747be160e280", OTHER),  # the SDK's own example id: hex with digits
        ("x_deadbeefcafe", OTHER),  # 12 hex letters in a row
        (" Settlement_Pending \n", "settlement_pending"),  # lowercased, trimmed
        ("http_404", "http_404"),
        ("x402_v1_header", "x402_v1_header"),
        ("_".join(["payload"] * 12), "_".join(["payload"] * 12)),  # 95 characters
        ("_".join(["payload"] * 13), OTHER),  # 103: longer than any code
        ("x" * 16, "x" * 16),
        ("x" * 17, OTHER),  # a word longer than any code's: a key, a signature
        ("All connection attempts failed", OTHER),  # words, not a code
        ("Facilitator verify failed (502): <html>", OTHER),
        (ADDRESS, OTHER),
        (TX, OTHER),
        (f"payer_{ADDRESS}", OTHER),
        (f"nonce_{ADDRESS[2:14]}", OTHER),  # a run of hex digits: an address's, a hash's
        (f"x_{ADDRESS[2:12]}_{ADDRESS[12:22]}_{ADDRESS[22:32]}", OTHER),  # split into words
        (BASE58, OTHER),
        (f"insufficient_funds_{BASE58}", OTHER),
        ("amount_19999_quoted_20000", OTHER),  # 5 digits in a word: an amount
        ("balance_12345", OTHER),  # 5 digits: an amount
        ("eip_12345", OTHER),
        ("insufficient_funds\nforged", OTHER),
        ("a", OTHER),  # one character is no code
        ("_leading", OTHER),
        ("", OTHER),
        (None, OTHER),
        (402, OTHER),
        ("x" * 1_000_000, OTHER),
    ],
)
def test_a_reason_is_kept_only_as_a_code(reason: object, kept: str) -> None:
    assert payment_reason(reason) == kept


def test_an_outcome_names_its_reason_only_where_it_has_one() -> None:
    assert payment_outcome(QUOTED) == "quoted"
    assert payment_outcome(SETTLED, "ignored") == "settled"
    assert payment_outcome(UNAVAILABLE) == "unavailable"
    assert payment_outcome(INTERRUPTED) == "interrupted"
    assert payment_outcome(REFUSED, "insufficient_funds") == "refused: insufficient_funds"
    assert payment_outcome(NOT_CHARGED, "http_404") == "not charged: http_404"
    assert payment_outcome(SETTLE_FAILED, None) == "settle failed: (other)"
    assert payment_outcome(REFUSED, ADDRESS) == "refused: (other)"
    assert payment_outcome("paid") == OTHER  # no such outcome
    assert payment_outcome(CREDIT) == "paid with credit"
    assert set(OUTCOMES) == {
        QUOTED,
        SETTLED,
        CREDIT,
        UNAVAILABLE,
        INTERRUPTED,
        REFUSED,
        NOT_CHARGED,
        SETTLE_FAILED,
    }


def test_each_paid_call_is_counted_by_surface_and_outcome(
    caplog: pytest.LogCaptureFixture,
) -> None:
    demand = DemandSignals()
    with caplog.at_level(logging.INFO, logger="aimart.demand"):
        demand.payment("rest:POST /v1/convert", QUOTED)
        demand.payment("rest:POST /v1/convert", QUOTED)
        demand.payment("rest:POST /v1/convert", payment_outcome(REFUSED, "insufficient_funds"))
        demand.payment("mcp:convert_to_parquet", SETTLED)
        demand.payment("mcp:convert_to_parquet", "refused: Not A Code")  # not one it makes
        demand.payment("bad surface\n", SETTLED)
    assert demand.snapshot()["payments"] == {
        OTHER: {"settled": 1},
        "mcp:convert_to_parquet": {OTHER: 1, "settled": 1},
        "rest:POST /v1/convert": {"quoted": 2, "refused: insufficient_funds": 1},
    }
    logged = [
        (r.surface, r.outcome)  # type: ignore[attr-defined]
        for r in caplog.records
        if r.name == "aimart.demand" and getattr(r, "kind", None) == "payment"
    ]
    assert logged == [  # a quote is counted, never logged
        ("rest:POST /v1/convert", "refused: insufficient_funds"),
        ("mcp:convert_to_parquet", "settled"),
        ("mcp:convert_to_parquet", OTHER),
        (OTHER, "settled"),
    ]


def test_a_surface_has_at_most_max_outcomes() -> None:
    demand = DemandSignals()
    letters = str.maketrans("0123456789", "ghijklmnop")
    for i in range(MAX_OUTCOMES + 20):
        code = "code_" + f"{i:04}".translate(letters)
        demand.payment("rest:POST /v1/convert", payment_outcome(REFUSED, code))
    counted = demand.snapshot()["payments"]["rest:POST /v1/convert"]
    assert len(counted) == MAX_OUTCOMES
    assert counted[OTHER] == 21
    assert demand.snapshot()["outcome_limit"] == MAX_OUTCOMES


def test_the_counts_come_back_after_a_restart(tmp_path: Path) -> None:
    first = DemandSignals(tmp_path / ".demand")
    first.payment("rest:POST /v1/convert", QUOTED)
    first.payment("mcp:inspect_parquet", payment_outcome(NOT_CHARGED, "artifact_not_found"))
    first.flush()
    again = DemandSignals(tmp_path / ".demand")
    assert again.snapshot()["payments"] == {
        "mcp:inspect_parquet": {"not charged: artifact_not_found": 1},
        "rest:POST /v1/convert": {"quoted": 1},
    }


def test_a_loaded_file_is_sanitized_like_live_counts(tmp_path: Path) -> None:
    # The file's keys were checked for their shape alone, which kept an address, a hash or a
    # key that payment_outcome never writes (review 2026-12-12).
    folder = tmp_path / ".demand"
    folder.mkdir()
    hidden = f"rest:POST /v1/convert {ADDRESS.upper()[2:]}"  # a surface, an address in it
    saved: dict[str, Any] = {
        "version": 1,
        "since": 1,
        "payments": {
            "rest:POST /v1/convert": {
                "settled": 3,
                "refused: insufficient_funds": 1,
                "refused: (other)": 1,
                f"refused: payer_{ADDRESS}": 2,
                f"refused: {TX[2:]}": 2,
                "refused: nonce_cdcdcdcdcdcd": 1,
                f"settle failed: {BASE58.lower()}": 1,
                "not charged: balance_12345": 1,
                "paid in full": 4,
                "quoted: insufficient_funds": 1,  # an outcome that names no reason
                "refused": 1,  # one that must
            },
            f"rest:POST /v1/convert?payer={ADDRESS}\n": {"settled": 5},
            hidden: {"settled": 6},
        },
    }
    (folder / STATE_FILE).write_text(json.dumps(saved))
    demand = DemandSignals(folder)
    assert demand.snapshot()["payments"] == {
        OTHER: {"settled": 11},
        "rest:POST /v1/convert": {
            OTHER: 13,
            "refused: (other)": 1,  # one payment_outcome writes: a reason it did not keep
            "refused: insufficient_funds": 1,
            "settled": 3,
        },
    }
    demand.flush()  # what the file held and the report did not keep is written out of it
    on_disk = (folder / STATE_FILE).read_text().lower()
    for detail in (ADDRESS[2:], TX[2:], "cdcdcdcdcdcd", BASE58.lower(), "1234"):
        assert detail not in on_disk, detail


def test_a_file_an_older_release_wrote_loads_with_no_payments(tmp_path: Path) -> None:
    folder = tmp_path / ".demand"
    folder.mkdir()
    older = {"version": 1, "since": 1, "output_formats": {"csv": 2}}
    (folder / STATE_FILE).write_text(json.dumps(older))
    snap = DemandSignals(folder).snapshot()
    assert snap["payments"] == {}
    assert snap["output_formats"] == {"csv": 2}


def test_a_failure_to_count_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def __enter__(self) -> None:
            raise RuntimeError(ADDRESS)

        def __exit__(self, *_: object) -> None:  # pragma: no cover - never entered
            return None

    demand = DemandSignals()
    demand._lock = Broken()  # type: ignore[assignment]
    with caplog.at_level(logging.WARNING, logger="aimart.demand"):
        demand.payment("rest:POST /v1/convert", SETTLED)  # returns, as every recorder does
    [line] = [r for r in caplog.records if r.getMessage() == "demand signal not recorded"]
    assert (line.kind, line.error) == ("payment", "RuntimeError")  # type: ignore[attr-defined]
    assert ADDRESS not in json.dumps(line.__dict__, default=str)
