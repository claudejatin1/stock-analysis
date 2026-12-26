"""Robustness tests around the engine: parameter search, out-of-sample and walk-forward testing, sensitivity,
and Monte Carlo resampling of trades."""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from datetime import timedelta
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from ..broker.base import Instrument
from ..charges import ChargeModel
from ..errors import MarketLabError
from ..history import Bars
from ..strategy import Evaluator, Strategy, with_values
from ..timeutil import day_start, iso, ist_date
from . import metrics as mt
from .engine import Execution, Result, run_backtest

MAX_COMBINATIONS = 600
Data = list[tuple[Instrument, Bars]]
OBJECTIVES = {
    "net_pnl": "Net P&L", "sharpe": "Sharpe ratio", "sortino": "Sortino ratio", "profit_factor": "Profit factor",
    "recovery_factor": "Recovery factor", "expectancy": "Expectancy per trade",
}  # fmt: skip


class Range(BaseModel):
    path: str  # one path, or several joined with '|' that move together
    label: str = ""
    start: float
    stop: float
    step: float = Field(gt=0)

    def values(self) -> list[float]:
        if self.stop < self.start:
            raise MarketLabError("A range's end is below its start.")
        n = int(math.floor((self.stop - self.start) / self.step + 1e-9)) + 1
        if n > MAX_COMBINATIONS:
            raise MarketLabError("That range has too many steps.")
        return [round(self.start + k * self.step, 6) for k in range(n)]


class Search(BaseModel):
    ranges: list[Range] = Field(min_length=1, max_length=4)
    objective: Literal["net_pnl", "sharpe", "sortino", "profit_factor", "recovery_factor", "expectancy"] = "sharpe"
    min_trades: int = Field(10, ge=1)


def combos(search: Search) -> list[dict[str, float]]:
    lists = [r.values() for r in search.ranges]
    total = math.prod(map(len, lists))
    if total > MAX_COMBINATIONS:
        raise MarketLabError(f"That is {total} combinations; the limit is {MAX_COMBINATIONS}. Use bigger steps.")
    return [dict(zip([r.path for r in search.ranges], vals, strict=True)) for vals in itertools.product(*lists)]


def cut(data: Data, start: float, end: float, warmup: int = 0) -> tuple[Data, int]:
    """Candles in [start, end), plus `warmup` earlier candles so indicators are ready on the first day."""
    out = []
    for inst, b in data:
        a, z = np.searchsorted(b.ts, [start, end])
        out.append((inst, b.slice(max(0, a - warmup), z)))
    return out, warmup


def _score(m: dict, search: Search) -> float | None:
    return m[search.objective] if m["trades"] >= search.min_trades else None


class Lab:
    """Runs one strategy many times over the same data."""

    WARMUP = 250

    def __init__(self, strategy: Strategy, data: Data, config: Execution, model: ChargeModel, job=None):
        self.s, self.data, self.cfg, self.model, self.job = strategy, data, config, model, job
        self.done, self.total = 0, 1

    def _tick(self, message: str = "") -> None:
        self.done += 1
        if self.job:
            self.job.check()
            self.job.update(self.done / self.total, message or f"{self.done} of {self.total} runs")

    def run(self, s: Strategy, data: Data, evs: dict | None = None, start: float | None = None) -> Result:
        """`start` hides warm-up candles: signals before it are dropped, so nothing trades there."""
        check: Callable[[], None] = self.job.check if self.job else lambda: None
        if start is None:
            return run_backtest(s, data, self.cfg, self.model, evs, check)
        from .engine import Backtester

        bt = Backtester(s, self.cfg, self.model)
        for inst, bars in data:
            if not len(bars):
                continue
            bt.add(inst, bars, (evs or {}).get(inst.groww_symbol))
            first = int(np.searchsorted(bars.ts, start))
            for key in ("entry_long", "entry_short"):
                # The candle just before `start` may signal: its fill is the first candle inside the window.
                sig = bt.states[-1].sig[key]
                for i in range(max(0, first - 1)):
                    sig[i] = False
        r = bt.run(check)
        k = int(np.searchsorted(r.equity_ts, start))
        r.equity_ts, r.equity = r.equity_ts[k:], r.equity[k:]
        return r

    def _metrics(self, s: Strategy, data: Data, evs=None, start=None) -> dict:
        return mt.summarize(self.run(s, data, evs, start), self.cfg.capital, self.cfg.risk_free_percent)

    @staticmethod
    def evaluators(data: Data) -> dict[str, Evaluator]:
        return {inst.groww_symbol: Evaluator(b) for inst, b in data if len(b)}

    def search(self, search: Search, data: Data, start: float | None = None) -> list[dict]:
        evs = self.evaluators(data)
        out = []
        for values in combos(search):
            try:
                m = self._metrics(with_values(self.s, values), data, evs, start)
                error = None
            except (MarketLabError, ValueError) as e:  # e.g. a fast length of 0
                m, error = None, str(e).split("\n")[0]
            out.append({
                "values": values, "score": _score(m, search) if m else None, "error": error,
                **({k: m[k] for k in ("net_pnl", "return_percent", "trades", "win_rate", "profit_factor", "sharpe",
                                      "sortino", "max_drawdown_percent", "recovery_factor", "expectancy")} if m else {}),
            })  # fmt: skip
            self._tick()
        return sorted(out, key=lambda r: (r["score"] is None, -(r["score"] or 0)))

    def optimize(self, search: Search) -> dict:
        self.total = len(combos(search))
        rows = self.search(search, self.data)
        return {
            "objective": search.objective,
            "ranges": [r.model_dump() | {"values": r.values()} for r in search.ranges],
            "rows": rows,
            "tested": len(rows),
            "warning": "The best row was chosen because it fitted this period. Check it out of sample before trusting it.",
        }

    def _period(self) -> tuple[int, int]:
        ts = [b.ts for _, b in self.data if len(b)]
        if not ts:
            raise MarketLabError("No candles in this period.")
        return int(min(t[0] for t in ts)), int(max(t[-1] for t in ts)) + 1

    def out_of_sample(self, search: Search | None, percent: float) -> dict:
        """Choose parameters on the first part, then test them once on the part they never saw."""
        a, z = self._period()
        split = day_start(ist_date(a + (z - a) * percent / 100))
        train, _ = cut(self.data, a, split)
        test, _ = cut(self.data, split, z, self.WARMUP)
        self.total = (len(combos(search)) if search else 0) + 2
        best, s = None, self.s
        if search:
            rows = self.search(search, train)
            best = next((r for r in rows if r["score"] is not None), None)
            if not best:
                raise MarketLabError("No combination reached the minimum number of trades in the first part.")
            s = with_values(self.s, best["values"])
        inside = self._metrics(s, train)
        self._tick("Testing the first part")
        r = self.run(s, test, None, split)
        self._tick("Testing the unseen part")
        return {
            "split": iso(split),
            "values": best["values"] if best else {},
            "in_sample": inside,
            "out_of_sample": mt.summarize(r, self.cfg.capital, self.cfg.risk_free_percent),
            "equity": mt.thin(r.equity_ts, r.equity),
        }

    def walk_forward(self, search: Search, train_days: int, test_days: int) -> dict:
        """Optimise on a window, trade the next one, roll forward. Only the unseen windows count."""
        a, z = self._period()
        windows, cur = [], ist_date(a)
        while True:
            t0, t1 = day_start(cur), day_start(cur + timedelta(days=train_days))
            t2 = min(z, day_start(cur + timedelta(days=train_days + test_days)))
            if t1 >= z:
                break
            windows.append((t0, t1, t2))
            cur += timedelta(days=test_days)
        if not windows:
            raise MarketLabError("The period is shorter than one training window. Use a longer period or shorter windows.")
        if len(windows) > 60:
            raise MarketLabError("That makes more than 60 windows. Use a longer test window.")
        self.total = len(windows) * (len(combos(search)) + 1)
        rows, ts, eq, trades, level = [], [], [], [], self.cfg.capital
        for t0, t1, t2 in windows:
            train, _ = cut(self.data, t0, t1)
            found = self.search(search, train)
            best = next((r for r in found if r["score"] is not None), None)
            row = {"train_start": iso(t0), "test_start": iso(t1), "test_end": iso(t2 - 1)}
            if best is None:
                rows.append({**row, "values": None, "note": "too few trades to choose parameters; stayed out"})
                self._tick()
                continue
            test, _ = cut(self.data, t1, t2, self.WARMUP)
            r = self.run(with_values(self.s, best["values"]), test, None, t1)
            m = mt.summarize(r, self.cfg.capital, self.cfg.risk_free_percent)
            rows.append({
                **row, "values": best["values"], "train_score": best["score"], "train_return": best["return_percent"],
                "test_return": m["return_percent"], "test_trades": m["trades"], "test_net": m["net_pnl"],
                "test_drawdown": m["max_drawdown_percent"],
            })  # fmt: skip
            ts.append(r.equity_ts)
            eq.append(r.equity - self.cfg.capital + level)
            if len(r.equity):
                level = float(eq[-1][-1])
            trades += r.trades
            self._tick()
        if not ts:
            raise MarketLabError("No training window reached the minimum number of trades.")
        joined = Result(trades, np.concatenate(ts), np.concatenate(eq), {}, [], 0, level)
        tested = [r for r in rows if r.get("values")]
        good = [r for r in tested if r["test_net"] > 0]
        train_year = np.mean([r["train_return"] / train_days for r in tested])
        test_year = np.mean([r["test_return"] / test_days for r in tested])
        return {
            "windows": rows,
            "metrics": mt.summarize(joined, self.cfg.capital, self.cfg.risk_free_percent),
            "equity": mt.thin(joined.equity_ts, joined.equity),
            "profitable_windows": f"{len(good)} of {len(tested)}",
            # Return per day out of sample over return per day in sample.
            "efficiency": float(test_year / train_year) if train_year > 0 else None,
        }

    def sensitivity(self, ranges: list[Range]) -> dict:
        """Vary one parameter at a time around the strategy's own values."""
        self.total = sum(len(r.values()) for r in ranges)
        evs = self.evaluators(self.data)
        out = []
        for r in ranges:
            points = []
            for v in r.values():
                try:
                    m = self._metrics(with_values(self.s, {r.path: v}), self.data, evs)
                    points.append({"value": v, "net_pnl": m["net_pnl"], "sharpe": m["sharpe"], "trades": m["trades"],
                                   "max_drawdown_percent": m["max_drawdown_percent"]})  # fmt: skip
                except (MarketLabError, ValueError) as e:
                    points.append({"value": v, "error": str(e).split("\n")[0]})
                self._tick()
            nets = [p["net_pnl"] for p in points if "net_pnl" in p]
            out.append({"path": r.path, "label": r.label, "points": points,
                        "profitable_share": sum(n > 0 for n in nets) / len(nets) if nets else None})  # fmt: skip
        return {"parameters": out}


def monte_carlo(nets: list[float], capital: float, runs: int = 2000, seed: int = 1, method: str = "bootstrap") -> dict:
    """Reorder (`shuffle`) or redraw (`bootstrap`) the trades to see how much of the result was their sequence.
    Assumes trades are independent and fixed in rupees, which real trades are not entirely."""
    if len(nets) < 10:
        raise MarketLabError("Monte Carlo needs at least 10 trades.")
    rng = np.random.default_rng(seed)
    x = np.array(nets)
    n = len(x)
    draws = x[rng.integers(0, n, (runs, n))] if method == "bootstrap" else rng.permuted(np.tile(x, (runs, 1)), axis=1)
    curve = capital + np.concatenate([np.zeros((runs, 1)), np.cumsum(draws, axis=1)], axis=1)
    peak = np.maximum.accumulate(curve, axis=1)
    dd = ((curve - peak) / peak * 100).min(axis=1)
    final = curve[:, -1]
    steps = np.unique(np.linspace(0, n, min(n + 1, 120)).astype(int))
    pct = lambda a, q: float(np.percentile(a, q))  # noqa: E731
    actual = capital + np.concatenate([[0], np.cumsum(x)])
    return {
        "method": method,
        "runs": runs,
        "trades": n,
        "final": {str(q): pct(final, q) for q in (5, 25, 50, 75, 95)},
        "drawdown": {str(q): pct(dd, q) for q in (5, 25, 50, 75, 95)},
        "loss_probability": float((final < capital).mean() * 100),
        "ruin_probability": float((curve.min(axis=1) < capital * 0.5).mean() * 100),
        "bands": [
            [int(k), *(round(pct(curve[:, k], q), 2) for q in (5, 25, 50, 75, 95)), round(float(actual[k]), 2)]
            for k in steps
        ],
    }
