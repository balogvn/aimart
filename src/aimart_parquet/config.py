"""Runtime settings, read from ``AIMART_*`` environment variables.

The server never needs a private key: it only names the addresses that receive payment. A
leaked environment can therefore redirect future revenue but can never move funds already
received — which is why there is no ``*_PRIVATE_KEY`` setting here, and there must never be.
"""

from __future__ import annotations

import re
import secrets
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_EVM_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
_SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
_PRICE = re.compile(r"^\$\d+(\.\d{1,6})?$")
_CONTACT = re.compile(r"https://[^\s\"<>]+|[^\s@\"<>:]+@[^\s@\"<>:]+\.[^\s@\"<>:]+")

# How long a caller's signed authorization stays valid (``maxTimeoutSeconds``; EIP-3009
# validBefore). Waiting for a job slot, downloading the input and running the job all happen
# inside it, and settlement after them: past it, the work is done and cannot be paid for.
PAYMENT_WINDOW_S = 300
# Kept free in the window for the upload, verify and settle around the work.
SETTLE_MARGIN_S = 60


class NetworkMode(StrEnum):
    TESTNET = "testnet"
    MAINNET = "mainnet"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AIMART_",
        env_file=".env",
        extra="ignore",
        # An error would quote the settings it was given, cut in the middle: the end of a secret.
        hide_input_in_errors=True,
    )

    # ---------------------------------------------------------------- service identity
    service_name: str = "AImart Parquet"
    public_base_url: str = Field(
        default="http://localhost:8000",
        description="Externally reachable origin, used in x402 resource URLs and download links.",
    )

    # ---------------------------------------------------------------- payments
    network_mode: NetworkMode = NetworkMode.TESTNET
    pay_to_evm: str | None = Field(
        default=None, description="Address on Base that receives USDC. Receive-only."
    )
    pay_to_svm: str | None = Field(
        default=None, description="Address on Solana that receives USDC. Receive-only."
    )
    facilitator_urls: str | None = Field(
        default=None,
        description=(
            "Comma-separated facilitator URLs, in priority order. Each (network, scheme) is served "
            "by the first facilitator that supports it. Default depends on network_mode."
        ),
    )
    cdp_api_key_id: SecretStr | None = Field(
        default=None,
        description=(
            "ID of a CDP Secret API key (portal.cdp.coinbase.com). With "
            "AIMART_CDP_API_KEY_SECRET, on mainnet, Coinbase's CDP facilitator settles Base "
            "first, which lists the service in the CDP Bazaar and on agentic.market; xpay and "
            "Primer stay behind it. Unset: nothing changes. An API credential for the "
            "facilitator, not a wallet key: it cannot move the payee's funds."
        ),
    )
    cdp_api_key_secret: SecretStr | None = Field(
        default=None,
        description=(
            "The secret of that key: base64 (Ed25519) or a PEM block (ECDSA). Never logged; a "
            "key CDP refuses is skipped with one error line, and the deploy's selftest fails."
        ),
    )
    payments_enabled: bool = True
    # Floors are set by facilitator economics, not taste: Dexter rejects payments under about
    # $0.0013 on Solana mainnet, and fee-charging facilitators cost $0.001-0.002 per settlement.
    # Below $0.002 a call can be unsettleable or settle at a loss. Compare fee to margin.
    price_convert: str = "$0.02"  # buyer panel: every persona would pay $0.03-$0.10
    price_inspect: str = "$0.002"
    price_preview: str = "$0.002"
    price_query: str = "$0.005"
    price_quantum_compress: str = "$0.50"
    price_quantum_portfolio: str = "$1.00"
    bazaar_tag: str | None = Field(
        default=None, description="Optional discovery tag placed in accepts[].extra.tag."
    )

    # ---------------------------------------------------------------- prepaid credit
    # credit/, docs/credit.md. Sold only when all of the first five are set, on mainnet; with
    # none of them (the default) nothing about the service changes.
    moove_api_key: SecretStr | None = Field(
        default=None,
        description=(
            "API key of a Moove Receive Agent, which can create and read payment links and move "
            "nothing. Never a key of another kind."
        ),
    )
    moove_webhook_secret: SecretStr | None = Field(
        default=None,
        description="The signing secret of this service's webhook endpoint at Moove (whsec_...).",
    )
    credit_db: Path | None = Field(
        default=None,
        description=(
            "SQLite file that holds who has how much credit. On a disk that one running service "
            "writes and that outlives it: never Modal's Volume, which has no file locks, nor "
            "Cloud Run's /tmp, which is the instance's memory."
        ),
    )
    credit_seller_name: str | None = Field(
        default=None, description="Who sells the credit, shown on the page before a person pays."
    )
    credit_seller_contact: str | None = Field(
        default=None,
        description="Where that page sends questions and refunds: an email or https address.",
    )
    credit_max_usd: int = Field(
        default=5, ge=1, le=100, description="The most credit one payment buys, in US dollars."
    )

    # ---------------------------------------------------------------- limits
    max_input_bytes: int = 50 * 1024 * 1024
    max_decompressed_bytes: int = Field(
        default=256 * 1024 * 1024,
        description=(
            "Bytes a gzip/bz2/zip input may expand to; past it the call fails with 413 "
            "input_too_large, unpaid (a zip from its directory, before anything is inflated, a "
            "gzip/bz2 stream as soon as the next byte would pass it). The decompressed file is "
            "written to the work directory, RAM on Cloud Run, and counts toward "
            "job_memory_limit_mb with the CSV's staged copy and output, so a stream is stopped "
            "here before it fills the instance: measured, a 255 MiB CSV sent as 39 MB of gzip "
            "converted at 481 MiB of the 700 MB cap. Workbooks have their own cap, "
            "max_workbook_xml_bytes."
        ),
    )
    max_workbook_xml_bytes: int = Field(
        default=512 * 1024 * 1024,
        description=(
            "Bytes all the XML parts of an xlsx/ods together may expand to, read from the "
            "zip's directory before anything is inflated; past it the call fails with 413 "
            "input_too_large, unpaid. A bomb cap over every sheet, though one is parsed and "
            "none is written to disk: under the stream cap (256 MB) a 27.5 MB workbook, a "
            "200-row sheet beside two raw sheets of 259 MB of XML in all, was refused for "
            "every sheet, so workbooks keep the 512 MB that cap had before."
        ),
    )
    max_json_repair_bytes: int = 5 * 1024 * 1024
    max_export_bytes: int = Field(
        default=64 * 1024 * 1024,
        ge=1,
        description=(
            "Bytes a convert's export file (output_format csv, json, ndjson, jsonl or xlsx) may "
            "take; past it the call fails with 413 input_too_large, unpaid. Exports are kept "
            "until they expire, like the Parquet, and the readers measured them at 3x to 31x "
            "its size: 64 MB holds one call to 1/16 of Modal's 1 GiB of stored outputs."
        ),
    )
    max_export_xlsx_cells: int = Field(
        default=500_000,
        ge=1,
        description=(
            "Cells (rows x columns) an xlsx export may hold; past it the call fails with 413 "
            "input_too_large, unpaid, before the export is written. openpyxl wrote 500,000 "
            "cells in about 3 s on one laptop core, and Modal reserves a quarter of a core: "
            "measure there before raising it."
        ),
    )
    max_preview_rows: int = 500
    max_query_rows: int = 1000
    max_cell_chars: int = 2000
    convert_timeout_s: float = 120.0
    query_timeout_s: float = 15.0
    fetch_timeout_s: float = 60.0
    facilitator_timeout_s: float = Field(
        default=20.0,
        description=(
            "How long one call to a facilitator (verify, settle) may take. The SDK's default is "
            "90 s each: on a host that cuts a request at 150 s (Modal) a slow verify, the job "
            "and a slow settle could outlast the request while the transfer still went through, "
            "a caller charged for an answer it never received. Verify and settle on Base "
            "normally take a few seconds."
        ),
    )
    max_concurrent_jobs: int = 2
    isolate_jobs: bool = Field(
        default=True,
        description="Run DuckDB-heavy jobs in a child process (crash isolation, hard deadline).",
    )
    job_memory_limit_mb: int = Field(
        default=700,
        ge=0,
        description=(
            "Memory (MB) one isolated job may use, counting its resident memory plus its "
            "temporary files (the call's work directory and the job's own temp directory: on "
            "Cloud Run /tmp is RAM inside the same instance); over it the job is killed and "
            "the call fails with 413 input_too_large, unpaid. Sized for a 2 GiB instance: the "
            "API (~250 MB) and the forkserver (~250 MB) plus max_concurrent_jobs=2 jobs at "
            "700 MB, since a 1.6 KB PDF or a query of huge strings once took one job to 2 GB, "
            "and a 1.5 MB gzip CSV wrote 500 MB of temporary files. On Linux it includes the "
            "~160 MB of preloaded engine each child shares with the forkserver. Inside a job "
            "DuckDB is held at this minus 300 MB and its spill files at the rest, so the two "
            "together stay under it. Ordinary inputs peak at 250-500 MB. A CSV conversion's "
            "process stays at 150-330 MiB whatever the file's size (it was about 3.5 times the "
            "file) and its files are 1.0-1.6 times the CSV: measured in the child, 191 MiB of "
            "CSV converted at 430 MiB in all and 429 MiB reached the cap; with sort_by, 95 MiB "
            "converted at 461 MiB and 191 MiB reached it. 0 disables it. Needs isolate_jobs "
            "(the parent polls the child's RSS and files)."
        ),
    )
    queue_wait_s: float | None = Field(
        default=None,
        description=(
            "Seconds a call waits for a job slot before it is answered 503 busy, unpaid. Unset: "
            "what the payment window leaves the call's operation, the 300 s an authorization is "
            "valid for minus 60 s to verify and settle, fetch_timeout_s and the operation's own "
            "timeout: 60 s to convert, 165 s to inspect or preview and 160 s to query at the "
            "defaults (queue_wait_for). A fixed 10 s turned a paid convert queued 14 s behind a "
            "slow download into a 503 after its payment was verified, though it would have run "
            "and settled well inside the window."
        ),
    )
    duckdb_memory_limit: str = "1GB"
    duckdb_threads: int = 2
    rate_limit_per_minute: int = 120
    trust_forwarded_for: bool = Field(
        default=False,
        description=(
            "Behind a proxy (Cloud Run): read the client address from X-Forwarded-For, counting "
            "trusted_proxy_hops entries from the right. Off: use the TCP peer."
        ),
    )
    trusted_proxy_hops: int = Field(
        default=1,
        ge=1,
        le=5,
        description=(
            "Proxies that append to X-Forwarded-For (Cloud Run's front end: 1; behind an extra "
            "HTTPS load balancer: 2). The client address is read this many entries from the right."
        ),
    )
    allow_private_urls: bool = Field(
        default=False, description="Test-only escape hatch for the SSRF guard. Never in prod."
    )

    # ---------------------------------------------------------------- artifacts
    artifact_dir: Path = Path("/tmp/aimart-artifacts")  # noqa: S108 - ephemeral by design
    work_dir: Path | None = Field(
        default=None,
        description=(
            "Where each call's temporary files go; unset, artifact_dir/.work. Set it apart when "
            "artifact_dir is persistent network storage (Modal's Volume): a job's inputs, "
            "decompressed streams and spill files then stay on the instance's local disk, and "
            "only the finished output is moved into the store (copied across filesystems)."
        ),
    )
    artifact_ttl_s: int = 3600
    artifact_max_total_bytes: int = Field(
        default=512 * 1024 * 1024,
        description="Local artifact budget. On Cloud Run the disk is RAM: keep this small.",
    )
    gcs_bucket: str | None = Field(
        default=None, description="Store artifacts in this GCS bucket (needs the gcs extra)."
    )
    signing_secret: SecretStr = Field(
        default_factory=lambda: SecretStr(secrets.token_urlsafe(32)),
        description="HMAC key for download links. Random per boot unless set.",
    )

    # ---------------------------------------------------------------- quantum + provenance
    enable_quantum: bool = Field(
        default=False,
        description=(
            "Serve the premium quantum tools (needs the quantum extra). Off by default: a buyer "
            "panel valued them at $0 and said they made the core product look like hype."
        ),
    )
    quantum_timeout_s: float = 90.0
    signing_key_mldsa: SecretStr | None = Field(
        default=None,
        description="Base64 of a 32-byte ML-DSA-65 seed. Unset: ephemeral key per boot (dev only).",
    )
    hosted_url: str | None = Field(
        default=None,
        description="Local mode: URL of the hosted service, mentioned once in results for premium tools.",
    )

    admin_token: SecretStr | None = Field(
        default=None,
        description="Bearer token for GET /v1/demand (demand signals). Unset: the endpoint is off.",
    )
    demand_state_dir: Path | None = Field(
        default=None,
        description=(
            "Where the demand report is kept across restarts and deploys (demand.py). Unset, it "
            "is kept in memory and starts again with each start. Name only a folder that "
            "outlives the instance: Modal's Volume (/artifacts/.demand, set by "
            "deploy/modal_app.py), never Cloud Run's /tmp, which is the instance's memory. "
            "Inside artifact_dir it must be a dot-folder, which the store never takes for an "
            "artifact."
        ),
    )

    # ---------------------------------------------------------------- ops
    log_level: str = "INFO"
    log_json: bool = True

    def queue_wait_for(self, work_s: float) -> float:
        """How long a call whose job may run ``work_s`` seconds waits for a job slot.

        The wait, all of the call's downloads (one ``fetch_timeout_s``) and the job happen
        inside the caller's payment authorization, with ``SETTLE_MARGIN_S`` left to settle:
        a call that waited longer would run work that can no longer be paid for. 0 means a
        free slot only; ``Payments`` refuses to start when even that does not fit.
        """
        if self.queue_wait_s is not None:
            return self.queue_wait_s
        return max(0.0, PAYMENT_WINDOW_S - SETTLE_MARGIN_S - self.fetch_timeout_s - work_s)

    @field_validator("*", mode="before")
    @classmethod
    def _without_surrounding_whitespace(cls, value: object) -> object:
        """A value pasted into a host's settings page often ends with a line break or a space.

        The first Modal deploy's AIMART_PAY_TO_EVM ended with CR LF, pasted from a phone message.
        Left in, a bare line feed passed the address check below (``$`` also matches before a
        final newline) and the service would have named a payee nobody can pay; "true\n" is no
        boolean and "mainnet\n" no network mode. No setting means anything by its outer spaces.
        """
        return value.strip() if isinstance(value, str) else value

    @field_validator("credit_db", mode="before")
    @classmethod
    def _blank_is_not_set(cls, value: object) -> object:
        """As it is for the other credit settings: a blank path is '.', and would count as set."""
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _validate(self) -> Self:
        self.public_base_url = self.public_base_url.rstrip("/")
        if self.pay_to_evm and not _EVM_ADDRESS.fullmatch(self.pay_to_evm):
            msg = "AIMART_PAY_TO_EVM must be a 0x-prefixed 40-hex-character address"
            raise ValueError(msg)
        if self.pay_to_svm and not _SOLANA_ADDRESS.fullmatch(self.pay_to_svm):
            msg = "AIMART_PAY_TO_SVM must be a base58 Solana address"
            raise ValueError(msg)
        for name in (
            "price_convert",
            "price_inspect",
            "price_preview",
            "price_query",
            "price_quantum_compress",
            "price_quantum_portfolio",
        ):
            if not _PRICE.fullmatch(getattr(self, name)):
                msg = f"AIMART_{name.upper()} must look like '$0.01'"
                raise ValueError(msg)
        if self.credit_seller_contact and not _CONTACT.fullmatch(self.credit_seller_contact):
            msg = "AIMART_CREDIT_SELLER_CONTACT must be an email or an https:// address"
            raise ValueError(msg)
        for name, rule in (
            ("demand_state_dir", "must be a dot-folder such as .demand"),
            ("credit_db", "must be in a dot-folder such as .credit"),
        ):
            kept = getattr(self, name)
            if kept is None:
                continue
            # As the disk has them: one may be relative, hold '..', or lead there by a symlink.
            place, artifacts = kept.resolve(), self.artifact_dir.resolve()
            if not place.is_relative_to(artifacts):
                continue
            # The store's sweep and eviction read every folder there whose name could be an
            # artifact id; a dot-folder never is one (artifacts._folders).
            inside = place.relative_to(artifacts).parts
            if not inside or not inside[0].startswith("."):
                msg = (
                    f"AIMART_{name.upper()} inside AIMART_ARTIFACT_DIR {rule}, "
                    "which the artifact store never takes for an artifact"
                )
                raise ValueError(msg)
        # A missing payee is checked by the HTTP app factory, not here: the local stdio MCP mode
        # never takes payment and must start with no environment at all.
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
