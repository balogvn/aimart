"""``ci-ok`` is the one check branch protection requires, so it must be red unless every CI job
really passed or was skipped by design (``secrets`` in the merge queue, ``dependency-review``
outside pull requests).

It used to fail only on the two results it listed, failure and cancelled. On 2026-12-08 the
macOS tests never got a runner, GitHub reported ``tests: abandoned`` (a result its docs do not
list), and ``ci-ok`` passed while the run itself was red (run 48173753315). It now passes only
success and skipped.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
GATE = "Every job passed or was skipped by design"

needs_bash_and_jq = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None, reason="needs bash and jq"
)


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    return jobs


def _script() -> str:
    (step,) = [s for s in _jobs()["ci-ok"]["steps"] if s.get("name") == GATE]
    script: str = step["run"]
    return script


def _run(results_json: str) -> subprocess.CompletedProcess[str]:
    """Run the gate's script as GitHub runs a step with no ``shell:`` (``bash -e``)."""
    return subprocess.run(
        ["bash", "-e", "-c", _script()],
        env={**os.environ, "RESULTS": results_json},
        capture_output=True,
        text=True,
        check=False,
    )


def _gate(results: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """``needs`` as ``toJSON(needs)`` gives it: every needed job, success unless stated."""
    needs = {name: {"result": "success", "outputs": {}} for name in _jobs()["ci-ok"]["needs"]}
    for name, result in results.items():
        needs[name]["result"] = result
    return _run(json.dumps(needs, indent=2))


def test_the_gate_needs_every_other_job_and_always_runs() -> None:
    """Branch protection requires only ``ci-ok``: a job it does not need gates nothing, and a
    gate skipped after a failure counts as passing."""
    jobs = _jobs()
    assert set(jobs["ci-ok"]["needs"]) == set(jobs) - {"ci-ok"}
    assert jobs["ci-ok"]["if"] == "always()"


@needs_bash_and_jq
def test_every_job_passed_or_skipped_by_design_passes() -> None:
    gate = _gate({"secrets": "skipped", "dependency-review": "skipped"})
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "tests: success" in gate.stdout.splitlines()
    assert "dependency-review: skipped" in gate.stdout.splitlines()


@needs_bash_and_jq
@pytest.mark.parametrize("result", ["abandoned", "failure", "cancelled", "timed_out", ""])
def test_any_other_result_fails_and_the_log_names_the_job(result: str) -> None:
    """``abandoned`` is what GitHub reported for the macOS tests that never got a runner."""
    gate = _gate({"tests": result, "dependency-review": "skipped"})
    assert gate.returncode == 1, gate.stdout + gate.stderr
    assert f"tests: {result}" in gate.stdout.splitlines()
    assert "::error::at least one required job did not pass" in gate.stdout


@needs_bash_and_jq
@pytest.mark.parametrize("results_json", ["", "not json", "null", "{}", "[]"])
def test_results_it_cannot_read_fail(results_json: str) -> None:
    """Fail closed, whatever jq's version: jq 1.6's ``-e`` exits 0 when it reads no input."""
    assert _run(results_json).returncode != 0
