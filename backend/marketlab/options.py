"""Option chain, open-interest snapshots, analytics and multi-leg payoff."""

from __future__ import annotations

import math
import time
from datetime import date
from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field

from . import pricing
from .broker.base import Broker
from .charges import ChargeModel, add
from .db import Database, oi_snapshots
from .errors import MarketLabError, NotFound
from .instruments import InstrumentManager
from .timeutil import day_start, iso, ist_date

SNAPSHOT_EVERY = 60  # seconds between stored open-interest snapshots


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


class OptionsService:
    def __init__(self, db: Database, broker: Broker, instruments: InstrumentManager):
        self.db, self.broker, self.im = db, broker, instruments
        self._cache: dict[tuple, tuple[float, dict]] = {}

    def chain(self, exchange: str, underlying: str, expiry: str, rate: float = 0.065) -> dict:
        """Prices, volume, OI and Greeks come from get_option_chain as sent. Our own model values are added beside
        them under `model`, never in their place."""
        key = (self.broker.source, exchange, underlying, expiry)
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < 3:
            return hit[1]
        raw = self.broker.option_chain(exchange, underlying, expiry)
        spot = _f(raw.get("underlying_ltp"))
        if not spot or not raw.get("strikes"):
            raise NotFound(f"Groww returned no option chain for {underlying} {expiry}.")
        contracts = {
            (c.strike_price, c.instrument_type): c for c in self.im.contracts(exchange, underlying, expiry) if c.is_option
        }
        now = self.broker.now()
        t = pricing.years_to_expiry(now, expiry)
        base = self._baseline(key[0], f"{exchange}:{underlying}", expiry, now)
        rows = []
        for text, sides in raw["strikes"].items():
            strike = float(text)
            row: dict = {"strike": strike}
            for side in ("CE", "PE"):
                d = sides.get(side)
                if not d:
                    row[side] = None
                    continue
                ltp, oi = _f(d.get("ltp")), _f(d.get("open_interest"))
                iv = pricing.implied_vol(side, ltp, spot, strike, t, rate) if ltp else None
                inst = contracts.get((strike, side))
                before = base["values"].get((strike, side)) if base else None
                g = d.get("greeks") or {}
                row[side] = {
                    "symbol": inst.groww_symbol if inst else None,
                    "trading_symbol": d.get("trading_symbol"),
                    "lot_size": inst.lot_size if inst else None,
                    "ltp": ltp,
                    "volume": _f(d.get("volume")),
                    "oi": oi,
                    "oi_change": oi - before if oi is not None and before is not None else None,
                    "itm": strike < spot if side == "CE" else strike > spot,
                    "greeks": {k: _f(g.get(k)) for k in ("delta", "gamma", "theta", "vega", "rho", "iv")},
                    "model": {**pricing.greeks(side, spot, strike, t, rate, iv), "iv": iv * 100} if iv else None,
                }
            rows.append(row)
        rows.sort(key=lambda r: r["strike"])
        self._snapshot(key[0], f"{exchange}:{underlying}", expiry, now, rows)
        out = {
            "exchange": exchange,
            "underlying": underlying,
            "expiry": expiry,
            "spot": spot,
            "time": iso(now),
            "source": self.broker.source,
            "days_to_expiry": (date.fromisoformat(expiry) - ist_date(now)).days,
            "rate_percent": rate * 100,
            "rows": rows,
            "analytics": analytics(rows, spot),
            "oi_baseline": base["time"] if base else None,
        }
        self._cache[key] = (time.time(), out)
        return out

    # ── open interest over time ──
    def _snapshot(self, source: str, und: str, expiry: str, now: float, rows: list[dict]) -> None:
        c = oi_snapshots.c
        where = sa.and_(c.source == source, c.underlying == und, c.expiry == expiry)
        last = self.db.one(sa.select(sa.func.max(c.ts).label("ts")).where(where))["ts"]
        if last and 0 <= now - last < SNAPSHOT_EVERY:
            return
        pick = lambda r, s, k: r[s][k] if r[s] else None  # noqa: E731
        self.db.upsert(
            oi_snapshots,
            [
                {
                    "source": source, "underlying": und, "expiry": expiry, "ts": int(now), "strike": r["strike"],
                    "ce_oi": pick(r, "CE", "oi"), "pe_oi": pick(r, "PE", "oi"),
                    "ce_ltp": pick(r, "CE", "ltp"), "pe_ltp": pick(r, "PE", "ltp"),
                }
                for r in rows
            ],
        )  # fmt: skip

    def _baseline(self, source: str, und: str, expiry: str, now: float) -> dict | None:
        """The comparison point for OI change: the last snapshot of an earlier day, else today's first one."""
        c = oi_snapshots.c
        where = sa.and_(c.source == source, c.underlying == und, c.expiry == expiry)
        today = day_start(ist_date(now))
        ts = self.db.one(sa.select(sa.func.max(c.ts).label("t")).where(where, c.ts < today))["t"]
        if ts is None:
            ts = self.db.one(sa.select(sa.func.min(c.ts).label("t")).where(where, c.ts >= today, c.ts < now))["t"]
        if ts is None:
            return None
        values = {}
        for r in self.db.all(sa.select(oi_snapshots).where(where, c.ts == ts)):
            values[(r["strike"], "CE")], values[(r["strike"], "PE")] = r["ce_oi"], r["pe_oi"]
        return {"time": iso(ts), "values": values}

    def oi_history(self, exchange: str, underlying: str, expiry: str, limit: int = 500) -> list[dict]:
        c = oi_snapshots.c
        stmt = (
            sa.select(c.ts, sa.func.sum(c.ce_oi).label("ce"), sa.func.sum(c.pe_oi).label("pe"))
            .where(c.source == self.broker.source, c.underlying == f"{exchange}:{underlying}", c.expiry == expiry)
            .group_by(c.ts)
            .order_by(c.ts.desc())
            .limit(limit)
        )
        rows = self.db.all(stmt)[::-1]
        return [{"time": iso(r["ts"]), "ce_oi": r["ce"], "pe_oi": r["pe"], "pcr": r["pe"] / r["ce"] if r["ce"] else None} for r in rows]

    def oi_change(self, symbol: str, minutes: int) -> dict | None:
        """Percent OI change of one contract against the snapshot closest to `minutes` ago."""
        inst = self.im.get(symbol)
        if not inst.is_option:
            raise MarketLabError("Open-interest alerts need an option contract.")
        self.chain(inst.exchange, inst.underlying_symbol, inst.expiry_date)
        c = oi_snapshots.c
        col = c.ce_oi if inst.instrument_type == "CE" else c.pe_oi
        where = sa.and_(
            c.source == self.broker.source, c.underlying == f"{inst.exchange}:{inst.underlying_symbol}",
            c.expiry == inst.expiry_date, c.strike == inst.strike_price, col.is_not(None),
        )  # fmt: skip
        now = self.broker.now()
        latest = self.db.one(sa.select(c.ts, col.label("oi")).where(where).order_by(c.ts.desc()))
        old = self.db.one(sa.select(c.ts, col.label("oi")).where(where, c.ts <= now - minutes * 60).order_by(c.ts.desc()))
        if not latest or not old or not old["oi"] or now - minutes * 60 - old["ts"] > max(900, minutes * 60):
            return None  # no comparable snapshot
        return {"value": (latest["oi"] / old["oi"] - 1) * 100, "oi": latest["oi"], "since": iso(old["ts"])}


def analytics(rows: list[dict], spot: float) -> dict:
    val = lambda r, s, k: (r[s] or {}).get(k) or 0  # noqa: E731
    ce_oi, pe_oi = sum(val(r, "CE", "oi") for r in rows), sum(val(r, "PE", "oi") for r in rows)
    ce_v, pe_v = sum(val(r, "CE", "volume") for r in rows), sum(val(r, "PE", "volume") for r in rows)
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))
    pain = min(
        rows,
        key=lambda k: sum(
            val(r, "CE", "oi") * max(0, k["strike"] - r["strike"]) + val(r, "PE", "oi") * max(0, r["strike"] - k["strike"])
            for r in rows
        ),
    )
    top = lambda s: [  # noqa: E731
        {"strike": r["strike"], "oi": val(r, s, "oi"), "share": val(r, s, "oi") / tot * 100}
        for r in sorted(rows, key=lambda r: -val(r, s, "oi"))[:3]
        if (tot := ce_oi if s == "CE" else pe_oi)
    ]
    straddle = val(atm, "CE", "ltp") + val(atm, "PE", "ltp")
    ivs = [m["iv"] for s in ("CE", "PE") if atm[s] and (m := atm[s]["model"])]
    changes = lambda s: [r[s]["oi_change"] for r in rows if r[s] and r[s]["oi_change"] is not None]  # noqa: E731
    return {
        "atm_strike": atm["strike"],
        "atm_iv": sum(ivs) / len(ivs) if ivs else None,
        "atm_straddle": straddle or None,
        "implied_move_percent": straddle / spot * 100 if straddle else None,
        "total_ce_oi": ce_oi,
        "total_pe_oi": pe_oi,
        "pcr_oi": pe_oi / ce_oi if ce_oi else None,
        "pcr_volume": pe_v / ce_v if ce_v else None,
        "total_ce_volume": ce_v,
        "total_pe_volume": pe_v,
        "ce_oi_change": sum(changes("CE")) if changes("CE") else None,
        "pe_oi_change": sum(changes("PE")) if changes("PE") else None,
        "max_pain": pain["strike"] if ce_oi + pe_oi else None,
        "top_ce": top("CE"),
        "top_pe": top("PE"),
    }


# ── payoff ──


class Leg(BaseModel):
    side: Literal["BUY", "SELL"]
    type: Literal["CE", "PE", "FUT"]
    strike: float = Field(0, ge=0)
    premium: float = Field(ge=0)  # price paid or received per unit; for a future, its entry price
    lots: int = Field(1, ge=1, le=500)
    lot_size: int = Field(1, ge=1)
    expiry: str | None = None
    iv: float | None = None  # percent; solved from the premium when absent


class PayoffRequest(BaseModel):
    exchange: str = "NSE"
    spot: float = Field(gt=0)
    legs: list[Leg] = Field(min_length=1, max_length=12)
    rate_percent: float = Field(6.5, ge=0, le=20)


def payoff(req: PayoffRequest, now: float, model: ChargeModel) -> dict:
    """Expiry P&L is exact (piecewise linear). The curve for today is a Black-Scholes estimate."""
    legs = req.legs
    if any(leg.type != "FUT" and leg.strike <= 0 for leg in legs):
        raise MarketLabError("Every option leg needs a strike price.")
    if len({leg.expiry for leg in legs if leg.expiry}) > 1:
        raise MarketLabError("A payoff at expiry needs all legs to share one expiry.")
    rate = req.rate_percent / 100
    sign = lambda leg: (1 if leg.side == "BUY" else -1) * leg.lots * leg.lot_size  # noqa: E731

    def value(leg: Leg, s: float) -> float:
        if leg.type == "FUT":
            return s
        return max(0.0, s - leg.strike) if leg.type == "CE" else max(0.0, leg.strike - s)

    pnl = lambda s: sum(sign(leg) * (value(leg, s) - leg.premium) for leg in legs)  # noqa: E731
    # Linear between strikes, so extremes and zero crossings sit at 0, at strikes, or on the outer slope.
    knots = sorted({0.0, *(leg.strike for leg in legs if leg.type != "FUT")})
    slope = sum(sign(leg) for leg in legs if leg.type in ("CE", "FUT"))
    values = [pnl(k) for k in knots]
    max_profit = None if slope > 0 else max(values)
    max_loss = None if slope < 0 else min(values)
    beven = []
    for (a, pa), (b, pb) in zip(zip(knots, values, strict=True), list(zip(knots, values, strict=True))[1:], strict=False):
        if pa == 0:
            beven.append(a)
        if pa * pb < 0:
            beven.append(a + (b - a) * pa / (pa - pb))
    if values[-1] == 0:
        beven.append(knots[-1])
    elif slope and -values[-1] / slope > 0:
        beven.append(knots[-1] - values[-1] / slope)
    expiry = next((leg.expiry for leg in legs if leg.expiry), None)
    t = pricing.years_to_expiry(now, expiry) if expiry else 0
    vols = []
    for leg in legs:
        iv = leg.iv / 100 if leg.iv else None
        if leg.type != "FUT" and not iv:
            iv = pricing.implied_vol(leg.type, leg.premium, req.spot, leg.strike, t, rate)
        vols.append(iv)
    estimable = t > 0 and all(v or leg.type == "FUT" for v, leg in zip(vols, legs, strict=True))

    def today(s: float) -> float | None:
        if not estimable:
            return None
        total = 0.0
        for leg, v in zip(legs, vols, strict=True):
            now_value = s * math.exp(rate * t) if leg.type == "FUT" else pricing.price(leg.type, s, leg.strike, t, rate, v)
            total += sign(leg) * (now_value - leg.premium)
        return total

    marks = [*knots[1:], req.spot, *beven]
    lo, hi = min(marks), max(marks)
    pad = max((hi - lo) * 0.6, req.spot * 0.05)
    lo, hi = max(0.0, lo - pad), hi + pad
    grid = sorted({lo + (hi - lo) * i / 160 for i in range(161)} | {k for k in marks if lo <= k <= hi})
    total = {}
    for leg in legs:
        kind = "futures" if leg.type == "FUT" else "options"
        total = add(total, model.order(kind, req.exchange, leg.side, leg.premium, leg.lots * leg.lot_size, ist_date(now)))
        # Leaving at the entry price is the usual round-trip estimate; an expiry in the money is taxed differently.
        other = "SELL" if leg.side == "BUY" else "BUY"
        total = add(total, model.order(kind, req.exchange, other, leg.premium, leg.lots * leg.lot_size, ist_date(now)))
    net = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    if estimable:
        for leg, v in zip(legs, vols, strict=True):
            g = {"delta": 1} if leg.type == "FUT" else pricing.greeks(leg.type, req.spot, leg.strike, t, rate, v)
            for k in net:
                net[k] += sign(leg) * g.get(k, 0)
    premium = sum(sign(leg) * leg.premium for leg in legs if leg.type != "FUT")
    return {
        "max_profit": max_profit,
        "max_loss": max_loss,
        "breakevens": sorted({round(b, 2) for b in beven}),
        "net_premium": -premium,  # positive: received
        "points": [[round(s, 2), round(pnl(s), 2), None if (v := today(s)) is None else round(v, 2)] for s in grid],
        "charges": {k: round(v, 2) for k, v in total.items()},
        "greeks": net if estimable else None,
        "ivs": [v * 100 if v else None for v in vols],
        "estimate_note": "Today's curve and the Greeks are Black-Scholes estimates."
        if estimable
        else "No estimate for today: a leg has no expiry, or no volatility fits its premium.",
    }
