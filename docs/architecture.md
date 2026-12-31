# Architecture

One ASGI process serves three things: the REST API (FastAPI), a remote MCP server
(Streamable HTTP at `/mcp`), and free discovery documents. REST and MCP are two front doors to
the same `Service`. Every operation has exactly one implementation, so both doors always agree
on what counts as success, and success is what triggers settlement.

```mermaid
flowchart LR
    agent(["AI agent with an x402 client"])

    subgraph app["ASGI app (api/app.py)"]
        direction TB
        mw["AccessLog → RateLimit → BodyLimit → WholeBody → FormPeek<br/>(api/middleware.py)"]
        rest["REST routes /v1/*<br/>behind the x402 HTTP middleware"]
        mcp["MCP /mcp (mcp/server.py)<br/>initialize + tools/list free<br/>tools/call via X402McpGate"]
        disc["free: /pricing /llms.txt /.well-known/*<br/>/openapi.json /v1/verify downloads"]
    end

    fac[("x402 facilitator<br/>verify and settle")]
    svc["Service (service.py)<br/>one implementation per operation"]
    src["sources.py<br/>SSRF-safe fetch, base64, artifact_id"]
    job["isolated job (engine/isolate.py)<br/>forkserver child, deadline, memory cap, own temp dir<br/>convert / inspect / preview / query / quantum"]
    store[("artifact store (artifacts.py)<br/>Local TTL disk or GCS")]
    sign["provenance.py<br/>ML-DSA-65 manifest + signature"]

    agent -- "HTTP 402 → PAYMENT-SIGNATURE" --> mw
    agent -- "tools/call + _meta x402/payment" --> mw
    mw --> rest & mcp & disc
    rest -- "step 1: verify" --> fac
    mcp -- "step 1: verify" --> fac
    rest -- "step 2: run" --> svc
    mcp -- "step 2: run" --> svc
    svc --> src
    svc --> job
    job -- "out.parquet" --> svc
    svc -- "put" --> store
    svc -- "sign manifest" --> sign
    svc -- "result + artifact ref + provenance" --> rest & mcp
    rest -- "step 3: settle only if HTTP status is below 400" --> fac
    mcp -- "step 3: settle only if isError is false" --> fac
```

## Request path

1. **Edge middleware** (pure ASGI, outermost first). `AccessLogMiddleware` assigns a request
   ID and logs whether a payment settled. `RateLimitMiddleware` runs a token bucket per client
   IP. `BodyLimitMiddleware` enforces 16 MB for JSON and MCP requests, 64 KB for the free
   `/v1/verify` and `/v1/feedback` and the input cap for multipart uploads, and counts the commas
   and brackets of a JSON body (at most 25,000), while the body streams. How long its names and
   texts may be (`text_refusal`) is checked once it is read as JSON: by `_body_check` for REST, by
   `MessageLimit` for MCP, which gives the SDK only what it has read as a JSON-RPC message.
   `WholeBodyMiddleware` takes a `POST` in once all of its body is here: it waits on disk
   past 64 KB, for at most 120 s. Bodies over 256 KB and paid calls, whose answers are held
   until they are settled and sent, go in 4 at a time (`places_for`), which is what the
   instance's memory is planned for; over MCP, `MessageLimit` sees the payment. A caller who
   leaves while it waits is neither run nor charged. An unpaid upload form goes in with its
   first 2 MB, all that its quote needs. `FormPeekMiddleware` reads up to 1 MiB of an upload
   form, so its `options` can be checked before the quote, then replays it unchanged.
2. **Payment gate.** A request that can only fail is refused before any quote: an invalid
   REST body or form is a 400 (`_body_check`, `_form_check` in `api/app.py`), invalid MCP tool
   arguments an `isError` result (`argument_checker`), and a tool this deployment does not
   serve is a free "Unknown tool". An empty unpaid body stays a price probe.
   - REST: the x402 SDK's FastAPI middleware sits in front of the paid `/v1/*` routes only. We
     wrap it so the facilitator is initialized lazily on the first paid request (see
     [payments.md](payments.md)).
   - MCP: the x402 HTTP middleware is deliberately **not** in front of `/mcp`, because
     `initialize` and `tools/list` must stay free for discovery. `payments/mcp_gate.py`
     charges per `tools/call` instead.
3. **`Service`** (`service.py`). Each operation first takes a job slot (`_job()`); a full
   queue answers 503 `busy`, and nothing is charged. Holding the slot, it materializes the
   input into a private work directory: exactly one of `url`, `content_base64`, `artifact_id`
   or an upload (copied in by `convert_upload`), plus `path` in local mode only. All URL and
   base64 inputs of one call share one `max_input_bytes` budget, and the stored artifacts the
   call reads are held (`store.hold()`) so nothing evicts them while it runs.
4. **Isolated job.** Every engine call (convert, inspect, preview, query and the quantum
   tools; with the default `AIMART_ISOLATE_JOBS=true`) runs in a child forked from a `forkserver` that has already imported the engine, so
   a job costs a fork, not a fresh interpreter. The parent kills the child at its deadline
   (504 `timeout`) or when its resident memory plus its temporary files (under its own temp
   directory and the call's work directory: RAM on Cloud Run) pass
   `AIMART_JOB_MEMORY_LIMIT_MB` (700 MB by default; 413 `input_too_large`), and deletes the
   job's own temporary directory either way. A crash becomes `InvalidInput`; any other
   unexpected exception is reported by its type only, and logged by its type and traceback
   frames, never its text. All of these are unpaid. The cap is an RSS-plus-files watchdog, not
   `RLIMIT_AS`: a Linux child starts at about 2 GB of virtual memory. Inside it DuckDB is held
   at the cap minus 300 MB (400 MiB) and may spill only the rest (300 MiB), so the two together
   never pass the cap. A CSV conversion's process stays at about 150-330 MiB whatever the
   file's size; its files (the upload, the staged copy of the text, the output) grow with it,
   and no input outlives its read: a gzip of CSV or TSV of one member is read by DuckDB where
   it lies, and what is unpacked or transcoded is deleted once the reader returns. Measured with
   the defaults, the input caps bind before the job cap: a 255 MiB CSV sent as 37 MiB of gzip
   peaked at 245 MiB in all, and 230 MiB of cp1252 CSV sent as 45 MiB of gzip at 533 MiB (its
   UTF-8 version, transcoded from the stream, on disk while it is read); as bz2 or zip, its
   unpacked text beside that UTF-8 version, at 574-664 MiB. With the caps raised a 446 MiB CSV
   sent as gzip converted (506 MiB), and 450 MB uncompressed reached the job cap (a 413). A
   convert's input is on that disk once: an upload is written into the work directory, and a
   stored artifact is hard-linked there, not copied; the reader gets a hard link of its own.
   A gzip/bz2/zip stream also stops as it inflates past `max_decompressed_bytes` (256 MB), and
   a workbook's XML parts, every sheet counted though one is parsed, have their own
   `max_workbook_xml_bytes` (512 MB). See [ADR 0005](adr/0005-job-isolation-forkserver.md).
5. **Engine** (`engine/`). Detection by magic bytes (`detect.py`) is followed by bomb-safe
   decompression (`safety.py`: gzip, bz2 or zip, and one more layer inside, such as a zip of a
   gzip; xz, zstd and a third layer are refused) and UTF-8 transcoding (`text.py`). A reader
   (`readers/`) produces a raw table in a locked-down DuckDB connection (`duck.py`); for
   delimited text it is a view over a compressed Parquet copy of the text, so memory stays
   flat as files grow, and DuckDB's memory limit sits under the job's cap (`limits.py`). Because `/tmp` is
   RAM on Cloud Run, a gzip of CSV or TSV of one member is not decompressed at all (DuckDB
   reads it, once a Python pass has counted all of it against the bomb cap; text that is not
   UTF-8 is transcoded from the stream after that pass), and any decompressed or transcoded
   input is deleted as soon as the reader returns. A gzip DuckDB would read otherwise is
   unpacked: one of more members, as DuckDB 1.5 can stop before the last of them with no error,
   or with a header DuckDB refuses. Next come type inference in SQL (`infer.py`),
   name normalization (`names.py`), and the writer (`writer.py`): DuckDB `COPY` to zstd
   Parquet, or pyarrow when labels must be embedded
   ([ADR 0006](adr/0006-duckdb-copy-writer.md)).
6. **Artifact store.** The output goes to `LocalArtifactStore` (TTL disk, HMAC-signed links)
   or `GcsArtifactStore` (V4 signed URLs). The caller gets a reference (`artifact_id` and
   `download_url`), not the bytes ([ADR 0007](adr/0007-artifact-references-not-bytes.md)).
   Room is made before an output is stored, never by evicting an unsettled output, a local
   one that has not expired (its response promised it until `expires_at`; on GCS eviction
   drops only the cached copy), or one a running call reads: an output that cannot fit is
   refused (413 over the whole budget, 503 `busy` with when to retry otherwise), unpaid.
   At the TTL an artifact becomes unreachable; a sweep on the request path deletes it soon
   after ([privacy.md](privacy.md) has the retention promise and its worst case).
7. **Provenance.** `Service._publish`, the single place every output passes through, signs a
   manifest with ML-DSA-65 ([ADR 0009](adr/0009-post-quantum-provenance.md)).
8. **Settlement.** REST settles only after a response below 400. MCP settles only for a
   result with `isError=false`. If settlement itself fails, the result is withheld. Outputs
   stored during a paid call stay provisional until then: committed when it settles, deleted
   when it does not (error, failed settlement, exception or cancellation).

## Single sources of truth

| question | the one answer |
|---|---|
| what costs what, at which route or tool | `payments/pricing.py` `OPERATIONS`, `active_operations()` |
| what this deployment serves (quantum extra installed and `AIMART_ENABLE_QUANTUM=true`?) | `pricing.active_operations(settings)` |
| the configuration | `config.Settings` (`AIMART_*` environment variables) |
| how an operation behaves | the `Service` method used by both REST and MCP |
| the public contract (fields agents read) | `engine/models.py`, `quantum/models.py` |
| discovery documents | `api/discovery.py`, generated from `OPERATIONS` and `Settings` |

## Local mode

`aimart-parquet mcp` builds the same `Service` with `local_mode=True` and no payments. Tools
accept `path` and `output_path`, outputs are written next to the input, and nothing is signed.
If `AIMART_HOSTED_URL` is set, convert results carry a one-line `hint` pointing at the hosted
service.

## Code map

The code map, with what each module is for, is in [AGENTS.md](../AGENTS.md#code-map).
Decision records are in [adr/](adr/README.md).
