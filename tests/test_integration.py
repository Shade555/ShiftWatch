import asyncio

import httpx
import pytest
from pydantic import ValidationError

from app.change import apply_change
from app.ingestion import KPI
from app.jobs import process
from app.store import read_json, writer_lock, Rules
from app.verification import clean_digest, verify
from app.web import create_app
from conftest import sample, write_csv


def test_workers_produce_identical_data_answers_and_reanalysis(dataset, tmp_path, rules):
    root = tmp_path / "runtime"
    rules.pipeline.workers = 1
    one = process("run", root, dataset, rules)
    assert one["answers"] == {
        "A1": 6,
        "A2": "2.00",
        "A3": 0,
        "A4": "28.10",
        "A5": [],
        "A6": None,
        "A7": None,
    }
    assert one["incidents"][0]["ticket"] == "T1"
    assert one["timeline"]["OLD-1"][:4] == "1055"
    assert one["timeline"]["SITE-1"][:6] == "330061"
    rules.pipeline.workers = 4
    four = process("run", root, dataset, rules)
    assert one["answers"] == four["answers"]
    assert clean_digest(root / one["db"]) == clean_digest(root / four["db"])
    assert verify(dataset, root)["verified"]["A2"] == "2.00"
    rules.incident_min_intervals = 3
    changed = process("analyze", root, None, rules)
    assert changed["db"] == four["db"] and changed["incidents"] == []
    assert read_json(root / (four["id"] + ".json"))["incidents"] == four["incidents"]


def test_distinct_sites_and_unused_window(dataset, tmp_path, rules):
    # The second site is retired at interval two. Its two earlier observed down
    # slots still count; expected silence thereafter does not create an outage.
    write_csv(
        dataset / "kpi_5min.csv",
        KPI,
        [
            sample(i, t, c, avail=0)
            for i, (c, t) in enumerate([("OLD-1", 0), ("SITE-2", 0), ("OLD-1", 1), ("SITE-2", 1)])
        ],
    )
    report = process("run", tmp_path / "r", dataset, rules)
    assert report["answers"]["A3"] == 1 and len(report["incidents"]) == 2


def test_failure_preserves_snapshot_and_quarantines(dataset, tmp_path, rules):
    root = tmp_path / "r"
    previous = process("run", root, dataset, rules)
    write_csv(dataset / "kpi_5min.csv", KPI, [sample(1, 0, prb="bad")])
    with pytest.raises(ValueError, match="rejected"):
        process("run", root, dataset, rules)
    status = read_json(root / "status.json")
    assert status["state"] == "failed" and status["rejected"] == 1
    assert "bad" in (root / (status["run"] + ".quarantine.jsonl")).read_text()
    assert read_json(root / "published.json") == {"id": previous["id"]}
    assert read_json(root / "clean.json")["db"] == previous["db"]
    with writer_lock(root), pytest.raises(RuntimeError, match="Another pipeline"):
        process("ingest", root, dataset, rules)


def test_api_snapshot_contract(dataset, tmp_path, rules):
    root = tmp_path / "r"

    async def check():
        transport = httpx.ASGITransport(app=create_app(root))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.get("/api/health")).json()["published"] is False
            assert (await client.get("/api/summary")).status_code == 503
            report = process("run", root, dataset, rules)
            assert (await client.get("/api/summary")).json()["answers"] == report["answers"]
            assert (await client.get("/api/pipeline/status")).json()["state"] == "complete"
            path = "/api/cells/SITE-2/timeseries"
            assert (await client.get(path + "?version=broken")).status_code == 422
            response = await client.get(path, params={"version": report["id"]})
            assert response.json()["prb"][0] == 50
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            unknown = await client.get(
                path.replace("SITE-2", "MISSING"), params={"version": report["id"]}
            )
            assert unknown.status_code == 404
            assert (await client.get("/runtime/clean.json")).status_code == 404

    asyncio.run(check())


def test_invalid_config(rules):
    invalid = rules.model_dump()
    invalid["pipeline"]["workers"] = 0
    with pytest.raises(ValidationError):
        Rules.model_validate(invalid)


def test_broken_worker_does_not_publish(dataset, tmp_path, rules, monkeypatch):
    from concurrent.futures import Future
    from concurrent.futures.process import BrokenProcessPool
    from app import ingestion

    class CrashedPool:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, fn, batch):
            failed = Future()
            failed.set_exception(BrokenProcessPool("simulated child exit"))
            return failed

    root = tmp_path / "r"
    with monkeypatch.context() as patch:
        patch.setattr(ingestion, "ProcessPoolExecutor", CrashedPool)
        with pytest.raises(RuntimeError, match="worker terminated"):
            process("run", root, dataset, rules)
    assert read_json(root / "status.json")["state"] == "failed"
    assert not (root / "published.json").exists()
    assert process("run", root, dataset, rules)["answers"]["A1"] == 6


def test_change_request_applies_late_rows_and_three_interval_rule(dataset, tmp_path, rules):
    root = tmp_path / "r"
    # Give SITE-1 a two-slot outage (slots 2, 3) plus a reset, so 3-interval drops the incident.
    write_csv(
        dataset / "kpi_5min.csv",
        KPI,
        [
            sample(1, 0, counter=100, prb=10, avail=300),
            sample(2, 1, counter=300, avail=300),
            sample(3, 2, counter=300, avail=0),
            sample(4, 3, counter=300, avail=0),
        ],
    )
    original = process("run", root, dataset, rules)
    assert original["answers"]["A2"] == "0.00" and original["answers"]["A3"] == 1
    orig_digest = clean_digest(root / original["db"])

    late = dataset / "kpi_late.csv"
    write_csv(
        late,
        KPI,
        [
            # Higher seq replaces slot 1 counter (causing a reset before slot 2 -> 6.00 GB total),
            # and SITE-2 gains a 3-slot outage while SITE-1's 2-slot outage no longer triggers.
            sample(10, 1, counter=2_000_000_100, avail=300),
            sample(11, 4, counter=4_000_000_100, avail=300),
            sample(12, 0, "SITE-2", counter=0, avail=0),
            sample(13, 1, "SITE-2", counter=0, avail=0),
            sample(14, 2, "SITE-2", counter=0, avail=0),
        ],
    )
    changed = apply_change(root, late)
    assert clean_digest(root / original["db"]) == orig_digest
    assert changed["original_id"] == original["id"]
    assert changed["answers"]["A1"] == 4 and changed["answers"]["A3"] == 1
    assert changed["answers"]["A6"] == "6.00" and changed["answers"]["A7"] == 1
    assert changed["current"]["A1"] == 8
    assert verify(dataset, root)["change_verified"]["A6"] == "6.00"
    # Running apply_change again branches from original rather than double-counting late rows.
    again = apply_change(root, late)
    assert again["current"]["A1"] == 8 and again["answers"] == changed["answers"]
