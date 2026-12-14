DGP1.eyJ2IjoxLCJyIjoiMjMyMDE5IiwibiI6IlNsZXZpbiBDb3JkZWlybyIsInMiOjE3OTcyMjcwMTgxOTIsImEiOnsiYTEiOiIyNzI2MTMiLCJhMiI6IjYyNzM2LjY3IiwiYTMiOiIxNSIsImE0IjoiNDIuMDYiLCJhNSI6Ik1IMTI3NC0xLCBNSDY5MDAtMSwgTUg3Mzg3LTMsIE1INzM5Ni0xIiwiYTYiOiI2Mjc0Mi4xNCIsImE3IjoiMTIifSwidCI6eyJhMSI6WzQwNDQ4NTIsNDA0NDg1Ml0sImEyIjpbNDA1ODg2NSw0MDU4ODY1XSwiYTMiOls0MDcwMTAyLDQwNzAxMDJdLCJhNCI6WzQwODE0NDQsNDA4MTQ0NF0sImE1IjpbNDA5MzgwNyw0MDkzODA3XSwiYTYiOls0OTc3MTMyLDQ5NzcxMzJdLCJhNyI6WzQ5ODQyMjAsNDk4NDIyMF19LCJjciI6NDIzNTUwMywiZyI6NTAzMDQzNX0.cc2v06

# ShiftWatch — Network Operations Intelligence

ShiftWatch reconstructs a two-day mobile-network shift from late and repeated five-minute counter readings. The local console lets an operator follow a site incident to its affected sectors, replay cell states, and compare a sleeping-cell suspect with its traffic at the same time the previous day.

## Run on Windows

Use PowerShell in the repository root with Python 3.12 installed. Place the three original files together in `data/`, or pass their existing directory. The application opens only `cells.csv`, `maintenance.csv` and `kpi_5min.csv` there. First-time dependency installation needs internet access. Processing and the console work offline.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.cli run --data-dir "$env:USERPROFILE\Downloads"
```

Open [the local console](http://127.0.0.1:8000). The `run` command ingests, analyzes and serves the results. After a successful run, restart the dashboard in seconds with `.\.venv\Scripts\python.exe -m app.cli serve`. Press Ctrl+C in the serving terminal to stop it. Use `--port` on either command to choose another port.

For separate steps, run the following in order. To watch a replay, serve the same runtime in a second terminal and open **Pipeline health**.

```powershell
.\.venv\Scripts\python.exe -m app.cli ingest --data-dir "$env:USERPROFILE\Downloads" --workers 4
.\.venv\Scripts\python.exe -m app.cli analyze
.\.venv\Scripts\python.exe -m app.change "$env:USERPROFILE\Downloads\kpi_late.csv"
.\.venv\Scripts\python.exe -m app.cli answers
.\.venv\Scripts\python.exe -m app.cli verify --data-dir "$env:USERPROFILE\Downloads"
```

## How readings become a handover

```mermaid
flowchart LR
  CSV[CSV row iterator] --> B[Bounded batches]
  B --> W[Parser processes]
  W --> DB[(Single SQLite writer)]
  DB --> A[Ordered per-cell analysis]
  A --> S[Immutable result snapshot]
  S --> API[Read-only FastAPI]
  API --> UI[Local ECharts console]
```

- **Ingestion.** `app/ingestion.py` validates metadata and column names, reads one KPI record at a time and submits batches to a persistent `ProcessPoolExecutor`. Defaults are four workers, 1,000 rows per batch and eight outstanding batches. Each child parses numbers, converts UTC timestamps to slots, checks identifiers and validates PRB in vendor units. The parent consumes bounded futures in input order, measures rows behind the greatest timestamp seen, and writes parameterized batches with foreign keys, WAL journaling and transactions.
- **Deduplication and late reports (R1–R2).** The key is cell plus UTC slot. An atomic UPSERT updates the entire reading only when the incoming sequence is higher. Clean rows retain raw counters and PRB. Analytics scan each cell in event-time order after end of input, so a late correction changes the correct pair of adjacent deltas. The raw file is never materialized in memory.
- **Traffic (R3).** The first reading contributes zero. Each following reading contributes its increase since the previous available clean reading. A decreasing counter contributes its current value and increments the reset count. Across a gap the whole delta is attributed to the later observation. Sum integer bytes before converting at one billion bytes per GB.
- **Outages (R4–R5).** Zero availability marks a down slot. Missing and partially available slots break a run. At least two consecutive down slots form a cell incident. Sort the half-open runs by site and start, then merge while the next start is strictly before the running end. This handles transitive overlaps and keeps touching incidents distinct. The console retains every constituent span.
- **Maintenance (R6).** Convert the supplied India times (UTC+05:30) to UTC. One approved window on the same site must contain the complete merged incident. Only a matching observed incident receives a planned classification and ticket.
- **PRB (R7).** Apply the verified vendor multiplier to each nonempty clean reading. Include real zeros and average over readings. Each cell contributes according to its available samples.
- **Storage and interface.** SQLite gives this local job indexed point lookups and ordered scans with one writer. Analytics hold one cell’s numeric series at a time and precompute the 576-slot network totals and compact status strings. `app/web.py` serves a coherent summary and a single selected cell’s derived time series. The browser groups cells by cluster, site and sector. The inputs provide no coordinates. ECharts Canvas draws contiguous state rectangles across all 480 cells and 576 slots. Time and cell zoom controls expose short runs.

## Evidence for the PRB correction

The dictionary reverses the units for BRAVO and CHARLIE. These are raw values **after deduplication**. The verification command above reproduces the counts directly from SQLite.

| Vendor | Raw range | Nonempty | Above 1 | Empty | Multiplier |
| --- | --- | ---: | ---: | ---: | ---: |
| ALPHA | 0–99.5 | 131,853 | 131,643 | 661 | 1 |
| BRAVO | 0–99.5 | 86,668 | 86,503 | 432 | 1 |
| CHARLIE | 0–0.995 | 52,766 | 0 | 233 | 100 |

BRAVO reports percentages and CHARLIE reports ratios. Applying the correction by vendor also preserves genuine percentages below one. Over 271,287 nonempty clean readings the resulting mean is **42.06%**.

## Sleeping-cell evidence

`app/analytics.py` compares each day-two slot with the same cell exactly 288 intervals earlier. Both observations must have full availability and an immediately preceding counter reading. A reset, gap, retirement or overlapping maintenance window disqualifies the corresponding comparison. Separate supported runs stay separate.

Require six consecutive matched slots, at least 10 MB of baseline traffic per slot, and day-two traffic at most 1% of baseline. These are detection choices. Exploring all continuous day-two zero-traffic runs showed that quiet-cell runs carried at most 0.034 GB during the corresponding day-one period. The busy-cell runs carried 2.66–31.21 GB. A 1 MB per-slot trial admitted a quiet case with about one baseline user. The 10 MB floor separated these populations without imposing a suspect count.

Four cells meet the criteria. In their longest supported runs, day-two traffic and mean connected users both fell to zero despite full availability. Baseline mean connected users ranged from about 19 to 90. **Sleeping cells** ranks suspects by longest supported duration, then by baseline volume. Select one to see all supported periods, both traffic traces, available seconds, users and normalized PRB. A single baseline day supports a suspicion, while fault confirmation requires further operational evidence.

## Verified processing and performance

The supplied feed produced **272,613 clean readings** from **278,062 rows**, with **5,449 duplicates** and zero rejected records. The independent verifier counts occupied slots directly from the CSV, uses SQL `LAG` for traffic, groups consecutive down slots with SQL window functions for incidents, and infers vendor units from observed ranges. It checked **62,736,669,634,564 bytes**, **15 unplanned** and **7 planned** incidents. Applying the change request (`app/change.py`) backs up the clean SQLite database without re-reading `kpi_5min.csv`, upserts all **101** rows from `kpi_late.csv` into **272,688 clean readings**, enforces `incident_min_intervals = 3`, and verifies **62,742,139,981,224 bytes** (`A6 = 62742.14 GB`) and **12 unplanned** (`A7 = 12`) plus **7 planned** incidents. The **Assessment answers** view and CLI supply the copyable values.

Benchmarks used Windows 11, Intel Core 7 150U and Python 3.12.4. The table gives medians of three fresh databases per worker count, alternating which count ran first. Each run used 1,000-row batches and the same eight-batch limit.

| Workers | Median ingestion | Raw rows/s | Highest sampled process-tree RSS |
| ---: | ---: | ---: | ---: |
| 1 | 15.215 s | 18,275 | 78.4 MiB |
| 4 | 21.762 s | 12,777 | 171.2 MiB |

The timing includes all file hashing and reading, schema creation, process startup and shutdown, parsing, validation, transactions, deduplication and final clean count. Analytics and verification run after the timed section. Progress callbacks during the benchmark do no UI publication. RSS samples cover parent and children every 250 ms and can double-count shared pages. The measured speedup was **0.699×**. Four processes added cost for this input. Windows process startup, serialization and the single durable writer are plausible contributors. The benchmark did not isolate their individual effects.

Every repetition checked a SHA-256 digest over **all clean row fields in key order** and compared all computed answers. Install the development dependencies to repeat the measurements or tests.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m app.cli benchmark --data-dir "$env:USERPROFILE\Downloads" --repeats 3
```

All 42 synthetic tests passed in 8.74 seconds in a fresh virtual environment installed from the requirements. FastAPI emitted one upstream OpenTelemetry deprecation warning. The suite covers parsing, quarantine, replay, worker-count equivalence, a failed worker, event-time deltas, maintenance boundaries, PRB units, matched-day evidence, failed publication, the API, and the late-feed/three-interval change request. A local Chrome check exercised all six views, the 480-cell map, time and cluster controls, incident and sleeping-cell evidence and a mobile viewport. The warm summary endpoint took a median of 12.38 ms over 12 localhost requests. Per-run ingestion measurements and hashes are in `runtime/benchmark.json`.

## Recovery, privacy and rule changes

- `app/jobs.py` takes an OS writer lock for each job. Every new ingestion uses a fresh database. A failed worker, validation error or interrupted write leaves the last published snapshot available. Invalid KPI rows go to the run’s local `.quarantine.jsonl` with their record number and reason. Correct the input and replay. Abrupt termination releases the OS lock and the status endpoint identifies an interrupted run.
- Publication writes a versioned result first and atomically replaces a small pointer. A dashboard detail request uses the exact version displayed in the overview. `clean.json` identifies the latest successful ingestion. `published.json` identifies the latest successful analysis. Prior result files remain available locally for comparison. The input SHA-256 fingerprints and configuration hash identify each run. The main process writes rotating JSON logs under `logs/`.
- Uvicorn binds to loopback. Dashboard routes are read-only, cell lookups use bound SQL parameters and a validated snapshot identifier, and only static application assets are mounted. The frontend uses text nodes for data. The three CSVs, runtime history, logs, PDFs, screenshots and virtual environment are Git-ignored. Apache ECharts 5.6.0 is vendored from the published npm package with its LICENSE and NOTICE.
- Edit a copy of `config/rules.json` to change supported thresholds or PRB units. Recompute against the stored clean counters with `python -m app.cli analyze --config path/to/rules.json` using the project interpreter. The existing snapshots keep their own answers. For a separate dataset use a different `--runtime` directory on each command. The independent `verify` command checks both the original snapshot and, when present, the post-change snapshot against `kpi_late.csv`.
- `app/change.py` applies `kpi_late.csv` onto a backup of the original clean database and computes `A6` and `A7` under the three-interval incident rule without re-ingesting `kpi_5min.csv`. The receipt belongs on the first line of this README after generating it on the assessment site. Publishing the repository and submitting the form are manual steps.
- The observation origin and 576 five-minute slots match this assessment. A different feed period requires adjusting `app/store.py`. Analysis waits for the finite replay to finish. It uses no live watermark, geographic placement or multi-host deployment. Old snapshot files use disk space until the operator archives them.
