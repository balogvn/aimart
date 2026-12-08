"""The deploy's selftest, run here as Modal runs it: 0.3.0's first deploy failed in it.

``deploy/modal_app.py``'s ``selftest`` runs only on Modal, right after ``modal deploy``: until
now no test ran its code, they only read its text. 0.3.0's deploy (2026-12-01) made the xlsx
export on Modal, then failed reading it back: the store keeps every file as data.parquet,
whatever it holds, and openpyxl refuses a path whose suffix is not an Excel one
("InvalidFileException: openpyxl does not support .parquet file format"). The service was
live and right; the release's deploy job was red, and the address check and smoke test after
the selftest never ran.

Here the function is compiled from that file without its Modal decorators (the modal package
is not a dependency) and run in full: a conversion through the isolated job child, the xlsx
export read back, the memory watchdog stopping a job, and the CDP check (no key, no request).
"""

from __future__ import annotations
import __future__

import ast
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import aimart_testkit as kit

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

pytestmark = pytest.mark.anyio

APP = Path(__file__).resolve().parents[2] / "deploy" / "modal_app.py"


def deployed_selftest() -> Callable[[], Awaitable[dict[str, Any]]]:
    """``selftest`` from deploy/modal_app.py, as written there, less its ``@app.function``."""
    tree = ast.parse(APP.read_text(encoding="utf-8"), filename=str(APP))
    [node] = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "selftest"]
    node.decorator_list = []
    code = compile(
        ast.Module(body=[node], type_ignores=[]),
        str(APP),
        "exec",
        flags=__future__.annotations.compiler_flag,  # the file's own `from __future__` import
        dont_inherit=True,
    )
    namespace: dict[str, Any] = {"Any": Any, "Path": Path}  # the file's module-level names it uses
    exec(code, namespace)  # this repository's own deploy file
    selftest: Callable[[], Awaitable[dict[str, Any]]] = namespace["selftest"]
    return selftest


async def test_the_deploy_selftest_passes_with_this_code(monkeypatch: pytest.MonkeyPatch) -> None:
    # The settings Modal gives it, from the environment, as there; no .env from a checkout. Not
    # by changing directory: the job child's forkserver re-imports the runner's __main__, and
    # under mutmut that reads mutmut's config from the working directory (it crashed in a temp
    # directory, so `make mutate` could not collect the suite).
    from aimart_parquet.config import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("AIMART_PUBLIC_BASE_URL", kit.BASE_URL)
    monkeypatch.setenv("AIMART_PAY_TO_EVM", kit.PAY_TO_EVM)
    monkeypatch.setenv("AIMART_SIGNING_SECRET", "test-signing-secret")
    result = await deployed_selftest()()
    assert result["rows"] == 1000
    assert result["xlsx_rows"] == 1000  # read back from the export the job child wrote
    assert "memory budget" in result["watchdog"]
    assert result["cdp"].startswith("no CDP key configured")
