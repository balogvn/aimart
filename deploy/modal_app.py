"""AImart Parquet on Modal, the deployment host (deploy/README.md, section 0).

Deploy with ``deploy/modal-deploy.sh`` (``.github/workflows/deploy-modal.yml`` runs it after every
release). The script first writes ``dist/modal/``: ``requirements.txt``, ``uv export`` of
``uv.lock`` with hashes, so the image runs exactly the pins CI tests; and this commit's wheel, so
``/health`` reports the release's version. This file reads them only on the deploying machine:
Modal builds image definitions lazily, and inside a container the deployed definition is used.

Shape, mirroring the Cloud Run service (deploy.yml):

* A quarter of a CPU core and 512 MiB reserved, up to 2 GiB used, and exactly one container,
  kept running (``MIN_CONTAINERS``). Modal bills the higher of what a container reserves and
  what it uses for every second it is up, so the reservation is what an idle container costs:
  about $0.016 an hour here. The first deploy reserved a whole core and 2 GiB (Cloud Run's
  shape, where CPU is billed only during requests): $0.063 an hour awake, which spent the
  Starter plan's card-less $1 of credit in a day and a half and got the workspace disabled.
  Kept running, the container costs about $11.70 a month, inside the $30 of monthly credits.
  It scaled to zero until 2026-11-21: directory and index health checks woke it many times a
  day, each wake-up made its first caller wait about 7 s for the start, and the wake-ups cost
  about as much (about $0.45 a day). Kept running, it also deletes expired outputs within a
  minute or two instead of at the next wake-up (docs/privacy.md).
* Up to ``MAX_INPUTS`` requests at once, where Cloud Run gets 4. The app itself decides how many
  of them may hold much memory (``api/middleware.py``, ``WholeBodyMiddleware``): the rest wait,
  on this container's local disk, for the last of their body or for a place.
* Stored outputs on the Volume ``aimart-artifacts`` (background commits every few seconds and a
  final one at shutdown), so a download link outlives the container's scale-down. The Volume's
  version is the workspace's default: nothing here needs hard links on it.
  Each call's temporary files stay on the container's local disk (``AIMART_WORK_DIR``): only the
  finished output is moved to the Volume. The owner's demand report is kept there too
  (``AIMART_DEMAND_STATE_DIR``, ``/artifacts/.demand``), so a deploy keeps it.
* Modal answers a web request still running after ``HTTP_LIMIT_S`` with a 303 redirect, which a
  paying client must not see. ``RUNTIME_ENV`` keeps the longest paid call (queue wait, one fetch
  allowance, the operation, verify and settle) inside it, well inside the 300 s payment window;
  ``tests/unit/test_modal_deploy.py`` checks the arithmetic.
* Secrets: ``aimart-parquet-keys`` (the ML-DSA signing seed and the download-link HMAC key, made
  once by ``deploy/modal_keys.py``, never printed), and the CDP API key and the admin token for
  ``GET /v1/demand`` when the deploying environment has them (``SECRET_KEYS``: GitHub secrets,
  never variables, kept apart from the configuration so nothing that shows the configuration can
  show them). Everything else is
  deploy-time configuration
  from the deploying environment (GitHub variables in CI), passed whole on every deploy: a value
  changed by hand in Modal is replaced by the next deploy, as on Cloud Run.
* The client address is Modal's own (``request.client``), so X-Forwarded-For is not trusted.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import modal

APP_NAME = "aimart-parquet"
LABEL = "aimart-parquet"  # the URL: https://<workspace>--aimart-parquet[.<region>].modal.run
KEYS_SECRET = "aimart-parquet-keys"  # noqa: S105 - the secret's name, made by modal_keys.py
VOLUME_NAME = "aimart-artifacts"
ARTIFACT_DIR = "/artifacts"
UV_VERSION = "0.13.0"  # as in ci.yml and the Dockerfile
HTTP_LIMIT_S = 150  # Modal's limit for one web request before it redirects (303)
MIN_CONTAINERS = 1  # one container always up: no cold start for the first caller (see above)
MAX_INPUTS = 100  # requests at once: every wait the app allows, and room for quotes beside them
SCALEDOWN_S = 60  # idle seconds before a container beyond MIN_CONTAINERS stops
# What the container reserves is billed whenever it is up; what it uses beyond that is billed
# only while it is used (a job's seconds). The limit is the 2 GiB the job caps are sized for.
CPU_REQUEST = 0.25
MEMORY_REQUEST_MB = 512
MEMORY_LIMIT_MB = 2048

# Settings Modal needs on top of the application defaults; a deploy-time variable of the same
# name wins. Timeouts: 15 s queue + 30 s fetch + 60 s job leaves 45 s of HTTP_LIMIT_S to verify,
# settle and send the response. Plain literals: tests read this dict without importing modal.
RUNTIME_ENV = {
    "AIMART_ARTIFACT_DIR": "/artifacts",  # ARTIFACT_DIR, the Volume's mount
    # The demand report, on the Volume: a deploy keeps it (demand.py). Never a local disk.
    "AIMART_DEMAND_STATE_DIR": "/artifacts/.demand",
    "AIMART_WORK_DIR": "/tmp/aimart-work",  # noqa: S108 - the container's own local disk
    "AIMART_ARTIFACT_MAX_TOTAL_BYTES": "1073741824",  # 1 GiB: the Volume is not RAM (Cloud Run)
    "AIMART_CONVERT_TIMEOUT_S": "60",
    "AIMART_QUANTUM_TIMEOUT_S": "60",
    "AIMART_FETCH_TIMEOUT_S": "30",
    "AIMART_QUEUE_WAIT_S": "15",
    "AIMART_TRUST_FORWARDED_FOR": "false",
}

# Deploy-time configuration read from the deploying environment, the same names deploy.yml uses.
CONFIG_KEYS = (
    "AIMART_PUBLIC_BASE_URL",
    "AIMART_NETWORK_MODE",
    "AIMART_PAY_TO_EVM",
    "AIMART_PAY_TO_SVM",
    "AIMART_FACILITATOR_URLS",
    "AIMART_ENABLE_QUANTUM",
    "AIMART_JOB_MEMORY_LIMIT_MB",
    "AIMART_ARTIFACT_MAX_TOTAL_BYTES",
)

# Deploy-time secrets, from the production environment's secrets (deploy-modal.yml): the CDP
# Secret API key that puts CDP's facilitator first for Base (payments/cdp.py), both or neither;
# and the admin token that switches on GET /v1/demand, the owner's report of what agents asked
# for (demand.py). modal-deploy.sh checks their shape without printing them.
SECRET_KEYS = ("AIMART_CDP_API_KEY_ID", "AIMART_CDP_API_KEY_SECRET", "AIMART_ADMIN_TOKEN")

DIST = Path(__file__).resolve().parent.parent / "dist" / "modal"


def _config() -> dict[str, str | None]:
    """RUNTIME_ENV plus the deploying environment's non-empty values; empty off the deployer."""
    if not modal.is_local():
        return {}
    values: dict[str, str | None] = dict(RUNTIME_ENV)
    # Stripped: a value pasted into a settings page often ends with a line break (the first
    # deploy's wallet address did). modal-deploy.sh trims too; this also covers `modal deploy`.
    values.update({k: v for k in CONFIG_KEYS if (v := os.environ.get(k, "").strip())})
    if not values.get("AIMART_PUBLIC_BASE_URL"):
        raise RuntimeError(
            "Set AIMART_PUBLIC_BASE_URL to https://<workspace>--aimart-parquet.modal.run"
        )
    if not (values.get("AIMART_PAY_TO_EVM") or values.get("AIMART_PAY_TO_SVM")):
        raise RuntimeError("Set AIMART_PAY_TO_EVM (or AIMART_PAY_TO_SVM): the address that is paid")
    return values


def _secrets() -> dict[str, str | None]:
    """SECRET_KEYS' non-empty values, trimmed; never part of ``_config()``. Empty in a container."""
    if not modal.is_local():
        return {}
    return {k: v for k in SECRET_KEYS if (v := os.environ.get(k, "").strip())}


def _wheel() -> Path:
    wheels = sorted(DIST.glob("aimart_parquet-*.whl"))
    if len(wheels) == 1:
        return wheels[0]
    if modal.is_local():
        raise RuntimeError(f"expected one wheel in {DIST}; deploy with deploy/modal-deploy.sh")
    return DIST / "aimart_parquet.whl"  # never read inside a container


WHEEL = _wheel()
image = (
    modal.Image.debian_slim(python_version="3.13")
    .env({"PYTHONUNBUFFERED": "1"})
    .uv_pip_install(requirements=[str(DIST / "requirements.txt")], uv_version=UV_VERSION)
    .add_local_file(str(WHEEL), f"/root/{WHEEL.name}", copy=True)
    .uv_pip_install(f"/root/{WHEEL.name}", extra_options="--no-deps", uv_version=UV_VERSION)
)
app = modal.App(APP_NAME, image=image)
volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
secrets = [
    modal.Secret.from_name(KEYS_SECRET),
    modal.Secret.from_dict(_config()),
    modal.Secret.from_dict(_secrets()),
]


@app.function(
    cpu=CPU_REQUEST,
    memory=(MEMORY_REQUEST_MB, MEMORY_LIMIT_MB),
    timeout=HTTP_LIMIT_S,
    min_containers=MIN_CONTAINERS,  # kept running: no 7 s cold start, cleanup every minute
    max_containers=1,  # the cost ceiling's first line, as on Cloud Run
    scaledown_window=SCALEDOWN_S,
    volumes={ARTIFACT_DIR: volume},
    secrets=secrets,
)
@modal.concurrent(max_inputs=MAX_INPUTS)
@modal.asgi_app(label=LABEL)
def web() -> Any:
    from aimart_parquet.api.app import create_app  # noqa: PLC0415 - exists in the image only

    return create_app()


@app.function(
    cpu=CPU_REQUEST, memory=(MEMORY_REQUEST_MB, MEMORY_LIMIT_MB), timeout=300, secrets=secrets
)
async def selftest() -> dict[str, Any]:
    """Convert and read back a small CSV through the isolated job child, export it as xlsx and
    read that back, then check the memory watchdog stops a job, in this image on Modal's
    hardware. The deploy runs it before the smoke test: job isolation (a forkserver child, RSS
    read from /proc) is what Modal's sandbox could break, and no unpaid route exercises it. The
    xlsx export is the one thing every local test would pass with openpyxl missing from the
    image (it was a dev dependency until convert's output_format). Uses a scratch store, never
    the Volume.

    With a CDP key configured, one authenticated GET /supported (no payment) fails the deploy
    when CDP refuses the key: in production a refused key only moves Base to xpay, and nothing
    else would show that the listing it was set up for stopped."""
    import base64  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    from aimart_parquet.artifacts import build_store  # noqa: PLC0415
    from aimart_parquet.config import Settings  # noqa: PLC0415
    from aimart_parquet.engine.models import ConvertOptions  # noqa: PLC0415
    from aimart_parquet.errors import InputTooLarge  # noqa: PLC0415
    from aimart_parquet.payments import cdp  # noqa: PLC0415
    from aimart_parquet.service import Service, SourceRef  # noqa: PLC0415

    def source(rows: int) -> SourceRef:
        csv = b"id,city,amount\n" + b"".join(b"%d,Lagos,%d.50\n" % (i, i) for i in range(rows))
        return SourceRef(content_base64=base64.b64encode(csv).decode(), filename="selftest.csv")

    async def run() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            return await check(Path(tmp))

    async def check(root: Path) -> dict[str, Any]:
        settings = Settings(artifact_dir=root / "artifacts", work_dir=root / "work")
        if not settings.isolate_jobs:
            raise RuntimeError("isolate_jobs is off: the selftest would not test isolation")
        service = Service(settings, build_store(settings), local_mode=False)
        result = await service.convert(source(1000), ConvertOptions())
        inspected = await service.inspect(SourceRef(artifact_id=result.artifact.id))
        if inspected.rows != 1000:
            raise RuntimeError(f"converted {inspected.rows} rows, expected 1000")
        exported = (
            await service.convert(source(1000), ConvertOptions(), output_format="xlsx")
        ).export
        if exported is None or exported.download_url is None:
            raise RuntimeError("convert with output_format='xlsx' returned no export file")
        # /v1/artifacts/<id>/<filename>: the export's id is in its link (and its manifest).
        _, stored = service.store.get(urlsplit(exported.download_url).path.split("/")[3])
        import openpyxl  # noqa: PLC0415 - the export job, in the child, needed it first

        # Opened here and handed over as a file: the store keeps every file as data.parquet,
        # whatever it holds, and openpyxl refuses a path by its suffix. 0.3.0's first deploy
        # failed here with the export made and right (tests/integration/test_modal_selftest_runs.py).
        with stored.open("rb") as file:
            book = openpyxl.load_workbook(file, read_only=True)
            try:
                xlsx_rows = sum(1 for _ in book["data"].iter_rows()) - 1  # less the header
            finally:
                book.close()
        if xlsx_rows != 1000:
            raise RuntimeError(f"the xlsx export holds {xlsx_rows} rows, expected 1000")
        # The watchdog first looks 0.1 s into a job: 300,000 rows keep the job running past that.
        capped = settings.model_copy(update={"job_memory_limit_mb": 1})
        try:
            await Service(capped, build_store(capped), local_mode=False).convert(
                source(300_000), ConvertOptions()
            )
        except InputTooLarge as exc:
            watchdog = exc.message
            if "memory budget" not in watchdog:  # refused, but by something else (DuckDB's limit)
                raise RuntimeError(f"the watchdog did not stop the job: {watchdog}") from exc
        else:
            raise RuntimeError("a 1 MB job memory cap did not stop the job")
        return {
            "rows": inspected.rows,
            "xlsx_rows": xlsx_rows,
            "watchdog": watchdog,
            "cdp": await cdp.check_key(settings),  # raises CdpKeyError on 401/403 or a bad key
        }

    try:
        return await run()
    except Exception as exc:  # noqa: BLE001 - every failure must cross to the deployer
        # Raised as a builtin: the deploying machine has no aimart_parquet to rebuild an
        # AimartError from, and would report a deserialization error instead of this one.
        raise RuntimeError(f"selftest failed: {type(exc).__name__}: {exc}") from None
