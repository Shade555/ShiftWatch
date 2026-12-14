"""A fresh database per ingestion and an atomic pointer per successful analysis."""

import os
from pathlib import Path
from uuid import uuid4

from .ingestion import ingest
from .store import digest, event, now, publish, read_json, writer_lock


def process(command, root, folder, rules):
    root = Path(root)
    with writer_lock(root):
        run_id = uuid4().hex
        state = {
            "run": run_id,
            "pid": os.getpid(),
            "started": now(),
            "rules": digest(rules.model_dump()),
        }

        def progress(changes):
            state.update(changes)
            publish(root / "status.json", state)

        try:
            if command in {"run", "ingest"}:
                progress({"state": "ingesting"})
                path = root / (run_id + ".sqlite3")
                event("ingestion_start", run_id=run_id)
                metrics = ingest(folder, path, rules, progress)
                source = {"db": path.name, "metrics": metrics}
                publish(root / "clean.json", source)
                progress({"state": "ingested", **metrics})
            else:
                source = read_json(root / "clean.json")
                if not source:
                    raise ValueError("Ingest the dataset before analysis")
            if command in {"run", "analyze"}:
                from .analytics import analyze

                progress({"state": "analyzing", **source["metrics"]})
                report = analyze(root / source["db"], source["metrics"], rules)
                report.update(
                    id=run_id,
                    db=source["db"],
                    completed=now(),
                    rules=state["rules"],
                    configuration=rules.model_dump(),
                )
                publish(root / (run_id + ".json"), report)
                publish(root / "published.json", {"id": run_id})
                event(
                    "snapshot_published",
                    run_id=run_id,
                    resets=report["resets"],
                    incidents=len(report["incidents"]),
                    suspects=len(report["sleeping"]),
                )
                progress({"state": "complete", "completed": report["completed"]})
                return report
            return source
        except BaseException as exc:
            progress({"state": "failed", "error": type(exc).__name__, "completed": now()})
            event(
                "pipeline_failed",
                level=40,
                run_id=run_id,
                category=type(exc).__name__,
                detail=str(exc),
            )
            raise
