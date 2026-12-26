"""Instruments, quotes, candles, breadth, watchlists, scanner, research and options."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from .. import pricing, timeutil
from ..errors import MarketLabError, NotFound
from ..options import PayoffRequest, payoff
from ..scanner import ScanRequest, breadth, presets, universes
from .deps import C, R

router = APIRouter()


# ── instruments ──
@router.get("/instruments/search")
def search(
    rt: R, q: str = "", exchange: str | None = None, segment: str | None = None, kind: str | None = None,
    underlying: str | None = None, expiry: str | None = None, limit: Annotated[int, Query(le=200)] = 30, offset: int = 0,
):  # fmt: skip
    return rt.instruments.search(q, exchange, segment, kind, underlying, expiry, limit, offset)


@router.get("/instruments/detail")
def detail(symbol: str, rt: R):
    return rt.instruments.get(symbol).dict()


@router.get("/instruments/all")
def all_symbols(rt: R):
    """Indices, stocks and futures in short form, for the chart's own symbol search."""
    return [[r["groww_symbol"], r["name"] or r["trading_symbol"], r["instrument_type"]] for r in rt.instruments.cash_symbols()]


@router.get("/instruments/indices")
def indices(rt: R):
    return [i.dict() for i in rt.instruments.indices()]


@router.get("/instruments/underlyings")
def underlyings(rt: R):
    return rt.instruments.underlyings()


@router.get("/instruments/expiries")
def expiries(exchange: str, underlying: str, rt: R, year: int | None = None, month: int | None = None):
    if year:
        return rt.instruments.expiries(exchange, underlying, year, month)
    return rt.instruments.live_expiries(exchange, underlying)


@router.get("/instruments/contracts")
def contracts(exchange: str, underlying: str, expiry: str, rt: R):
    return [c.dict() for c in rt.instruments.contracts(exchange, underlying, expiry)]


@router.post("/instruments/refresh")
def refresh(rt: R):
    out = rt.instruments.refresh()
    rt.instrument_error = None
    return out


# ── prices ──
@router.get("/quote")
def quote(symbol: str, rt: R):
    """Everything get_quote returned, unchanged, beside the app's own view of the price."""
    inst = rt.instruments.get(symbol)
    if inst.groww_symbol.startswith("CSV-"):
        raise MarketLabError("Imported data has no live quote.")
    return {"instrument": inst.dict(), "quote": rt.hub.quote(inst.groww_symbol), "raw": rt.broker.quote(inst)}


@router.get("/candles")
def candles(
    symbol: str, interval: str, rt: R, start: int | None = None, end: int | None = None,
    limit: Annotated[int, Query(ge=1, le=20000)] = 500,
):  # fmt: skip
    """Rows are [epoch seconds, open, high, low, close, volume|null, oi|null], oldest first, end exclusive."""
    now = rt.broker.now()
    if start is not None:
        bars, report = rt.history.load(symbol, interval, start, end or now + 1)
        if len(bars) > limit:
            bars = bars.slice(len(bars) - limit, len(bars))
    else:
        bars, report = rt.history.recent(symbol, interval, limit, before=end)
    return {"symbol": report.symbol, "interval": interval, "source": report.source, "rows": bars.rows(), "report": report.dict()}


@router.get("/universes")
def list_universes(core: C):
    out = [{"id": k, "name": v["name"], "count": len(v["symbols"]), "as_of": v.get("as_of")} for k, v in universes().items()]
    out.append({"id": "indices", "name": "Indices", "count": None, "as_of": None})
    return out + [
        {"id": f"watchlist:{w['id']}", "name": w["name"], "count": len(w["symbols"]), "as_of": None}
        for w in core.db.doc_list("watchlist")
    ]


@router.get("/universes/{id}")
def universe(id: str, rt: R):
    return [rt.instruments.get(s).dict() for s in rt.scanner.symbols(id)]


@router.get("/breadth")
def get_breadth(rt: R, universe: str = "nifty50"):
    """From the live quotes the server already follows. The page subscribes to the list first."""
    symbols = rt.scanner.symbols(universe)
    names = {s: rt.instruments.get(s).trading_symbol for s in symbols}
    quotes = [rt.hub.quote(s) for s in symbols]
    return breadth(quotes, names) | {"universe": universe, "statuses": sorted({q["status"] for q in quotes})}


# ── watchlists ──
class Watchlist(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    symbols: list[str] = Field([], max_length=300)


@router.get("/watchlists")
def watchlists(core: C):
    return sorted(core.db.doc_list("watchlist"), key=lambda w: w["created_at"])


@router.post("/watchlists")
def create_watchlist(body: Watchlist, core: C, rt: R):
    symbols, unknown = _known(rt, body.symbols)
    return core.db.doc_put("watchlist", {"name": body.name.strip(), "symbols": symbols}) | {"unknown": unknown}


@router.put("/watchlists/{id}")
def save_watchlist(id: str, body: Watchlist, core: C, rt: R):
    if not core.db.doc_get("watchlist", id):
        raise NotFound("That watchlist no longer exists.")
    symbols, unknown = _known(rt, body.symbols)
    return core.db.doc_put("watchlist", {"name": body.name.strip(), "symbols": symbols}, id) | {"unknown": unknown}


@router.delete("/watchlists/{id}")
def delete_watchlist(id: str, core: C):
    if not core.db.doc_delete("watchlist", id):
        raise NotFound("That watchlist no longer exists.")
    return {"ok": True}


def _known(rt, symbols: list[str]) -> tuple[list[str], list[str]]:
    """Imported lists may hold trading symbols; keep what resolves and report the rest."""
    good, bad = [], []
    for s in symbols:
        try:
            good.append(rt.instruments.get(s.strip()).groww_symbol)
        except NotFound:
            bad.append(s)
    return list(dict.fromkeys(good)), bad


# ── scanner ──
@router.get("/scanner/presets")
def scanner_presets():
    return presets()


@router.post("/scanner/run")
def run_scan(body: ScanRequest, core: C, rt: R):
    return core.jobs.start("scan", f"Scan {body.universe} {body.interval}", lambda job: rt.scanner.scan(body, job)).dict()


class SavedScan(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scan: ScanRequest


@router.get("/scanner/saved")
def saved_scans(core: C):
    return core.db.doc_list("scan")


@router.post("/scanner/saved")
def save_scan(body: SavedScan, core: C):
    return core.db.doc_put("scan", body.model_dump())


@router.delete("/scanner/saved/{id}")
def delete_scan(id: str, core: C):
    core.db.doc_delete("scan", id)
    return {"ok": True}


# ── research ──
@router.get("/research/overview")
def research(symbol: str, rt: R, days: Annotated[int, Query(ge=60, le=2500)] = 365, benchmark: str | None = None):
    return rt.research.overview(symbol, days, benchmark)


class Compare(BaseModel):
    symbols: list[str]
    days: int = Field(365, ge=60, le=2500)


@router.post("/research/compare")
def compare(body: Compare, rt: R):
    return rt.research.compare(body.symbols, body.days)


# ── options ──
@router.get("/options/chain")
def chain(exchange: str, underlying: str, expiry: str, core: C, rt: R):
    return rt.options.chain(exchange, underlying, expiry, core.prefs.value.rate_percent / 100)


@router.get("/options/oi-history")
def oi_history(exchange: str, underlying: str, expiry: str, rt: R):
    return rt.options.oi_history(exchange, underlying, expiry)


@router.post("/options/payoff")
def calc_payoff(body: PayoffRequest, core: C, rt: R):
    return payoff(body, rt.broker.now(), core.prefs.charges())


class GreeksRequest(BaseModel):
    type: Literal["CE", "PE"]
    spot: float = Field(gt=0)
    strike: float = Field(gt=0)
    expiry: str
    premium: float | None = Field(None, gt=0)
    iv_percent: float | None = Field(None, gt=0, le=500)
    rate_percent: float = Field(6.5, ge=0, le=20)


@router.post("/options/greeks")
def calc_greeks(body: GreeksRequest, rt: R):
    t = pricing.years_to_expiry(rt.broker.now(), body.expiry)
    if t <= 0:
        raise MarketLabError("That contract has expired.")
    rate = body.rate_percent / 100
    iv = body.iv_percent / 100 if body.iv_percent else None
    if iv is None:
        if not body.premium:
            raise MarketLabError("Enter a premium or a volatility.")
        iv = pricing.implied_vol(body.type, body.premium, body.spot, body.strike, t, rate)
        if not iv:
            raise MarketLabError("No volatility gives that premium. It may be below the option's intrinsic value.")
    return {
        "price": float(pricing.price(body.type, body.spot, body.strike, t, rate, iv)),
        "iv_percent": iv * 100,
        "days": t * 365,
        "expires": timeutil.iso(pricing.expiry_ts(body.expiry)),
        **pricing.greeks(body.type, body.spot, body.strike, t, rate, iv),
        "note": "Black-Scholes estimate for a European option. Not a Groww value.",
    }
