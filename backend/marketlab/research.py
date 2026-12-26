"""Price-based research: returns, volatility, trend, levels, drawdown, relative performance and correlation."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import indicators as ind
from .backtest.metrics import drawdowns
from .errors import MarketLabError
from .history import Bars, HistoryService
from .instruments import InstrumentManager
from .timeutil import DAY, iso

DAYS = 252


def _r(v, n: int = 4) -> float | None:
    return None if v is None or not math.isfinite(v) else round(float(v), n)


def _series(ts, values, n: int = 4) -> list[list]:
    return [[int(t), _r(v, n)] for t, v in zip(ts, values, strict=True) if math.isfinite(v)]


def levels(b: Bars, wing: int = 5, limit: int = 4) -> dict:
    """Support and resistance: prices where swing highs and lows cluster (within half an ATR), by touches."""
    if len(b) < wing * 2 + 20:
        return {"support": [], "resistance": []}
    b = b.slice(max(0, len(b) - 500), len(b))
    a = ind.atr(b, 14)[-1]
    width = a / 2 if math.isfinite(a) and a > 0 else b.close[-1] * 0.005
    points = []
    for i in range(wing, len(b) - wing):
        if b.high[i] == b.high[i - wing : i + wing + 1].max():
            points.append((float(b.high[i]), i))
        if b.low[i] == b.low[i - wing : i + wing + 1].min():
            points.append((float(b.low[i]), i))
    points.sort()
    clusters: list[list[tuple[float, int]]] = []
    for p in points:
        if clusters and p[0] - np.mean([x[0] for x in clusters[-1]]) <= width:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    last = float(b.close[-1])
    out = [
        {"price": round(float(np.mean([p for p, _ in c])), 2), "touches": len(c), "last": iso(int(b.ts[max(i for _, i in c)]))}
        for c in clusters
        if len(c) >= 2
    ]
    near = lambda rows: sorted(rows, key=lambda r: abs(r["price"] - last))[:limit]  # noqa: E731
    return {
        "support": near([r for r in out if r["price"] < last]),
        "resistance": near([r for r in out if r["price"] > last]),
        "method": f"Swing points with {wing} candles on each side, grouped within half an ATR, at least 2 touches.",
    }


class Research:
    def __init__(self, history: HistoryService, instruments: InstrumentManager):
        self.h, self.im = history, instruments

    def _daily(self, symbol: str, days: int) -> Bars:
        now = self.h.broker.now()
        bars, _ = self.h.load(symbol, "1d", now - days * DAY, now)
        if len(bars) < 30:
            raise MarketLabError(f"{symbol} has only {len(bars)} daily candles in this period; at least 30 are needed.")
        return bars

    def overview(self, symbol: str, days: int, benchmark: str | None = None) -> dict:
        inst = self.im.get(symbol)
        b = self._daily(symbol, max(days, 420))
        full, c = b, b.close
        n = int(np.searchsorted(b.ts, self.h.broker.now() - days * DAY))
        b = b.slice(n, len(b))
        logret = np.diff(np.log(full.close), prepend=np.nan)
        vol20 = pd.Series(logret).rolling(20).std().to_numpy() * math.sqrt(DAYS) * 100
        vol60 = pd.Series(logret).rolling(60).std().to_numpy() * math.sqrt(DAYS) * 100
        last = float(c[-1])
        horizon = {}
        for label, back in (("1D", 1), ("1W", 5), ("1M", 21), ("3M", 63), ("6M", 126), ("1Y", 252)):
            horizon[label] = _r((last / c[-1 - back] - 1) * 100, 2) if len(c) > back else None
        year = full.slice(max(0, len(full) - DAYS), len(full))
        averages = {
            f"{k} {n_}": _r(v[-1], 2)
            for k, n_, v in (
                ("SMA", 20, ind.sma(c, 20)), ("SMA", 50, ind.sma(c, 50)), ("SMA", 200, ind.sma(c, 200)),
                ("EMA", 20, ind.ema(c, 20)), ("EMA", 50, ind.ema(c, 50)),
            )
        }  # fmt: skip
        adx = ind.compute(full, "adx")
        st = ind.compute(full, "supertrend")
        rets = np.diff(b.close) / b.close[:-1]
        dd, dips = drawdowns(b.close, float(b.close[0]))
        out = {
            "instrument": inst.dict(),
            "last": last,
            "date": iso(int(full.ts[-1])),
            "source": self.h.source_of(inst, self.h.broker),
            "candles": len(b),
            "returns": horizon,
            "period_return": _r((b.close[-1] / b.close[0] - 1) * 100, 2),
            "high_52w": _r(year.high.max(), 2),
            "low_52w": _r(year.low.min(), 2),
            "averages": {k: {"value": v, "distance": _r((last / v - 1) * 100, 2) if v else None} for k, v in averages.items()},
            "trend": {
                "adx": _r(adx["adx"][-1], 1),
                "plus_di": _r(adx["plus_di"][-1], 1),
                "minus_di": _r(adx["minus_di"][-1], 1),
                "supertrend": "up" if st["direction"][-1] > 0 else "down",
                "rsi": _r(ind.compute(full, "rsi")["value"][-1], 1),
            },
            "volatility": {
                "daily": _r(np.std(rets, ddof=1) * 100, 3),
                "annual": _r(np.std(rets, ddof=1) * math.sqrt(DAYS) * 100, 2),
                "now_20d": _r(vol20[-1], 2),
                "now_60d": _r(vol60[-1], 2),
                "atr": _r(ind.atr(full, 14)[-1], 2),
                "atr_percent": _r(ind.atr(full, 14)[-1] / last * 100, 2),
            },
            "distribution": self._distribution(rets * 100),
            "best_day": _r(rets.max() * 100, 2),
            "worst_day": _r(rets.min() * 100, 2),
            "positive_days": _r((rets > 0).mean() * 100, 1),
            "max_drawdown": _r(min((d["depth"] for d in dips), default=0), 2),
            "levels": levels(full),
            "series": {
                "close": _series(b.ts, b.close, 2),
                "sma50": _series(b.ts, ind.sma(c, 50)[n:], 2),
                "sma200": _series(b.ts, ind.sma(c, 200)[n:], 2),
                "vol20": _series(b.ts, vol20[n:], 2),
                "vol60": _series(b.ts, vol60[n:], 2),
                "drawdown": _series(b.ts, dd, 2),
            },
        }
        if benchmark and self.im.get(benchmark).groww_symbol != inst.groww_symbol:
            out["benchmark"] = self._against(b, self._daily(benchmark, days), benchmark)
        return out

    @staticmethod
    def _distribution(rets: np.ndarray) -> list[dict]:
        from .backtest.metrics import histogram

        return histogram(rets.tolist(), 30)

    @staticmethod
    def _against(a: Bars, m: Bars, name: str) -> dict:
        df = pd.DataFrame({"a": pd.Series(a.close, a.ts)}).join(pd.Series(m.close, m.ts, name="m"), how="inner")
        r = df.pct_change().dropna()
        if len(r) < 20:
            raise MarketLabError("Too few days in common with the benchmark.")
        var = r["m"].var()
        beta = r["a"].cov(r["m"]) / var if var else float("nan")
        return {
            "symbol": name,
            "beta": _r(beta, 2),
            "correlation": _r(r["a"].corr(r["m"]), 2),
            "return": _r((df["m"].iloc[-1] / df["m"].iloc[0] - 1) * 100, 2),
            "excess_return": _r((df["a"].iloc[-1] / df["a"].iloc[0] - df["m"].iloc[-1] / df["m"].iloc[0]) * 100, 2),
            "tracking_error": _r((r["a"] - r["m"]).std() * math.sqrt(DAYS) * 100, 2),
        }

    def compare(self, symbols: list[str], days: int) -> dict:
        """Performance indexed to 0% on the first day all have, and correlation of daily returns."""
        if not 2 <= len(symbols) <= 8:
            raise MarketLabError("Compare between 2 and 8 instruments.")
        names = list(dict.fromkeys(self.im.get(s).groww_symbol for s in symbols))
        frames = {}
        for s in names:
            b = self._daily(s, days)
            frames[s] = pd.Series(b.close, b.ts)
        df = pd.DataFrame(frames).dropna()
        if len(df) < 20:
            raise MarketLabError("These instruments have too few trading days in common.")
        perf = (df / df.iloc[0] - 1) * 100
        rets = df.pct_change().dropna()
        corr = rets.corr()
        stats = []
        for s in df:
            dd, dips = drawdowns(df[s].to_numpy(), float(df[s].iloc[0]))
            stats.append({
                "symbol": s, "return": _r(perf[s].iloc[-1], 2), "volatility": _r(rets[s].std() * math.sqrt(DAYS) * 100, 2),
                "max_drawdown": _r(min((d["depth"] for d in dips), default=0), 2),
                "return_over_volatility": _r(rets[s].mean() / rets[s].std() * math.sqrt(DAYS), 2) if rets[s].std() else None,
            })  # fmt: skip
        return {
            "symbols": list(df.columns),
            "start": iso(int(df.index[0])),
            "end": iso(int(df.index[-1])),
            "days": len(df),
            "performance": {s: _series(df.index, perf[s].to_numpy(), 2) for s in df},
            "correlation": [[_r(corr.loc[a, b], 2) for b in df] for a in df],
            "stats": stats,
        }
