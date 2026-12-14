"""Cross-check published results and time fresh end-to-end ingestion runs."""

import csv
import hashlib
import platform
import statistics
import tempfile
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .analytics import analyze
from .ingestion import ingest
from .store import START, STEP, database, event, publish, read_json


def checked_totals(db, minimum):
    traffic = db.execute("""WITH samples AS (
      SELECT counter,lag(counter) OVER(PARTITION BY cell_id ORDER BY slot) prev FROM readings)
      SELECT sum(CASE WHEN prev IS NULL THEN 0 WHEN counter<prev THEN counter
        ELSE counter-prev END) FROM samples""").fetchone()[0]
    # Date islands from the difference between slot and ordinal. A running prior
    # maximum then splits site islands even when one sector contains another.
    site_counts = dict(
        db.execute("""WITH down AS (
      SELECT site, cell_id, slot,slot-row_number() OVER(PARTITION BY cell_id ORDER BY slot) island
      FROM readings JOIN cells USING(cell_id) WHERE avail=0 AND (retired IS NULL OR slot<retired)
    ), spans AS (SELECT site,cell_id,min(slot) a,max(slot)+1 z FROM down GROUP BY site,cell_id,island
      HAVING count(*)>=?), ordered AS (SELECT *,max(z) OVER(PARTITION BY site ORDER BY a,z,cell_id
      ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) prior_end FROM spans),
    groups_ AS (SELECT *,sum(CASE WHEN prior_end IS NULL OR a>=prior_end THEN 1 ELSE 0 END)
      OVER(PARTITION BY site ORDER BY a,z,cell_id) grp FROM ordered),
    outages AS (SELECT site,min(a)*300 start,max(z)*300 finish FROM groups_ GROUP BY site,grp)
    SELECT EXISTS(SELECT 1 FROM maintenance m WHERE m.site=o.site AND m.start_sec<=o.start
    AND o.finish<=m.end_sec),count(*) FROM outages o GROUP BY 1""", (minimum,))
    )
    return traffic, site_counts


def csv_slots(paths):
    keys = defaultdict(int)
    for path in paths:
        with path.open(newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                interval = int((datetime.fromisoformat(r["ts"]) - START).total_seconds() // STEP)
                keys[r["cell_id"]] |= 1 << interval
    return sum(x.bit_count() for x in keys.values())


def verify_snapshot(db_path, expected, csv_paths, min_intervals):
    with database(db_path, True) as db:
        traffic, site_counts = checked_totals(db, min_intervals)
        distribution = db.execute("""SELECT vendor,min(prb),max(prb),count(prb),sum(prb>1),sum(prb IS NULL)
           FROM cells JOIN readings USING(cell_id) GROUP BY vendor ORDER BY vendor""").fetchall()
        # Infer units from each vendor's observed distribution, independently of config.
        prb = db.execute("""WITH units AS (SELECT vendor,CASE WHEN max(prb)<=1 THEN 100 ELSE 1 END m
          FROM readings JOIN cells USING(cell_id) GROUP BY vendor)
          SELECT avg(prb*m) FROM readings JOIN cells USING(cell_id) JOIN units USING(vendor)""").fetchone()[
            0
        ]
    calculated = dict(
        A1=csv_slots(csv_paths),
        A2=f"{traffic / 1e9:.2f}",
        A3=site_counts.get(0, 0),
        A4=f"{prb:.2f}" if prb is not None else None,
    )
    for key, value in calculated.items():
        if expected[key] != value:
            raise ValueError(f"Independent verification failed on {key}")
    return {
        "verified": calculated,
        "bytes": traffic,
        "planned": site_counts.get(1, 0),
        "vendor_min_max_count_above_one_missing": distribution,
    }


def verify(folder, root):
    ref = read_json(root / "published.json")
    if not ref:
        raise ValueError("No published snapshot")
    report = read_json(root / (ref["id"] + ".json"))
    folder = Path(folder)
    if "original_id" in report:
        original = read_json(root / (report["original_id"] + ".json"))
        base = verify_snapshot(root / original["db"], report["answers"], [folder / "kpi_5min.csv"], 2)
        late = folder / "kpi_late.csv"
        if not late.exists():
            return base
        min_intervals = report["configuration"]["incident_min_intervals"]
        changed = verify_snapshot(
            root / report["db"], report["current"], [folder / "kpi_5min.csv", late], min_intervals
        )
        if (report["answers"]["A6"], report["answers"]["A7"]) != (
            changed["verified"]["A2"],
            changed["verified"]["A3"],
        ):
            raise ValueError("Independent change verification failed on A6/A7")
        return {**base, "change_verified": {"A6": report["answers"]["A6"], "A7": report["answers"]["A7"], **changed}}
    return verify_snapshot(root / report["db"], report["answers"], [folder / "kpi_5min.csv"], 2)


def clean_digest(path):
    h = hashlib.sha256()
    with database(path, True) as db:
        for row in db.execute("SELECT * FROM readings ORDER BY cell_id,slot"):
            h.update((repr(row) + "\n").encode())
    return h.hexdigest()


def sample_memory(stop, peak):
    try:
        import psutil
    except ImportError:
        return
    proc = psutil.Process()
    while not stop.is_set():
        size = 0
        for p in [proc, *proc.children(recursive=True)]:
            try:
                size += p.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        peak[0] = max(peak[0], size)
        stop.wait(0.25)


def benchmark(folder, root, rules, repeats):
    root.mkdir(parents=True, exist_ok=True)
    result = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu": platform.processor(),
        "batch_size": rules.pipeline.batch_size,
        "runs": [],
    }
    reference = None
    for repeat in range(repeats):
        for workers in (1, 4) if repeat % 2 == 0 else (4, 1):
            config = rules.model_copy(deep=True)
            config.pipeline.workers = workers
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                path = Path(tmp) / "bench.sqlite3"
                stop = threading.Event()
                peak = [0]
                sampler = threading.Thread(target=sample_memory, args=(stop, peak), daemon=True)
                sampler.start()
                try:
                    begin = time.perf_counter()
                    metrics = ingest(folder, path, config, lambda _: None)
                    elapsed = time.perf_counter() - begin
                finally:
                    stop.set()
                    sampler.join()
                answers = analyze(path, metrics, config)["answers"]
                signature = (clean_digest(path), answers, metrics["dataset"])
                if reference is not None and signature != reference:
                    raise ValueError("Benchmark clean data or answers diverged")
                reference = signature
                result["runs"].append(
                    dict(
                        repeat=repeat + 1,
                        workers=workers,
                        seconds=elapsed,
                        rows=metrics["raw"],
                        clean=metrics["clean"],
                        rows_per_sec=metrics["raw"] / elapsed,
                        peak_rss_mib=peak[0] / 2**20 or None,
                    )
                )
    med = {
        n: statistics.median(r["seconds"] for r in result["runs"] if r["workers"] == n)
        for n in (1, 4)
    }
    result.update(
        median_seconds=med,
        speedup=med[1] / med[4],
        clean_sha256=reference[0],
        answers=reference[1],
        dataset=reference[2],
    )
    publish(root / "benchmark.json", result)
    event("benchmark_complete", speedup=result["speedup"])
    return result
