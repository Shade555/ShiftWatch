"""Apply the offline collector's late delivery to a copy of the original snapshot."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
from uuid import uuid4

from .analytics import analyze
from .ingestion import KPI, UPSERT, init_worker, parse_batch, records
from .store import RUNTIME, Rules, database, digest, event, now, publish, read_json, setup_logging, writer_lock
from .verification import checked_totals


def apply_change(root, late):
    with writer_lock(root):
        pointer = read_json(root / "published.json")
        if not pointer:
            raise ValueError("Run the original analysis first")
        previous = read_json(root / (pointer["id"] + ".json"))
        original_id = previous.get("original_id", previous["id"])
        original = read_json(root / (original_id + ".json"))
        rules = Rules.model_validate(original["configuration"])
        rules.incident_min_intervals = 3
        run = uuid4().hex
        path = root / (run + ".sqlite3")
        metrics = original["metrics"].copy()
        with late.open("rb") as stream:
            metrics["files"] = {**metrics["files"], "kpi_late.csv": hashlib.file_digest(stream, "sha256").hexdigest()}
        metrics["dataset"] = digest(metrics["files"])
        count = 0
        with database(root / original["db"], True) as source, database(path) as db:
            source.backup(db)
            init_worker(dict(db.execute("SELECT cell_id,vendor FROM cells")), rules.prb_multipliers)
            rows = enumerate(records(late, KPI), 2)
            while batch := list(itertools.islice(rows, rules.pipeline.batch_size)):
                good, bad, _ = parse_batch(batch)
                if bad:
                    path.with_suffix(".quarantine.jsonl").write_text(
                        "\n".join(json.dumps(item) for item in bad) + "\n", encoding="utf8"
                    )
                    raise ValueError(f"Invalid late reading at record {bad[0]['record']}")
                db.executemany(UPSERT, good)
                count += len(good)
            metrics["clean"] = db.execute("SELECT count(*) FROM readings").fetchone()[0]
            volume, incidents = checked_totals(db, 3)
        for key in ("raw", "valid", "late"):
            metrics[key] += count
        metrics["duplicates"] = metrics["valid"] - metrics["clean"]
        report = analyze(path, metrics, rules)
        current = report["answers"]
        if (current["A2"], current["A3"]) != (f"{volume/1e9:.2f}", incidents.get(0, 0)):
            raise ValueError("Independent late-feed verification disagrees")
        report.update(id=run, db=path.name, completed=now(), rules=digest(rules.model_dump()),
                      configuration=rules.model_dump(), original_id=original_id, current=current,
                      answers={**original["answers"], "A6": current["A2"], "A7": current["A3"]})
        publish(root / (run + ".json"), report)
        publish(root / "published.json", {"id": run})
        publish(root / "status.json", {**metrics, "run": run, "state": "complete", "completed": report["completed"]})
        event("change_applied", run_id=run, original_id=original_id, a6=current["A2"], a7=current["A3"])
        return report


if __name__ == "__main__":
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("late_csv", type=Path)
    parser.add_argument("--runtime", type=Path, default=RUNTIME)
    args = parser.parse_args()
    print(json.dumps(apply_change(args.runtime, args.late_csv)["answers"], indent=2))
