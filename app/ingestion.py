"""Read bounded batches, validate in child processes and write winning rows in one process."""

import csv
import hashlib
import itertools
import json
import logging
import math
import os
import re
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from .store import START, STEP, SLOTS, database, digest, event

KPI = "ingest_seq ts cell_id dl_bytes_total prb_util rrc_conn drop_calls call_attempts avail_sec".split()
CELLS = "cell_id site_id cluster vendor band_mhz status decommissioned_at".split()
MAINT = "ticket site_id activity start_ist end_ist".split()
SCHEMA = """
CREATE TABLE cells(cell_id TEXT PRIMARY KEY, site TEXT, cluster TEXT, vendor TEXT,
 band INTEGER, status TEXT, retired INTEGER);
CREATE TABLE maintenance(ticket TEXT PRIMARY KEY, site TEXT, activity TEXT, start_sec INTEGER, end_sec INTEGER);
CREATE TABLE readings(cell_id TEXT REFERENCES cells, slot INTEGER, seq INTEGER, counter INTEGER,
 prb REAL, users INTEGER, drops INTEGER, attempts INTEGER, avail INTEGER,
 PRIMARY KEY(cell_id,slot)) WITHOUT ROWID;
"""
UPSERT = """INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(cell_id,slot) DO UPDATE SET
 seq=excluded.seq,counter=excluded.counter,prb=excluded.prb,users=excluded.users,
 drops=excluded.drops,attempts=excluded.attempts,avail=excluded.avail WHERE excluded.seq>readings.seq"""


def records(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if sorted(header) != sorted(columns):
            raise ValueError(f"{path.name}: expected columns {', '.join(columns)}")
        order = [header.index(col) for col in columns]
        for row in reader:
            yield [row[i] for i in order] if len(row) == len(columns) else row


@lru_cache(maxsize=2048)
def slot(ts):
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        raise ValueError("timestamp requires UTC offset")
    sec = (dt - START).total_seconds()
    if sec % STEP or not 0 <= sec < STEP * SLOTS:
        raise ValueError("timestamp outside grid")
    return int(sec // STEP)


def integer(value, name, maximum=2**63 - 1):
    try:
        n = int(value)
    except ValueError as exc:
        raise ValueError(f"invalid {name}") from exc
    if not 0 <= n <= maximum:
        raise ValueError(f"{name} outside range")
    return n


def ist_seconds(value):
    local = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(
        tzinfo=timezone(timedelta(hours=5, minutes=30))
    )
    return int((local - START).total_seconds())


def metadata(db, folder, rules):
    vendors, sites = {}, set()
    for cid, site, cluster, vendor, band, status, retired in records(folder / "cells.csv", CELLS):
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]+", cid)
            or not cid.startswith(site + "-")
            or not site
            or not cluster
            or vendor not in rules.prb_multipliers
            or status not in {"active", "decommissioned"}
            or bool(retired) != (status == "decommissioned")
        ):
            raise ValueError(f"Invalid metadata for {cid}")
        db.execute(
            "INSERT INTO cells VALUES(?,?,?,?,?,?,?)",
            (
                cid,
                site,
                cluster,
                vendor,
                integer(band, "band"),
                status,
                slot(retired) if retired else None,
            ),
        )
        vendors[cid] = vendor
        sites.add(site)
    if not vendors:
        raise ValueError("Empty cell inventory")
    for ticket, site, activity, start, end in records(folder / "maintenance.csv", MAINT):
        a, b = ist_seconds(start), ist_seconds(end)
        if not ticket or not activity or site not in sites or a >= b:
            raise ValueError(f"Invalid maintenance window {ticket}")
        db.execute("INSERT INTO maintenance VALUES(?,?,?,?,?)", (ticket, site, activity, a, b))
    return vendors


def init_worker(vendors, factors):
    global VENDORS, FACTORS
    VENDORS, FACTORS = vendors, factors


def parse_batch(batch):
    good, bad = [], []
    for line, row in batch:
        try:
            seq, ts, cid, counter, prb, users, drops, attempts, avail = row
            if cid not in VENDORS:
                raise ValueError("unknown cell")
            raw = float(prb) if prb.strip() else None
            if raw is not None and not (
                math.isfinite(raw) and 0 <= raw * FACTORS[VENDORS[cid]] <= 100
            ):
                raise ValueError("PRB outside vendor range")
            good.append(
                (
                    cid,
                    slot(ts),
                    integer(seq, "sequence"),
                    integer(counter, "counter"),
                    raw,
                    integer(users, "users"),
                    integer(drops, "drops"),
                    integer(attempts, "attempts"),
                    integer(avail, "availability", STEP),
                )
            )
        except (ValueError, OverflowError) as exc:
            bad.append({"record": line, "reason": str(exc), "values": row})
    return good, bad, os.getpid()


def ingest(folder, path, rules, progress):
    started = time.perf_counter()
    folder = Path(folder)
    signatures = {}
    for name in ("cells.csv", "maintenance.csv", "kpi_5min.csv"):
        with (folder / name).open("rb") as source:
            signatures[name] = hashlib.file_digest(source, "sha256").hexdigest()
    cfg = rules.pipeline
    metrics = dict(
        raw=0,
        valid=0,
        rejected=0,
        late=0,
        workers=cfg.workers,
        batch_size=cfg.batch_size,
        max_pending=cfg.max_pending_batches,
        dataset=digest(signatures),
        files=signatures,
    )
    latest = -1
    workers_seen = set()
    with (
        database(path) as db,
        path.with_suffix(".quarantine.jsonl").open("w", encoding="utf8") as quarantine,
    ):
        db.executescript(SCHEMA)
        vendors = metadata(db, folder, rules)
        event(
            "inventory_validated",
            run_id=path.stem,
            cells=len(vendors),
            prb_multipliers=rules.prb_multipliers,
        )
        rows = enumerate(records(folder / "kpi_5min.csv", KPI), 2)
        batch_number = 0
        with ProcessPoolExecutor(
            cfg.workers, initializer=init_worker, initargs=(vendors, rules.prb_multipliers)
        ) as pool:
            pending = deque()
            while True:
                while len(pending) < cfg.max_pending_batches:
                    batch = list(itertools.islice(rows, cfg.batch_size))
                    if not batch:
                        break
                    pending.append(pool.submit(parse_batch, batch))
                if not pending:
                    break
                try:
                    good, bad, pid = pending.popleft().result()
                except BrokenProcessPool as exc:
                    raise RuntimeError("Parsing worker terminated; rerun ingestion") from exc
                batch_number += 1
                workers_seen.add(pid)
                for row in good:
                    metrics["late"] += row[1] < latest
                    latest = max(latest, row[1])
                with db:
                    db.executemany(UPSERT, good)
                for failure in bad:
                    quarantine.write(json.dumps(failure) + "\n")
                metrics["valid"] += len(good)
                metrics["rejected"] += len(bad)
                metrics["raw"] += len(good) + len(bad)
                event(
                    "batch_written",
                    level=logging.DEBUG,
                    run_id=path.stem,
                    batch=batch_number,
                    worker=pid,
                    rows=metrics["raw"],
                    duration_s=time.perf_counter() - started,
                )
                if batch_number % 10 == 1:
                    progress({**metrics, "elapsed": time.perf_counter() - started})
        metrics["clean"] = db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        metrics["duplicates"] = metrics["valid"] - metrics["clean"]
        metrics["worker_processes"] = len(workers_seen)
        if metrics["rejected"] or not metrics["clean"]:
            progress(metrics)
            raise ValueError(
                f"Incomplete input: {metrics['rejected']} rejected, {metrics['clean']} clean. See quarantine."
            )
    metrics["elapsed"] = time.perf_counter() - started
    metrics["rate"] = metrics["raw"] / metrics["elapsed"]
    event("ingestion_complete", run_id=path.stem, **metrics)
    return metrics
