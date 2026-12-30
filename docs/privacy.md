# What happens to your data

Every AI-agent buyer we asked raised data handling before price. These are facts about the code,
not aspirations. The same summary is served live at `GET /` and `GET /pricing` (`data_retention`)
and in `GET /llms.txt`, generated from the deployment's settings.

| data | what happens | where in the code |
|---|---|---|
| **Inputs** (URL downloads, base64 content, uploads) | Written to a per-call work directory, created once the call holds a job slot and deleted when the call finishes, whether it succeeds or fails. While a request arrives, paid for or not, its body is held in memory, or past 64 KB in an unnamed temporary file, which is gone once the service has read it or refused the request. An upload is then held by the web framework in the same way (past 1 MiB in such a file) and copied into that directory. The isolated job's own temporary files (a query's links to its inputs, spill files) are in a per-job directory that is deleted when the job ends, even when it was killed at its deadline or memory cap. | `Service._job()`, `Service._workdir()` and the `finally: shutil.rmtree(...)` in every operation in `src/aimart_parquet/service.py`, where `Service.convert_upload` copies uploads; `WholeBodyMiddleware` in `api/middleware.py`; `run_isolated` in `engine/isolate.py` |
| **Outputs** (converted Parquet, its CSV, JSON, NDJSON or Excel export when a convert asks for one with `output_format`, quantum outputs) | Kept as an artifact so you can query or download it. At the TTL (`AIMART_ARTIFACT_TTL_S`, default 3600 s = 60 minutes) it becomes **unreachable**: every lookup checks the expiry, and download links (HMAC-signed, or Cloud Storage V4 signed URLs) expire with it. A convert's export is an artifact of its own that becomes unreachable the same second as its Parquet; a Markdown export is returned in the response and never stored. Deletion follows later (see below). An output of a paid call that is not settled (the call failed, settlement failed, or the client went away) is deleted at once, an export with its Parquet. | the TTL checks, `maybe_sweep` and the bucket-listing sweep in `artifacts.py`; `_sweeper` in `api/app.py`; `discard_withheld`, called from `payments/__init__.py` and `payments/mcp_gate.py`; `deploy/setup-gcp.sh` lifecycle rule |
| **Download links** | HMAC-signed (with Cloud Storage, V4 signed URLs) and expire with the artifact. | `artifacts.py` (`sign`, `verify`; `GcsArtifactStore` for signed URLs) |
| **Logs** | Request method, path, status and duration. Demand signals record only: a rejected file's *extension*; the *names*, never the values, of the arguments, body fields, form parts or query parameters a paid call was refused for before its price was quoted (at most 10 a call; a name longer than 40 characters or with other characters than letters, digits, `_`, `.` and `-` is recorded as "(other)", and so is a name that is a credit key); the value of a refused format field (`output_format`, `options.format`, or preview's and query's `format`), lowercased, and only when it is at most 20 letters, digits or `_.+-` (else "(other)"); the export format each conversion that ran chose, paid or not ("parquet" for none); what became of each call to a paid feature (asked the price, paid, refused, not charged, its payment failed), with the reason only as a short code from the payment service or the service itself (such as `insufficient_funds`): a reason in words, or one holding a long number, a long word or a run of hex digits (the shape of an amount, a key, an address or a transaction), is recorded as "(other)", and the payment itself and the paying wallet are never recorded; and the text an agent chooses to send via `request_capability`, with any credit key in it taken out. File contents are never logged. When a job fails with an unexpected error (a bug, not a refusal), the log records the error's type and where in the code it was raised (file, line, function), never its text, which could quote a column name or value; the caller sees only the type. | `api/middleware.py` (`AccessLogMiddleware`), `demand.py`, `run_isolated` and `_where` in `engine/isolate.py` |
| **Demand report** | The demand signals above, counted, and the latest 200 `request_capability` texts, kept in one file so that a restart or a deploy keeps them: on the hosted service `.demand/state.json` on its storage volume (the folder `AIMART_DEMAND_STATE_DIR` names; where it is unset, the report stays in memory and ends with the instance). A request's text is deleted 30 days after it was sent, by the running service: while a deployment is stopped, or rolled back to a release older than 0.4.0, nothing deletes it, and it is deleted when 0.4.0 or later starts again. The counts hold only names, format values and payment outcome codes, and are kept. Only the operator reads it: `GET /v1/demand` answers only with the admin token (`AIMART_ADMIN_TOKEN`; 404 otherwise, and off when unset). | `DemandSignals` in `demand.py` (`flush`, `_prune`), `demand_state_dir` in `config.py`, `demand_report` in `api/app.py` |
| **Prepaid credit** (only where a deployment sells it; the hosted service does not) | For as long as the seller keeps its books: a SHA-256 of the credit key, never the key; each payment's amount, times, Moove link and, where Moove sent one, transaction id; and each charge's amount, time and tool. Moove's signed messages about payments are deleted 90 days after they are used, and an order nobody paid two days after its link closes, once Moove has said that nobody did. Never your data, or what a call was about. When a payment needs the seller, the log names its order and its Moove link. | `credit/ledger.py`, `credit/service.py` |
| **Training** | Never. The service runs no model on your data. | — |
| **Third parties** | The payment facilitator sees the x402 payment, never your data. URLs you pass are fetched from the hosts you name. Where prepaid credit is sold, Moove takes the payment on its own site and never gets the credit key or your data. | `payments/`, `sources.py`, `credit/moove.py` |
| **Local mode** | `aimart-parquet mcp` runs on your machine and never sends files anywhere. | `cli.py` |

## When outputs are deleted

- **While the service runs, within about a minute of the TTL.** A cleanup sweep runs when the
  service starts, and then at most once a minute while it runs. It deletes expired artifacts
  from local disk and, on Google Cloud Storage deployments, their stored copies.
- **The hosted service** (on Modal) keeps one copy running at all times, so the cleanup runs
  about once a minute and an output is normally deleted within a minute or two of becoming
  unreachable. Outputs are kept on a storage volume that outlives any one copy, so that an
  `artifact_id` and its download link work for their full 60 minutes. Modal sometimes replaces
  the running copy (a redeploy, or a machine it reclaims); an output that expires in that gap
  is deleted as soon as the next copy starts, normally within a minute. This is how the service
  is run, not a guarantee: if Modal stops it for longer (an outage, or the month's budget
  running out), deletion waits for the next start. Until 21 November 2026 the service stopped
  when idle, and an output that expired on a quiet day could stay stored for up to about 16
  hours.
- **Local disk** on Cloud Run is the instance's memory (`/tmp`), wiped when the instance stops.
- **Worst case, about a day** (Cloud Storage only). A copy whose local record was lost when an
  instance restarted is found by a sweep of the bucket listing (at most every 6 hours, while the
  service has traffic) or, at the latest, by the bucket's 1-day lifecycle rule. Cloud Storage
  applies lifecycle rules asynchronously, so that last deletion can come some hours after the
  copy turns one day old.

## What we do not claim

Things we do **not** claim: we do not offer a data processing agreement, regional data
residency, or certifications today. Do not send data your own obligations forbid sharing with a
third-party processor; use the free local mode instead, which processes everything on your machine.

Artifacts are reachable by anyone holding their unguessable `artifact_id` (144 random bits) or
signed link until they expire. Treat both like temporary passwords.
