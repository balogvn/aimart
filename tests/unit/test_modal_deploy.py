"""The Modal deployment (deploy/modal_app.py, deploy/modal-deploy.sh, deploy-modal.yml).

modal is not a dependency of this package, so the app file is read with ``ast``, not imported.
What must hold:

* Modal answers a web request still running after 150 s with a 303 redirect; a paying client
  must never see one. The runtime settings keep the longest paid call (queue wait, one fetch
  allowance, the job, verify and settle) inside that limit, and inside the payment window.
* Outputs live on the Volume and each call's temporary files on the container's local disk.
* Every deploy-time variable the app reads is one the workflow passes.
* The modal client version is pinned in one place.
"""

from __future__ import annotations

import ast
import base64
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

import aimart_testkit as kit
from aimart_parquet.api import middleware
from aimart_parquet.artifacts import build_store
from aimart_parquet.config import PAYMENT_WINDOW_S, SETTLE_MARGIN_S, Settings
from aimart_parquet.demand import CapabilityRequest, DemandSignals
from aimart_parquet.engine.models import ConvertOptions
from aimart_parquet.logs import JsonFormatter
from aimart_parquet.service import Service, SourceRef

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "deploy" / "modal_app.py"
SCRIPT = ROOT / "deploy" / "modal-deploy.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy-modal.yml"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
# Sending the response once verify, the job and settle are done.
RESPONSE_S = 5

pytestmark = pytest.mark.anyio


def _constants() -> dict[str, Any]:
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    values: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id.isupper():
                try:
                    values[target.id] = ast.literal_eval(node.value)
                except ValueError:
                    continue  # not a literal (a Path, a modal object)
    return values


def _modal_settings(**overrides: Any) -> Settings:
    env = _constants()["RUNTIME_ENV"]
    fields = {key.removeprefix("AIMART_").lower(): value for key, value in env.items()}
    return Settings(  # type: ignore[call-arg]
        _env_file=None, enable_quantum=True, payments_enabled=False, **fields, **overrides
    )


def test_the_longest_paid_call_fits_modals_request_limit() -> None:
    limit = _constants()["HTTP_LIMIT_S"]
    settings = _modal_settings()
    jobs = (
        settings.convert_timeout_s,  # convert, convert_upload
        settings.query_timeout_s,  # inspect, preview
        settings.query_timeout_s + 5,  # query: Service.query's outer deadline
        settings.quantum_timeout_s,  # the quantum tools, when enabled
    )
    for job in jobs:
        call = settings.queue_wait_for(job) + settings.fetch_timeout_s + job
        # Verify before the job and settle after it: each bounded by facilitator_timeout_s
        # (the SDK's default, 90 s each, did not fit, and a settle that outlasts the request
        # can still move the money).
        assert call + 2 * settings.facilitator_timeout_s + RESPONSE_S <= limit, (job, call)
        assert call + SETTLE_MARGIN_S <= PAYMENT_WINDOW_S  # Payments._check_payment_window


def test_a_call_that_brings_its_data_may_wait_for_a_place_first() -> None:
    """A paid call or a large body may wait ``PLACE_WAIT_S`` before the app takes it in. A call
    that names a url may then need more than the limit, but only if its download, its job and its
    settle all take the longest they may."""
    limit = _constants()["HTTP_LIMIT_S"]
    settings = _modal_settings()
    around = middleware.PLACE_WAIT_S + 2 * settings.facilitator_timeout_s + RESPONSE_S
    for job in (settings.convert_timeout_s, settings.query_timeout_s, settings.quantum_timeout_s):
        assert around + settings.queue_wait_for(job) + job <= limit, job
    query = settings.query_timeout_s + 5  # may still join a table by its url
    assert around + settings.queue_wait_for(query) + settings.fetch_timeout_s + query <= limit
    # And a body that is let in at the last moment leaves time for a call of the usual length.
    assert limit - middleware.ARRIVE_S >= 30


def test_the_host_runs_more_at_once_than_can_be_waiting() -> None:
    """Every wait the app allows, together, leaves room for price quotes and health checks."""
    source = APP.read_text(encoding="utf-8")
    assert source.count("@modal.concurrent(max_inputs=MAX_INPUTS)") == 1
    # For the rest of a body; in the app with a place; for a place there.
    places = middleware.places_for(_modal_settings().max_concurrent_jobs)
    waiting = middleware.MAX_SLOW + places + middleware.MAX_WAITING
    assert waiting + 10 <= _constants()["MAX_INPUTS"]


def test_cloud_run_lets_in_no_more_than_its_memory_holds() -> None:
    """Its /tmp is memory: every body there, whole or on its way, counts against the 2 GiB."""
    flags = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    places = middleware.places_for(_modal_settings().max_concurrent_jobs)
    assert re.findall(r"--concurrency=(\d+)", flags) == [str(places)]


def test_an_idle_container_is_cheap_enough_to_be_awake_all_month() -> None:
    """Modal bills the higher of a container's request and its use for every second it is up.

    The first deploy reserved Cloud Run's shape, a whole core and 2 GiB: $0.063 an hour awake.
    A public address is rarely idle, so the Starter plan's $1 of card-less credit lasted a day
    and a half, and Modal disabled the workspace: every request answered 404.
    """
    core_second, gib_second = 0.0000131, 0.00000222  # modal.com/pricing, November 2026
    constants = _constants()
    cpu, reserved_mb = constants["CPU_REQUEST"], constants["MEMORY_REQUEST_MB"]
    idle_hour = (cpu * core_second + reserved_mb / 1024 * gib_second) * 3600
    assert idle_hour * 24 * 31 < 15  # a month awake: under half the plan's $30 of credits
    assert (1.0 * core_second + 2 * gib_second) * 3600 * 24 * 31 > 30  # the first shape was not
    assert constants["MEMORY_LIMIT_MB"] == 2048  # what the job caps are sized for
    source = APP.read_text(encoding="utf-8")
    assert source.count("cpu=CPU_REQUEST") == 2  # the web function and the selftest
    assert source.count("memory=(MEMORY_REQUEST_MB, MEMORY_LIMIT_MB)") == 2
    assert constants["SCALEDOWN_S"] <= 60


def test_one_container_is_kept_running_and_never_more() -> None:
    """Scaled to zero, every directory health check woke the service and its first caller waited
    about 7 s for the start (2026-11-21), and expired outputs waited for the next wake-up to be
    deleted. One container is kept running; the cost ceiling is still one."""
    constants = _constants()
    assert constants["MIN_CONTAINERS"] == 1
    source = APP.read_text(encoding="utf-8")
    assert source.count("min_containers=MIN_CONTAINERS") == 1  # the web function only
    assert "min_containers=0" not in source
    assert source.count("max_containers=1") == 1


def test_the_function_timeout_is_the_request_limit() -> None:
    source = APP.read_text(encoding="utf-8")
    assert "timeout=HTTP_LIMIT_S," in source
    assert _constants()["HTTP_LIMIT_S"] == 150  # Modal's documented web limit


def test_outputs_go_to_the_volume_and_work_files_stay_local() -> None:
    constants = _constants()
    env = constants["RUNTIME_ENV"]
    assert env["AIMART_ARTIFACT_DIR"] == constants["ARTIFACT_DIR"]
    assert "volumes={ARTIFACT_DIR: volume}" in APP.read_text(encoding="utf-8")
    work = Path(env["AIMART_WORK_DIR"])
    assert not work.is_relative_to(constants["ARTIFACT_DIR"])
    assert env["AIMART_TRUST_FORWARDED_FOR"] == "false"  # Modal's request.client is the caller


def test_every_config_key_is_a_variable_the_workflow_passes() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    [deploy] = [s for s in workflow["jobs"]["deploy"]["steps"] if s.get("id") == "deploy"]
    assert deploy["run"] == "deploy/modal-deploy.sh"
    env = deploy["env"]
    for key in _constants()["CONFIG_KEYS"]:
        assert env[key] == "${{ vars." + key + " }}"
    assert env["MODAL_TOKEN_ID"] == "${{ secrets.MODAL_TOKEN_ID }}"
    assert workflow["jobs"]["deploy"]["environment"]["name"] == "production"


def test_the_modal_version_is_pinned_once() -> None:
    [version] = re.findall(r'^MODAL_VERSION="([\d.]+)"', SCRIPT.read_text(), flags=re.MULTILINE)
    keys = (ROOT / "deploy" / "modal_keys.py").read_text(encoding="utf-8")
    assert f"modal=={version}" in keys
    assert "modal==" not in WORKFLOW.read_text(encoding="utf-8")  # the script installs it


def test_the_deploy_runs_the_deployed_selftest() -> None:
    """Not `modal run`, which would build a second, ephemeral app beside the deployed one."""
    script = SCRIPT.read_text(encoding="utf-8")
    assert 'modal.Function.from_name("aimart-parquet", "selftest").remote()' in script
    assert "modal run " not in "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    app = APP.read_text(encoding="utf-8")
    assert 'raise RuntimeError(f"selftest failed: {type(exc).__name__}: {exc}") from None' in app


def test_the_selftest_runs_before_the_address_check() -> None:
    """The first deploy cannot know its address: it must still prove the app works."""
    script = SCRIPT.read_text(encoding="utf-8")
    assert script.index('"selftest").remote()') < script.index("get_web_url()")
    assert "set AIMART_PUBLIC_BASE_URL (and PRODUCTION_URL) to" in script


# Synthetic stand-ins for what agents send: neither may reach a public CI log.
AGENTS_WORDS = "SYNTHETIC agent words: convert our payroll export"
CHOSEN_NAME = "synthetic_caller_chosen_name"


def _app_log(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the deployed app writes, one line per record as its own formatter writes them: each
    demand signal from the real recorders, the access log, an INFO line, this service's
    warnings and errors, another library's warning, and a crash at start (not JSON)."""
    with caplog.at_level(logging.INFO):
        logging.getLogger("aimart.access").info(
            "request", extra={"path": "/v1/convert?synthetic-caller-path", "status": 400}
        )
        logging.getLogger("aimart").info("started", extra={"version": "0.0.0"})
        demand = DemandSignals()
        demand.unknown_arguments("mcp:convert_to_parquet", [CHOSEN_NAME])
        demand.refused_value("rest:POST /v1/convert", "output_format", "xml")
        demand.output_format("csv")
        demand.capability_request(CapabilityRequest(task=AGENTS_WORDS, agent="synthetic-agent"))
        logging.getLogger("aimart.demand").warning("demand report not saved", extra={"error": "x"})
        logging.getLogger("aimart.payments").warning(
            "facilitator skipped", extra={"url": "https://facilitator.invalid", "error": "E"}
        )
        try:
            raise OSError("synthetic disk full")  # a logged exception, as in production
        except OSError:
            logging.getLogger("aimart.artifacts").exception("artifact sweep failed")
        logging.getLogger("mcp.server.transport_security").warning(
            "Invalid Host header: %s", "synthetic-caller-host.test"
        )
    lines = [JsonFormatter().format(record) for record in caplog.records]
    return [
        *lines,
        "Traceback (most recent call last):",
        '  File "/root/aimart_parquet/api/app.py", line 1, in create_app',
        "RuntimeError: synthetic crash at start",
    ]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_failed_deploy_prints_errors_but_no_demand_data_or_access_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """deploy-modal.yml prints ``--logs`` when a step fails, into a log anyone can read.

    Before 2026-12-02 its filter dropped only the access log (this test then checked that one
    grep was in the script): every demand_signal line of the last 20 minutes, agents' own
    request_capability words and the argument names they chose, was printed there by any
    failed deploy. It now runs the real script over the app's own log lines and keeps only
    what says why a deploy failed."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    [logs] = [s for s in workflow["jobs"]["deploy"]["steps"] if "--logs" in s.get("run", "")]
    assert logs["if"] == "failure()"
    assert logs["run"] == "deploy/modal-deploy.sh --logs"

    written = _app_log(caplog)
    assert sum('"logger": "aimart.demand"' in line for line in written) == 5  # proves something
    canned = tmp_path / "modal-app.log"
    canned.write_text("\n".join(written) + "\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"  # stands in for `uv run ... modal app logs`, and nothing else
    fake_uv.write_text(
        '#!/bin/sh\ncase " $* " in\n'
        '  *" modal app logs aimart-parquet "*) cat "$CANNED_LOG" ;;\n'
        '  *) echo "unexpected uv call: $*" >&2; exit 99 ;;\nesac\n',
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CANNED_LOG": str(canned),
        "AIMART_PUBLIC_BASE_URL": "https://someone--aimart-parquet.modal.run",
        "AIMART_PAY_TO_EVM": "0x" + "aB" * 20,
        "MODAL_TOKEN_ID": "ak-" + "A1b2C3" * 4,
        "MODAL_TOKEN_SECRET": "as-" + "Z9y8X7" * 4,
    }
    done = subprocess.run(
        ["bash", str(SCRIPT), "--logs"], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    printed = done.stdout + done.stderr
    for private in (
        AGENTS_WORDS,
        CHOSEN_NAME,
        '"aimart.demand"',
        "demand_signal",
        "synthetic-caller-path",  # the access log
        "synthetic-caller-host.test",  # another library's line, quoting a caller's header
        '"msg": "started"',  # INFO
    ):
        assert private not in printed, private
    for kept in (
        '"msg": "facilitator skipped"',
        '"msg": "artifact sweep failed"',
        "OSError: synthetic disk full",
        "RuntimeError: synthetic crash at start",
    ):
        assert kept in printed, kept


def test_the_release_passes_the_modal_token_to_the_called_deploy() -> None:
    """A called workflow sees an environment's secrets only if the caller names them: release
    0.1.0 called the deploy with none, and it stopped at "no MODAL_TOKEN_ID" (checked on GitHub
    with a throwaway caller: by name and `secrets: inherit` both reach the job, nothing does not).
    """
    # Was the Modal token alone. The CDP key (optional) is a production secret too: a release
    # that did not pass it would deploy without it and silently move Base off CDP, out of the
    # Bazaar (test_modal_deploy_cdp.py has the rest of its plumbing).
    names = {"MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", *_constants()["SECRET_KEYS"]}
    release = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["jobs"]["deploy"]
    assert release["secrets"] == {name: "${{ secrets." + name + " }}" for name in names}
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow[True] if True in workflow else workflow["on"]  # YAML reads `on` as True
    assert set(triggers["workflow_call"]["secrets"]) == names
    [deploy] = [s for s in workflow["jobs"]["deploy"]["steps"] if s.get("id") == "deploy"]
    for name in names:
        assert deploy["env"][name] == "${{ secrets." + name + " }}"


def test_a_release_deploys_to_modal_unless_cloud_run_is_chosen() -> None:
    jobs = yaml.safe_load(RELEASE.read_text(encoding="utf-8"))["jobs"]
    assert jobs["deploy"]["uses"] == "./.github/workflows/deploy-modal.yml"
    assert "vars.DEPLOY_HOST != 'cloudrun'" in jobs["deploy"]["if"]
    assert jobs["deploy-cloudrun"]["uses"] == "./.github/workflows/deploy.yml"
    assert jobs["deploy-cloudrun"]["if"] == "vars.DEPLOY_HOST == 'cloudrun'"


async def test_work_files_go_to_work_dir_and_outputs_to_the_store(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    """The layout Modal runs: work_dir apart from artifact_dir (a different filesystem there)."""
    work = tmp_path / "local-disk"
    settings = make_settings(artifact_dir=tmp_path / "volume", work_dir=work)
    service = Service(settings, build_store(settings), local_mode=False)
    csv = base64.b64encode(b"id,city\n1,Lagos\n2,Abuja\n").decode()
    result = await service.convert(
        SourceRef(content_base64=csv, filename="cities.csv"), ConvertOptions()
    )
    _, stored = service.store.get(result.artifact.id)
    assert stored.is_relative_to(tmp_path / "volume")
    assert not (tmp_path / "volume" / ".work").exists()
    assert work.is_dir()
    assert list(work.iterdir()) == []  # each call's work directory is removed with the call
    inspected = await service.inspect(SourceRef(artifact_id=result.artifact.id))
    assert inspected.rows == 2


async def test_the_app_starts_and_sells_a_conversion_with_modals_runtime_settings(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    """RUNTIME_ENV as the service reads it on Modal. The payment-window check at startup must
    accept the tighter timeouts, and a paid conversion must be delivered and settled once."""
    env = _constants()["RUNTIME_ENV"]
    fields: dict[str, Any] = {k.removeprefix("AIMART_").lower(): v for k, v in env.items()}
    fields.update(artifact_dir=tmp_path / "volume", work_dir=tmp_path / "local-disk")
    settings = make_settings(**fields)
    assert settings.convert_timeout_s == 60  # the strings of RUNTIME_ENV, as the env gives them
    assert settings.trust_forwarded_for is False
    facilitator = kit.FakeFacilitator()
    body = {"content_base64": kit.b64(b"id,city\n1,Lagos\n2,Abuja\n"), "filename": "cities.csv"}
    async with kit.running_app(settings, facilitator=facilitator) as app:
        assert (await app.http.get("/health")).status_code == 200
        assert (await app.http.post("/v1/convert", json=body)).status_code == 402
        paid = await app.paying.post("/v1/convert", json=body)
        assert paid.status_code == 200, paid.text
        assert paid.json()["report"]["rows"] == 2
        assert len(facilitator.settled) == 1
