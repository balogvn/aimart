"""``scripts/credit_demo.py``, which is shown to people: it must keep up with the service."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parents[2] / "scripts" / "credit_demo.py"


def test_the_demo_runs_from_start_to_finish() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    ran = subprocess.run(
        [sys.executable, str(DEMO), "--auto", "--port", str(port)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    for line in (
        "that costs $0.02. Payment required",
        "The payment arrived: $5 of credit.",
        "Paid $0.02 from prepaid credit; $4.98 is left.",
        "Nothing was charged: $4.98 is still left.",
    ):
        assert line in ran.stdout, ran.stdout
    assert ran.stderr == ""
