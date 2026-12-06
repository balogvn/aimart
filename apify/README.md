# AImart Parquet: messy files to clean Parquet, plus SQL

**AImart Parquet** turns messy data files into **clean, typed Parquet** and, if you ask, answers a
**read-only SQL query** over each file. Give it links to CSV, Excel, SPSS, Stata, SAS or JSON
files, or tables in digital PDFs; get back one Parquet file per input, a report of every column's
type, nulls and rejected values, and your query's rows. Want the cleaned table as **CSV, JSON,
Excel or Markdown** too? Pick it in **Also return the table as**: same price.

It is built for **AI agents and data pipelines**: a 100,000-row CSV of 4.2 MB became 0.6 MB of
typed Parquet, and its schema digest is about 59 tokens where reading the CSV is about a
million. It is the same engine as the open-source
[`aimart-parquet`](https://github.com/balogvn/aimart) package and the hosted x402 service.

## What can it convert?

| input | details |
|---|---|
| CSV / TSV | delimiter, header, encoding (UTF-8, UTF-16, cp1252, Latin-1...) and number style (`1,234.5` or `1.234,5`) detected |
| JSON / NDJSON | arrays of records, a records path inside a document (`data.items`), nested objects kept or flattened |
| Excel | xlsx, xls, ods; pick a sheet by name or number |
| SPSS, Stata, SAS | sav, zsav, por, dta, sas7bdat, xpt; variable and value labels kept |
| PDF | tables in digital (not scanned) PDFs, across pages |
| Parquet | column names normalized, text columns re-typed, schema validated |

Inputs may be gzip, bz2 or zip compressed. Text columns become integers, decimals, booleans,
dates and timestamps when every value fits; the report says what was inferred and shows up to
three values that did not fit.

## The cleaned table as CSV, JSON, Excel or Markdown

Every input is converted to Parquet. Set **Also return the table as** (`outputFormat`) and each
converted file also comes back in that format, **at the same price**: the `file-converted`
event covers both, nothing else is charged.

| `outputFormat` | what you get | written as |
|---|---|---|
| `parquet` (default) | the Parquet file only | |
| `csv` | a `.csv` file and its download link | a header row, UTF-8 without a BOM; a null is an empty field. Values are exact and never rewritten: cells a spreadsheet might run as formulas (starting with `=`, `+`, `-` or `@`) are counted in `export.notes`, so ask for `xlsx` to open the table in Excel |
| `json` | a `.json` file and its download link | one array of row objects, strict JSON |
| `ndjson`, `jsonl` | a `.ndjson` or `.jsonl` file and its download link | one object per line (the same bytes under either name) |
| `xlsx` | an Excel workbook and its download link | one sheet, `data`, with a header row; **every text cell is stored as text, never as a formula**, whatever it starts with |
| `markdown` | the table itself, in the item's `export.text` (nothing is stored) | the first rows, up to 500 rows and 64 KiB, cells cut at 2,000 characters; `export.truncated` is `true` when rows were left out |

The item's `export` holds the format, the row count, the file's link (`export.url`) and its size,
and `export.notes`, which says what the format writes differently from the Parquet: in JSON, NaN
and infinity are `null` and integers past ±(2^53 − 1) are text; in Excel, numbers of more than 15
digits and dates outside 1900-9999 are text and an instant is its UTC wall time. SPSS, Stata and
SAS labels stay in the Parquet; set `value_labels` to `both` or `apply` in **Conversion options**
to export the label text. The export files are also listed under **Storage > Key-value store**
(keys starting with `export-`). The SQL query always runs over the Parquet.

An export that cannot be written fails its input, which is **not charged**, and nothing of it
is kept: an Excel export over 500,000 cells (or Excel's 1,048,575 rows or 16,384 columns), any
export file over 64 MB, or a Markdown table whose first row alone is over 64 KiB. The error's
hint says what to do (ask for csv or ndjson, or no export).

## How to use it

1. Put one or more **public links** in **File links** (a pre-signed S3 or Google Cloud Storage
   link works), or paste small files as base64 in **Inline files**.
2. Optionally set **Conversion options** (e.g. `{"sheet": "2025", "sort_by": ["date"]}`),
   **Also return the table as** (CSV, JSON, Excel or Markdown) and a **SQL query** over the
   table `data`.
3. Run it. Each input gets one row in the **Output** tab: its Parquet download link, its export,
   row count, column types and the query result, or the error and what to do about it.

### Input example

```json
{
    "urls": ["https://raw.githubusercontent.com/balogvn/aimart/main/docs/examples/sales.csv"],
    "sql": "SELECT region, sum(units * unit_price) AS revenue FROM data GROUP BY region ORDER BY revenue DESC"
}
```

### Output example

One dataset item per input (the full `report` is shortened here):

```json
{
    "index": 1,
    "input": "https://raw.githubusercontent.com/balogvn/aimart/main/docs/examples/sales.csv",
    "status": "converted",
    "fileName": "sales.parquet",
    "parquetKey": "parquet-001-sales.parquet",
    "parquetUrl": "https://api.apify.com/v2/key-value-stores/<storeId>/records/parquet-001-sales.parquet?signature=<signature>",
    "sizeBytes": 1022,
    "sourceFormat": "csv",
    "rows": 6,
    "columns": [
        {"name": "order_id", "type": "int64"},
        {"name": "order_date", "type": "date32[day]"},
        {"name": "region", "type": "string"},
        {"name": "units", "type": "int64"},
        {"name": "unit_price", "type": "double"}
    ],
    "warnings": [],
    "report": {"source_format": "csv", "encoding": "utf-8", "delimiter": ",", "rows": 6, "columns": ["..."]},
    "sql": "SELECT region, sum(units * unit_price) AS revenue FROM data GROUP BY region ORDER BY revenue DESC",
    "query": {
        "columns": ["region", "revenue"],
        "types": ["string", "double"],
        "rows": [["North", 551.88], ["South", 282.41999999999996], ["West", 245.0], ["East", 139.92999999999998]],
        "row_count": 4,
        "truncated": false
    },
    "charged": ["file-converted", "query-run"]
}
```

With `"outputFormat": "xlsx"` the item also carries the export, for the same single
`file-converted` charge:

```json
{
    "export": {
        "format": "xlsx",
        "fileName": "sales.xlsx",
        "mediaType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "rows": 6,
        "sizeBytes": 5096,
        "sha256": "<sha256 of the file>",
        "key": "export-001-sales.xlsx",
        "url": "https://api.apify.com/v2/key-value-stores/<storeId>/records/export-001-sales.xlsx?signature=<signature>",
        "notes": []
    },
    "charged": ["file-converted"]
}
```

and with `"outputFormat": "markdown"` the table itself:

```json
{
    "export": {
        "format": "markdown",
        "mediaType": "text/markdown; charset=utf-8",
        "rows": 6,
        "text": "| order_id | order_date | region | units | unit_price |\n|---|---|---|---|---|\n| 1001 | 2026-01-05 | North | 12 | 19.99 |\n...",
        "truncated": false,
        "notes": []
    }
}
```

A failed input looks like this, and costs nothing:

```json
{
    "index": 2,
    "input": "file:broken.xlsx",
    "status": "failed",
    "error": {"code": "invalid_input", "message": "...", "hint": "..."},
    "charged": []
}
```

The Parquet files are also listed under **Storage > Key-value store** (keys starting with
`parquet-`, and `export-` for the exports). The `parquetUrl` and `export.url` links download
the files without an Apify account.

## How much does it cost?

Pay per event, nothing else:

| event | price | when |
|---|---|---|
| `file-converted` | **$0.02** per file | a file was converted and its Parquet stored, with its CSV, JSON, Excel or Markdown export when you asked for one (no extra charge) |
| `query-run` | **$0.005** per query | your SQL ran successfully over one converted file (even if it matched no rows) |

So converting 100 files costs $2.00, with or without an export, and converting and querying them
$2.50. **Failed inputs are never charged**: a link that cannot be fetched, a file that cannot be
read, an invalid option, an export that cannot be written or a query that fails each produce an
item with the error, and no charge. A query that fails does not undo the conversion's charge,
since the Parquet file (and its export) was delivered.

You control the most a run may cost (**Max cost per run** in the run options, or
`maxTotalChargeUsd` through the API and MCP). The Actor checks the remaining budget before every
file: when it cannot pay for the next one, that file and the rest are marked `skipped`
(`charge_limit_reached`), uncharged, and the run ends normally.

If Apify moves your run to another server mid-way, or you resurrect a finished run, the Actor
picks up where it stopped: inputs already reported are not converted, charged or reported again.

## For AI agents

- **Apify MCP server** (`https://mcp.apify.com`): call this Actor with the `call-actor` tool
  (put `maxTotalChargeUsd` in `callOptions`), then read the result with `get-dataset-items`
  using the run's `defaultDatasetId`. The input fields above are the tool's arguments; every
  field's description says what it accepts.
- **No Apify account?** Agents can buy a prepaid, spend-capped Apify token with x402, MPP or
  Skyfire at [agi.apify.com](https://agi.apify.com) and run this Actor with it (it uses limited
  permissions, which prepaid tokens require).
- **Paying in USDC directly?** The same converter runs as an x402 service: pay per call in USDC
  on Base, no account at all. REST and remote MCP at
  `https://balogvn--aimart-parquet.us-east.modal.run` (MCP at `/mcp`, pricing at `/pricing`,
  agent notes at `/llms.txt`), at the same prices.

## Data handling

- Each input is downloaded once into the run's container, converted there, and the container is
  discarded when the run ends. Only the Parquet files and their exports (in the run's key-value
  store) and the dataset items stay, in **your** Apify account, for as long as your plan keeps
  run storages (unnamed run storages are deleted automatically after your plan's data retention
  period). An output whose charge did not go through is deleted.
- The Actor runs with **limited permissions**: it can read and write only its own run's storages,
  nothing else in your account.
- Links must be public: private and local network addresses (and cloud metadata addresses) are
  refused, and every redirect is checked again. Files on the machine running the Actor cannot be
  named as inputs.
- Logs record errors by type only, never file contents or query results.
- The run's key-value store also holds one small `progress-NNN` record per input (its status and
  the events charged), so that a restarted run does not charge you twice. While an input is
  being charged, its record briefly holds that input's result.

## Limits

- Up to 20 links and 10 inline files per run; each file up to 50 MB (after download; up to
  256 MB decompressed).
- Each conversion has 120 seconds, its export included; each query 15 seconds; a query returns
  at most 1,000 rows (`queryLimit`, default 100).
- An export file holds up to 64 MB, an Excel export up to 500,000 cells, and a Markdown export
  up to 500 rows and 64 KiB (past those it is cut, and `export.truncated` says so).
- If failed inputs use more than 120 seconds of a run in total (usually one file that hits the
  conversion limit), the inputs after them are not started. They are reported as `skipped`
  (`failure_budget_reached`), uncharged; run them again in a new run.
- Scanned PDFs (images of tables) are not read: there is no OCR.
- SQL is DuckDB's dialect: one `SELECT` (CTEs, `DESCRIBE`, `SUMMARIZE` too) over `data`.

## FAQ

**My file is private.** Use a pre-signed link (S3, Google Cloud Storage, Azure SAS) that works
without signing in, or send it inline as base64 if it is small.

**An input failed. What now?** Read its `error.hint`: it says what to change (for example which
option to set, such as `sheet` or `encoding` in **Conversion options**). You were not charged
for it.

**Can I keep the Parquet file?** Download it from `parquetUrl`, or copy it from the run's
key-value store before your plan's retention period ends.

**I need a spreadsheet, not Parquet.** Set **Also return the table as** to **Excel workbook
(.xlsx)** or **CSV file**: you get the file beside the Parquet, at the same price. Text that
starts with `=` stays text in the Excel file; it is never run as a formula.

**Is it open source?** Yes, Apache-2.0: [github.com/balogvn/aimart](https://github.com/balogvn/aimart).
For local files, `uvx aimart-parquet mcp` runs the same converter as a free local MCP server.
