"""Local runtime, configuration and consistent snapshot publication."""

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "config/rules.json"
RUNTIME = ROOT / "runtime"
START = datetime(2026, 12, 7, tzinfo=UTC)
STEP = 300
SLOTS = 576
DAY = 288


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Pipeline(Settings):
    workers: Annotated[int, Field(ge=1, le=32)]
    batch_size: Annotated[int, Field(ge=1, le=10000)]
    max_pending_batches: Annotated[int, Field(ge=1, le=64)]


class Rules(Settings):
    pipeline: Pipeline
    prb_multipliers: dict[str, PositiveInt]
    incident_min_intervals: Annotated[int, Field(ge=1, le=SLOTS)]
    sleep_min_intervals: Annotated[int, Field(ge=1, le=DAY)]
    sleep_min_baseline_bytes: PositiveInt
    sleep_max_ratio: Annotated[float, Field(ge=0, lt=1)]

    @model_validator(mode="after")
    def check_units(self):
        if set(self.prb_multipliers) != {"ALPHA", "BRAVO", "CHARLIE"}:
            raise ValueError("Specify PRB units for all three vendors")
        return self


def load_rules(path=RULES):
    return Rules.model_validate_json(Path(path).read_bytes())


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_json(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def publish(path, value):
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(value, separators=(",", ":"), allow_nan=False), encoding="utf8")
    # A Windows reader may briefly hold the previous pointer open.
    for attempt in range(4):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.04 * (attempt + 1))


@contextmanager
def writer_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / "writer.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another pipeline is writing to this runtime") from exc
        yield


@contextmanager
def database(path, readonly=False):
    db = sqlite3.connect(
        path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc"), uri=True, timeout=5
    )
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            db.execute("PRAGMA journal_mode=WAL")
        with db:
            yield db
    finally:
        db.close()


class JsonLog(logging.Formatter):
    def format(self, record):
        return json.dumps(
            {
                "utc": now(),
                "level": record.levelname,
                "component": record.name,
                "event": record.getMessage(),
                **getattr(record, "fields", {}),
            }
        )


def setup_logging():
    folder = ROOT / "logs"
    folder.mkdir(exist_ok=True)
    log = logging.getLogger("shiftwatch")
    if log.handlers:
        return
    file = RotatingFileHandler(
        folder / "operations.log", maxBytes=2_000_000, backupCount=3, encoding="utf8"
    )
    file.setFormatter(JsonLog())
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    log.setLevel(logging.DEBUG)
    log.addHandler(file)
    log.addHandler(console)


def event(name, *, level=logging.INFO, **fields):
    logging.getLogger("shiftwatch").log(level, name, extra={"fields": fields})
