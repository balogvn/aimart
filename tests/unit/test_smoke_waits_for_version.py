"""The release smoke waits for the version it was told to expect, not the first healthy answer.

0.2.0's release (2026-11-26) deployed, and its smoke step read ``/health`` while Modal's old
container still answered: the version check failed and the release showed red, though 0.2.0
served every request a minute later. ``wait_healthy`` took the first 200. With
``--expect-version`` it now waits, within ``--wait``, until that version answers
``IN_A_ROW`` times in a row; if it never does, the version check still fails, naming what
answered. ``scripts/smoke.py`` is loaded as the deploy runs it, with the clock faked.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke.py"
BASE = "https://smoke.invalid"


def load_smoke() -> ModuleType:
    spec = importlib.util.spec_from_file_location("aimart_smoke_script", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


smoke = load_smoke()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A fake clock: sleeping advances it, so no test waits for real."""
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(smoke.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(smoke.time, "sleep", sleep)
    return now


def health(*versions: str | None) -> tuple[httpx.Client, list[str]]:
    """A server whose /health answers with these versions in turn (None: a 503), then the last."""
    answered: list[str] = []
    replies = itertools.chain(versions, itertools.repeat(versions[-1]))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        version = next(replies)
        answered.append(str(version))
        if version is None:
            return httpx.Response(503, text="starting")
        return httpx.Response(200, json={"status": "ok", "version": version})

    return httpx.Client(transport=httpx.MockTransport(handler)), answered


def test_the_old_container_answering_first_no_longer_fails_the_release(clock: list[float]) -> None:
    # What 0.2.0's smoke saw: the previous version, then the new one.
    client, answered = health("0.1.3", "0.1.3", "0.2.0")
    body = smoke.wait_healthy(client, BASE, 180, "0.2.0")
    assert body == {"status": "ok", "version": "0.2.0"}
    assert answered == ["0.1.3", "0.1.3", "0.2.0", "0.2.0", "0.2.0"]  # three in a row
    assert clock[0] < 180


def test_a_version_that_flips_back_must_answer_three_times_in_a_row(clock: list[float]) -> None:
    client, answered = health("0.2.0", "0.1.3", "0.2.0", "0.2.0", "0.2.0")
    assert smoke.wait_healthy(client, BASE, 180, "0.2.0") == {"status": "ok", "version": "0.2.0"}
    assert answered == ["0.2.0", "0.1.3", "0.2.0", "0.2.0", "0.2.0"]


def test_a_version_that_never_serves_still_fails_naming_what_answered(
    clock: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    client, _ = health("0.1.3")
    body = smoke.wait_healthy(client, BASE, 60, "0.2.0")
    assert body == {"status": "ok", "version": "0.1.3"}  # the run's version check then fails
    assert clock[0] <= 60
    said = capsys.readouterr().out
    assert "did not report 0.2.0 3 times in a row within 60s (version 0.1.3)" in said


def test_the_run_reports_the_version_that_answered(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = health("0.1.3")
    args: Any = type("Args", (), {"wait": 30.0, "skip_mcp": True})()
    expect: Any = type("Expect", (), {"version": "0.2.0"})()

    def stop(*_: object) -> list[Any]:  # the checks after /health are not this file's subject
        raise json.JSONDecodeError("stop", "", 0)

    monkeypatch.setattr(smoke, "check_pricing", stop)
    report = smoke.run(client, BASE, args, expect)
    failed = [msg for kind, msg in report.lines if kind == "FAIL"]
    assert "/health version 0.2.0: got 0.1.3" in failed


def test_without_an_expected_version_the_first_healthy_answer_is_enough(clock: list[float]) -> None:
    client, answered = health(None, "0.1.3")
    assert smoke.wait_healthy(client, BASE, 120) == {"status": "ok", "version": "0.1.3"}
    assert answered == ["None", "0.1.3"]


def test_a_host_that_never_answers_200_still_fails(
    clock: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    client, _ = health(None)
    assert smoke.wait_healthy(client, BASE, 20, "0.2.0") is None
    assert "/health not healthy within 20s (HTTP 503)" in capsys.readouterr().out
