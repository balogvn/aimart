"""``make mutate`` runs the suite inside mutants/, which holds only what [tool.mutmut] puts there.

mutmut copies ``source_paths`` (the whole package), tests/, pyproject.toml and uv.lock itself;
the rest of the repository reaches mutants/ only through ``also_copy``, and the tests read it:
docs, README, deploy and workflow configs, the Actor, server.json. An entry left out fails the
first test that reads it there, and the weekly run stops before it tests a single mutant. From
2026-11-01 to 2026-12-06 every weekly run stopped collecting the tests (only part of the package
was copied), and no one saw it: the run reports, it does not gate.
"""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "mutation.yml"
COPIED_BY_MUTMUT = {"src", "tests", "pyproject.toml", "uv.lock"}  # source_paths, and its own list


def _mutmut() -> dict[str, Any]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    config: dict[str, Any] = pyproject["tool"]["mutmut"]
    return config


def test_the_whole_package_is_copied() -> None:
    # With only the mutated files copied, `aimart_parquet` imported as a namespace package with
    # no __init__ and every test module failed to import.
    assert _mutmut()["source_paths"] == ["src/aimart_parquet/"]


def test_each_mutant_runs_in_a_worker_from_a_clean_server() -> None:
    # Forked from mutmut's main process, after two whole test runs, a worker for a mutant no
    # test catches hung until the timeout (pyproject.toml's comment): 27 minutes, not 2.
    assert _mutmut()["process_isolation"] == "forkserver"


def test_a_failed_whole_suite_run_says_which_test_failed() -> None:
    # In forkserver mode the stats and clean runs happen in a forked child, and the output mutmut
    # prints when one fails is lost with it: the log said only "failed to collect stats".
    assert _mutmut()["debug"] is True
    assert 'PYTHONUNBUFFERED: "1"' in WORKFLOW.read_text(encoding="utf-8")


def test_the_weekly_jobs_share_every_mutant() -> None:
    # One job ran past GitHub's 5-hour limit and reported nothing, so ten jobs split the mutants
    # by the last digit of their number: a digit missing here is a tenth of them never tested.
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "digit: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]" in workflow
    assert 'MUTANTS="*__mutmut_*${DIGIT}"' in workflow


def test_every_tracked_top_level_entry_reaches_the_sandbox() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # a hook's index
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],  # -z, or git quotes a non-ASCII name
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if listed.returncode != 0 or not listed.stdout:
        pytest.skip("not this repository's checkout (inside mutants/ nothing is tracked)")
    tracked = {path.split("/", 1)[0] for path in listed.stdout.split("\0") if path}
    copied = {entry.rstrip("/") for entry in _mutmut()["also_copy"]}
    missing = sorted(tracked - COPIED_BY_MUTMUT - copied)
    assert not missing, f"add to also_copy in [tool.mutmut] (pyproject.toml): {missing}"
