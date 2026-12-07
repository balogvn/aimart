"""DuckDB stays below 2.0 everywhere this project installs it (AGENTS.md, "A dependency PR
merged with its checks red").

On 2026-12-07 Dependabot's DuckDB 2.0.1 PR (#30) was merged with 1,237 tests failing: DuckDB 2.0
removed ``Relation.fetchone()``, and every conversion became a 500. It also rewrote the Apify
Actor's hashed pins. Worse, ``duckdb>=1.5.6`` had no upper bound, so a fresh ``pip install
aimart-parquet`` (and ``uvx aimart-parquet mcp``, the free local mode) already got DuckDB 2.0 and
failed every file; only the hosted service's lock had kept it on 1.5.6. These four places must
agree until DuckDB 2.x is migrated to by hand.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_the_declared_range_stops_below_duckdb_2() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    [spec] = [d for d in project["dependencies"] if re.match(r"duckdb\b", d)]
    assert "<2" in spec.replace(" ", ""), spec  # what pip resolves for every PyPI install


def test_the_service_lock_holds_duckdb_1() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [duckdb] = [p for p in lock["package"] if p["name"] == "duckdb"]
    assert duckdb["version"].startswith("1."), duckdb["version"]


def test_the_apify_actor_pins_duckdb_1() -> None:
    pins = (ROOT / "apify" / "requirements.lock").read_text(encoding="utf-8")
    [version] = re.findall(r"^duckdb==(\S+)", pins, flags=re.MULTILINE)
    assert version.startswith("1."), version


def test_dependabot_never_proposes_a_duckdb_major() -> None:
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    [uv] = [u for u in config["updates"] if u["package-ecosystem"] == "uv"]
    ignored = [
        rule
        for rule in uv.get("ignore", [])
        if rule["dependency-name"] == "duckdb"
        and "version-update:semver-major" in rule.get("update-types", [])
    ]
    assert ignored, uv.get("ignore")
