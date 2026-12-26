"""Data manager: downloads, datasets, CSV in and out, storage and backup."""

from __future__ import annotations

import csv
import io
import os
import re
import tempfile
from datetime import date

import sqlalchemy as sa
from fastapi import APIRouter, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import db as tables
from ..broker.base import Instrument
from ..errors import MarketLabError, NotFound, Unsupported
from ..history import Report, normalize
from ..intervals import get_interval
from ..timeutil import DAY, day_start, iso
from .deps import C, R

router = APIRouter(prefix="/data")
MAX_UPLOAD = 60 * 1024 * 1024


class Download(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=100)
    intervals: list[str] = Field(min_length=1, max_length=12)
    start: date
    end: date
    force: bool = False


@router.post("/download")
def download(body: Download, core: C, rt: R):
    if body.end < body.start:
        raise MarketLabError("The end date is before the start date.")
    for i in body.intervals:
        get_interval(i)
    work = [(rt.instruments.get(s).groww_symbol, i) for s in body.symbols for i in body.intervals]
    a, z = day_start(body.start), day_start(body.end) + DAY

    def run(job):
        reports = []
        for n, (symbol, interval) in enumerate(work):

            def progress(r: Report, n=n, symbol=symbol, interval=interval):
                part = r.done / r.chunks if r.chunks else 1
                job.update(
                    (n + part) / len(work),
                    f"{symbol} {interval}: piece {r.done} of {r.chunks}, {r.downloaded:,} candles",
                    current=r.dict(),
                )

            bars, r = rt.history.load(symbol, interval, a, z, force=body.force, on_progress=progress, cancelled=job.cancelled)
            reports.append(
                r.dict()
                | {
                    "candles": len(bars),
                    "available": {"start": iso(int(bars.ts[0])), "end": iso(int(bars.ts[-1]))} if len(bars) else None,
                }
            )
            job.update(detail_reports=len(reports))
        return {"reports": reports}

    title = f"{work[0][0]} {work[0][1]}" + (f" and {len(work) - 1} more" if len(work) > 1 else "")
    return core.jobs.start("download", f"Download {title}", run).dict()


@router.get("/datasets")
def datasets(rt: R):
    return rt.history.datasets()


@router.delete("/datasets")
def delete_dataset(source: str, symbol: str, interval: str, core: C, rt: R):
    n = rt.history.delete_dataset(source, symbol, interval)
    if not n:
        raise NotFound("That dataset is already gone.")
    if source == "csv":
        c = tables.candles.c
        left = core.db.one(sa.select(sa.func.count().label("n")).where(c.source == "csv", c.symbol == symbol))["n"]
        if not left:
            t = tables.instruments
            core.db.run(sa.delete(t).where(t.c.source == "csv", t.c.groww_symbol == symbol))
            rt.instruments._cache.pop(symbol, None)
    return {"deleted": n}


@router.get("/integrity")
def integrity(source: str, symbol: str, interval: str, rt: R):
    return rt.history.integrity(source, symbol, interval)


@router.get("/rows")
def rows(source: str, symbol: str, interval: str, core: C, offset: int = 0, limit: int = 200):
    """A page of stored candles, newest first."""
    c = tables.candles.c
    where = sa.and_(c.source == source, c.symbol == symbol, c.interval == interval)
    stmt = sa.select(c.ts, c.open, c.high, c.low, c.close, c.volume, c.oi).where(where)
    total = core.db.one(sa.select(sa.func.count().label("n")).where(where))["n"]
    page = core.db.all(stmt.order_by(c.ts.desc()).offset(offset).limit(min(limit, 1000)))
    return {"total": total, "rows": [{**r, "time": iso(r["ts"])} for r in page]}


@router.get("/export")
def export(source: str, symbol: str, interval: str, rt: R):
    b = rt.history.stored(source, symbol, interval)
    if not len(b):
        raise NotFound("That dataset is empty.")

    def lines():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time", "open", "high", "low", "close", "volume", "oi", "source"])
        for n, r in enumerate(b.rows()):
            w.writerow([iso(r[0]), *("" if v is None else v for v in r[1:]), source])
            if n % 2000 == 1999:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    prefix = "SIMULATED_" if source == "simulated" else ""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{prefix}{symbol}_{interval}") + ".csv"
    return StreamingResponse(lines(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


COLUMNS = {
    "time": ("time", "timestamp", "date", "datetime", "date_time"),
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
    "volume": ("volume", "vol", "v"),
    "oi": ("oi", "open_interest", "openinterest"),
}


@router.post("/import")
def import_csv(file: UploadFile, name: str, interval: str, rt: R, core: C):
    """Imported candles live under their own CSV- symbol and never mix with Groww's."""
    get_interval(interval)
    clean = re.sub(r"[^A-Z0-9_]", "", name.upper().replace(" ", "_").replace("-", "_"))[:40]
    if not clean:
        raise MarketLabError("Give the imported data a name with letters or numbers.")
    raw = file.file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise MarketLabError("The file is larger than 60 MB.")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
        header = [h.strip().lower().replace(" ", "_") for h in next(reader)]
    except (UnicodeDecodeError, StopIteration, csv.Error) as e:
        raise MarketLabError("That is not a readable CSV file.") from e
    at = {k: next((header.index(n) for n in names if n in header), None) for k, names in COLUMNS.items()}
    # Files that keep the date and the clock time in two columns.
    clock = header.index("time") if "date" in header and "time" in header else None
    if clock is not None:
        at["time"] = header.index("date")
    missing = [k for k in ("time", "open", "high", "low", "close") if at[k] is None]
    if missing:
        raise MarketLabError(f"The file has no column for: {', '.join(missing)}. Found: {', '.join(header[:12])}.")
    parsed = []
    for row in reader:
        if not row:
            continue
        cell = lambda k, row=row: row[at[k]].strip() if at[k] is not None and at[k] < len(row) else None  # noqa: E731
        t = cell("time")
        if clock is not None and t and clock < len(row):
            t = f"{t} {row[clock].strip()}"
        num = lambda k: (v.replace(",", "") if (v := cell(k)) else None)  # noqa: E731, B023
        parsed.append([float(t) if t and re.fullmatch(r"\d{9,13}", t) else t, *(num(k) for k in ("open", "high", "low", "close", "volume", "oi"))])
    symbol = f"CSV-{clean}"
    report = Report(symbol, interval, "csv", (0, 0))
    good = normalize(parsed, report)
    if not good:
        first = report.rejected[0]["problem"] if report.rejected else "no rows"
        raise MarketLabError(f"No usable candles in the file ({first}).")
    inst = Instrument(symbol, "NSE", "CASH", clean, name=f"Imported: {name}"[:200], instrument_type="EQ")
    core.db.upsert(tables.instruments, [{"source": "csv", **inst.dict()}])
    rt.history.store("csv", symbol, interval, good)
    rt.history._mark("csv", symbol, interval, good[0][0], good[-1][0] + 1, len(good))
    return {
        "symbol": symbol, "interval": interval, "candles": len(good), "duplicates": report.duplicates,
        "rejected": report.rejected_count, "examples": report.rejected, "first": iso(good[0][0]), "last": iso(good[-1][0]),
    }  # fmt: skip


@router.get("/storage")
def storage(core: C):
    counts = {}
    for t in tables.meta.sorted_tables:
        counts[t.name] = core.db.one(sa.select(sa.func.count().label("n")).select_from(t))["n"]
    size = None
    if core.db.dialect == "sqlite":
        path = core.db.engine.url.database
        size = sum(os.path.getsize(path + s) for s in ("", "-wal", "-shm") if os.path.exists(path + s))
    elif core.db.dialect == "postgresql":
        size = core.db.one(sa.text("select pg_database_size(current_database()) as n"))["n"]
    return {"database": core.db.dialect, "bytes": size, "rows": counts}


@router.get("/backup")
def backup(core: C):
    """A consistent copy of the database. It holds no Groww credentials: those are never stored in it."""
    if core.db.dialect != "sqlite":
        raise Unsupported("Use pg_dump to back up a PostgreSQL database.")
    folder = tempfile.mkdtemp(prefix="marketlab-")
    path = os.path.join(folder, "backup.db")
    with core.db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text("VACUUM INTO :p"), {"p": path})

    def clean() -> None:
        os.unlink(path)
        os.rmdir(folder)

    stamp = date.today().isoformat()
    return FileResponse(path, filename=f"marketlab-{stamp}.db", media_type="application/octet-stream", background=BackgroundTask(clean))


@router.post("/compact")
def compact(core: C):
    if core.db.dialect == "sqlite":
        with core.db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text("VACUUM"))
            conn.execute(sa.text("PRAGMA wal_checkpoint(TRUNCATE)"))
    return storage(core)
