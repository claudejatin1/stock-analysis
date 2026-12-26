"""Historical candles: split a range into requests Groww allows, retry, validate, store, and report exactly what
was and was not received. Stored candles are only ever added to or refreshed, never deleted by a short answer."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import sqlalchemy as sa

from . import timeutil
from .broker.base import Broker, Instrument
from .db import Database, candles, coverage
from .errors import AuthRequired, Cancelled, MarketLabError, NotFound, NotPermitted, RateLimited, UpstreamError
from .instruments import InstrumentManager
from .intervals import Interval, get_interval
from .timeutil import DAY, day_start, iso, ist_date

log = logging.getLogger("marketlab.history")


@dataclass
class Bars:
    """Candles as arrays, oldest first."""

    symbol: str
    interval: str
    ts: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray  # NaN where the source gave none
    oi: np.ndarray

    def __len__(self) -> int:
        return len(self.ts)

    def slice(self, a: int, b: int) -> Bars:
        cols = (getattr(self, k)[a:b] for k in ("ts", "open", "high", "low", "close", "volume", "oi"))
        return Bars(self.symbol, self.interval, *cols)

    @classmethod
    def from_rows(cls, symbol: str, interval: str, rows: list) -> Bars:
        a = np.array(
            [[math.nan if v is None else v for v in r] for r in rows], dtype=float
        ).reshape(-1, 7)
        return cls(symbol, interval, a[:, 0].astype(np.int64), *(a[:, k] for k in range(1, 7)))

    def rows(self) -> list[list]:
        def clean(v: float) -> float | None:
            return None if v != v else v

        cols = (self.open, self.high, self.low, self.close, self.volume, self.oi)
        lists = [c.tolist() for c in cols]
        return [
            [t, *(clean(c[i]) for c in lists)] for i, t in enumerate(self.ts.tolist())
        ]


@dataclass
class Report:
    symbol: str
    interval: str
    source: str
    requested: tuple[int, int]
    chunks: int = 0
    done: int = 0
    downloaded: int = 0
    from_cache: bool = False
    duplicates: int = 0
    rejected: list[dict] = field(default_factory=list)
    rejected_count: int = 0
    failed: list[dict] = field(default_factory=list)
    empty: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        d["requested"] = {"start": iso(self.requested[0]), "end": iso(self.requested[1])}
        return d


def normalize(raw: list, report: Report | None = None) -> list[tuple]:
    """Groww's rows ([time, o, h, l, c, volume, oi]) to clean, sorted, unique tuples. A row that cannot be a real
    candle is dropped and reported; missing volume or OI stays None."""
    out: dict[int, tuple] = {}
    for row in raw:
        problem = None
        try:
            ts = timeutil.parse_time(row[0])
            o, h, l, c = (float(row[k]) for k in range(1, 5))
            v = float(row[5]) if len(row) > 5 and row[5] is not None else None
            oi = float(row[6]) if len(row) > 6 and row[6] is not None else None
            if not all(math.isfinite(x) for x in (o, h, l, c)):
                problem = "price is not a number"
            elif min(o, h, l, c) <= 0:
                problem = "price is zero or negative"
            elif h < max(o, c, l) or l > min(o, c, h):
                problem = "high/low do not contain open/close"
            elif v is not None and (v < 0 or not math.isfinite(v)):
                problem = "negative volume"
        except (TypeError, ValueError, IndexError):
            problem = "missing or unreadable values"
            ts = None
        if problem:
            if report is not None:
                report.rejected_count += 1
                if len(report.rejected) < 20:
                    report.rejected.append({"time": iso(ts) if ts else str(row[:1]), "problem": problem})
            continue
        if ts in out and report is not None:
            report.duplicates += 1
        out[ts] = (ts, o, h, l, c, v, oi)
    return [out[k] for k in sorted(out)]


def split_range(start: int, end: int, interval: Interval) -> list[tuple[int, int]]:
    """Consecutive [start, end) pieces no longer than Groww allows. Cuts fall on day, week (Monday) or month
    boundaries, so a candle is never split between two requests."""
    out = []
    cur = start
    while cur < end:
        limit = ist_date(cur) + timedelta(days=interval.max_days - 1)
        if interval.code == "1w":
            limit -= timedelta(days=limit.weekday())
        elif interval.code == "1M":
            limit = limit.replace(day=1)
        stop = min(end, day_start(limit))
        if stop <= cur:
            stop = min(end, cur + interval.max_days * DAY)
        out.append((cur, stop))
        cur = stop
    return out


def subtract(start: int, end: int, covered: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Parts of [start, end) that no covered range includes."""
    out, cur = [], start
    for a, b in sorted(covered):
        if b <= cur:
            continue
        if a >= end:
            break
        if a > cur:
            out.append((cur, a))
        cur = max(cur, b)
    if cur < end:
        out.append((cur, end))
    return out


def merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def bucket_start(ts: float, interval: Interval) -> int:
    """Open time of the candle that contains `ts`. Intraday candles count from the 09:15 open."""
    d = day_start(ist_date(ts))
    if interval.intraday:
        anchor = d + timeutil.OPEN_MIN * 60
        return int(anchor + (ts - anchor) // interval.seconds * interval.seconds)
    if interval.code == "1w":
        return day_start(ist_date(ts) - timedelta(days=ist_date(ts).weekday()))
    if interval.code == "1M":
        return day_start(ist_date(ts).replace(day=1))
    return d


def last_closed_boundary(now: float, interval: Interval) -> int:
    """Candles opening before this moment are final. The candle still forming is fetched again next time."""
    if interval.code == "1d" and timeutil.minute_of_day(now) >= timeutil.CLOSE_MIN + 15:
        return day_start(ist_date(now)) + DAY
    return bucket_start(now, interval)


class HistoryService:
    def __init__(self, db: Database, broker: Broker, instruments: InstrumentManager, sleep=time.sleep):
        self.db, self.broker, self.instruments = db, broker, instruments
        self._locks: dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()
        self._sleep = sleep

    def _lock(self, *key) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    @staticmethod
    def source_of(inst: Instrument, broker: Broker) -> str:
        return "csv" if inst.groww_symbol.startswith("CSV-") else broker.source

    # ── storage ──
    def covered(self, source: str, symbol: str, interval: str) -> list[tuple[int, int]]:
        c = coverage.c
        rows = self.db.all(
            sa.select(c.start_ts, c.end_ts).where(c.source == source, c.symbol == symbol, c.interval == interval)
        )
        return merge([(r["start_ts"], r["end_ts"]) for r in rows])

    def stored(
        self,
        source: str,
        symbol: str,
        interval: str,
        start: int | None = None,
        end: int | None = None,
        last: int | None = None,
    ) -> Bars:
        c = candles.c
        stmt = sa.select(c.ts, c.open, c.high, c.low, c.close, c.volume, c.oi).where(
            c.source == source, c.symbol == symbol, c.interval == interval
        )
        if start is not None:
            stmt = stmt.where(c.ts >= start)
        if end is not None:
            stmt = stmt.where(c.ts < end)
        with self.db.engine.connect() as conn:
            if last:
                rows = [tuple(r) for r in conn.execute(stmt.order_by(c.ts.desc()).limit(last))][::-1]
            else:
                rows = [tuple(r) for r in conn.execute(stmt.order_by(c.ts))]
        return Bars.from_rows(symbol, interval, rows)

    def store(self, source: str, symbol: str, interval: str, rows: list[tuple]) -> None:
        keys = ("ts", "open", "high", "low", "close", "volume", "oi")
        base = {"source": source, "symbol": symbol, "interval": interval}
        self.db.upsert(candles, [{**base, **dict(zip(keys, r, strict=True))} for r in rows])

    def _mark(self, source: str, symbol: str, interval: str, start: int, end: int, count: int) -> None:
        if end <= start:
            return
        with self.db.engine.begin() as conn:
            conn.execute(
                sa.insert(coverage).values(
                    source=source, symbol=symbol, interval=interval, start_ts=start, end_ts=end,
                    candles=count, fetched_at=int(time.time()),
                )
            )  # fmt: skip

    # ── download ──
    def ensure(
        self,
        symbol: str,
        interval: str,
        start: float,
        end: float,
        *,
        force: bool = False,
        on_progress: Callable[[Report], None] | None = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> Report:
        """Make [start, end) available locally, asking Groww only for the parts not stored yet."""
        inst = self.instruments.get(symbol)
        iv = get_interval(interval)
        now = self.broker.now()
        source = self.source_of(inst, self.broker)
        start, end = int(start), int(min(end, now + 1))
        report = Report(inst.groww_symbol, interval, source, (start, end))
        if source == "csv":
            report.from_cache = True
            return report
        floor = day_start(timeutil.DATA_START)
        if start < floor:
            report.notes.append("Groww's history starts in 2020; the earlier part of the request is not available.")
            start = floor
        if not iv.intraday:
            start = bucket_start(start, iv)
        if inst.expiry_date:
            end = min(end, day_start(date.fromisoformat(inst.expiry_date)) + DAY)
        if start >= end:
            return report
        with self._lock(source, inst.groww_symbol, interval):
            have = [] if force else self.covered(source, inst.groww_symbol, interval)
            missing = subtract(start, end, have)
            work = [piece for a, b in missing for piece in split_range(a, b, iv)]
            report.chunks = len(work)
            report.from_cache = not work
            if on_progress:
                on_progress(report)
            for a, b in reversed(work):  # newest first, so a chart can show recent data early
                if cancelled():
                    raise Cancelled("Download cancelled. Everything received so far was kept.", report=report.dict())
                self._fetch_chunk(inst, iv, source, a, b, report, cancelled)
                report.done += 1
                if on_progress:
                    on_progress(report)
        return report

    def _fetch_chunk(self, inst: Instrument, iv: Interval, source, a, b, report: Report, cancelled) -> None:
        for attempt in range(4):
            try:
                raw = self.broker.candles(inst, iv.code, a, b - 1)
                break
            except (AuthRequired, NotFound, NotPermitted):  # every other piece would fail the same way
                raise
            except (UpstreamError, RateLimited) as e:
                retry = isinstance(e, RateLimited) or e.details.get("retryable")
                if attempt == 3 or not retry or cancelled():
                    report.failed.append({"start": iso(a), "end": iso(b), "error": e.message})
                    log.warning("chunk %s %s %s failed: %s", inst.groww_symbol, iv.code, iso(a), e.message)
                    return
                self._sleep((5 if isinstance(e, RateLimited) else 1) * 2**attempt)
        rows = [r for r in normalize(raw, report) if a <= r[0] < b]
        self.store(source, inst.groww_symbol, iv.code, rows)
        report.downloaded += len(rows)
        if not rows:
            report.empty.append({"start": iso(a), "end": iso(b)})
        # Never mark the forming candle, or a range that lost rows to validation, as complete.
        final = min(b, last_closed_boundary(self.broker.now(), iv))
        self._mark(source, inst.groww_symbol, iv.code, a, final, len(rows))

    def load(self, symbol: str, interval: str, start: float, end: float, **kw) -> tuple[Bars, Report]:
        """Ensure, then read. Raises when nothing at all is available."""
        report = self.ensure(symbol, interval, start, end, **kw)
        bars = self.stored(report.source, report.symbol, interval, int(start), int(end))
        if not len(bars) and report.failed:
            raise UpstreamError(f"No candles for {report.symbol}: {report.failed[0]['error']}")
        return bars, report

    def recent(self, symbol: str, interval: str, count: int, before: float | None = None, **kw) -> tuple[Bars, Report]:
        """The last `count` candles before a time. Looks further back until it has enough or the history ends."""
        inst = self.instruments.get(symbol)
        iv = get_interval(interval)
        source = self.source_of(inst, self.broker)
        end = int(before if before is not None else self.broker.now() + 1)
        if inst.expiry_date:  # an expired contract's last candles are at its expiry, not now
            end = min(end, day_start(date.fromisoformat(inst.expiry_date)) + DAY)
        if source == "csv":
            return self.stored(source, inst.groww_symbol, interval, end=end, last=count), Report(
                inst.groww_symbol, interval, source, (0, end), from_cache=True
            )
        per_day = max(1.0, timeutil.SESSION_MINUTES / iv.minutes) if iv.intraday else 1440 / iv.minutes * 7 / 5
        days = int(count / per_day * (7 / 5) * 1.12) + 6
        floor = day_start(timeutil.DATA_START)
        report = None
        for _ in range(4):
            start = max(floor, end - days * DAY)
            report = self.ensure(symbol, interval, start, end, **kw)
            bars = self.stored(source, inst.groww_symbol, interval, end=end, last=count)
            if len(bars) >= count or start <= floor or report.failed:
                break
            if inst.segment == "FNO" and len(bars) and report.empty:
                break  # before the contract was listed
            days *= 2
        if not len(bars) and report.failed:
            raise UpstreamError(f"No candles for {report.symbol}: {report.failed[0]['error']}")
        return bars, report

    # ── datasets ──
    def datasets(self) -> list[dict]:
        c = candles.c
        rows = self.db.all(
            sa.select(
                c.source, c.symbol, c.interval,
                sa.func.count().label("candles"), sa.func.min(c.ts).label("first"), sa.func.max(c.ts).label("last"),
            ).group_by(c.source, c.symbol, c.interval)
        )  # fmt: skip
        k = coverage.c
        fetched = {
            (r["source"], r["symbol"], r["interval"]): r["at"]
            for r in self.db.all(
                sa.select(k.source, k.symbol, k.interval, sa.func.max(k.fetched_at).label("at")).group_by(
                    k.source, k.symbol, k.interval
                )
            )
        }
        out = []
        for r in rows:
            try:
                inst = self.instruments.get(r["symbol"])
                ex, seg = inst.exchange, inst.segment
            except MarketLabError:
                ex, seg = r["symbol"].split("-")[0], "FNO" if r["symbol"].count("-") >= 3 else "CASH"
            out.append(
                {
                    **r,
                    "exchange": ex,
                    "segment": seg,
                    "first": iso(r["first"]),
                    "last": iso(r["last"]),
                    "downloaded_at": iso(fetched.get((r["source"], r["symbol"], r["interval"]))),
                    "source_label": {"groww": "Groww", "simulated": "Simulated sample", "csv": "Imported CSV"}[
                        r["source"]
                    ],
                }
            )
        return sorted(out, key=lambda r: (r["source"], r["symbol"], r["interval"]))

    def delete_dataset(self, source: str, symbol: str, interval: str) -> int:
        n = 0
        for t in (candles, coverage):
            n = max(n, self.db.run(sa.delete(t).where(t.c.source == source, t.c.symbol == symbol, t.c.interval == interval)))
        return n

    def integrity(self, source: str, symbol: str, interval: str) -> dict:
        """Compare what is stored with the trading calendar. Holidays before 2026 are not known to the app, so a
        weekday without candles is confirmed as a holiday only when NIFTY has none that day either."""
        iv = get_interval(interval)
        b = self.stored(source, symbol, interval)
        if not len(b):
            raise NotFound("That dataset is empty.")
        bad = int(np.sum((b.high < np.maximum(b.open, b.close)) | (b.low > np.minimum(b.open, b.close))))
        result = {
            "candles": len(b),
            "duplicates": int(len(b) - len(np.unique(b.ts))),
            "invalid": bad,
            "zero_volume": int(np.sum(b.volume == 0)),
            "no_volume": int(np.sum(np.isnan(b.volume))),
            "no_oi": int(np.sum(np.isnan(b.oi))),
            "missing_days": [],
            "short_days": [],
            "coverage": [{"start": iso(a), "end": iso(z)} for a, z in self.covered(source, symbol, interval)],
        }
        if iv.minutes > 1440:
            return result
        day_of = (b.ts + timeutil.IST_OFFSET) // DAY
        days, counts = np.unique(day_of, return_counts=True)
        have = {date(1970, 1, 1) + timedelta(days=int(d)): int(n) for d, n in zip(days, counts, strict=True)}
        first, last = min(have), max(have)
        ref = self.stored(source, "NSE-NIFTY", "1d", day_start(first), day_start(last) + DAY)
        ref_days = {ist_date(t) for t in ref.ts.tolist()}
        ref_span = (min(ref_days), max(ref_days)) if ref_days else None
        expected = math.ceil(timeutil.SESSION_MINUTES / iv.minutes) if iv.intraday else 1
        d = first
        while d <= last:
            if d.weekday() < 5 and d not in timeutil.holidays():
                n = have.get(d, 0)
                if not n:
                    known = d.year in timeutil.calendar_years()
                    closed = ref_span and ref_span[0] <= d <= ref_span[1] and d not in ref_days
                    if not closed:
                        result["missing_days"].append({"date": d.isoformat(), "certain": known or bool(ref_span)})
                elif iv.intraday and n < expected and d != ist_date(self.broker.now()):
                    result["short_days"].append({"date": d.isoformat(), "candles": n, "expected": expected})
            d += timedelta(days=1)
        result["missing_total"], result["short_total"] = len(result["missing_days"]), len(result["short_days"])
        result["missing_days"], result["short_days"] = result["missing_days"][:200], result["short_days"][:200]
        result["calendar_note"] = (
            "Checked against NIFTY's own trading days." if ref_span else
            "Holidays before 2026 are not in the app's calendar. Download NIFTY 1d for the same period to tell "
            "holidays from missing data."
        )  # fmt: skip
        return result
