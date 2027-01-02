# AGENTS.md

Guide for any AI coding agent (and human) working in this repo. Claude Code reads it through
`CLAUDE.md` (staged in `proposed-agent-config/` until the owner installs it; see "Agent
tooling"); other agents read it directly. Keep it short enough to read every session and
accurate enough to act on: if you change a command, path or rule below, change it here too.

## What this is

**AImart Parquet** (`aimart-parquet` on PyPI, import `aimart_parquet`): a pay-per-call service
that AI agents use to turn messy CSV/TSV, JSON/NDJSON, Excel (xlsx/xls/ods), SPSS (sav/zsav/por),
Stata (dta) and SAS (sas7bdat/xpt) files, and tables in digital (not scanned) PDFs, into clean,
typed, zstd Parquet, then inspect (footer only), preview, and query them with sandboxed
read-only DuckDB SQL (joins across up to 8 artifacts per query). Every hosted artifact carries an
ML-DSA-65 (post-quantum) provenance signature. An optional premium tier, **off by default**
(`AIMART_ENABLE_QUANTUM=true` plus the `quantum` extra), adds simulated-quantum kernel PCA and
QAOA portfolio selection, each with a classical baseline; treat it as opt-in everywhere (docs,
discovery, smoke checks), not as part of the default product.

One ASGI app serves the REST API (FastAPI) and a remote MCP server (Streamable HTTP at `/mcp`).
Callers pay in USDC with x402 v2 on Base or Solana; testnet (Base Sepolia, `eip155:84532`) is the
default. `aimart-parquet mcp` is a free local stdio MCP server for local files.

**The money is real on mainnet.** A bug in the payment path does not produce a stack trace: it
produces a caller charged for nothing, or work given away. The server holds no private keys,
only receive (`payTo`) addresses.

## Setup and commands

Python 3.13 venv at `.venv`, managed by uv. If `uv` is not on PATH, pass `UV=/path/to/uv`.

| command | does |
|---|---|
| `make setup` | `uv sync --all-extras --frozen` (all extras: `gcs`, `quantum`; plus the dev group) |
| `make fmt` | `ruff format .` then `ruff check --fix .` (rewrites files) |
| `make lint` | `ruff format --check .` and `ruff check .` |
| `make type` | `mypy src` (strict) |
| `make test` | `pytest -q -m "not slow and not network and not testnet" --cov --cov-report=term-missing` (coverage gate 90%) |
| `make check` | lint + type + test: the definition of green; CI runs the same commands |
| `make serve` | `aimart-parquet serve`: REST + MCP on `$PORT` or 8000 (needs `AIMART_PAY_TO_EVM` and/or `AIMART_PAY_TO_SVM`, or `AIMART_PAYMENTS_ENABLED=false`) |
| `make mcp` | `aimart-parquet mcp`: free local stdio MCP |
| `make docker` | `docker build -t aimart-parquet:dev .` |
| `make smoke URL=https://host` | `scripts/smoke.py`: decodes live 402s and checks prices, payTo, network (`SMOKE_ARGS="--expect-pay-to 0x..."`) |
| `make mutate` | `mutmut run`: the whole package is copied (`source_paths`), only `payments/`, `sources.py`, `engine/safety.py`, `engine/tabular.py` and `engine/duck.py` are mutated (`only_mutate`; see `[tool.mutmut]`). Linux only (its forkserver workers crash on macOS): run it from GitHub Actions, "Mutation testing", Run workflow (ten jobs, split by the last digit of each mutant's number). `MUTANTS='aimart_parquet.sources.*'` runs only the mutants a pattern matches |

Make targets run through `uv run --frozen`, which never rewrites `uv.lock`. For a single test,
call the venv directly: `.venv/bin/pytest tests/unit/test_detect.py -q -k magic`. The CLI also
converts one file: `.venv/bin/aimart-parquet convert data.sav -o out.parquet`, and
`.venv/bin/aimart-parquet inspect out.parquet`.

Pytest runs with `filterwarnings = error`, `--strict-markers`, and markers `slow`, `network`,
`testnet` (spends testnet USDC against a live facilitator; never in default runs).

## Code map

Module docstrings explain the why; read the one you are about to change.

- `config.py`: `Settings` from `AIMART_*` env vars: network mode, payTo addresses, facilitators,
  prices, limits, artifact storage, signing keys. There is no private-key setting, on purpose.
  Two decompression caps: `max_decompressed_bytes` (256 MB, a gzip/bz2/zip stream, counted as
  it inflates) and `max_workbook_xml_bytes` (512 MB, all the XML parts of an xlsx/ods, every
  sheet counted though one is parsed); two export caps for convert's `output_format`,
  `max_export_bytes` (64 MB a file) and `max_export_xlsx_cells` (500,000); `engine/limits.py`'s
  `Limits` defaults equal them.
- `errors.py`: `AimartError` subclasses, each with `code`, `http_status` (always >= 400) and a
  concrete `hint`. Raising one is what guarantees the caller is not charged. `InternalError.of()`
  is the one 500 for an unexpected exception (the isolated child, REST's
  `InternalErrorMiddleware` and MCP's `_guard`): its type only, hint "Retry; if it persists,
  report it. You were not charged.". `without_paths()` strips server paths from any message
  built from a library's exception text.
- `redact.py`: credentials out of text a payer or a log line gets: "Bearer <token>", anything
  shaped like a JWT, a prepaid credit key, and what `keep_out` was given (CDP's key ID, from
  `CdpAuth`; Moove's API key and webhook secret).
  `payments._Answered` cleans every facilitator answer and error with it, `payments/settle.py`
  its readings before their length caps, `logs.py` every line as it is written, and `demand.py`
  (`_clean`, `argument_name`) what an agent tells the operator, before its cuts.
- `engine/`: the pure conversion engine. `detect.py` (magic bytes over extensions; a `%PDF-` header
  anywhere in the first 1 KB), `safety.py` (gzip/zip bomb caps; `sniff_compression` and
  `unread_compression`, the compression a file starts with, bz2 by its block magic, not 'BZh'
  alone; `gzip_chunks`, the pass that lets DuckDB read a gzip only where it reads it as Python
  does: one member), `text.py` (UTF-8 transcoding, from a file or, with `transcode`, a gzip
  stream counted to its end first; `replace=True` renames the UTF-8 version over the reader's
  input; a forced 'utf-8' is checked only with `check_forced`, which the JSON reader passes),
  `duck.py` (sandboxed DuckDB; `NOWHERE` for every `$HOME`-derived setting), `readers/` (delimited,
  jsonish, excel, statistical, columnar, pdf; the `READERS` map is in `convert.py`), `infer.py`
  (type ladder in SQL; the number convention is decided per column, then by the file's other number
  columns when they agree and one writes '1,234.5' or '1.234,5', else by the dialect; text with a
  zone only ever becomes TIMESTAMPTZ; constant lists go through `_one_of`, never `IN`), `names.py`,
  `convert.py` (pipeline, `expected_schema`, report; CSV/TSV jobs run DuckDB on one thread; a gzip
  of CSV/TSV of one member is read by DuckDB as it is, `keep_gzip`; `unwrap` removes up to two
  layers of gzip, bz2 or zip, refusing a third and compression no reader reads, and hands a
  reader a file of the pipeline's own, deleted once it returns), `writer.py` (DuckDB `COPY` by
  default, pyarrow when labels exist), `inspect.py` (footer-only stats), `tabular.py` (preview
  and SELECT-only query: inputs are views over DuckDB's own Parquet reader (`_native_view`), long
  cells are cut inside DuckDB, rows are built by position, results over `MAX_RESULT_BYTES` are
  refused; `markdown_cell` escapes a Markdown cell: line breaks, controls, HTML, `\`, `|`, a
  `]` before `(` or `[`), `export.py` (convert's `output_format`: csv, json, ndjson, jsonl and
  xlsx files and inline markdown, written from the converted Parquet with one aggregate pass
  deciding, per column and nested path, what JSON or Excel cannot hold, as a note; xlsx text
  cells are inline strings, never formulas; openpyxl imported inside the writer), `isolate.py`
  (forkserver child per job: deadline, a watchdog on RSS plus the job's temporary files (its temp
  directory and the `job_dirs` the service passes) for `job_memory_limit_mb`, a per-job temp
  directory the parent deletes; a crash is logged by type and frames, never its text), `limits.py`
  (per-job limits; under the watchdog DuckDB's memory limit is the cap minus 300 MB and its spill
  cap the rest of the cap, `within_job_cap`), `models.py` (the pydantic contract agents read).
  Delimited text is staged once as zstd Parquet and `raw` is a view over it. DuckDB running out of
  memory is a 413 (`read_csv` in `delimited.py`; any other step in `convert_file`), never a 500 that
  says retry.
- `quantum/`: premium tools (`kernel_pca.py`, `portfolio.py`, `data.py`, `models.py`). Served only
  when the `quantum` extra is installed AND `AIMART_ENABLE_QUANTUM=true` (off by default; a buyer
  panel valued them at $0). `pricing.active_operations(settings)` decides. Spec:
  `docs/specs/quantum-premium.md`.
- `demand.py`: demand signals, which decide the roadmap: unsupported file extensions; the names,
  never the values, of arguments, body fields, form parts and query parameters a paid call was
  refused for before the quote (`unknown_arguments`, from `argument_checker`, `_body_check` and
  `_upload_check`; at most 10 a call); a refused value of a format field only (`refused_value`:
  `output_format`, `options.format`, preview/query `format`; lowercased, else "(other)"); what
  each successful hosted convert returned (`output_format`, from `Service._convert`); the
  free `request_capability` tool / `POST /v1/feedback`; and what became of each request to a
  paid route or tool (`payment`, by surface: `quoted`, `settled`, `paid with credit` (from
  `Credit.pay_for`, which counts its own refusals too), `unavailable`, `interrupted`,
  or `refused` / `not charged` / `settle failed` with a reason, from REST's
  `payments.http_middleware` (`rest_payment_outcome`, reading the SDK's 402 and receipt headers;
  `_Answered` notes a verify or settle that raised; the upload form check counts its own
  refusals) and the MCP gate's branches). A reason is kept only as a code (`payment_reason`:
  lowercase snake_case up to 96 characters, words of at most 16, at most 4 digits in a word, no
  run of 6 hex digits holding a digit, nor of 8), else "(other)": the payment and the
  payer are never read into it, and an unbroken address, key or hash, or an amount of 5 or
  more digits, in a reason makes it "(other)". The file's keys are checked again when it loads
  (`_payment_key`, `_surface`). A
  quote is counted, not logged. Every recorder is wrapped and never
  raises (a failure is logged by type); a counter holds at most 500 keys (a surface's
  outcomes 100), then "(other)". Logged
  as `demand_signal`; `GET /v1/demand` behind `AIMART_ADMIN_TOKEN`, read with
  `scripts/demand_report.py`. With `AIMART_DEMAND_STATE_DIR` set (on Modal `/artifacts/.demand`,
  on the Volume; `Settings` refuses one inside the artifact directory that is not a dot-folder)
  the report is kept across restarts in its `state.json` (loaded at startup, saved atomically at
  most every 5 s by the lifespan and at shutdown; request texts 30 days; stale temporary copies
  deleted at load; an unusable or oversized file starts afresh with one WARNING); unset, it
  stays in memory.
- `provenance.py`: ML-DSA-65 manifests and signatures for every hosted artifact.
- `sources.py`: SSRF-safe URL fetch (validated IPs at connect time, re-checked redirects, port
  allow-list, size cap; spaces, controls and non-ASCII in a path, query or Location
  percent-encoded, since h11 takes only 0x21-0x7E in a request target, after tabs and line
  breaks are removed from a Location as WHATWG does; a space only in the host, not the userinfo,
  which is never sent, is refused; `downloads_deadline`,
  opened by `Service._job`, gives all of a call's URL downloads one `fetch_timeout_s`),
  `check_base64` (exact: the standard or URL-safe alphabet, whitespace ignored, padding
  completed, a `data:` URL only with a `base64` parameter, every other character, or an empty
  file, refused before the quote), `safe_filename`.
- `artifacts.py`: `LocalArtifactStore` (TTL disk, HMAC-signed links, `delete()`, and a
  request-path sweep at most once a minute) and `GcsArtifactStore` (also deletes expired blobs;
  a bucket-listing sweep at most every 6 h catches blobs a restart orphaned, and the bucket's
  1-day lifecycle rule is the last resort). The TTL makes an artifact unreachable; the sweeps
  delete it. `discovery.retention_policy()` publishes exactly that, so change both together.
  The budget: `put()` makes room before storing and refuses instead (413 over the whole budget,
  503 `busy` when room needs a protected artifact); `track_puts`/`outputs_of` keep a paid call's
  outputs provisional until `commit()` or `discard_withheld()`; `hold()` pins what a running
  call reads. A local output lives until its `expires_at`: capacity evicts only expired ones,
  and a `busy` refusal's hint (and `details.retry_after_s`) says when enough will have expired
  (`MIN_RESIDENCY_S` is gone). On GCS eviction drops only the cache. A record carries its
  `media_type` (Parquet when absent: records 0.2.0 wrote), and every artifact's bytes are
  `<id>/data.parquet` whatever their type; `put(..., media_type=, expires_at=)` lets a convert's
  export expire the same second as its Parquet. Every scan of the root goes through `_folders`,
  which reads only artifact ids (`_ID`), so a dot-folder there (`.work`, and on Modal the demand
  report's `.demand`) is never swept, evicted or counted against the budget.
- `service.py`: `Service`, the **one** implementation of every operation, used by REST and MCP.
  `_job()` holds a job slot and `store.hold()` from before any input is fetched; all URL and
  base64 inputs of a call share one `max_input_bytes` budget; a queued call gives up when
  its payment window would not fit the wait (`Settings.queue_wait_for`: the 300 s window minus
  60 s to settle, `fetch_timeout_s` and the operation's timeout; or `queue_wait_s` when set);
  `convert_upload` copies an upload into the convert's own work directory, inside
  the slot (an empty one is refused); with `output_format`, `_export` runs `export_table` as a
  second isolated job in the same slot, within what the conversion left of `convert_timeout_s`,
  after deleting all of the work directory but `out.parquet`, and the export is stored after
  the Parquet as an output of its own (a failure discards both); inspect, preview, query and
  the premium tools refuse an export's id (422, unpaid); `_execute` runs every engine call (inspect and preview
  too) in the child, its work directory counted toward the cap. `query` takes a map of table
  names (`data` + up to 7 joined artifacts) for one query price. Before the quote:
  `check_input`, `check_parquet_input` (inline bytes that cannot be Parquet, for inspect and
  preview), `check_query` (with `check_tables`, which `query` runs too), `check_convert` (with
  `check_options`: `pdf_pages`, `encoding` or `delimiter` the reader of the input's format can
  never use, as `ConvertOptions.refusal`; any other format ignores them. The format is
  `options.format`, else `detect.format_from_start` over the inline bytes or an upload's first
  KB (`FormPeek.starts`), bytes before the name as the engine decides; a url's or artifact's
  file, or compressed bytes, is not known before the quote, so only `options.format` counts).
- `payments/`: `pricing.py` (`OPERATIONS`, the single source of prices, routes and tool names;
  `usd_to_atomic`), `__init__.py` (`Payments`: x402 resource server, REST route configs with the
  Bazaar extension, lazy facilitator init, price-floor check; `http_middleware(prevalidate=,
  store=)` commits or deletes a paid call's outputs from its final status, and makes a paid
  response whose client has disconnected a 499 `client_disconnected` before the SDK settles
  it), `settle.py` (`LenientSettleClient`, the facilitator client `from_settings` builds:
  the service's own reading of a `/settle` answer, and the only place that touches the SDK's
  private helpers), `cdp.py` (Coinbase's CDP facilitator, first for Base on mainnet when
  `AIMART_CDP_API_KEY_ID`/`_SECRET` are set: the per-request JWT, `CdpFacilitatorClient`, a
  `LenientSettleClient` that logs every 401/403 at ERROR, and `check_key`, the deploy
  selftest's money-free key check; the key is never logged), `mcp_gate.py` (x402
  for MCP tool calls, same commit or delete), `bazaar.py` (catalog examples).
- `credit/`: prepaid credit for agents without a wallet, bought by a person through a Moove
  payment link. Off unless all of `credit.SETTINGS` is set on mainnet, and not live
  ([docs/credit.md](docs/credit.md)). `service.py` (`Credit`: `buy`, `check`, `pay_for`, the one
  place a call is charged to credit, `hear`/`work` for webhooks, `run`, the timer), `ledger.py`
  (the books, SQLite: every method one `BEGIN IMMEDIATE` transaction), `moove.py` (the API client,
  webhook signatures, `PaymentLink.is_for`), `keys.py`, `page.py` (what the person reads before
  paying). `kit.FakeMoove` stands in for Moove in tests. `payments/mcp_gate.py` takes `credit_key`
  out of a tool's arguments, and `payments.http_middleware` reads it as a bearer token. What
  makes a tool call a paid one is asked in two places, of one function (`credit_key_of`): the
  gate, and `MessageLimit`, which gives it its place before the SDK has it.
- `mcp/server.py`: `build_mcp(...)`, the tools and their descriptions (the whole interface an
  agent sees). Remote: `convert_to_parquet` takes `url`/`content_base64`/`artifact_id`, every
  other tool `url`/`artifact_id`. Local: convert takes `path`/`url`/`content_base64`, the others
  `path`/`url`. A refusal's hint names only the calling tool's inputs (`SourceRef.takes`).
  `argument_checker` validates tool arguments before the gate quotes a price, and refuses an
  argument the tool does not declare (the SDK would drop it silently), except `filename`, which
  only names the input.
- `api/`: `app.py` (`create_app`; routes, OpenAPI `x-payment-info`, middleware order; the MCP
  app is the router's `default`, given what no route takes, and `_wrong_method` types the 405;
  `_body_check` and `_form_check` refuse a request that can only fail before the 402;
  `InternalErrorMiddleware`, inside the body limit and outside the x402 middleware, makes any
  other exception the typed 500, never settled; `_upload_check` refuses an upload form part the
  route does not declare, and `options` or `output_format` sent as a file part, and the route
  refuses a part FormPeek did not see; `_body_check` refuses a body field sent in a paid
  route's query string, which FastAPI would drop), `middleware.py`
  (access log, rate limit, body limit, `WholeBodyMiddleware`: gives the app a `POST` once all
  of its body is here, large ones and paid calls a few at a time (over MCP `MessageLimit` sees
  the payment or the credit key), and an unpaid upload form with its first 2 MB,
  `FormPeekMiddleware`: reads up
  to 1 MiB of an upload form before the payment middleware, and a field still open there to its
  end, applying Starlette's form limits (1 MiB a field, 1000 fields, 1000 files) and noting
  empty file parts, then replays it unchanged),
  `discovery.py`
  (`/llms.txt`, server card, pricing, `retention_policy()`: the one data-retention statement,
  and for crawlers `/robots.txt` and `/.well-known/glama.json`, equal to the root `glama.json`;
  no A2A agent card, as its interfaces must speak A2A: `integration/test_crawler_files.py`),
  `schemas.py`.
- `cli.py`: `serve`, `mcp`, `convert`, `inspect`, and `credit give`/`credit cancel` for an operator.

Outside `src/`: `tests/` (`aimart_testkit.py` helpers, `unit/`, `integration/`, `quantum/`),
`scripts/smoke.py` (live 402 decoder), `scripts/demand_report.py` (the owner reads
`GET /v1/demand` in plain English: stdlib only, Python 3.9 for macOS's own python3, the token
from `AIMART_ADMIN_TOKEN`, the Keychain or a hidden prompt, never printed, never in an address,
never sent on a redirect), `Dockerfile`, `.github/workflows/` (`ci.yml`,
`codeql.yml`, `release.yml`, `deploy.yml`, `synthetic.yml`, `mutation.yml`, `scorecard.yml`,
`claude-review.yml`, `deploy-modal.yml`), `deploy/` (Modal, the host: `modal_app.py` with the
web function and the deploy's selftest, `modal-deploy.sh`, `modal_keys.py`; Cloud Run, the
alternative with `DEPLOY_HOST=cloudrun`: `setup-gcp.sh`; `smoke-flags.sh` shared by both deploys'
and the synthetic smoke steps), `server.json` (MCP Registry manifest; prices and tools there
must match `OPERATIONS`), `docs/examples/agent_pays.py` (paying client example). Both deploys
pass the service's whole configuration on every deploy: a runtime setting they do not pass (from
a GitHub variable, or `RUNTIME_ENV` in `deploy/modal_app.py`) does not exist in production. On
Modal a web request may last 150 s; `tests/unit/test_modal_deploy.py` keeps paid calls inside it.

Docs: [architecture](docs/architecture.md), [payments](docs/payments.md), [privacy](docs/privacy.md),
[agents guide](docs/agents-guide.md), [quantum tier](docs/quantum.md),
[discovery](docs/discovery.md), [economics](docs/economics.md),
[prepaid credit](docs/credit.md), [ADRs](docs/adr/README.md),
[security](SECURITY.md), [contributing](CONTRIBUTING.md).

## Conventions

- **Comments explain why**, and the best ones carry the incident that caused them. A fix
  without its reason invites the same bug back. Do not narrate what the code does.
- **One implementation per question.** REST and MCP call the same `Service` method; every price,
  route and tool name comes from `pricing.OPERATIONS`; discovery documents are generated from
  the same table. If you need "is this paid" or "what does this cost" somewhere new, import
  the existing answer. A second copy that agrees today is a disagreement later.
- **Text is interface.** Tool descriptions, field descriptions and error hints are what calling
  agents read to decide what to do. Make hints concrete ("pass `sheet`", not "check input").
- **Errors are typed.** Raise an `AimartError` subclass, never a bare exception, from anything a
  caller can trigger.
- Line length 100; ruff with many rule sets; mypy strict. `make fmt` before committing.
- Conventional Commits (`feat:`, `fix:`, `docs:`...): release-please builds the changelog.

## Money invariants

1. **verify -> work -> settle only on success.** REST settles only for HTTP < 400 (the x402
   middleware); MCP settles only when the tool result has `is_error=False` (`mcp_gate.py`). A
   failure must therefore always surface as >= 400 or `isError`, never as a 200 with an error.
2. **Paid means listed.** A paid route's path and a paid tool's name must match its
   `OPERATIONS` row exactly; a mismatch makes it silently free.
3. **Integer money.** Prices are strings like `"$0.01"`; `usd_to_atomic` converts exactly
   ("$0.01" -> 10000). No floats near money.
4. **Price floor $0.002.** Dexter rejects payments below about $0.00125 (Solana) / $0.00145
   (Base); fee-charging facilitators cost $0.001 (CDP) to ~$0.0022 (PayAI) per settlement;
   below the floor a call is unsettleable or loss-making ([economics](docs/economics.md)).
5. **Receive-only server.** Only `payTo` addresses in config. Never add a private key setting,
   never log a payment payload in full.
6. **Testnet by default.** Mainnet only by explicit owner configuration.
7. **Never quote what can only fail.** A paid request with an invalid body, form or tool
   arguments, or an unserved tool, is refused (400 / `isError` / free "Unknown tool") before
   any 402 or PaymentRequired. An empty or `{}` unpaid body, and an unpaid form without its
   file, stay price probes (catalogs replay them).
8. **An output nobody paid for does not stay.** Outputs stored during a paid call are
   provisional until settlement: committed when settled, deleted otherwise (error status,
   `isError`, failed settle, exception, or cancellation, which is a `BaseException`).
9. **Credit is set, held, charged.** What an order received is *set* to the total Moove reports,
   never added to. A price is held before the work and charged only on success, inside one
   transaction each. Nothing is credited that is not USDC on Base, or not signed by Moove or
   read from its API. What cannot be credited is marked for a person, and an unpaid order is
   deleted only after Moove answered that nobody paid it (`Credit._catch_up`).

## Quantum honesty contract

From `docs/specs/quantum-premium.md`, non-negotiable: every quantum result says it ran on a
**simulator** and names the device; ships an exact or standard **classical baseline** computed
in the same call with a comparable metric; and never claims speed-ups, "quantum advantage" or
security properties it does not have. ML-DSA-65 proves origin and integrity of a file, nothing
more; "tamper-proof via quantum kernels" is not a real technique and must not be implied.

## Testing rules

- **Assert on the wire.** Decode the base64 `PAYMENT-REQUIRED` header (or MCP
  `structuredContent`) and compare `amount`, `payTo`, `network`, `asset`, `resource`. A test that
  reads the settings object back proves only that the config agrees with itself.
- **Mutation-test money paths.** For every money test, break the code on purpose (rename the
  route, settle on error, return success from a failure) and confirm the test fails. A test
  that cannot fail when the bug is reintroduced is decoration.
- **Fields load-bearing for discovery but inert for function get omitted** by anyone reasoning
  from function. Bazaar `extensions`, `x-payment-info`, `resource.url`, server-card fields: each
  needs a test that fails when it is missing.
- **Fake the facilitator, not the middleware.** Build the real app with
  `create_app(settings, payments=Payments(settings, [fake]))`; the fake has a sync
  `get_supported()` and async `verify()`/`settle()` that count calls. Run lifespans with
  `async with app.router.lifespan_context(app):`.
- **`Settings(isolate_jobs=False)` in unit tests** (fast, coverage-visible). Keep a few tests
  that exercise the isolated child for real. Any script or test module that triggers isolated
  jobs as `__main__` needs an `if __name__ == "__main__":` guard: forkserver re-imports `__main__`.
- **Isolated-job tests assert the error type, not wall-clock time** (the forkserver's first
  start took over 15 s under load); memory-cap tests keep touching their allocation (macOS pages
  idle memory out before the poll sees it). Never give DuckDB ~1,500-level JSON in-process.
- **A test that encoded the bug is updated, never deleted or loosened**, with a comment saying
  what it asserted before and why that changed. Some such values look arbitrary and are not:
  `unit/test_convert.py::TestShaping::test_row_group_size` needs 5000 rows, not 2500, because
  without the `IN` join DuckDB's order-preserving COPY writes a final batch under about 3000
  rows as one group; the spill caps in `unit/test_fix_csv_memory.py` are the rest of the job
  cap, not the cap.
- A streamed paid upload needs `io.BytesIO` through the plain client with an explicit payment
  header (ASGITransport and x402's transport send one message). The shared fake GCS client is
  `tests/fixtures/money/fake_gcs.py`.
- No real network in default tests (`allow_private_urls=True` only to fetch from a local test
  server). Mark anything else `network` or `testnet`.
- **A test's id is the same every time it is collected, even twice in one process**:
  `make mutate` (mutmut) records ids in one pytest run and asks for them by name in the next.
  No time or randomness in a value pytest names (gzip `mtime=0`), and an `ids=` function or
  list gives plain characters, no backslash: pytest keeps the ids it made on the mark and
  escapes them again on the second collection, so ids carrying JSON's `\"` are "not found"
  (pytest exit 4) and mutmut quietly marks every mutant those tests cover "suspicious", untested.

## Security rules

- **Remote callers never name server paths.** `path` inputs exist only in local stdio mode;
  `output_path` likewise. Every caller-supplied filename goes through `safe_filename`.
- **SSRF guard stays at connect time** (`sources.GuardedBackend`): resolve, check every address
  with `ip_is_public`, connect to the checked address; re-check every redirect hop.
  `allow_private_urls` is for tests only.
- **DuckDB lockdown on every connection** (`engine/duck.connect`): `allowed_directories` limited
  to the job's own directories, `enable_external_access=false`, no extension autoload, no
  setting that names a host path (SQL can read every setting), then `lock_configuration=true`
  last. The query path runs exactly one SELECT with a row cap and an interrupt at the deadline;
  its inputs are hard links (or copies) in its own spill directory, the only one it may read.
- **Decompression is streamed against caps**; zips are checked from the central directory
  before inflating. Every parse of a caller's file, caller Parquet included (inspect, preview,
  query), runs in the forkserver child with a deadline and a memory cap. The cap is the parent's
  watchdog on RSS plus the job's files (on Cloud Run `/tmp` is RAM): never
  `RLIMIT_AS`/`RLIMIT_DATA`, as a Linux child starts at about 2 GB virtual. A child's unexpected
  exception is logged by type and frames only (never its text: `retention_policy()` says logs
  hold no file contents); the caller sees only its type.
- **No server path in a reply.** Every caller-visible message built from exception text goes
  through `errors.without_paths`.
- **No credential in a facilitator's words.** A refused verify's or settle's reason and message
  reach the payer (`PAYMENT-REQUIRED`'s `error`, `PAYMENT-RESPONSE`, the MCP result), with the rest
  of a settle answer (`payer`, `extra`, `extensions`, keys and values), and the SDK's HTTP client
  raises with the facilitator's body in its message. `redact.py` takes "Bearer <token>" (after a
  space, `%20` or `+`), anything shaped like a JWT (whole wherever it starts; cut by a length cap,
  where a word starts) and CDP's key ID (`keep_out`, from `CdpAuth`) out where facilitator text
  comes in: `_Answered.verify`/`settle` for every answer (each field but `transaction`) and
  exception, and `settle.py` before each 200-character cut (a key ID cut first is one it no longer
  knows: for that, CDP's unreadable verify answer is told by its status alone, still as a
  `FacilitatorResponseError`). `logs.py` redacts each value of every line before writing it as JSON,
  the SDK's own lines included (it logs a facilitator's EXTENSION-RESPONSES header as it came), all
  but `transaction`, `pending_transaction` and `second_transaction`. Reason codes come through as
  they were (the demand report counts them). A facilitator, or a proxy in front of it, that quoted
  the request it refused handed the payer this service's CDP JWT, valid about 120 s for that
  endpoint, settle's included (review 2026-12-13; `integration/test_fix_facilitator_credentials.py`,
  `unit/test_redact.py`, `unit/test_logs.py`). Known gaps: a transaction is passed on as it came, to
  the payer and to log lines, since both look it up on chain (a Solana signature can start as a JWT
  does); a JWT cut inside its header and glued to a letter or a digit (a colour code, a repr escape)
  keeps that piece of its header, which names the key ID but holds no signature; an id or a Solana
  address that starts a word with 'eyJ' (a few in a million) reads `[redacted]` in a log line or a
  receipt's `payer`; an exception type whose message is not built from its arguments would keep its
  text (none a facilitator client raises does).
- **Secrets**: never read, print or commit `.env*` (except `.env.example`), `.wallets/`,
  `.local/`, `*.pem`, `*.key`. Check a secret by length (`${#NAME}`), never by value. The server
  holds no private keys; a paying test wallet's key stays on the client side with the user.
- Report vulnerabilities per [SECURITY.md](SECURITY.md).

## Definition of done

- `make check` is green (lint, type, tests, coverage >= 90%).
- New behaviour has tests that assert values a real client receives, and money or security
  tests were shown to fail when the bug is reintroduced.
- Docs that describe the changed behaviour are updated in the same change (README tables,
  `docs/`, tool descriptions, `server.json` when prices or tools change).
- Payments, security or quantum changes were reviewed by the matching reviewer
  (`payments-reviewer`, `security-reviewer`, `quantum-honesty-reviewer`; see below).
- Nothing was committed, pushed, tagged, published or deployed without the owner asking.

## Bugs already paid for: do not reintroduce

From this repo and the owner's previous x402 project (x402 Mesh); each one shipped past a green
test suite.

- **The passing test that protects the bug.** A test used the one path the client would call as
  its example of an *unknown* path, and passed while every real request 404'd. Assert what a
  real consumer receives, not what the code contains.
- **"Deployed" is not a value.** A secret listed as deployed was an empty string in the
  container; payouts failed for two hours while the run was reported clean. Verify by
  decoding a live 402 (`make smoke`) and checking secrets by length.
- **Two fields called "tags".** A leaderboard filtered on `accepts[].extra.tag`, not the route's
  `tags` array, and also required `extra.asset`. Discovery fields that do nothing for function
  get dropped; pin them with tests (here: `bazaar_tag` -> `accepts[].extra.tag`).
- **Fee versus margin.** A flat settlement fee equal to the margin made every request net zero.
  Compare the fee to the margin, not to the payment; hence the $0.002 floor.
- **A truncated list is worse than no list.** A catalog query with `limit=100` returned an
  arbitrary slice and reported "rank 4 of 54" for rank 14 of 831. Paginate to the reported
  total, and fail rather than silently cap.
- **Two implementations of one question** disagreed (a readiness check versus the router) and
  hid an outage. Import the one answer; do not re-derive it.
- **State outlives its assumptions.** Records written on testnet kept routing traffic after the
  switch to mainnet. Anything keyed by network must check the network.
- **The error that says nothing.** On a failed paid retry the body is `{}`; the reason is in the
  `PAYMENT-REQUIRED` header. Clients and docs must read the header.
- **The "charge before capacity" bug does not exist.** The x402 middleware buffers the response
  and settles only below 400; a 503 `busy` cancels payment. Read the middleware before filing it.
- **Native parsers crash, not just raise.** DuckDB `read_json` segfaults on JSON nested ~21,600
  levels (a 50 KB file). Heavy jobs run in a forkserver child so a crash is one failed, unpaid
  call ([ADR 0005](docs/adr/0005-job-isolation-forkserver.md)).
- **BLAS thread pools do not survive fork.** On macOS (Accelerate) quantum kernel PCA segfaulted
  in a worker; BLAS is pinned to one thread before the forkserver starts (`engine/isolate.py`).
- **The SDK's MCP helpers target mcp 1.x.** `x402.mcp` imports the removed
  `mcp.server.fastmcp`; `payments/mcp_gate.py` implements the transport instead
  ([ADR 0002](docs/adr/0002-x402-v2-rest-middleware-and-mcp-extension.md)).
- **`sync_facilitator_on_start=False` means "never", not "later".** With that flag the SDK's
  FastAPI middleware never initializes the resource server (its lazy path is behind the same
  flag), so every paid request would fail. We keep the flag (a facilitator blip at cold start
  must not crash-loop the server) and initialize lazily ourselves in
  `Payments.ensure_initialized()`, called by `Payments.http_middleware()` before paid paths.
- **The forkserver re-imports `__main__`.** A script that triggers isolated jobs
  (`Settings(isolate_jobs=True)`, the default) without an `if __name__ == "__main__":` guard
  re-runs itself in the forkserver. Under pytest it works; in ad-hoc scripts, guard.
- **Text that promised more than the code did.** The published retention said "deleted 60
  minutes after creation" while the code only made artifacts unreachable; the README's decoded
  402 kept a `$0.01` amount after convert moved to `$0.02`; discovery summaries never mentioned
  PDFs or joins. Docs, samples and discovery text are interface: `tests/*/test_fix_docs_*.py`
  compare them with the wire and the code, so update both in one change.
- **The release that reverted a PR.** PRs #31 and #32 were merged 16 seconds apart, and
  release-please wrote the 0.1.2 release commit from `server.json` as it was before #32, plus
  the version bump. Nobody reads a release PR line by line, so merging it silently reverted
  #32 and the MCP Registry published 0.1.2 with the old x402 networks; the same race can undo a
  dependency or security bump in `uv.lock`. `scripts/check_release_diff.py` now runs in
  `release.yml` right after the release is created and fails the run, before anything is
  published, unless the merge changed only version numbers in release-please's files and only
  added to `CHANGELOG.md`. When it fails, the tag already exists: fix main and release again.
  Known gaps of the guard (review 2026-11-17, all low): in `pyproject.toml`, `server.json` and
  `__init__.py` a non-version line passes if its only change is the old version string becoming
  the new one (`uv.lock` is checked strictly); a file-mode change is missed when the same file's
  content also changes; a line holding the version twice would be blocked wrongly (no managed
  file has one today); a managed file turned into a symlink is reported with garbled lines,
  though it still fails.
- **Two callers of one script, one input short.** The synthetic smoke ran `smoke-flags.sh`
  without `AIMART_ENABLE_QUANTUM`, so it never required the quantum tools the deploy smoke did.
  A test now checks every workflow that calls it passes every input it reads.

Found by the engine unit suite (commit 0fea70d), each with a regression test:

- **JSON fast path accepted `[]` and `[{}, {}]`** and wrote a junk column instead of rejecting
  input with no fields (`engine/readers/jsonish.py`).
- **An SPSS/Stata/SAS variable that is missing in every row** crashed the conversion with a
  500 instead of producing an all-null column (`engine/readers/statistical.py`).
- **Integer `SUM()` is HUGEINT** (decimal128(38, 0) in Arrow) and rendered as a string; it is
  now a JSON number, kept as a string only beyond 2^53 where JSON readers lose digits
  (`engine/tabular.py`).
- **The query sandbox leaked the server's cwd.** DuckDB's default spill directory is
  `<cwd>/.tmp`, which it also adds to `allowed_directories`, readable via
  `current_setting()`. Queries now spill to a private throwaway directory; connections
  without one set `temp_directory = ''` (`engine/duck.py`, `engine/tabular.py`).
- **Short cp1252/Latin-1 files were misdetected as cp437/cp1250**, giving silent mojibake.
  cp1252 is preferred when its decoding reads as Latin text (`engine/text.py`).

Found by profiling CSV memory (a 200 MB CSV peaked at the 700 MB job cap; all of it DuckDB),
each pinned in `tests/unit/test_fix_csv_memory.py`:

- **The whole CSV as a VARCHAR table**, read through 256 MB of buffers (DuckDB's default is
  16 x `max_line_size`). Delimited text is now staged as zstd Parquet and `raw` is a view.
- **`IN (...)` with 5+ constants is a hash join** in DuckDB, one per occurrence: ~600 MB for a
  40-column file's null-token lists (the same join as in "No `IN (...)`" below). Use
  `infer._one_of`.
- **An ordered COPY on 2 threads holds every batch a faster thread finished early** (400-650 MB
  for 40 columns). CSV jobs run DuckDB on one thread; production has one vCPU anyway.
- **DuckDB's 1 GB limit sat above the 700 MB cap**, so a sort was killed before it could spill.
  `Limits.from_settings` holds DuckDB at the cap minus 300 MB and its spill files at the rest
  of the cap: the watchdog counts spill files with the job's memory (they are RAM on Cloud
  Run), so the two together never pass it.
- **The input outlived the read on that RAM disk**: the decompressed text, a copy of every
  upload and a UTF-8 copy stayed to the end of the job (777 MiB of files for a 446 MiB CSV,
  1.25 GiB with `sort_by`). `unwrap` hands the reader a file of the pipeline's own (a hard link
  to a file in the work directory, a copy of one elsewhere: a local caller's file is never
  linked), the UTF-8 version is renamed over it (`to_utf8(replace=True)`), and `convert_file`
  deletes it once the reader returns. The source, a caller's file or a stored artifact, is
  never deleted or written. That file keeps the caller's suffixes ('input.csv.gz', a zip
  member's 'unzipped.csv.zst'), and DuckDB inflates a '.gz' or '.zst' name unless told: the
  readers pass `compression` ('uncompressed', or 'gzip' for a checked gzip), or cp1252 text
  under such a name was a 422 (`unit/test_fix_csv_followup.py`).
- **A gzip of CSV/TSV is read by DuckDB where it lies** (`keep_gzip`, the format decided by
  `format_from_start` over the first KB it holds), and other text is transcoded from the
  stream, unless DuckDB would read it otherwise than Python: then it is unpacked, as d83c738
  unpacked every gzip. DuckDB 1.5 does not check a member's CRC or length (a truncated or
  corrupt file reads as far as it inflates) and refuses FTEXT, FHCRC, FCOMMENT and the zero
  padding Python skips, so `safety.gzip_chunks` lets it read only a member that both read the
  same way, and counts it against the 256 MB stream cap. Only one member: DuckDB 1.5.6 refills
  its 32 KiB input buffer as each member ends, and once a refill has read exactly to the end of
  the file the next refill reads nothing and it stops, dropping the members still in its
  buffer, with no error. A gzip of one member per CSV line lost its last 712 rows of 9,000, a
  200 for wrong data; such files also converted 2.7-3.5x slower than d83c738 unpacked them
  (`gzip_chunks` re-sliced its read buffer for every member, and DuckDB starts each member
  afresh on each of its two reads), and DuckDB refuses a later member's header of 32,760 bytes
  or more (`unit/test_fix_csv_followup_safety.py`, CS5 and CS1; `unit/test_fix_csv_followup.py`,
  CF2). What gzip, pigz, Python and pandas write is one member. Text that is not UTF-8 is
  transcoded from the stream only after that pass has counted all of it against the cap
  (`text.transcode`), and is not checked again: transcoding first capped only its input, and a
  gzip of cp1252 0x80 bytes ('€', three bytes of UTF-8) wrote 3x the cap before the job's
  watchdog stopped it, a 413 that blamed the job's memory where d83c738 refused the stream (CS2,
  and `integration/test_final_integrate_stream_cap.py`).
- **A dependency PR merged with its checks red.** On 2026-12-07 Dependabot's DuckDB 2.0.1 PR
  (#30: 1,237 tests failed; 2.0 removed `Relation.fetchone()`) and its runtime bundle (#75, which
  also rewrote `apify/requirements.txt`: the Actor's reviewed pins, Apify SDK 4.2.1 to 4.3.0, and
  with #30 and #45 DuckDB 2.0.1 and web3 8 under aimart-parquet 0.3.0) were merged red; the
  bundle shipped as 0.4.1, safe only because the service's lock still held DuckDB 1.5.6. And
  `duckdb>=1.5.6` had no upper bound, so a fresh `pip install` of any release got DuckDB 2.0 and
  failed every conversion. Now: `duckdb>=1.5.6,<2`, Dependabot ignores DuckDB majors, and
  `unit/test_dependency_bounds.py` holds all four places. DuckDB 2.x is a migration of the engine
  (every `.fetchone()` on a relation, the relation calls mypy flags), done by hand, never a bump.
  Never merge a PR whose checks are red. The Actor's pins move only by docs/apify.md's
  procedure: they are `apify/requirements.lock`, not `.txt`, because Dependabot's uv updates
  read every `.txt` and `.in` one folder below the root and kept proposing them (#82, #84,
  #85); CI's audit job checks them for known vulnerabilities instead.

## Bug classes guarded since the review of 6f99145

Each was a 200 for wrong data, a charge for nothing, or a bare 500. Paths are under `tests/`;
each test's docstring has the incident.

- **Charged for a link that dies, or for nothing.** An output over the whole artifact budget is
  a 413 before it is stored; eviction spares unsettled outputs, unexpired local ones and what a
  running call reads (`hold`; on GCS a join's second table evicted its first), and when room
  needs one of those, `put()` is a 503 `busy` that evicts nothing. Never add an eviction path that ignores `_provisional` or `_pins`. Withheld results
  delete their outputs (invariant 8). (`unit/test_fix_money_artifacts.py`,
  `{unit,integration}/test_fix_money_capacity.py`, `integration/test_fix_money_withheld.py`)
- **Quoting what cannot succeed** (invariant 7), and **capacity spent before the job slot** (the
  slot is taken before any download or upload copy; one input budget per call). Refused before the
  quote: undecodable or empty `content_base64`, inline bytes that cannot be Parquet sent to
  inspect, preview or query, URLs that can never be fetched, SQL that plainly is not one SELECT (by
  its first word and semicolons: it is parsed only in the job's child),
  forms past Starlette's limits or with an empty file part, MCP arguments a tool does not declare
  (but `filename`), an option value the reader of the input's format can never use (that format
  decided from the bytes, as the engine decides it: by the name alone an xlsx named data.csv
  with encoding 'auto' was refused, a lost sale). Also charged for and ignored, so refused: an
  upload form part the route does not declare, and a body field in a paid route's query string
  (`?output_format=csv` settled and returned no export; `integration/test_output_formats.py`).
  (`integration/test_fix_money_gate.py`, `integration/test_fix_money_upload_check.py`,
  `unit/test_fix_money_form_peek.py`, `unit/test_fix_money_service.py`,
  `integration/test_final_validate_*.py`, `integration/test_final_integrate_empty_upload.py`,
  `integration/test_final_integrate_mcp_unknown_args.py`,
  `integration/test_final_integrate_option_formats.py`,
  `integration/test_final_verify_option_bytes.py`,
  `integration/test_final_integrate_url_spaces.py`)
- **Host paths readable from SQL** through DuckDB settings. (`unit/test_fix_money_duck.py`)
- **Inflate errors that are not `OSError`.** zlib's 'invalid block type', zipfile's bad CRC, an
  encrypted or deflate64 member: each escaped `decompress_stream` or `extract_single_member`
  as the 500 that says retry. They are 422s (`safety._CORRUPT`). So is text a forced
  `encoding` does not fit (`text.undecodable`). `to_utf8` passes 'utf-8' unchecked to the CSV
  reader, whose DuckDB refuses such bytes itself; for the JSON reader it checks all of it
  (`check_forced`): its own decoding raised UnicodeDecodeError, and DuckDB's lenient NDJSON
  pass skipped a later line, a 200 for the rest (XA2).
  (`unit/test_final_integrate_corrupt_streams.py`, `unit/test_fix_csv_followup.py`)
- **Compressed bytes read as text.** `unwrap` removed one layer, and the next one's compressed
  bytes were read as cp1252 text: a zip of data.csv.gz, sent without `encoding`, was a 200 of
  10 garbage rows (d83c738 too), and xz named data.csv one of 128. It removes up to two layers
  of gzip, bz2 or zip, each to the same cap and checks as the first, and refuses a third and
  compression no reader reads (xz, zstd, lz4, 7z, rar), 415. bz2 is known by its block size and
  block magic: 'BZh' alone begins text too, and a CSV whose header began so was a 422.
  (`unit/test_fix_csv_followup.py`, XA1)
- **Numbers in the wrong convention** ('1.5' as 15 in an EU column, '1.234' as 1.234 in a
  semicolon file). Casts are gated on the style's own pattern (`_style_fit`; never `TRY_CAST` an
  unmatched value: DuckDB reads '1_000' as 1000), the convention is decided per column
  (`TypeInferrer._text_style`), then by the file's other number columns
  (`TypeInferrer._decimal_comma`), only when they agree (GPS columns ('54.565860') beside
  '1.093.086,46' make a mixed file) and one of them proves it: a value with a thousands group
  and a decimal separator ('1,234.5', '1.234,5'). Any one-sided evidence overrode the dialect
  (740ddae: '398.53' made a semicolon file's '16.469' kg 16.469), but versions '2.23', factors
  '0.95', coordinates, day.month dates and times are written the same, and a comma file's
  quoted choices '"2,4"' like '"12,5"': each read counts '43.445' or incomes '"238,308"' 1000x
  off where 07fa450 read them right (c5237d3's H.MM discount made it worse). Then by the
  dialect, as at 07fa450, and every ambiguous choice adds a
  note. (`unit/test_fix_infer_numbers.py`,
  `unit/test_roundtrip_property.py`, `unit/test_final_data_decimals.py`,
  `unit/test_final_integrate_decimal_vote.py`, `unit/test_final_verify_decimal_dialect.py`)
- **Offsets dropped, zones carried over.** DuckDB's TIMESTAMP cast drops offsets; its
  TIMESTAMPTZ cast carries a zone name ('09:00 EST') to later naive values in the same 2048-row
  vector. Zoned text is read only as TIMESTAMPTZ, in CASE branches no naive row takes
  (`_has_zone`, `_zoned_ts`, `_instant`). A time past year 9999 is an unknown range in inspect
  and a 422 in preview and query. (`unit/test_fix_infer_timestamps.py`, `unit/test_inspect.py`)
- **Zones misread by ICU.** ICU resolves an abbreviation through legacy Java IDs: 'BST' is
  Asia/Dhaka, 'MST' Phoenix (summer time in 1967), and a UK log came back with every summer
  instant five hours early, a 200 with no note. A zone is only an
  offset or `Z`, UTC with whole hours, an IANA name (US POSIX forms such as `EST5EDT`
  included), or a `ZONE_ABBREVIATIONS` entry (GMT, EST, MST, HST, JST), rewritten to its offset
  before the cast. BST, IST, CST, PST, CET and the like are counted rejects, or the column stays
  text, with the `unread_zone_note`. (`unit/test_final_data_zones.py`)
- **No `IN (...)` over constants in generated SQL.** DuckDB plans `IN` over five or more
  constants as a MARK hash join: 6-12 MB each, so a 100-row CSV with 30 date columns ran out of
  memory (a 500), and past one 122,880-row group rows were written out of source order. Use
  `infer._one_of` (`list_contains`). (`unit/test_final_data_wide_and_order.py`, whose EXPLAIN
  test fails on any join in a column expression)
- **`expected_schema` rewriting values.** Scale 0 is not "unset" (check `is None`), a decimal
  never rounds and a bool is only 0 or 1 (else a counted reject), a column declared string keeps
  its text, and `strict` counts values inference nulled. `count_if` is NULL, not 0, when no row
  gives it a value (a CSV that is only its header, a column nobody filled in): read it as
  `int(x or 0)`, or the schema is a 500. (`unit/test_fix_infer_schema.py`,
  `unit/test_fix_csv_followup.py`)
- **Readers losing values.** Nested keys that differ only by case (DuckDB matches STRUCT fields
  ignoring ASCII case and silently dropped every `K`) are renamed (`K_2`) with a warning, only
  where DuckDB reads a STRUCT: MAP keys and JSON text are data. `read_csv` skips exactly the blank
  lines the sniffer skipped. (`unit/test_fix_readers_json.py`,
  `integration/test_fix_readers_json_api.py`, `unit/test_fix_readers_delimited.py`)
- **Results and inputs outside DuckDB's `memory_limit`.** Rows are built by position, never
  through `to_pylist()` dicts (joins repeat names); long cells are cut inside DuckDB at any depth;
  results are read 256 rows at a time and refused over 64 MiB; preview batches are sized from the
  footer. Query inputs are `read_parquet` views checked against the Arrow scan's names and types
  (`_native_view`, `_widens`). The Arrow scan decodes whole row groups (3.3 GB for `count(*)` on
  a 260-byte dictionary bomb) and is kept only for INT96, decimals over 38 digits (DuckDB reads
  them as a wrong DOUBLE), UUID, INTERVAL and column chunks over 64 MiB. A non-Parquet table is a
  422. (`unit/test_fix_readers_tabular.py`, `unit/test_fix_readers_preview.py`,
  `integration/test_fix_readers_query.py`)
- **Hostile PDFs.** Glyphs and shapes are budgeted (100k a page, 2M a document), and so is the
  table search (it grows with the square of a page's line crossings); reference chains stop at
  32 hops (`PDFObjRef.resolve`, patched at import); metadata and page labels are never resolved;
  `pdf_pages` is clamped to the page count before iterating. (`unit/test_fix_pdf_reader.py`)
- **PDF tables read wrong.** The header is the row naming the most typed columns (the topmost of
  equals: "widest row" and "narrower than the body" both shipped bugs), and never a data row: a
  first row written like the body is data, the columns are `column_1`.. and a warning says to
  pass `header=true`. Lines above it are dropped and reported (a running title once a page,
  each line shown once); continuations are merged before the usable-table filter; a BOM or junk
  before `%PDF-` is still a PDF. A line atop a continuation page is dropped as a running title
  only on evidence that it is this table's: it says 'continued', it repeats the line dropped
  above page 1, or it names its page under a header row. It is body when it is a pending row or
  a section row (text in at most half the cells; see `_continuation`). A line that may be a new
  table's header (it names every typed column or fills more than half the cells) is a running
  title only when it repeats the line dropped above page 1: page labels ('P02', 'P5') and
  'Cont.' inside a header are column names. Anything else splits the page off ('found N
  tables'): a split is a reported partial result, a different table merged in is silent wrong
  data. The last one or two rows of a borderless table, alone on its last page, are read at the
  previous page's column edges and kept only when they look like body. A header of scale
  points ('Statement', '1', ..., '5') ends them (it was taken as a row), and so does another
  table's header, which keeps the rows above it. Below rows with no such header, three more
  rows holding values under two typed columns are a table alignment could not read, and the
  rows above may be its first: they are split off as a table of their own ('found N tables'),
  neither merged (a junk row) nor dropped (a84df39 lost 5 of 45 rows with no warning).
  (`unit/test_fix_pdf_reader.py`, `unit/test_fix_pdf_detect.py`,
  `unit/test_final_data_pdf.py`, `unit/test_final_data_pdf_next_page.py`,
  `unit/test_final_data_pdf_page_tops.py`, `unit/test_final_data_pdf_header_lines.py`,
  `unit/test_final_integrate_pdf_spill.py`, `unit/test_final_verify_pdf_spill.py`)
- **One job taking the instance down** (a 1.6 KB PDF reached 2 GB in 15 s): the RSS watchdog,
  the per-job temp directory (it holds a query's linked inputs: RAM on Cloud Run), and crash text
  kept out of responses. (`integration/test_isolate.py`) The cap counts the job's temporary
  files: a 1.5 MB gzip CSV wrote 500 MB into the work directory while RSS alone stayed under it.
  (`integration/test_final_isolate_disk.py`, `integration/test_final_integrate_stream_cap.py`)
  No input outlives its read: a gzip of UTF-8 CSV of one member is never unpacked, a
  non-UTF-8 text's UTF-8 version replaces its input, a second layer's compressed file is
  deleted once unpacked, and the caller's file or a stored artifact is never deleted or written
  (`unit/test_final_integrate_transcode_files.py`,
  `unit/test_fix_csv_memory.py`, `unit/test_final_isolate_service.py`).
- **Charged for a response nobody received.** Cloud Run's 120 s request timeout answered 504
  to paid calls the payment window lets run 300 s, and the x402 middleware settled one that
  finished afterwards; a caller that hung up was settled the same way. The timeout is the
  window (`deploy.yml`), and a paid REST response whose client is gone is a 499, unsettled.
  (`unit/test_final_verify_deploy_timeout.py`, `integration/test_final_verify_disconnect.py`)
- **A called workflow without its environment's secrets.** `release.yml` calls
  `deploy-modal.yml`, whose job runs in the `production` environment, but a called workflow
  sees that environment's secrets only when the caller passes them (by name, or `inherit`):
  release 0.1.0 deployed with an empty Modal token and stopped. Runs started by hand were
  fine, which hid it (`unit/test_modal_deploy.py`).
- **A host that passes no `raw_path`.** The ASGI spec makes it optional and Modal's web
  endpoints leave it out; x402's FastAPI middleware reads `request.scope["raw_path"]`
  unguarded, so on the first Modal deploy every request, /health included, was a 500
  (KeyError). uvicorn and httpx's test transport always send it. `ScopeDefaultsMiddleware`
  (outermost) rebuilds it from `path` and defaults a missing `query_string`
  (`integration/test_host_scope_defaults.py`: the app behind a host that drops every optional
  key, free and paid). Never read an optional scope key with `scope[...]`. It also serves the
  MCP endpoint at broken spellings of its address (`/mcp&quot`, which a directory's health check
  sent every 7.5 hours on 2026-12-06), setting `path` and `raw_path` to /mcp before anything
  reads them, so the payment gate is the same.
- **A mount that hid every wrong-method answer.** The MCP app was mounted at "/", which matches
  every path in full, so the router never got to its 405: a GET of a paid route, from a browser
  or a crawler, was the bare 404 of a page that does not exist (254 in a day, 2026-12-21). The
  app is the router's `default` now, and the 405 is typed, with `Allow` and where the API is
  described; `/v1/demand` stays a 404 to every method, told by the route that matched, not by
  the path's text ("$" also matches "/v1/demand%0A"). Keep `redirect_slashes` off: the SDK
  quotes "/v1/convert/", and a redirect is below 400, so a paid call would be settled for it.
  The mount had kept the router from redirecting, but for one spelling its pattern did not
  match: a paid "/v1/convert%0A/" was settled for a 307. The mount also turned a paid route
  declared too late into a 404; now it is served, and quoted without the body check, so
  declare it before the payment middleware is added (`integration/test_wrong_method.py`).
- **A setting pasted with a line break.** The first Modal deploy's `AIMART_PAY_TO_EVM` ended
  with CR LF (pasted from a phone message). Python's `$` also matches before a final newline,
  so an address ending in a bare line feed passed `Settings` and would have been named as a
  payee nobody can pay; `smoke-flags.sh` printed the break as a flag of its own. `Settings`
  now strips every value and matches addresses and prices with `fullmatch`; `smoke-flags.sh`
  and `modal-deploy.sh` trim their inputs, and the deploy says what is wrong with a Modal
  token pair (swapped, a whole command pasted, a proxy token) before it calls Modal, without
  printing either value (`unit/test_deploy_input_whitespace.py`,
  `unit/test_modal_deploy_inputs.py`). Use `fullmatch`, never `match` with `$`, for a validator.
- **A reservation billed around the clock.** On Modal a container is billed for every second
  it is up at the higher of its request and its use. `deploy/modal_app.py` first reserved
  Cloud Run's shape (`cpu=1.0`, `memory=2048`), $0.063 an hour awake; a public address is
  rarely idle, the $1 of card-less credit lasted a day and a half, and Modal disabled the
  workspace (every request: 404 "workspace is disabled"). It now requests a quarter core and
  512 MiB with a 2 GiB limit (`unit/test_modal_deploy.py` prices a month awake). A host's
  billing model is part of its shape: read it before copying another host's numbers.
- **One dead facilitator refused every paid call.** On 2026-11-12 the first mainnet default
  answered `GET /supported` with a 502 (a Cloudflare page); the SDK's `initialize()` stops at
  the first facilitator that raises, so `Payments.ensure_initialized()` failed as a whole
  though the second answered: every paid call a 503, the deploy's smoke test red. And a
  network no facilitator offered was a bare 500 on every paid route. `Payments._ask`
  now asks each facilitator itself (10 s each, at once), skips one that fails with a warning
  naming its URL and the error's type (never the message: the SDK puts the response body in
  it), and `_take_in` hands the SDK only those that answered (`_Answered`). A 402 quotes only
  networks some facilitator lists as x402 v2 'exact' (`Payments.served`, not `accepted`); none
  at all is the typed 503, asked again on the next request; a skipped one is asked again every
  `RETRY_SKIPPED_S`, in the background, never by a request that carries a payment. Never call
  the SDK's `initialize()` on the real clients, and never build a quote from `accepted` once
  initialized. A facilitator's kind does not shape the Base quote: the SDK builds it from its
  own asset table (EIP-3009 for USDC), so prefer facilitators that list Base without
  `assetTransferMethod` (`integration/test_fix_facilitator_init.py`,
  `integration/test_fix_mainnet_defaults.py`; ADR 0003's amendment has the survey).
- **A receipt without its amount.** The first paid calls on mainnet (2026-11-15) settled
  through xpay, whose settle response has no `amount` (optional in x402 v2); the service
  passed the receipt on as it came and `docs/examples/agent_pays.py` died on
  `settlement['amount']` after the payer was charged. The fake facilitator had always stated
  one. `_Answered.settle` now states the quoted amount on a successful 'exact' settlement
  that names none, and the example reads receipts through `settled_amount`
  (`integration/test_fix_receipt_amount.py`). A fake must be able to answer as tersely as the
  real thing: every optional field of a facilitator's answer is one it may leave out.
- **A settlement the SDK could not read.** The SDK's `HTTPFacilitatorClient` reads every
  `/settle` answer but an HTTP 200 its strict `SettleResponse` accepts as an error, and an
  error there is "not settled": a facilitator that had moved the money and then answered with
  the amount as a JSON number, without `network`, with the hash under `txHash`, or with a 201
  left the payer charged, with a 402 or `isError` and the output deleted (found in review on
  2026-11-16, not on mainnet: xpay's answers are schema-valid). `payments/settle.py` now reads
  the answer for every facilitator: any 2xx saying `"success": true` is a settlement, read
  leniently, unless something beside it says otherwise (an error, reason or message key, a
  `status`/`state` that is not a settled word, `ok`/`settled`/`isValid` not true);
  `"success": false` is a refusal; `success` present as anything no reader takes for a
  boolean (null, "failed", -1, an object) is unreadable, not settled; an answer with no
  `success` is a settlement only if it names a transaction id of the quoted network's shape
  (0x and 64 hex digits, not zero, on eip155; base58 on solana) and nothing that says
  otherwise, a `message` included, so that no facilitator can have work delivered by
  answering vaguely (review 2026-11-16, V1: `{"status": "reverted", "txHash": ...}`,
  `{"ok": false, ...}` and `{"transaction": "pending"}` had delivered unpaid work); a schema
  200 with `"success": true` beside an `errorReason` is still a settlement, as in the SDK, but
  logged at WARNING and its receipt drops the error; a non-2xx is not settled; nothing raises
  after a 2xx (the facilitator's amount is compared as digits, never `int()`). Each answer read
  outside the SDK's schema is one `aimart.payments.settle` line (URL, status, transaction;
  never the body), WARNING when read leniently and ERROR when unreadable: reconcile those
  against the chain. A successful 'exact' receipt names the quoted amount whatever the
  facilitator states (a WARNING when it states another), a failed settlement's receipt names
  the transaction the facilitator named (REST header and MCP `structuredContent`), and the
  access log's `payment_settled` is true only for a settlement that succeeded
  (`integration/test_fix_settle_answers.py`, `unit/test_fix_settle_reading.py`, whose last
  test fails when an SDK upgrade renames a private helper `LenientSettleClient` stands on;
  `integration/test_fix_settle_docs.py`). A `FakeFacilitator` returns SDK models and so can
  only answer in the SDK's schema: test a facilitator's wording with `kit.wire_facilitator`.
- **Quotes that waited for facilitators they did not need.** On 2026-12-30, 12 of the live
  service's 3,755 quotes took 10 s and 218 others 0.4 s or more, against 0.085 s for the rest:
  while a facilitator is skipped, one quote every `RETRY_SKIPPED_S` asked them all again and
  waited for the slowest, though CDP, which serves Base, had answered. The round now runs in
  the background (`Payments._start_round`): the quote that starts it is answered from what is
  known, and the next one takes its answers in (`_take_in`). A payment does neither while
  somebody is known to serve: the quote it answers is often the one that started the round, and
  a Solana quote names its facilitator's fee payer. A quote waits only in the cases `_must_wait`
  names. Work left behind a request may stop with it: Cloud Run gives a container its CPU only
  while a request is in flight, so a round that outlasted its own deadline says nothing about
  the facilitators, and one quote waits for the round that repeats it. Only one, and once per
  cool-down: when each quote waited until a round ended well, callers that give up after 5 s cut
  every one of them short, and none got a price. A test that counts who was asked waits for the
  round first (`kit.round_over`): straight after the quote nobody has been asked yet, however
  wrong the code. Assert "while the round runs" on the round, never on a stopwatch
  (`integration/test_fix_quotes_do_not_wait.py`).

Known gaps: ISO date formats accept 1-digit years ('1/2/3' becomes 0001-02-03); JSON timestamps
that all carry offsets become naive UTC with no note. A semicolon file whose only evidence of
a decimal point has no thousands group ('398.53' prices) reads its '16.469' kg as 16469, and a
tab file whose EU amounts ('96.076,50') sit beside H.MM times ('6.48') reads counts '43.445' as
43.445: the dialect's reading, as at 07fa450, with the note that says it was assumed (the same
evidence also comes from versions and times, which made right counts wrong). An
MCP tool call whose HTTP client disconnected once it had begun is still settled when it succeeds:
the gate has no view of the connection (REST checks it before settling; a call that still waits
for its place is dropped on both). In PDFs, a different table after a table's
last row on a continuation page is appended to it (strict xfail
`unit/test_final_data_pdf_next_page.py::test_a_different_table_after_the_last_row_is_not_appended`:
its only sign, a row naming every typed column, is also what a first suppressed row such as
'Area5', 'x', 'x' looks like), and a short one-cell title above a numeric header printed atop
every page is taken as the header, the numeric header then a data row on each page (123 rows for
120; at 07fa450 too). A page whose table text alignment cannot read (its first column wraps, as
long survey statements do) is not converted, and no warning names it (07fa450 too). A bz2 or zip
of text that is not UTF-8 is unpacked, and its UTF-8 version written beside the unpacked text
before replacing it: 230 MiB of cp1252 orders peaked at 574-664 MiB of the 700 MB job cap on
macOS, as at d83c738 (deploy/README.md), likely a 413 on Linux, whose RSS counts the
forkserver's shared pages; transcoding from the bz2 or zip stream, as from a gzip, would drop
the unpacked text. A gzip of more than one member (concatenated, appended to a row at a time,
bgzip's blocks) is unpacked too, as at d83c738, so it holds the unpacked text while it is read,
as a bz2 does; a file compressed twice also holds its second layer while that is unpacked.
A convert input that starts with xz, zstd, lz4, 7z or rar magic, or is compressed three times
over, can only fail (415, unpaid), yet it is still quoted: `Service.check_options` decides the
options alone. The first KB that FormPeek or a decoded `content_base64` already holds would let
`safety.unread_compression` refuse the magic-byte cases before the quote; a third layer cannot
be known before inflating. Before upgrading DuckDB past 1.5.6, run
`unit/test_fix_csv_followup_safety.py::test_duckdb_drops_the_members_left_when_a_refill_reads_to_the_end`:
if it fails, the multi-member gzip data loss may be fixed, but re-check with many random member
layouts before letting DuckDB read a gzip of more than one member again. Capacity numbers in
`deploy/README.md` are macOS measurements; re-measure on Linux/Cloud Run before raising caps.
xpay has verified and settled this service's EIP-3009 payloads on mainnet without a key
(two paid conversions on 2026-11-15, each 0.02 USDC, transactions 0xf8415eae… and
0xb0865212…). CDP, first for Base since 0.2.0, settled one paid call to each REST route on
2026-11-27, paid from an AgentCash wallet (convert 0x132ffe60…, inspect 0x880452a6…, preview
0x6edb1003…, query 0x34ffbe7b…; four different Coinbase relayer addresses submitted them), and
CDP's merchant discovery list then held all four routes. Primer, the fallback, and paid MCP
calls have not been exercised with real money yet. Primer's real answer to `/settle` has never
been seen: the
lenient reading (`payments/settle.py`) is built from the x402 v2 schema and from the variants
a review imagined, not from a capture, so capture one Primer settlement (status and body) and
add it to `integration/test_fix_settle_answers.py` before relying on Primer. A facilitator
that answers `"success": false` with a pending reason and a transaction id (a transfer
submitted but not yet confirmed) is read as a refusal: the SDK asks it once more when the
reason is exactly `settlement_pending`, and if it is still pending, or the reason is worded
otherwise, the caller gets a 402 or `isError` and no result. The receipt and an
`aimart.payments.settle` WARNING line name the transaction, yet the transfer may still land
and nothing here follows it up: reconcile that line against the chain and refund by hand. The
same holds for a non-2xx whose JSON says `"success": false` (CDP's HTTP 400
`X402SettlePaymentRejection`, `settlement_pending` included): until 2026-11-26 it was raised,
which skipped the SDK's retry and lost the transaction from both the receipt and the log
(`integration/test_fix_cdp_settle_failures.py`); and when that retry raises, or refuses naming
no transaction or another one, the receipt keeps the pending transaction
(`_Answered._still_pending`), since that is the one that may land. CDP known gaps (review
2026-11-26, low): a verify that hangs at CDP and then falls through to xpay adds a third
`facilitator_timeout_s`, and so does the SDK's one retry of a pending settlement, so the worst
paid call is about 170 s against Modal's 150 s (needs CDP to be slow twice while the call is
near every other limit; at most one $0.02 call charged and not delivered, and beyond 150 s the
payer gets Modal's 303 and no receipt); a 401, 403 or
402 from CDP drops it until the next deploy, and with one container kept running that is until
the owner runs Deploy to Modal (the selftest cannot see the 402, which only settle returns, so
a deploy before the payment method is added loses the first CDP-verified Base call again); only
CDP is rested after a failed settle: xpay, first when CDP is not, keeps Base after one (a
settle-only xpay outage fails every Base call meanwhile), because resting it would hand Base to
Primer before a Primer settlement has been captured (above); the deploy's selftest passes when
CDP is unreachable or its `/supported` does not list Base (only `CDP accepted the key; it lists
...` proves the key);
`deploy-modal.yml` deploys `github.sha`, not release-please's release commit, so merge a release
PR alone; whether CDP answers success again to a second settle of an already settled payload
(two concurrent calls carrying one signed payment) is unverified; and an MCP 402 carries no
`bazaar` declaration (`payments/mcp_gate.py`), so MCP sales settled by CDP list nothing (CDP's
discovery documents only `http` resources today; the SDK's `declare_mcp_discovery_extension`
would add one). Whether CDP really indexes after a settlement is closed source: confirm the
first listing as `deploy/README.md` step 6 says. A
facilitator
that takes longer than `facilitator_timeout_s` (20 s) to answer `/settle` leaves the outcome
unknown: the call is answered as failed and unsettled, yet the transfer may still complete
(the bound keeps the call inside Modal's 150 s, where the alternative was a cut connection
with the same doubt); read `duration_ms` in the access log at the first paid calls.
The lenient settle reading recognises refusals by key names and words (`payments/settle.py`:
`FAULT_WORDS`, `STATE_KEYS`, `FLAG_KEYS`, `WORDING_KEYS`); a refusal worded with none of them
beside a well-formed transaction id and no `success` (say `{"outcome": "rejected",
"txHash": "0x…"}`) would still be read as a settlement, so capture a real answer before
trusting a new facilitator. The access log's `payment_settled` reads only the REST
`PAYMENT-RESPONSE` header, so every paid MCP call is logged `/mcp 200 payment_settled=false`,
settled or not (review 2026-11-16, low): count MCP revenue from the `payment settled` line,
not the access log. A settled answer whose `extensions` nest about 300 levels deep makes the
MCP response fail (ExceptionGroup at the client) after the settlement while REST delivers
(review 2026-11-16, low; the SDK's own client does the same): the payer is charged and gets
`isError`; no real facilitator is known to send that.
Known gaps of convert's `output_format` (design review 2026-11-28; none paid for yet): an
export's stored id (in its manifest) passed to inspect, preview or query is quoted and verified
before its 422, unpaid, like an expired id (invariant 7's class). Export caps are checked after
the verify, as the row count is not known before the quote, and a COPY can write past 64 MB
before its check (the job's memory cap bounds it). Exports are kept until they expire, so a
convert may now store up to 64 MB more and Modal's 1 GiB answers 503 `busy` sooner. `_publish`
still copies, hashes and uploads both files on the event loop, outside the 150 s sum of
`tests/unit/test_modal_deploy.py`: measure a 64 MB export's publish on Modal, and xlsx at 500,000
cells (3 s on a laptop core; Modal reserves a quarter of one) before release, and lower
`AIMART_MAX_EXPORT_XLSX_CELLS` through `RUNTIME_ENV` if it takes over 20 s; moving `put` to a
worker thread needs a store lock. xlsx and Markdown keep less than the Parquet: times to the
millisecond, instants as UTC wall time, text cut at 32,767 characters, '' an empty cell like
null, and a Markdown export is a cut view. CSV is not formula-escaped (a note counts the cells).
A rollback to 0.2.0 cannot read an export's record: only an export's meta.json has `media_type`
(a Parquet's is written as 0.2.0 wrote it), so its link is a 404 after one, an hour at most.
From the review of 2026-11-30: DuckDB plans a CASE per column in time growing with the square
of the column count, and csv still writes a timestamp or time column's text with one (4,000
timestamp columns: 1.8 s on a laptop core; the aggregate pass and json's nulls no longer do,
see `_AGGREGATES_PER_SELECT`), and converting a CSV of 1,000 columns already takes 17.5 s,
on main too, which leaves its export less of the 60 s. Markdown cells (preview, query and
export) are not neutralized for GFM autolink literals: a bare URL, a 'www.' name or an e-mail
address still renders as a link, and bidi controls (U+202A-U+202E, U+2066-U+2069) pass
through; `markdown_cell` and the guide say so.
Known gaps of the demand report kept on the Volume (0.4.0): during a deploy two containers
overlap on one Volume and the last to save wins, so what the old one counted in its last
seconds can be lost (its `demand_signal` log lines keep it); its final save relies on Modal
running the ASGI lifespan's shutdown and committing the Volume after it, which no test here can
show. Only the refusals decided before the quote are counted: a form part or field that
FormPeek did not see (after the first 1 MiB), refused by the route after the verify, is not, and
neither is anything on a deployment without payments, where those checks do not run.
`refused_values` is keyed by field, so preview's and query's `format` share one key (the
`demand_signal` line names the surface). `retention_policy()['logs']`, the published one-line
summary, does not mention demand signals (it never did); `docs/privacy.md` lists them. The state
file has a format version: a release that changes it makes an older one start the report afresh
after a rollback, and overwrite the file. `output_formats` counts every conversion that ran,
paid or not: one whose settlement then failed, or whose caller left, is counted too (the script,
deploy/README.md and privacy.md say so); counting where the payment layer commits a call's
outputs would count only sales.
Known gaps of `WholeBodyMiddleware`: a burst of paid calls whose turn takes over 30 s to come is
served in part, the rest told to retry (503 `busy`, not charged): of 14 converts of 10 s at once, 8.
Of over 32 honest uploads that each need more than a second, the slowest are told the same. Any
unpaid body over 256 KB needs a place too, for its quote.
Known gaps of `payments` (0.5.0, counted from that deploy on): a paying agent's first, unpaid
request is a quote, so each payment is counted twice (`quoted`, then what became of it), and
an agent that pays without asking first is not (the script says so). On REST a reason is read
from the SDK's answer: a facilitator that refuses in words, not a code, is "(other)", as is an
exception outside `_Answered`; `not charged` gives REST's HTTP status (`http_404`), or
`internal_error` for a crash, and MCP's error code. `interrupted` is a cancellation (the caller
left), which can come during a settlement: whether money moved then is on the chain alone, as
the logs hold no receipt for it. A rollback to 0.4.x drops the table at its next save (`_Saved`
ignores unknown keys). A request refused before the payment layer sees it (the body limit's
413, the rate limit's 429) is not counted here, nor an unpaid one refused before its quote:
the other signals count what those were refused for. Nor is a paid path with a slash at its end:
the SDK quotes "/v1/convert/" and verifies a payment for it, but no route takes it, so it ends
in an unsettled 404 (or, before the first real paid path starts the payment layer, in the SDK's
500); on 2026-12-21 only our own smoke test asked for one. What `WholeBodyMiddleware` refuses
is counted with its code (`busy`, `timeout`, `client_disconnected`), but for a paid MCP message
over 256 KB that gets no place: nobody has read it, so nobody knows that it pays. The SDK
answers a v1 payment sent as PAYMENT-SIGNATURE with a 500 (it fails to read it), counted as
`refused: x402_v1`. Accepted
by design: a number of at most 4 digits is kept in a reason (`erc3009`, `permit2_2612` need it;
so a $0.002 or $0.005 price, 2000 or 5000 units, can be), as is an address cut into words of at
most 5 hex digits, which only a facilitator could write. A saved surface is checked on load for
its shape and an unbroken run of 12 hex digits only (`_surface`): a hand-edited `state.json`
could keep a base58 key, or a cut address, in one (review 2026-12-13).
The docs read from main (SKILL.md, the recipes, README) are live at merge: merge, release and
deploy together. Already broken before it, and filed apart: verify with `artifact_id` compares
the stored record, not the bytes, though README, the guide, `verify_provenance` and `VerifyBody`
say it re-checks the hash; the download route ignores the filename in its URL; a caller's
Parquet with a negative interval is an untyped 500 (`writer.py`); a forced `options.format` that
reads 0 rows says nothing.
(The 422 for a time past 9999 in preview and query and the 413 for
`read_csv` running out of memory are tested in `integration/test_final_isolate_gaps.py`;
DuckDB's `memory_limit` no longer sits above the job cap, `unit/test_fix_csv_memory.py`.)
Closed 2026-11-21: the hosted service used to stop 60 s after its last request, so an output
that expired while it was stopped stayed on the Volume until the next start (12 to 16 h on a
quiet day). One container is now kept running (`MIN_CONTAINERS` in `deploy/modal_app.py`), so
the sweep runs about once a minute; `docs/privacy.md` says so, and a test ties the two.

## Agent tooling

> Pending install: the Claude Code files below are staged in `proposed-agent-config/` for the
> owner's review (see its README) and are not active yet. Delete this note once installed.

- Skills (`.claude/skills/<name>/SKILL.md`, plain-markdown checklists any agent can follow):
  `add-input-format`, `add-paid-operation`, `release-and-deploy`, `verify-payments`.
- Reviewer subagents (`.claude/agents/`): `payments-reviewer`, `security-reviewer`,
  `quantum-honesty-reviewer`. Other agents: use their files as review checklists.
- Hooks (`.claude/settings.json`): a Bash guard that blocks secret printing, real-money spends
  and destructive commands; ruff fix + format after every Python edit.
- `.mcp.json`: this repo's own free stdio MCP server, for dogfooding.

**Real money:** any script that can spend mainnet USDC must refuse unless
`AIMART_MAINNET_CONFIRM` is the exact sentence `I_UNDERSTAND_THIS_SPENDS_REAL_USDC` (`--dry-run`
exempt). Only a human types it. An agent prepares the command and hands it to the user.
