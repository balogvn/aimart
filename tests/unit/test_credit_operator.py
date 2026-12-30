"""The owner's side of prepaid credit: its settings, and ``aimart-parquet credit``."""

from __future__ import annotations

import re
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

import aimart_testkit as kit
from aimart_parquet.cli import main
from aimart_parquet.config import Settings
from aimart_parquet.credit import SETTINGS, why_off
from aimart_parquet.credit.keys import key_hash, new_key
from aimart_parquet.credit.ledger import Ledger
from aimart_parquet.redact import redact

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def books(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "books.sqlite3"
    Ledger(path).close()
    monkeypatch.setenv("AIMART_CREDIT_DB", str(path))
    monkeypatch.setenv("AIMART_PUBLIC_BASE_URL", "https://service.test")
    monkeypatch.chdir(tmp_path)  # no .env
    return path


def test_free_credit_is_given_as_a_link_to_send(
    books: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["credit", "give", "2"]) == 0
    out = capsys.readouterr().out
    assert "$2 of free credit" in out
    link = re.search(r"https://service\.test/credit/([0-9a-f]{32})#(aic_\w+)", out)
    assert link is not None
    ledger = Ledger(books)
    account = ledger.account(key_hash(link[2]), int(time.time()))
    ledger.close()
    assert account is not None
    assert account.available == 2_000_000
    assert [order.id for order in account.orders] == [link[1]]


@pytest.mark.parametrize("dollars", ["0", "21", "1.5", "all"])
def test_free_credit_has_a_small_limit(
    books: Path, dollars: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        main(["credit", "give", dollars])
    assert info.value.code == 2
    assert "aic_" not in capsys.readouterr().out


def test_a_key_is_cancelled_by_its_order(books: Path, capsys: pytest.CaptureFixture[str]) -> None:
    key, now = new_key(), int(time.time())
    ledger = Ledger(books)
    ledger.give("the-order", key_hash(key), 5_000_000, now)
    assert main(["credit", "cancel", "the-order"]) == 0
    account = ledger.account(key_hash(key), now)
    ledger.close()
    assert account is not None
    assert account.cancelled
    said = capsys.readouterr().out
    assert "no longer works" in said
    assert "$5 of credit was left on it" in said, "which a refund may owe too"
    assert main(["credit", "cancel", "another"]) == 2
    assert "no such order or key" in capsys.readouterr().err


@pytest.mark.parametrize(
    "pasted",
    [
        "{id}",
        "{id}#{key}",
        "/credit/{id}#{key}",
        "{page}#{key}",
        "{key}",
        "my key {KEY} is out",
        # As apps pass an address on, or cut it.
        "{page}",
        "<{page}>",
        "[pay]({page}).",
        "\u201c{id}\u201d",
        " {id}\n",
        "{ID}",
        "order {id}",
        "{page}/",
        "{page}?utm_source=chat.example",
        "https://out.example/" + "0" * 32 + "?to={page}&of=" + "1" * 32,
        "{page}%23{key}",
        "{page}#aic_cut",
    ],
)
def test_a_leaked_key_is_stopped_with_whatever_part_of_the_address_is_pasted(
    books: Path, pasted: str
) -> None:
    keys, orders, now = [new_key(), new_key()], [secrets.token_hex(16) for _ in range(2)], 1
    ledger = Ledger(books)
    for key, order in zip(keys, orders, strict=True):
        ledger.give(order, key_hash(key), 5_000_000, now)
    key, order = keys[0], orders[0]
    page = f"https://service.test/credit/{order}"
    text = pasted.format(id=order, ID=order.upper(), key=key, KEY=key.upper(), page=page)
    assert main(["credit", "cancel", text]) == 0
    stopped = [found.cancelled for k in keys if (found := ledger.account(key_hash(k), now))]
    ledger.close()
    assert stopped == [True, False], "that key, and no other"


def test_no_credit_is_given_without_an_address_to_send(
    books: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The page would be at http://localhost:8000, which opens nothing for anybody else."""
    monkeypatch.delenv("AIMART_PUBLIC_BASE_URL")
    assert main(["credit", "give", "1"]) == 2
    said = capsys.readouterr()
    assert "AIMART_PUBLIC_BASE_URL" in said.err
    assert "aic_" not in said.out
    ledger = Ledger(books)
    assert ledger._db.execute("SELECT COUNT(*) FROM accounts").fetchone() == (0,)
    ledger.close()


def test_without_books_nothing_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["credit", "give", "1"]) == 2
    monkeypatch.setenv("AIMART_CREDIT_DB", str(tmp_path / "mistyped.sqlite3"))
    assert main(["credit", "give", "1"]) == 2
    assert not (tmp_path / "mistyped.sqlite3").exists()
    assert "AIMART_CREDIT_DB" in capsys.readouterr().err


@pytest.mark.parametrize("contact", ["ada@seller.test", "https://seller.test/contact"])
def test_a_contact_people_can_use_is_taken(
    make_settings: Callable[..., Settings], contact: str
) -> None:
    assert make_settings(credit_seller_contact=contact).credit_seller_contact == contact


@pytest.mark.parametrize(
    "contact",
    [
        "ada",
        "http://seller.test",
        "javascript:alert(1)",
        "ada@seller",
        'https://a.test/"><b>',
        "a b@c.d",
    ],
)
def test_a_contact_nobody_can_use_stops_the_start(
    make_settings: Callable[..., Settings], contact: str
) -> None:
    with pytest.raises(ValidationError, match="AIMART_CREDIT_SELLER_CONTACT"):
        make_settings(credit_seller_contact=contact)


@pytest.mark.parametrize("dollars", [0, 101])
def test_one_payment_has_a_limit(make_settings: Callable[..., Settings], dollars: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(credit_max_usd=dollars)
    assert make_settings().credit_max_usd == 5


def test_the_secrets_are_not_shown_with_the_settings(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    shown = repr(make_settings(**kit.credit_settings(tmp_path)))
    assert kit.MOOVE_KEY not in shown
    assert kit.MOOVE_SECRET not in shown


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_settings_are_settings_not_made(
    make_settings: Callable[..., Settings], tmp_path: Path, blank: str
) -> None:
    """As a host's settings page, or a line 'AIMART_CREDIT_DB=' in a file, leaves them."""
    nothing = make_settings(**dict.fromkeys(SETTINGS, blank))
    assert nothing.credit_db is None
    assert why_off(nothing) is None
    one = make_settings(**{**kit.credit_settings(tmp_path), "credit_db": blank})
    assert why_off(one) == "set AIMART_CREDIT_DB"


@pytest.mark.parametrize(
    ("inside", "allowed"),
    [(".credit/b.sqlite3", True), ("credit/b.sqlite3", False), ("Zz" * 12 + "/b.sqlite3", False)],
)
def test_books_among_the_artifacts_must_be_in_a_dot_folder(
    make_settings: Callable[..., Settings], tmp_path: Path, inside: str, allowed: bool
) -> None:
    """The artifacts' clean-up takes any other folder there for an old output, and deletes it."""
    place = tmp_path / "artifacts" / inside
    if allowed:
        assert make_settings(credit_db=place).credit_db == place
    else:
        with pytest.raises(ValidationError, match=r"AIMART_CREDIT_DB .* in a dot-folder"):
            make_settings(credit_db=place)


def test_books_among_the_artifacts_are_seen_however_a_path_is_written(
    make_settings: Callable[..., Settings], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "elsewhere").symlink_to(tmp_path / "artifacts")
    whole = tmp_path / "artifacts" / "books" / "b.sqlite3"
    for place, artifacts in (
        (Path("artifacts/books/b.sqlite3"), tmp_path / "artifacts"),
        (whole, Path("artifacts")),
        (tmp_path / "other" / ".." / "artifacts" / "books" / "b.sqlite3", tmp_path / "artifacts"),
        (tmp_path / "elsewhere" / "books" / "b.sqlite3", tmp_path / "artifacts"),
        (whole, tmp_path / "elsewhere"),
    ):
        with pytest.raises(ValidationError, match="in a dot-folder"):
            make_settings(credit_db=place, artifact_dir=artifacts)
    beside = Path("credit/b.sqlite3")
    assert make_settings(credit_db=beside, artifact_dir=Path("artifacts")).credit_db == beside


@pytest.mark.parametrize(
    ("wrong", "last"),
    [
        ({"price_convert": "0.02"}, "moove_webhook_secret"),
        ({"credit_seller_contact": "ada at seller"}, "admin_token"),
    ],
    ids=["price", "contact"],
)
def test_a_wrong_setting_is_named_without_the_others(wrong: dict[str, str], last: str) -> None:
    """The start fails with this text in the log, and people paste it when they ask for help.
    pydantic would add the settings as they came: the end of the last one, whole secrets of 22
    characters or fewer among them."""
    secrets = {
        "moove_api_key": kit.MOOVE_KEY,
        "moove_webhook_secret": kit.MOOVE_SECRET,
        "admin_token": "an-admin-token-" + "9" * 25,
    }
    given = {**{k: v for k, v in secrets.items() if k != "admin_token" or k == last}, **wrong}
    with pytest.raises(ValidationError) as told:
        Settings(_env_file=None, **given)  # type: ignore[arg-type]
    said = str(told.value)
    assert f"AIMART_{next(iter(wrong)).upper()}" in said
    assert "input_value" not in said
    for secret in given.values():
        assert secret[-6:] not in said


def test_a_credit_key_is_taken_out_of_any_text() -> None:
    key = new_key()
    for text in (key, key.upper(), f"https://x.test/credit/1#{key}", f'{{"credit_key":"{key}"}}'):
        cleaned = redact(text)
        assert key not in cleaned.lower(), text
    assert redact("aic_ is how a key starts") == "aic_ is how a key starts"
