import pytest

from app.ingestion import UPSERT, SCHEMA, ingest, init_worker, parse_batch
from app.store import database
from conftest import sample, write_csv


def test_worker_conversion():
    init_worker({"SITE-1": "BRAVO"}, {"BRAVO": 1})
    valid, errors, _ = parse_batch([(2, list(map(str, sample(10, 2))))])
    assert errors == []
    assert valid == [("SITE-1", 2, 10, 100, 0.5, 4, 0, 10, 300)]


@pytest.mark.parametrize(
    "field,value",
    [
        (0, "no"),
        (1, "2026-12-07T00:01:00Z"),
        (1, "2026-12-07T00:00:00"),
        (2, "UNKNOWN"),
        (3, "-1"),
        (4, "nan"),
        (4, "101"),
        (5, "bad"),
        (8, "301"),
    ],
)
def test_quarantine_reason(field, value):
    init_worker({"SITE-1": "BRAVO"}, {"BRAVO": 1})
    row = list(map(str, sample(1, 0)))
    row[field] = value
    good, bad, _ = parse_batch([(2, row)])
    assert not good and bad[0]["reason"] and bad[0]["record"] == 2


@pytest.mark.parametrize("filename", ["kpi_5min.csv", "cells.csv", "maintenance.csv"])
def test_headers(dataset, tmp_path, rules, filename):
    write_csv(dataset / filename, ["wrong"], [])
    with pytest.raises(ValueError, match="expected columns"):
        ingest(dataset, tmp_path / "bad.db", rules, lambda _: None)


def test_winners_under_reversed_completion_and_replay(tmp_path):
    rows = [("SITE-1", 0, 2, 99, 2, 3, 4, 5, 6), ("SITE-1", 0, 1, 0, 0, 0, 0, 0, 0)]
    with database(tmp_path / "x.db") as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO cells(cell_id) VALUES('SITE-1')")
        for ordering in [rows, rows[::-1], rows]:
            with db:
                db.executemany(UPSERT, ordering)
            assert db.execute("SELECT * FROM readings").fetchall() == [rows[0]]
