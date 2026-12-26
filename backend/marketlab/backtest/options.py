"""Options strategies tested on each contract's own historical candles, never on the underlying as a stand-in.
Contracts come from Groww's discovery methods; a day whose contract or candle is missing is skipped and listed."""

from __future__ import annotations

import bisect
from datetime import date, timedelta
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, field_validator

from ..broker.base import Instrument
from ..charges import ChargeModel, add
from ..errors import Cancelled, MarketLabError
from ..history import Bars, HistoryService
from ..instruments import InstrumentManager
from ..timeutil import DAY, day_start, ist_date, minute_of_day
from . import metrics as mt
from .engine import Execution, Result, Trade


class LegRule(BaseModel):
    side: Literal["BUY", "SELL"]
    type: Literal["CE", "PE", "FUT"]
    strike: Literal["atm", "premium"] = "atm"
    offset: int = Field(0, ge=-50, le=50)  # strikes from ATM: positive is out of the money, negative in
    premium: float = Field(100, gt=0)  # nearest premium, when strike == "premium"
    lots: int = Field(1, ge=1, le=100)


class OptionTest(BaseModel):
    name: str = "Options strategy"
    exchange: str = "NSE"
    underlying: str = "NIFTY"
    expiry: Literal["nearest", "next", "monthly", "date"] = "nearest"
    expiry_date: str | None = None
    legs: list[LegRule] = Field(min_length=1, max_length=8)
    entry_time: str = "09:30"
    exit_time: str = "15:15"
    hold: Literal["intraday", "expiry"] = "intraday"
    weekdays: list[int] = [0, 1, 2, 3, 4]
    days_before_expiry: int | None = Field(None, ge=0, le=60)  # only enter this many calendar days before
    interval: Literal["1m", "3m", "5m", "15m"] = "5m"
    stop_percent: float = Field(0, ge=0)  # of the total premium paid or received; 0 = off
    target_percent: float = Field(0, ge=0)

    @field_validator("entry_time", "exit_time")
    @classmethod
    def _t(cls, v: str) -> str:
        h, m = map(int, v.split(":"))
        if not 9 * 60 + 15 <= h * 60 + m <= 15 * 60 + 30:
            raise ValueError("time must be within market hours, 09:15 to 15:30")
        return f"{h:02d}:{m:02d}"


def _minutes(t: str) -> int:
    h, m = map(int, t.split(":"))
    return h * 60 + m


class OptionsBacktester:
    def __init__(self, history: HistoryService, instruments: InstrumentManager, config: Execution, model: ChargeModel, job=None):
        self.h, self.im, self.cfg, self.model, self.job = history, instruments, config, model, job
        self.log: list[dict] = []
        self.notes: list[str] = []
        self._bars: dict[tuple, Bars] = {}

    def _skip(self, d: date, why: str) -> None:
        self.log.append({"date": d.isoformat(), "reason": why})

    def _contract_bars(self, inst: Instrument, interval: str, start: int, end: int) -> Bars:
        key = (inst.groww_symbol, start, end)
        if key not in self._bars:
            if len(self._bars) > 300:
                self._bars.clear()
            bars, report = self.h.load(inst.groww_symbol, interval, start, end)
            if report.failed:
                raise MarketLabError(f"part of {inst.groww_symbol}'s candles could not be downloaded")
            self._bars[key] = bars
        return self._bars[key]

    def _expiries(self, t: OptionTest, a: date, z: date) -> list[str]:
        out: list[str] = []
        for year in range(a.year, min((z + timedelta(days=45)).year, ist_date(self.h.broker.now()).year) + 1):
            out += self.im.expiries(t.exchange, t.underlying, year)
        out += self.im.live_expiries(t.exchange, t.underlying)
        return sorted(set(out))

    @staticmethod
    def pick_expiry(t: OptionTest, all_: list[str], d: date) -> str | None:
        """The expiry a trader on day `d` would have chosen from the calendar."""
        if t.expiry == "date":
            return t.expiry_date if t.expiry_date and t.expiry_date >= d.isoformat() else None
        k = bisect.bisect_left(all_, d.isoformat())
        ahead = all_[k:]
        if t.expiry == "monthly":
            ahead = [e for i, e in enumerate(ahead) if i + 1 < len(ahead) and ahead[i + 1][:7] != e[:7] or i + 1 == len(ahead)]
        n = 1 if t.expiry == "next" else 0
        return ahead[n] if len(ahead) > n else None

    def _choose(self, t: OptionTest, leg: LegRule, contracts: list[Instrument], spot: float, day: date, at: int) -> Instrument | None:
        pool = [c for c in contracts if c.instrument_type == leg.type]
        if leg.type == "FUT":
            return pool[0] if pool else None
        pool.sort(key=lambda c: c.strike_price)
        if not pool:
            return None
        strikes = [c.strike_price for c in pool]
        atm = int(np.argmin([abs(k - spot) for k in strikes]))
        if leg.strike == "atm":
            k = atm + (leg.offset if leg.type == "CE" else -leg.offset)
            return pool[k] if 0 <= k < len(pool) else None
        best, gap = None, float("inf")
        order = pool[max(0, atm - 25) : atm + 26]
        for c in order:
            b = self._contract_bars(c, t.interval, day_start(day), day_start(day) + DAY)
            i = int(np.searchsorted(b.ts, at, side="right")) - 1
            if i >= 0 and abs(b.close[i] - leg.premium) < gap:
                best, gap = c, abs(b.close[i] - leg.premium)
        return best

    def run(self, t: OptionTest, start: date, end: date) -> dict:
        und = self.im.underlying_instrument(t.exchange, t.underlying)
        a, z = day_start(start), min(day_start(end) + DAY, int(self.h.broker.now()) + 1)
        if self.job:
            self.job.update(0.01, f"Loading {und.trading_symbol} candles")
        spot_bars, rep = self.h.load(und.groww_symbol, t.interval, a, z, cancelled=self.job.cancelled if self.job else lambda: False)
        if not len(spot_bars):
            raise MarketLabError(f"No {und.trading_symbol} candles in this period.")
        if rep.failed:
            self.notes.append(f"{len(rep.failed)} pieces of the underlying's history could not be downloaded.")
        days = sorted({ist_date(x) for x in spot_bars.ts.tolist()})
        expiries = self._expiries(t, start, end)
        if not expiries:
            raise MarketLabError(f"Groww lists no expiries for {t.exchange} {t.underlying} in this period.")
        capital, equity = self.cfg.capital, self.cfg.capital
        trades: list[Trade] = []
        groups: list[dict] = []
        eq_ts: list[int] = [int(spot_bars.ts[0])]
        eq: list[float] = [capital]
        busy_until: date | None = None
        for n, d in enumerate(days):
            if self.job:
                self.job.check()
                self.job.update((n + 1) / len(days), f"{d:%d %b %Y}: {len(groups)} trades so far")
            if d.weekday() not in t.weekdays or (busy_until and d <= busy_until):
                continue
            expiry = self.pick_expiry(t, expiries, d)
            if not expiry:
                self._skip(d, "no expiry available")
                continue
            if t.days_before_expiry is not None and (date.fromisoformat(expiry) - d).days != t.days_before_expiry:
                continue
            try:
                group = self._trade(t, d, expiry, spot_bars, equity)
            except Cancelled:
                raise
            except MarketLabError as e:
                self._skip(d, e.message)
                continue
            if not group:
                continue
            trades += group["legs"]
            for ts, pnl in group["curve"]:
                eq_ts.append(ts)
                eq.append(equity + pnl)
            equity += group["net"]
            if equity <= 0:
                self.notes.append(f"The account ran out of money on {d.isoformat()}; the test stopped there.")
            groups.append({k: v for k, v in group.items() if k not in ("legs", "curve")})
            if t.hold == "expiry":
                busy_until = ist_date(group["exit_ts"])
            if equity <= 0:
                break
        self.notes.append("Lot sizes of expired contracts are not in Groww's data; today's lot size was used throughout.")
        if any(x.side == "SELL" for x in t.legs):
            self.notes.append(
                f"Margin for sold options is estimated at {self.cfg.short_option_margin_percent:g}% of contract value; "
                "your broker's SPAN and exposure margin will differ."
            )
        # A strategy's result is the sum of its legs, so statistics count each entry once.
        units = [
            Trade(g["title"], 1, g["entry_ts"], g["premium"], 1, "time", 0, g["exit_ts"], g["exit_premium"], 0,
                  g["reason"], g["gross"], g["charges"], g["net"], g["slippage"], g["worst"], g["best"], g["charge_parts"])
            for g in groups
        ]  # fmt: skip
        order = np.argsort(np.array(eq_ts), kind="stable")
        result = Result(units, np.array(eq_ts, dtype=np.int64)[order], np.array(eq)[order], {}, self.notes, 0, equity)
        out = mt.report(result, capital, self.cfg.risk_free_percent, t.name)
        out["trades"] = [mt.trade_dict(x, i + 1, t.name) for i, x in enumerate(trades)]
        out["groups"] = groups
        out["skipped_days"] = self.log[:400]
        out["skipped"] = {}
        for s in self.log:
            why = s["reason"] if len(s["reason"]) < 90 else s["reason"][:87] + "..."
            out["skipped"][why] = out["skipped"].get(why, 0) + 1
        return out

    def _trade(self, t: OptionTest, d: date, expiry: str, spot: Bars, equity: float) -> dict | None:
        d0 = day_start(d)
        a, z = np.searchsorted(spot.ts, [d0, d0 + DAY])
        entry_min, exit_min = _minutes(t.entry_time), _minutes(t.exit_time)
        # Decide on the candle that has closed by the entry time; fill at the next candle's open.
        step = int(spot.ts[a + 1] - spot.ts[a]) if z - a > 1 else 300
        closed = [i for i in range(a, z) if minute_of_day(spot.ts[i] + step) <= entry_min]
        k = closed[-1] if closed else a
        price = float(spot.close[k]) if closed else float(spot.open[a])
        at = int(spot.ts[k])
        contracts = self.im.contracts(t.exchange, t.underlying, expiry)
        if not contracts:
            raise MarketLabError(f"no contracts listed for expiry {expiry}")
        last_day = d if t.hold == "intraday" else date.fromisoformat(expiry)
        stop_at = day_start(last_day) + exit_min * 60
        legs = []
        for rule in t.legs:
            inst = self._choose(t, rule, contracts, price, d, at)
            if not inst:
                raise MarketLabError(f"no {rule.type} contract at that strike for {expiry}")
            b = self._contract_bars(inst, t.interval, d0, day_start(last_day) + DAY)
            i = int(np.searchsorted(b.ts, d0 + entry_min * 60))
            if i >= len(b) or ist_date(b.ts[i]) != d or b.ts[i] - (d0 + entry_min * 60) > 900:
                raise MarketLabError("a contract had no trades near the entry time")
            legs.append((rule, inst, b, i))
        slip = lambda px, buying: max(  # noqa: E731
            0.05, px + (1 if buying else -1) * (px * self.cfg.slippage_percent / 100 + self.cfg.slippage_points)
        )
        opened, need, premium, slippage = [], 0.0, 0.0, 0.0
        for rule, inst, b, i in legs:
            side = 1 if rule.side == "BUY" else -1
            qty = rule.lots * (inst.lot_size or 1)
            fill = slip(float(b.open[i]), side > 0)
            slippage += abs(fill - b.open[i]) * qty
            premium += side * fill * qty if rule.type != "FUT" else 0
            if rule.type == "FUT":
                need += fill * qty * self.cfg.futures_margin_percent / 100
            elif side < 0:
                need += inst.strike_price * qty * self.cfg.short_option_margin_percent / 100
            else:
                need += fill * qty
            opened.append([rule, inst, b, i, side, qty, fill])
        if need > equity:
            raise MarketLabError("not enough capital for this position")
        # Mark all legs together on the candles they share; a leg without a trade keeps its last price.
        times = sorted({int(x) for _, _, b, i, *_ in opened for x in b.ts[i:] if x <= stop_at})
        basis = abs(premium)
        stop = -basis * t.stop_percent / 100 if t.stop_percent and basis else None
        target = basis * t.target_percent / 100 if t.target_percent and basis else None
        curve, worst, best, exit_ts, reason = [], 0.0, 0.0, None, "time"
        idx = [i for _, _, _, i, *_ in opened]
        for ts in times:
            pnl = 0.0
            for j, (_, _, b, _, side, qty, fill) in enumerate(opened):
                while idx[j] + 1 < len(b) and b.ts[idx[j] + 1] <= ts:
                    idx[j] += 1
                pnl += (float(b.close[idx[j]]) - fill) * qty * side
            if ts >= stop_at:
                break
            worst, best = min(worst, pnl), max(best, pnl)
            if stop is not None and pnl <= stop or target is not None and pnl >= target:
                # Combined profit is only known at candle closes, so the exit is the next candle's open.
                exit_ts, reason = ts + 1, "stop loss" if stop is not None and pnl <= stop else "target"
                break
            if len(curve) < 400:
                curve.append((ts, pnl))
        exit_ts = exit_ts or stop_at
        out_legs, gross, charges, parts, exit_premium, last_ts = [], 0.0, 0.0, {}, 0.0, 0
        for rule, inst, b, i, side, qty, fill in opened:
            j = int(np.searchsorted(b.ts, exit_ts))
            if j < len(b):
                raw, ts, why = float(b.open[j]), int(b.ts[j]), reason
            else:  # no later candle: the last price it traded at
                raw, ts, why = float(b.close[-1]), int(b.ts[-1]), "expiry" if t.hold == "expiry" else "last traded price"
            px = slip(raw, side < 0)
            slippage += abs(px - raw) * qty
            kind = "futures" if inst.is_future else "options"
            day_out = ist_date(ts)
            c1 = self.model.order(kind, inst.exchange, "BUY" if side > 0 else "SELL", fill, qty, d)
            c2 = self.model.order(kind, inst.exchange, "SELL" if side > 0 else "BUY", px, qty, day_out)
            cp = add(c1, c2)
            g = (px - fill) * qty * side
            leg = Trade(inst.groww_symbol, side, int(b.ts[i]), fill, qty, "time", i, ts, px, j, why, g, cp["total"], g - cp["total"], charge_parts=cp)
            out_legs.append(leg)
            gross, charges, parts = gross + g, charges + cp["total"], add(parts, cp)
            exit_premium += side * px * qty if rule.type != "FUT" else 0
            last_ts = max(last_ts, ts)
        curve = [(ts, p - charges / 2) for ts, p in curve if ts < last_ts] + [(last_ts, gross - charges)]
        return {
            "title": f"{t.underlying} {expiry}", "date": d.isoformat(), "expiry": expiry, "spot": price,
            "entry_ts": min(x.entry_ts for x in out_legs), "exit_ts": last_ts, "premium": round(premium, 2),
            "exit_premium": round(exit_premium, 2), "gross": gross, "charges": charges, "net": gross - charges,
            "slippage": float(slippage), "reason": reason, "worst": worst, "best": best, "charge_parts": parts,
            "contracts": [f"{x[0].side} {x[1].groww_symbol}" for x in opened], "legs": out_legs, "curve": curve,
        }  # fmt: skip
