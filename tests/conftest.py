import csv
from datetime import timedelta

import pytest

from app.ingestion import CELLS, KPI, MAINT
from app.store import START, load_rules


def write_csv(path, headers, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)


def sample(seq, tick, cell="SITE-1", counter=100, prb=0.5, avail=300, users=4):
    ts = (START + timedelta(minutes=5 * tick)).isoformat().replace("+00:00", "Z")
    return [seq, ts, cell, counter, prb, users, 0, 10, avail]


@pytest.fixture
def rules():
    r = load_rules()
    r.pipeline.batch_size = 2
    return r


@pytest.fixture
def dataset(tmp_path):
    folder = tmp_path / "input"
    folder.mkdir()
    write_csv(
        folder / "cells.csv",
        CELLS,
        [
            ["SITE-1", "SITE", "CL-01", "BRAVO", 700, "active", ""],
            ["SITE-2", "SITE", "CL-01", "CHARLIE", 1800, "active", ""],
            ["OLD-1", "OLD", "CL-02", "ALPHA", 2300, "decommissioned", "2026-12-07T00:10:00Z"],
        ],
    )
    write_csv(
        folder / "maintenance.csv",
        MAINT,
        [["T1", "SITE", "Test window", "2026-12-07 05:30", "2026-12-07 05:40"]],
    )
    # Late and corrected rows cross batch boundaries. One cell has a gap then a reset.
    write_csv(
        folder / "kpi_5min.csv",
        KPI,
        [
            sample(1, 0, counter=100, prb=0, avail=0),
            sample(2, 1, counter=200, prb=80, avail=300),
            sample(3, 4, counter=2_000_000_300, prb="", avail=180),
            sample(4, 1, counter=300, prb=0.5, avail=0),
            sample(5, 5, counter=40, prb=10),
            sample(6, 0, "SITE-2", prb=0.5),
            sample(7, 0, "OLD-1", prb=80),
        ],
    )
    return folder
