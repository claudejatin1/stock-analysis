"""Scan a list of instruments with the same conditions strategies use, on closed candles."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from pydantic import BaseModel, Field

from . import indicators
from .db import Database
from .errors import AuthRequired, MarketLabError, NotFound
from .history import HistoryService, last_closed_boundary
from .instruments import InstrumentManager
from .intervals import get_interval
from .strategy import Evaluator, Group, _all, _c, _ind, _px, _val
from .timeutil import iso


@lru_cache
def universes() -> dict:
    return json.loads((Path(__file__).parent / "data" / "universes.json").read_text())


class ScanRequest(BaseModel):
    universe: str = "nifty50"  # a built-in list, "watchlist:<id>", "indices" or "custom"
    symbols: list[str] = Field([], max_length=500)
    interval: str = "1d"
    conditions: Group = Group()
    bars: int = Field(320, ge=60, le=2000)


def presets() -> list[dict]:
    ema = lambda n: _ind("ema", length=n)  # noqa: E731
    sma = lambda n: _ind("sma", length=n)  # noqa: E731
    st = _ind("supertrend", "direction", length=10, multiplier=3.0)
    items = [
        ("Up more than 2%", _all(_c(_ind("change_pct", length=1), ">", _val(2)))),
        ("Down more than 2%", _all(_c(_ind("change_pct", length=1), "<", _val(-2)))),
        ("Volume 2x average", _all(_c(_ind("relative_volume", length=20), ">", _val(2)))),
        ("RSI below 30", _all(_c(_ind("rsi", length=14), "<", _val(30)))),
        ("RSI above 70", _all(_c(_ind("rsi", length=14), ">", _val(70)))),
        ("EMA 9 crossed above EMA 21", _all(_c(ema(9), "crosses_above", ema(21)))),
        ("SMA 50 crossed above SMA 200", _all(_c(sma(50), "crosses_above", sma(200)))),
        ("MACD crossed above signal", _all(_c(_ind("macd", "macd"), "crosses_above", _ind("macd", "signal")))),
        ("New 20-bar high", _all(_c(_px("high"), ">", _ind("highest", length=20)))),
        ("New 20-bar low", _all(_c(_px("low"), "<", _ind("lowest", length=20)))),
        ("Breakout on volume", _all(_c(_px(), ">", _ind("highest", length=20)), _c(_ind("relative_volume", length=20), ">", _val(1.5)))),
        ("Supertrend is up", _all(_c(st, ">", _val(0)))),
        ("Supertrend turned up", _all(_c(st, "crosses_above", _val(0)))),
        ("Above EMA 200", _all(_c(_px(), ">", ema(200)))),
    ]  # fmt: skip
    return [{"name": n, "conditions": Group.model_validate(g).model_dump()} for n, g in items]


class Scanner:
    def __init__(self, db: Database, instruments: InstrumentManager, history: HistoryService):
        self.db, self.im, self.history = db, instruments, history

    def symbols(self, universe: str, custom: list[str] | None = None) -> list[str]:
        """groww_symbols of a list. Members the instrument file does not have are left out."""
        if universe == "custom":
            wanted = custom or []
        elif universe == "indices":
            return [i.groww_symbol for i in self.im.indices()]
        elif universe.startswith("watchlist:"):
            wl = self.db.doc_get("watchlist", universe.split(":", 1)[1])
            if not wl:
                raise NotFound("That watchlist no longer exists.")
            wanted = wl["symbols"]
        elif universe in universes():
            u = universes()[universe]
            wanted = [f"{u['exchange']}-{s}" for s in u["symbols"]]
        else:
            raise NotFound(f"Unknown list '{universe}'.")
        out = []
        for s in wanted:
            try:
                out.append(self.im.get(s).groww_symbol)
            except NotFound:
                continue
        return out

    def scan(self, req: ScanRequest, job=None) -> dict:
        if req.conditions.empty:
            raise MarketLabError("Add at least one condition to scan for.")
        iv = get_interval(req.interval)
        symbols = self.symbols(req.universe, req.symbols)
        if not symbols:
            raise MarketLabError("That list has no instruments.")
        matches, errors, scanned, latest = [], [], 0, None
        for n, symbol in enumerate(symbols):
            if job:
                job.check()
                job.update(n / len(symbols), f"{symbol} ({n + 1} of {len(symbols)})", matches=len(matches))
            try:
                bars, _ = self.history.recent(symbol, req.interval, req.bars)
                closed = int(np.searchsorted(bars.ts, last_closed_boundary(self.history.broker.now(), iv)))
                bars = bars.slice(0, closed)
                if len(bars) < 2:
                    raise MarketLabError("not enough candles")
                ev = Evaluator(bars)
                hit = bool(ev.group(req.conditions)[-1])
                scanned += 1
                latest = max(latest or 0, int(bars.ts[-1]))
                if hit:
                    matches.append({**self.im.get(symbol).dict(), **snapshot(ev)})
            except AuthRequired:
                raise
            except MarketLabError as e:
                errors.append({"symbol": symbol, "error": e.message})
        return {
            "matches": matches,
            "scanned": scanned,
            "errors": errors,
            "interval": req.interval,
            "candle": iso(latest),
            "basis": "SIMULATED" if self.history.broker.simulated else "HISTORICAL",
            "conditions": req.conditions.text(),
        }


def snapshot(ev: Evaluator) -> dict:
    b = ev.bars

    def last(id: str, params: dict, output: str | None = None) -> float | None:
        try:
            out = ev.indicator(id, indicators.clean_params(indicators.REGISTRY[id], params))
        except MarketLabError:
            return None
        v = out[output or next(iter(out))][-1]
        return None if v != v else round(float(v), 4)

    volume = b.volume[-1]
    return {
        "candle": iso(int(b.ts[-1])),
        "close": float(b.close[-1]),
        "change_pct": last("change_pct", {"length": 1}),
        "volume": None if volume != volume else float(volume),
        "relative_volume": last("relative_volume", {"length": 20}),
        "rsi": last("rsi", {"length": 14}),
        "supertrend": last("supertrend", {"length": 10, "multiplier": 3.0}, "direction"),
    }


def breadth(quotes: list[dict], names: dict[str, str]) -> dict:
    """Advancers, decliners and leaders from quotes that have a real previous close."""
    known = [q for q in quotes if q.get("change_pct") is not None and q.get("ltp")]
    rank = sorted(known, key=lambda q: q["change_pct"])
    row = lambda q: {**q, "name": names.get(q["symbol"], q["symbol"])}  # noqa: E731
    active = sorted((q for q in known if q.get("volume")), key=lambda q: -q["volume"] * q["ltp"])
    return {
        "total": len(quotes),
        "with_data": len(known),
        "advancers": sum(q["change_pct"] > 0 for q in known),
        "decliners": sum(q["change_pct"] < 0 for q in known),
        "unchanged": sum(q["change_pct"] == 0 for q in known),
        "average_change": sum(q["change_pct"] for q in known) / len(known) if known else None,
        "gainers": [row(q) for q in rank[::-1][:8] if q["change_pct"] > 0],
        "losers": [row(q) for q in rank[:8] if q["change_pct"] < 0],
        "active": [{**row(q), "value": q["volume"] * q["ltp"]} for q in active[:8]],
    }
