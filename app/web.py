"""Local, read-only HTTP interface to immutable analysis snapshots."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path as PathParam, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from .analytics import cell_series
from .store import ROOT, RUNTIME, database, read_json, writer_lock


def create_app(root=RUNTIME):
    root = Path(root)
    static = ROOT / "app/static"
    api = FastAPI(title="ShiftWatch", docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(GZipMiddleware, minimum_size=1800)

    @api.middleware("http")
    async def headers(request, call_next):
        res = await call_next(request)
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers["X-Frame-Options"] = "DENY"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
        return res

    @lru_cache(maxsize=2)
    def snapshot(key):
        report = read_json(root / (key + ".json"))
        if report is None:
            raise HTTPException(404, "Snapshot unavailable")
        return report

    def current():
        ref = read_json(root / "published.json")
        if not ref:
            raise HTTPException(503, "Awaiting first successful analysis")
        return snapshot(ref["id"])

    @api.get("/api/health")
    def health():
        return {"service": "ShiftWatch", "published": (root / "published.json").exists()}

    @api.get("/api/pipeline/status")
    def status():
        state = read_json(root / "status.json", {"state": "idle"})
        if state["state"] in {"ingesting", "analyzing"}:
            try:
                with writer_lock(root):
                    state = read_json(root / "status.json")
                    if state["state"] in {"ingesting", "analyzing"}:
                        state = {**state, "state": "interrupted"}
            except RuntimeError:
                pass
        ref = read_json(root / "published.json", {})
        return {**state, "snapshot": ref.get("id")}

    @api.get("/api/summary")
    def summary():
        # A single response supplies a coherent set of KPIs, aggregates and state
        # codes. Subsequent detail requests explicitly name this snapshot.
        return JSONResponse(current())

    @api.get("/api/cells/{cell_id}/timeseries")
    def timeseries(
        cell_id: Annotated[str, PathParam(max_length=80, pattern=r"^[A-Za-z0-9_-]+$")],
        version: Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")],
    ):
        report = snapshot(version)
        meta = next((c for c in report["cells"] if c["cell"] == cell_id), None)
        if not meta:
            raise HTTPException(404, "Unknown cell")
        with database(root / report["db"], True) as db:
            s = cell_series(db, cell_id, report["multipliers"][meta["vendor"]])
        return {k: s[k] for k in ("volume", "users", "prb", "avail")}

    @api.get("/")
    def index():
        return FileResponse(static / "index.html")

    api.mount("/static", StaticFiles(directory=static), name="static")
    return api
