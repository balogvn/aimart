# syntax=docker/dockerfile:1.28.0@sha256:bb22d9815c728170f72750f4e5b0d672e06176142e1d602c7e66c050100b7e5b
#
# AImart Parquet server image: REST + remote MCP (x402-paid) on $PORT (default 8080).
#
#   docker build -t aimart-parquet:dev .
#   docker run --rm -p 8080:8080 -e AIMART_PAY_TO_EVM=0x... aimart-parquet:dev
#
# Every base is pinned by digest so a rebuild of the same commit pulls the same bytes; Dependabot
# (docker ecosystem) proposes digest bumps as reviewable PRs. Tag text is for humans only.
#
# No HEALTHCHECK: Cloud Run ignores Docker HEALTHCHECK and uses its own startup probe (TCP on
# $PORT by default). Locally, `curl localhost:8080/health`. A HEALTHCHECK would also fork a
# Python process every interval for nothing on a scale-to-zero host.

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc

# ----------------------------------------------------------------------------- uv binary
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# ----------------------------------------------------------------------------- build
FROM ${PYTHON_IMAGE} AS build

COPY --from=uv /uv /usr/local/bin/uv

# UV_PYTHON_DOWNLOADS=never: use the digest-pinned interpreter above, never a downloaded one.
# UV_LINK_MODE=copy: the cache is a separate mount, so hardlinks are impossible anyway.
# Bytecode is compiled explicitly below (unchecked-hash), not by uv (timestamp-based).
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.13 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_LINK_MODE=copy

WORKDIR /src

# 1) Third-party dependencies only: this layer is reused until uv.lock or pyproject.toml change,
#    which is what makes source-only rebuilds take seconds instead of minutes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project --extra gcs --extra quantum

# 2) The project itself, installed as a regular (non-editable) wheel so the runtime stage needs
#    only /app/.venv and never the source tree.
COPY pyproject.toml uv.lock README.md LICENSE CHANGELOG.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --extra gcs --extra quantum

# 3) Bytecode, compiled once here. Two reasons it matters:
#    * pennylane's first import takes ~27 s from source; from .pyc it is a few seconds. On a
#      scale-to-zero host that is the difference between a cold start and a timeout.
#    * At runtime the app runs as uid 1000 over root-owned files, so Python could never write a
#      cache itself: without this, every process (and every forkserver child) recompiles.
#    unchecked-hash: the image is immutable, so skip per-import validation entirely. It also
#    survives layer timestamp rewriting (SOURCE_DATE_EPOCH), which would make timestamp-based
#    .pyc files look stale and silently bring the 27 s back.
# pennylane 0.45.1's wheel also installs its own test suite as a top-level `tests` package
# (37 MB, and it shadows any other `tests` import): drop it before compiling.
RUN rm -rf /app/.venv/lib/python3.13/site-packages/tests \
    && python -m compileall -q -j 0 --invalidation-mode unchecked-hash /app/.venv/lib \
    && /app/.venv/bin/aimart-parquet --version

# ----------------------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="aimart-parquet" \
      org.opencontainers.image.description="Pay-per-call MCP server and REST API: messy CSV/JSON/Excel/SPSS/Stata/SAS in, clean Parquet out. Paid in USDC via x402." \
      org.opencontainers.image.source="https://github.com/balogvn/aimart" \
      org.opencontainers.image.url="https://github.com/balogvn/aimart" \
      org.opencontainers.image.documentation="https://github.com/balogvn/aimart#readme" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.vendor="Kayode Balogun" \
      io.modelcontextprotocol.server.name="io.github.balogvn/aimart-parquet"

# zlib1g 1:1.3.dfsg+really1.3.1-1+deb13u1 (CVE-2026-85091, a heap overflow in gz_vacate(), and
# CVE-2026-76844) and libzstd1 1.5.7+dfsg-1+deb13u1 (CVE-2026-124851, an information disclosure
# through uninitialized memory; flagged by Trivy on 2026-11-27), OpenSSL 3.5.10-1~deb13u1 for
# libssl3t64, openssl and openssl-provider-legacy (CVE-2026-107494 and CVE-2026-124709, two
# denials of service in QUIC handling; flagged by Trivy on 2026-12-06, failing every pull
# request's container check), glibc 2.41-12+deb13u6 for libc6 and libc-bin (CVE-2026-136270,
# a privilege escalation in setuid programs through OUTPUT_CHARSET; flagged by Trivy on
# 2026-12-11), and shadow 1:4.17.5-0+deb13u1 for passwd and login.defs (CVE-2026-150246, a local
# privilege escalation through a --prefix symlink race; flagged by Trivy on 2026-12-21), are in
# trixie-security, but the pinned python:3.13-slim-trixie
# ships the older builds, and Trivy fails the CI on them. Just those packages are upgraded, to
# those exact versions. Remove a pin once a base image carries it: it is a no-op then, and the
# build fails loudly when a pin goes stale (apt refuses it as a downgrade under a newer base,
# and cannot find it once trixie-security supersedes it).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
       --only-upgrade zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1 libzstd1=1.5.7+dfsg-1+deb13u1 \
       libssl3t64=3.5.10-1~deb13u1 openssl=3.5.10-1~deb13u1 \
       openssl-provider-legacy=3.5.10-1~deb13u1 \
       libc6=2.41-12+deb13u6 libc-bin=2.41-12+deb13u6 \
       passwd=1:4.17.5-0+deb13u1 login.defs=1:4.17.5-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/*

# The official python images ship the stdlib without .pyc files (size), so compile it here for
# the same reason as above. pip is removed: nothing at runtime installs packages, and an unused
# installer is attack surface and scanner noise.
RUN python -m compileall -q -j 0 --invalidation-mode unchecked-hash /usr/local/lib/python3.13 \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip /usr/local/lib/python3.13/site-packages/pip-* \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.13 \
    && groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --no-create-home --home-dir /nonexistent \
               --shell /usr/sbin/nologin app

# Root-owned and read-only to the app user: a compromised request handler cannot rewrite the
# code that later requests run.
COPY --from=build /app/.venv /app/.venv

# PYTHONDONTWRITEBYTECODE: the tree is read-only to uid 1000, so do not even try.
# PORT: Cloud Run injects its own; 8080 is the container-contract default.
# AIMART_ARTIFACT_DIR: /tmp is writable (and RAM-backed on Cloud Run: keep
# AIMART_ARTIFACT_MAX_TOTAL_BYTES small there, or use AIMART_GCS_BUCKET).
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    AIMART_ARTIFACT_DIR=/tmp/aimart-artifacts

WORKDIR /app
USER 1000:1000
EXPOSE 8080

# Exec form: uvicorn is PID 1 and receives SIGTERM directly for its graceful shutdown.
CMD ["aimart-parquet", "serve"]
