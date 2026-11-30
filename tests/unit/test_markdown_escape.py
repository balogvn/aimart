"""A Markdown table holds its cells as text: no HTML, image or inline link
(``tabular.markdown_cell``).

Cells are caller data, and the agent reading a preview, a query or a convert's markdown export
may render it. Before: a CR alone split a row in two (only LF was escaped), and '<img src=...>',
an autolink '<https://...>' and '![](https://...)' rendered live. A bare URL still becomes a
link in a GFM renderer (AGENTS.md, known gaps). The pinned outputs in test_tabular.py and
test_fix_readers_tabular.py keep their expected text.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa
import pytest

import aimart_testkit as kit
from aimart_parquet.engine.tabular import markdown_cell, preview, query, render

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("cell", "shown"),
    [
        ("a|b", "a\\|b"),
        ("back\\slash", "back\\\\slash"),
        ("x\r\ny\rz\nw", "x y z w"),  # every line break ends a row
        ("  \x85\x0b\x0c\t", "      "),
        ("nul\x00bell\x07del\x7f", "nul�bell�del�"),
        ("<img src=x onerror=alert(1)>", "&lt;img src=x onerror=alert(1)&gt;"),
        ("<https://evil.example>", "&lt;https://evil.example&gt;"),
        ("![pixel](https://evil.example/t.gif)", "![pixel\\](https://evil.example/t.gif)"),
        ("[click][ref]", "[click\\][ref]"),
        ("a & b", "a &amp; b"),
        ("&lt;", "&amp;lt;"),  # an entity in the data stays the text it is
        ("[1, 2] ok] (x)", "[1, 2] ok] (x)"),  # a ']' before anything else is plain
        ("plain é 😀", "plain é 😀"),
    ],
)
def test_a_cell_is_its_text(cell: str, shown: str) -> None:
    assert markdown_cell(cell) == shown


HOSTILE = ["one\rtwo", "<img src=x>", "![a](http://e/x)", "c\x01d", "a|b\\c"]


def _table_lines(text: str | None) -> list[str]:
    assert text is not None
    return text.split("\n")


def test_preview_keeps_one_line_per_row(tmp_path: Path) -> None:
    path = kit.write_parquet(tmp_path / "h.parquet", {"v": HOSTILE, "<b>": [1, 2, 3, 4, 5]})
    result = preview(path, columns=None, offset=0, limit=10, fmt="markdown", max_chars=100)
    lines = _table_lines(result.text)
    assert len(lines) == 2 + len(HOSTILE)  # a CR split 'one\rtwo' into two rows before
    assert lines[0] == "| v | &lt;b&gt; |"
    assert lines[2:] == [
        "| one two | 1 |",
        "| &lt;img src=x&gt; | 2 |",
        "| ![a\\](http://e/x) | 3 |",
        "| c�d | 4 |",
        "| a\\|b\\\\c | 5 |",
    ]


def test_query_markdown_is_escaped_the_same_way(tmp_path: Path) -> None:
    path = kit.write_parquet(tmp_path / "h.parquet", {"v": HOSTILE})
    result = query(
        {"data": path},
        "SELECT v FROM data",
        limit=10,
        fmt="markdown",
        query_timeout=10,
        max_chars=100,
        memory_limit="256MB",
        threads=1,
    )
    assert _table_lines(result.text)[2:] == [
        "| one two |",
        "| &lt;img src=x&gt; |",
        "| ![a\\](http://e/x) |",
        "| c�d |",
        "| a\\|b\\\\c |",
    ]


def test_json_and_csv_are_not_escaped() -> None:
    table = pa.table({"v": ["<img>|\r"]})
    assert render(table, fmt="json", truncated=False, max_chars=99).rows == [["<img>|\r"]]
    assert render(table, fmt="csv", truncated=False, max_chars=99).text == 'v\n"<img>|\r"\n'
