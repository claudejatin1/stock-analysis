"""Candle-by-candle backtest. Signals are read on a candle's close and filled at the next candle's open.

What one candle can and cannot tell us is respected throughout:
- stops and targets fill at their price, or at the open when the candle opens beyond them;
- if one candle touches both stop and target, the order is unknown, so a configurable rule decides (default:
  the stop came first);
- a trailing stop moves only after a candle has closed, never within it."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from .. import charges as ch
from ..broker.base import Instrument
from ..errors import MarketLabError
from ..history import Bars
from ..strategy import Evaluator, Level, Strategy
from ..timeutil import DAY, IST_OFFSET


class Execution(BaseModel):
    capital: float = Field(100000, gt=0)
    slippage_percent: float = Field(0.02, ge=0, le=5)
    slippage_points: float = Field(0, ge=0)
    charges: bool = True
    fill: Literal["next_open"] = "next_open"
    same_bar: Literal["stop_first", "target_first", "nearest_open"] = "stop_first"
    # Share of a position's value that must be free. Broker margins change daily and are not in historical data.
    intraday_margin_percent: float = Field(100, ge=5, le=100)
    futures_margin_percent: float = Field(15, ge=5, le=100)
    short_option_margin_percent: float = Field(15, ge=5, le=100)
    risk_free_percent: float = Field(6.5, ge=0, le=20)
    max_positions: int = Field(10, ge=1, le=100)


@dataclass(slots=True)
class Trade:
    symbol: str
    side: int  # 1 long, -1 short
    entry_ts: int
    entry: float
    qty: int
    reason_in: str
    entry_index: int
    exit_ts: int = 0
    exit: float = 0.0
    exit_index: int = 0
    reason: str = ""
    gross: float = 0.0
    charges: float = 0.0
    net: float = 0.0
    slippage: float = 0.0
    mae: float = 0.0  # worst and best open P&L per share
    mfe: float = 0.0
    charge_parts: dict = field(default_factory=dict)


@dataclass(slots=True)
class _State:
    """One instrument's data and position while the test runs."""

    inst: Instrument
    kind: str | None
    lot: int
    ts: list
    o: list
    h: list
    l: list
    c: list
    day: list
    minute: list
    sig: dict[str, list]
    atr: list | None
    i: int = -1
    trade: Trade | None = None
    pending_in: int = 0
    pending_out: str = ""
    stop: float | None = None
    target: float | None = None
    trail: float | None = None  # distance
    best: float = 0.0
    entry_atr: float = 0.0
    today: int = -1
    trades_today: int = 0


@dataclass
class Result:
    trades: list[Trade]
    equity_ts: np.ndarray
    equity: np.ndarray
    skipped: dict[str, int]
    notes: list[str]
    exposure: float
    final_cash: float


def _distance(level: Level, price: float, atr: float) -> float | None:
    if level.type == "none":
        return None
    d = {"percent": price * level.value / 100, "points": level.value, "atr": atr * level.value}[level.type]
    return d if d > 0 and math.isfinite(d) else None


class Backtester:
    def __init__(self, strategy: Strategy, config: Execution, model: ch.ChargeModel):
        self.s, self.cfg, self.model = strategy, config, model
        self.trades: list[Trade] = []
        self.skipped: dict[str, int] = {}
        self.notes: list[str] = []
        self.realized = 0.0
        self.states: list[_State] = []
        self.start_min = strategy.session.minutes("start")
        self.end_min = strategy.session.minutes("end")
        self.square = strategy.session.minutes("square_off")
        self._days: dict[int, date] = {}

    def _date(self, day: int) -> date:
        if day not in self._days:
            self._days[day] = date.fromordinal(719163 + day)
        return self._days[day]

    def _skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1

    # ── setup ──
    def add(self, inst: Instrument, bars: Bars, evaluator: Evaluator | None = None) -> None:
        s = self.s
        intraday_bars = bars.interval not in ("1d", "1w", "1M")
        if s.intraday and not intraday_bars:
            raise MarketLabError("An intraday strategy needs intraday candles. Pick a shorter timeframe or turn intraday off.")
        kind = ch.kind_for(inst, s.intraday)
        if kind == "delivery" and s.side != "long":
            raise MarketLabError("Shares cannot be sold short overnight in the cash market. Make the strategy intraday, or test futures.")
        if kind is None:
            self.notes.append(
                f"{inst.trading_symbol} is an index and cannot be traded: this is a test of the signals only, without charges."
            )
        if inst.segment == "FNO" and inst.expired:
            self.notes.append(f"Groww lists no lot size for expired contracts; {inst.lot_size or 1} is today's lot size.")
        ev = evaluator or Evaluator(bars)
        sig = ev.signals(s)
        r = s.risk
        needs_atr = "atr" in (r.stop_loss.type, r.target.type, r.trailing.type)
        atr = ev.indicator("atr", {"length": r.atr_length})["value"].tolist() if needs_atr else None
        ist = bars.ts + IST_OFFSET
        self.states.append(
            _State(
                inst, kind, max(1, inst.lot_size or 1), bars.ts.tolist(), bars.open.tolist(), bars.high.tolist(),
                bars.low.tolist(), bars.close.tolist(), (ist // DAY).tolist(), (ist % DAY // 60).tolist(),
                {k: v.tolist() for k, v in sig.items()}, atr,
            )
        )  # fmt: skip

    # ── money ──
    def _equity(self) -> float:
        open_pnl = sum(
            (st.c[st.i] - st.trade.entry) * st.trade.qty * st.trade.side for st in self.states if st.trade and st.i >= 0
        )
        return self.cfg.capital + self.realized + open_pnl

    def _need(self, st: _State, side: int, price: float) -> float:
        """Capital one unit ties up."""
        cfg = self.cfg
        if st.inst.is_future:
            return price * cfg.futures_margin_percent / 100
        if st.inst.is_option and side < 0:
            return (st.inst.strike_price or price) * cfg.short_option_margin_percent / 100
        if st.kind == "intraday":
            return price * cfg.intraday_margin_percent / 100
        return price

    def _free(self) -> float:
        used = sum(self._need(st, st.trade.side, st.trade.entry) * st.trade.qty for st in self.states if st.trade)
        return self._equity() - used

    def _slip(self, price: float, buying: bool, inst: Instrument) -> float:
        d = price * self.cfg.slippage_percent / 100 + self.cfg.slippage_points
        tick = inst.tick_size or 0.05
        return max(tick, price + d if buying else price - d)

    def _quantity(self, st: _State, side: int, price: float, stop_distance: float | None) -> int:
        z, equity = self.s.sizing, self._equity()
        if equity <= 0:
            return 0
        need = self._need(st, side, price)
        if z.type == "quantity":
            raw = z.value
        elif z.type == "value":
            raw = z.value / price
        elif z.type == "percent_equity":
            raw = equity * z.value / 100 / need
        else:
            if not stop_distance:
                raise MarketLabError("Sizing by risk needs a stop loss, because risk is measured to the stop.")
            raw = equity * z.value / 100 / stop_distance
        lots = int(raw / st.lot + 1e-9)
        # Leave room for the entry's own charges.
        affordable = int(self._free() * 0.998 / need / st.lot + 1e-9)
        return max(0, min(lots, affordable)) * st.lot

    # ── orders ──
    def _open(self, st: _State, side: int) -> None:
        i = st.i
        raw = st.o[i]
        price = self._slip(raw, side > 0, st.inst)
        atr = st.atr[i - 1] if st.atr else 0.0
        r = self.s.risk
        stop_d = _distance(r.stop_loss, price, atr)
        trail = _distance(r.trailing, price, atr)
        if st.atr and not atr > 0:
            return self._skip("ATR not available yet")
        if sum(1 for x in self.states if x.trade) >= self.cfg.max_positions:
            return self._skip("maximum open positions reached")
        qty = self._quantity(st, side, price, stop_d or trail)
        if qty <= 0:
            return self._skip("not enough capital for one lot")
        t = Trade(st.inst.groww_symbol, side, st.ts[i], price, qty, "signal", i)
        t.slippage = abs(price - raw) * qty
        parts = self.model.order(st.kind, st.inst.exchange, "BUY" if side > 0 else "SELL", price, qty, self._date(st.day[i]))
        t.charge_parts = parts
        self.realized -= parts["total"]
        st.trade = t
        st.stop = price - side * stop_d if stop_d else None
        target_d = _distance(r.target, price, atr)
        st.target = price + side * target_d if target_d else None
        st.trail, st.best = trail, price
        st.trades_today += 1

    def _close(self, st: _State, price: float, reason: str, slip: bool = True) -> None:
        t, i = st.trade, st.i
        out = self._slip(price, t.side < 0, st.inst) if slip else price
        t.exit_ts, t.exit, t.exit_index, t.reason = st.ts[i], out, i, reason
        t.slippage += abs(out - price) * t.qty
        parts = self.model.order(
            st.kind, st.inst.exchange, "SELL" if t.side > 0 else "BUY", out, t.qty, self._date(st.day[i])
        )
        t.charge_parts = ch.add(t.charge_parts, parts)
        t.gross = (out - t.entry) * t.qty * t.side
        t.charges = t.charge_parts["total"]
        t.net = t.gross - t.charges
        self.realized += t.gross - parts["total"]
        self.trades.append(t)
        st.trade, st.stop, st.target, st.trail, st.pending_out = None, None, None, None, ""

    def _protect(self, st: _State) -> None:
        """Stop, trailing stop and target inside the current candle."""
        t, i = st.trade, st.i
        side = t.side
        o, h, l = st.o[i], st.h[i], st.l[i]
        stop, why = st.stop, "stop loss"
        if st.trail:
            trailing = st.best - side * st.trail
            if stop is None or (trailing - stop) * side > 0:
                stop, why = trailing, "trailing stop"
        target = st.target
        if stop is not None and (o - stop) * side <= 0 and st.ts[i] != t.entry_ts:
            return self._close(st, o, f"{why} (gap)")
        if target is not None and (o - target) * side >= 0 and st.ts[i] != t.entry_ts:
            return self._close(st, o, "target (gap)", slip=False)
        hit_stop = stop is not None and (l <= stop if side > 0 else h >= stop)
        hit_target = target is not None and (h >= target if side > 0 else l <= target)
        if hit_stop and hit_target:
            rule = self.cfg.same_bar
            stop_first = rule == "stop_first" or (rule == "nearest_open" and abs(o - stop) <= abs(target - o))
            self._skip_note()
            hit_target = not stop_first
            hit_stop = stop_first
        if hit_stop:
            self._close(st, stop, why)
        elif hit_target:
            self._close(st, target, "target", slip=False)  # a resting limit order

    def _skip_note(self) -> None:
        self.ambiguous = getattr(self, "ambiguous", 0) + 1

    def _bar(self, st: _State) -> None:
        i = st.i
        s = self.s
        minute, day = st.minute[i], st.day[i]
        new_day = day != st.today
        if new_day:
            st.today, st.trades_today = day, 0
        last_bar = i == len(st.ts) - 1
        ends_day = last_bar or st.day[i + 1] != day

        # 1. orders waiting for this open
        if st.trade and st.pending_out:
            self._close(st, st.o[i], st.pending_out)
        if st.pending_in and not st.trade:
            if s.intraday and (new_day or minute >= self.square):
                self._skip("signal on the day's last candle")
            else:
                self._open(st, st.pending_in)
        st.pending_in, st.pending_out = 0, ""

        # 2. time-based exit, then stops and targets
        if st.trade and s.intraday and minute >= self.square and st.trade.entry_ts != st.ts[i]:
            self._close(st, st.o[i], "square-off")
        if st.trade:
            self._protect(st)
        t = st.trade
        if t:
            up, down = (st.h[i] - t.entry), (st.l[i] - t.entry)
            t.mfe = max(t.mfe, up if t.side > 0 else -down)
            t.mae = min(t.mae, down if t.side > 0 else -up)
            if (s.intraday and ends_day) or (st.inst.expiry_date and last_bar and self._expires(st, day)):
                self._close(st, st.c[i], "expiry" if self._expires(st, day) else "square-off")
            elif last_bar:
                self._close(st, st.c[i], "end of data")
            else:
                st.best = max(st.best, st.h[i]) if t.side > 0 else min(st.best, st.l[i])

        # 3. read signals on this close, act on the next open
        if last_bar:
            return
        t = st.trade
        if t and st.sig["exit_long" if t.side > 0 else "exit_short"][i]:
            st.pending_out = "exit signal"
        want = 1 if st.sig["entry_long"][i] else -1 if st.sig["entry_short"][i] else 0
        if st.sig["entry_long"][i] and st.sig["entry_short"][i]:
            want = 0
            self._skip("long and short signals on the same candle")
        if not want or (t and t.side == want):
            return
        if t:  # an opposite entry closes the position and reverses it
            st.pending_out = st.pending_out or "reversal"
        intraday_bars = minute != 0
        if intraday_bars and not self.start_min <= minute <= self.end_min:
            return
        if (day + 3) % 7 not in s.session.weekdays:
            return
        if s.max_trades_per_day and st.trades_today >= s.max_trades_per_day:
            return
        st.pending_in = want

    def _expires(self, st: _State, day: int) -> bool:
        return bool(st.inst.expiry_date) and self._date(day).isoformat() >= st.inst.expiry_date

    # ── run ──
    def run(self, check: Callable[[], None] = lambda: None) -> Result:
        self.ambiguous = 0
        if not self.states:
            raise MarketLabError("Nothing to test: no instrument had candles in this period.")
        eq_ts: list[int] = []
        eq: list[float] = []
        in_market = steps = 0
        if len(self.states) == 1:
            st = self.states[0]
            for i, ts in enumerate(st.ts):
                if i % 5000 == 0:
                    check()
                st.i = i
                held = st.trade is not None
                self._bar(st)
                in_market += held or st.trade is not None
                eq_ts.append(ts)
                eq.append(self._equity())
            steps = len(st.ts)
        else:
            ts = np.concatenate([np.array(s.ts, dtype=np.int64) for s in self.states])
            who = np.concatenate([np.full(len(s.ts), k) for k, s in enumerate(self.states)])
            order = np.lexsort((who, ts))
            ts_l, who_l = ts[order].tolist(), who[order].tolist()
            for n, (t, k) in enumerate(zip(ts_l, who_l, strict=True)):
                if n % 5000 == 0:
                    check()
                st = self.states[k]
                st.i += 1
                self._bar(st)
                if n + 1 == len(ts_l) or ts_l[n + 1] != t:
                    eq_ts.append(t)
                    eq.append(self._equity())
                    in_market += any(s.trade for s in self.states)
                    steps += 1
        if self.ambiguous:
            rule = {"stop_first": "the stop was assumed first", "target_first": "the target was assumed first",
                    "nearest_open": "the level nearer the open was assumed first"}[self.cfg.same_bar]  # fmt: skip
            self.notes.append(f"{self.ambiguous} candles touched both stop and target; {rule}.")
        self.trades.sort(key=lambda t: (t.entry_ts, t.symbol))
        return Result(
            self.trades, np.array(eq_ts, dtype=np.int64), np.array(eq), self.skipped, self.notes,
            in_market / max(1, steps), self.cfg.capital + self.realized,
        )  # fmt: skip


def run_backtest(
    strategy: Strategy,
    data: list[tuple[Instrument, Bars]],
    config: Execution,
    model: ch.ChargeModel,
    evaluators: dict[str, Evaluator] | None = None,
    check: Callable[[], None] = lambda: None,
) -> Result:
    bt = Backtester(strategy, config, model)
    for inst, bars in data:
        if len(bars):
            bt.add(inst, bars, (evaluators or {}).get(inst.groww_symbol))
    return bt.run(check)


