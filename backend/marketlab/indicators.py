"""Technical indicators on candle arrays. Each value at bar i uses only bars up to i (a test checks this for every
output), so a strategy cannot see the future. Smoothing seeds match the chart's own indicators."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .errors import MarketLabError
from .history import Bars
from .timeutil import DAY, IST_OFFSET, OPEN_MIN

A = np.ndarray
NAN = np.nan


def _roll(x: A, n: int):
    return pd.Series(x).rolling(n, min_periods=n)


def sma(x: A, n: int) -> A:
    return _roll(x, n).mean().to_numpy()


def _smooth(x: A, n: int, alpha: float) -> A:
    """Exponential smoothing seeded with the average of the first n valid values."""
    out = np.full(len(x), NAN)
    valid = np.nonzero(~np.isnan(x))[0]
    if not len(valid) or len(x) - valid[0] < n:
        return out
    first = valid[0]
    s = x[first + n - 1 :].copy()
    s[0] = np.mean(x[first : first + n])
    out[first + n - 1 :] = pd.Series(s).ewm(alpha=alpha, adjust=False).mean().to_numpy()
    return out


def ema(x: A, n: int) -> A:
    return _smooth(x, n, 2 / (n + 1))


def rma(x: A, n: int) -> A:
    """Wilder's smoothing."""
    return _smooth(x, n, 1 / n)


def wma(x: A, n: int) -> A:
    out = np.full(len(x), NAN)
    if len(x) >= n:
        w = np.arange(1, n + 1, dtype=float)
        out[n - 1 :] = np.convolve(x, w[::-1], "valid") / w.sum()
    return out


def stdev(x: A, n: int) -> A:
    return _roll(x, n).std(ddof=0).to_numpy()


def highest(x: A, n: int) -> A:
    return _roll(x, n).max().to_numpy()


def lowest(x: A, n: int) -> A:
    return _roll(x, n).min().to_numpy()


def shift(x: A, n: int) -> A:
    if n <= 0:
        return x.copy()
    out = np.full(len(x), NAN)
    out[n:] = x[: len(x) - n]
    return out


def true_range(b: Bars) -> A:
    pc = shift(b.close, 1)
    tr = np.fmax(b.high - b.low, np.fmax(np.abs(b.high - pc), np.abs(b.low - pc)))
    return tr


def atr(b: Bars, n: int) -> A:
    return rma(true_range(b), n)


def session_day(b: Bars) -> A:
    return (b.ts + IST_OFFSET) // DAY


def source(b: Bars, name: str) -> A:
    return {
        "open": b.open,
        "high": b.high,
        "low": b.low,
        "close": b.close,
        "volume": b.volume,
        "hl2": (b.high + b.low) / 2,
        "hlc3": (b.high + b.low + b.close) / 3,
        "ohlc4": (b.open + b.high + b.low + b.close) / 4,
    }[name]


def _div(a: A, b: A) -> A:
    with np.errstate(divide="ignore", invalid="ignore"):
        out = a / b
    out[~np.isfinite(out)] = NAN
    return out


# ── indicators ──


def _rsi(x: A, n: int) -> A:
    d = np.diff(x, prepend=NAN)
    up, down = rma(np.where(np.isnan(d), NAN, np.maximum(d, 0)), n), rma(np.where(np.isnan(d), NAN, np.maximum(-d, 0)), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 - 100 / (1 + up / down)
    out[(down == 0) & (up > 0)] = 100
    out[(down == 0) & (up == 0)] = 50
    return out


def _vwap(b: Bars) -> A:
    """Session VWAP, restarting every trading day. Needs real volume."""
    day = session_day(b)
    pv = pd.Series(source(b, "hlc3") * b.volume).groupby(day).cumsum().to_numpy()
    v = pd.Series(b.volume).groupby(day).cumsum().to_numpy()
    return _div(pv, v)


def _supertrend(b: Bars, n: int, mult: float) -> dict[str, A]:
    a = atr(b, n)
    mid = source(b, "hl2")
    up, dn = mid + mult * a, mid - mult * a
    size = len(b)
    line, direction = np.full(size, NAN), np.full(size, NAN)
    fu = fl = NAN
    trend = -1
    close, U, L = b.close.tolist(), up.tolist(), dn.tolist()
    for i in range(size):
        if U[i] != U[i]:
            continue
        pc = close[i - 1] if i else close[i]
        prev_u, prev_l = fu, fl
        fu = U[i] if prev_u != prev_u or U[i] < prev_u or pc > prev_u else prev_u
        fl = L[i] if prev_l != prev_l or L[i] > prev_l or pc < prev_l else prev_l
        if prev_u != prev_u:
            trend = -1
        elif trend == -1 and close[i] > fu:
            trend = 1
        elif trend == 1 and close[i] < fl:
            trend = -1
        line[i], direction[i] = (fl if trend == 1 else fu), trend
    return {"line": line, "direction": direction}


def _psar(b: Bars, start: float, step: float, maximum: float) -> A:
    out = np.full(len(b), NAN)
    if len(b) < 2:
        return out
    h, l, c = b.high.tolist(), b.low.tolist(), b.close.tolist()
    rising = c[1] > c[0]
    ep, sar, af = (h[1], l[0], start) if rising else (l[1], h[0], start)
    out[1] = sar
    for i in range(2, len(h)):
        sar += af * (ep - sar)
        if rising:
            sar = min(sar, l[i - 1], l[i - 2])
            if l[i] < sar:
                rising, sar, ep, af = False, max(ep, h[i]), l[i], start
            elif h[i] > ep:
                ep, af = h[i], min(af + step, maximum)
        else:
            sar = max(sar, h[i - 1], h[i - 2])
            if h[i] > sar:
                rising, sar, ep, af = True, min(ep, l[i]), h[i], start
            elif l[i] < ep:
                ep, af = l[i], min(af + step, maximum)
        out[i] = sar
    return out


def _adx(b: Bars, n: int, smooth: int) -> dict[str, A]:
    up, down = np.diff(b.high, prepend=NAN), -np.diff(b.low, prepend=NAN)
    plus = np.where(np.isnan(up), NAN, np.where((up > down) & (up > 0), up, 0.0))
    minus = np.where(np.isnan(down), NAN, np.where((down > up) & (down > 0), down, 0.0))
    tr = rma(np.where(np.isnan(up), NAN, true_range(b)), n)
    pdi, mdi = 100 * _div(rma(plus, n), tr), 100 * _div(rma(minus, n), tr)
    total = pdi + mdi
    dx = np.where(total == 0, 0.0, _div(np.abs(pdi - mdi), total))
    return {"adx": 100 * rma(dx, smooth), "plus_di": pdi, "minus_di": mdi}


def _macd(b: Bars, fast: int, slow: int, signal: int) -> dict[str, A]:
    line = ema(b.close, fast) - ema(b.close, slow)
    sig = ema(line, signal)
    return {"macd": line, "signal": sig, "histogram": line - sig}


def _stoch_of(x: A, hi: A, lo: A, n: int) -> A:
    ll, hh = lowest(lo, n), highest(hi, n)
    return 100 * _div(x - ll, hh - ll)


def _stoch(b: Bars, k: int, smooth: int, d: int) -> dict[str, A]:
    line = sma(_stoch_of(b.close, b.high, b.low, k), smooth)
    return {"k": line, "d": sma(line, d)}


def _stoch_rsi(b: Bars, rsi_len: int, n: int, k: int, d: int) -> dict[str, A]:
    r = _rsi(b.close, rsi_len)
    line = sma(_stoch_of(r, r, r, n), k)
    return {"k": line, "d": sma(line, d)}


def _cci(b: Bars, n: int) -> A:
    tp = source(b, "hlc3")
    mean = sma(tp, n)
    dev = np.full(len(tp), NAN)
    if len(tp) >= n:
        win = np.lib.stride_tricks.sliding_window_view(tp, n)
        dev[n - 1 :] = np.abs(win - win.mean(axis=1, keepdims=True)).mean(axis=1)
    return _div(tp - mean, 0.015 * dev)


def _bands(basis: A, width: A) -> dict[str, A]:
    return {"upper": basis + width, "middle": basis, "lower": basis - width}


def _donchian(b: Bars, n: int) -> dict[str, A]:
    u, l = highest(b.high, n), lowest(b.low, n)
    return {"upper": u, "middle": (u + l) / 2, "lower": l}


def _ichimoku(b: Bars, conv: int, base: int, span: int, disp: int) -> dict[str, A]:
    """Leading spans are plotted `disp-1` bars ahead, so the cloud under bar i was known that many bars earlier.
    The lagging span needs future candles by definition and is left out of strategies."""
    mid = lambda n: (highest(b.high, n) + lowest(b.low, n)) / 2  # noqa: E731
    c, k = mid(conv), mid(base)
    return {"conversion": c, "base": k, "span_a": shift((c + k) / 2, disp - 1), "span_b": shift(mid(span), disp - 1)}


def _obv(b: Bars) -> A:
    return np.cumsum(np.nan_to_num(np.sign(np.diff(b.close, prepend=NAN)) * b.volume))


def _mfi(b: Bars, n: int) -> A:
    tp = source(b, "hlc3")
    d, flow = np.diff(tp, prepend=NAN), tp * b.volume
    pos = _roll(np.where(d > 0, flow, 0.0), n).sum().to_numpy()
    neg = _roll(np.where(d < 0, flow, 0.0), n).sum().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 - 100 / (1 + pos / neg)
    out[(neg <= 0) & (pos > 0)] = 100
    out[np.isnan(b.volume)] = NAN
    return out


def _opening_range(b: Bars, minutes: int) -> dict[str, A]:
    """High and low of the first `minutes` of the day, available only after that window has closed."""
    minute = ((b.ts + IST_OFFSET) % DAY) // 60
    day = session_day(b)
    inside = minute < OPEN_MIN + minutes
    hi = pd.Series(np.where(inside, b.high, NAN)).groupby(day).cummax().groupby(day).ffill().to_numpy()
    lo = pd.Series(np.where(inside, b.low, NAN)).groupby(day).cummin().groupby(day).ffill().to_numpy()
    return {"high": np.where(inside, NAN, hi), "low": np.where(inside, NAN, lo)}


def _previous_day(b: Bars) -> dict[str, A]:
    df = pd.DataFrame({"d": session_day(b), "h": b.high, "l": b.low, "c": b.close})
    g = df.groupby("d").agg(h=("h", "max"), l=("l", "min"), c=("c", "last")).shift(1)
    m = g.reindex(df["d"])
    return {"high": m["h"].to_numpy(), "low": m["l"].to_numpy(), "close": m["c"].to_numpy()}


@dataclass(frozen=True)
class Param:
    name: str
    default: Any
    min: float | None = None
    max: float | None = None
    options: tuple[str, ...] = ()

    @property
    def is_int(self) -> bool:
        return isinstance(self.default, int)


@dataclass(frozen=True)
class Indicator:
    id: str
    name: str
    group: str
    params: tuple[Param, ...]
    outputs: tuple[str, ...]
    fn: Callable[[Bars, dict], A | dict[str, A]]
    needs_volume: bool = False
    chart: str | None = None  # the chart's native indicator of the same name


def P(name: str, default: Any, lo: float = 1, hi: float = 500) -> Param:
    return Param(name, default, lo, hi)


SRC = Param("source", "close", options=("close", "open", "high", "low", "hl2", "hlc3", "ohlc4"))

_LIST = [
    Indicator("sma", "SMA", "Trend", (P("length", 20), SRC), ("value",), lambda b, p: sma(source(b, p["source"]), p["length"]), chart="sma"),
    Indicator("ema", "EMA", "Trend", (P("length", 20), SRC), ("value",), lambda b, p: ema(source(b, p["source"]), p["length"]), chart="ema"),
    Indicator("wma", "WMA", "Trend", (P("length", 20), SRC), ("value",), lambda b, p: wma(source(b, p["source"]), p["length"]), chart="moving-average"),
    Indicator("vwap", "VWAP (session)", "Trend", (), ("value",), lambda b, p: _vwap(b), True, "vwap"),
    Indicator("supertrend", "Supertrend", "Trend", (P("length", 10), P("multiplier", 3.0, 0.1, 20)), ("line", "direction"), lambda b, p: _supertrend(b, p["length"], p["multiplier"]), chart="supertrend"),
    Indicator("ichimoku", "Ichimoku Cloud", "Trend", (P("conversion", 9), P("base", 26), P("span", 52), P("displacement", 26)), ("conversion", "base", "span_a", "span_b"), lambda b, p: _ichimoku(b, p["conversion"], p["base"], p["span"], p["displacement"]), chart="ichimoku-cloud"),
    Indicator("psar", "Parabolic SAR", "Trend", (P("start", 0.02, 0.001, 1), P("step", 0.02, 0.001, 1), P("maximum", 0.2, 0.01, 1)), ("value",), lambda b, p: _psar(b, p["start"], p["step"], p["maximum"]), chart="parabolic-sar"),
    Indicator("adx", "ADX", "Trend", (P("length", 14), P("smoothing", 14)), ("adx", "plus_di", "minus_di"), lambda b, p: _adx(b, p["length"], p["smoothing"]), chart="average-directional-index"),
    Indicator("rsi", "RSI", "Momentum", (P("length", 14), SRC), ("value",), lambda b, p: _rsi(source(b, p["source"]), p["length"]), chart="rsi"),
    Indicator("macd", "MACD", "Momentum", (P("fast", 12), P("slow", 26), P("signal", 9)), ("macd", "signal", "histogram"), lambda b, p: _macd(b, p["fast"], p["slow"], p["signal"]), chart="macd"),
    Indicator("stochastic", "Stochastic", "Momentum", (P("k", 14), P("smooth", 1), P("d", 3)), ("k", "d"), lambda b, p: _stoch(b, p["k"], p["smooth"], p["d"]), chart="stochastic"),
    Indicator("stoch_rsi", "Stochastic RSI", "Momentum", (P("rsi_length", 14), P("length", 14), P("k", 3), P("d", 3)), ("k", "d"), lambda b, p: _stoch_rsi(b, p["rsi_length"], p["length"], p["k"], p["d"]), chart="stochastic-rsi"),
    Indicator("cci", "CCI", "Momentum", (P("length", 20),), ("value",), lambda b, p: _cci(b, p["length"]), chart="commodity-channel-index"),
    Indicator("williams_r", "Williams %R", "Momentum", (P("length", 14),), ("value",), lambda b, p: _stoch_of(b.close, b.high, b.low, p["length"]) - 100, chart="williams-percent-r"),
    Indicator("roc", "ROC", "Momentum", (P("length", 9),), ("value",), lambda b, p: 100 * (_div(b.close, shift(b.close, p["length"])) - 1), chart="rate-of-change"),
    Indicator("bollinger", "Bollinger Bands", "Volatility", (P("length", 20), P("deviations", 2.0, 0.1, 10)), ("upper", "middle", "lower"), lambda b, p: _bands(sma(b.close, p["length"]), p["deviations"] * stdev(b.close, p["length"])), chart="bollinger-bands"),
    Indicator("atr", "ATR", "Volatility", (P("length", 14),), ("value",), lambda b, p: atr(b, p["length"]), chart="average-true-range"),
    Indicator("keltner", "Keltner Channels", "Volatility", (P("length", 20), P("multiplier", 2.0, 0.1, 10), P("atr_length", 10)), ("upper", "middle", "lower"), lambda b, p: _bands(ema(b.close, p["length"]), p["multiplier"] * atr(b, p["atr_length"])), chart="keltner-channels"),
    Indicator("donchian", "Donchian Channels", "Volatility", (P("length", 20),), ("upper", "middle", "lower"), lambda b, p: _donchian(b, p["length"]), chart="donchian-channels"),
    Indicator("obv", "OBV", "Volume", (), ("value",), lambda b, p: _obv(b), True, "on-balance-volume"),
    Indicator("mfi", "MFI", "Volume", (P("length", 14),), ("value",), lambda b, p: _mfi(b, p["length"]), True, "money-flow-index"),
    Indicator("volume_sma", "Volume SMA", "Volume", (P("length", 20),), ("value",), lambda b, p: sma(b.volume, p["length"]), True, "ml-volume-sma"),
    Indicator("relative_volume", "Relative volume", "Volume", (P("length", 20),), ("value",), lambda b, p: _div(b.volume, shift(sma(b.volume, p["length"]), 1)), True),
    Indicator("highest", "Highest high (previous bars)", "Levels", (P("length", 20),), ("value",), lambda b, p: shift(highest(b.high, p["length"]), 1)),
    Indicator("lowest", "Lowest low (previous bars)", "Levels", (P("length", 20),), ("value",), lambda b, p: shift(lowest(b.low, p["length"]), 1)),
    Indicator("opening_range", "Opening range", "Levels", (P("minutes", 15, 1, 360),), ("high", "low"), lambda b, p: _opening_range(b, p["minutes"])),
    Indicator("previous_day", "Previous day", "Levels", (), ("high", "low", "close"), lambda b, p: _previous_day(b)),
    Indicator("change_pct", "Change % over bars", "Levels", (P("length", 1),), ("value",), lambda b, p: 100 * (_div(b.close, shift(b.close, p["length"])) - 1)),
]  # fmt: skip
REGISTRY: dict[str, Indicator] = {i.id: i for i in _LIST}


def clean_params(ind: Indicator, given: dict | None) -> dict:
    out = {}
    for p in ind.params:
        v = (given or {}).get(p.name, p.default)
        if p.options:
            if v not in p.options:
                raise MarketLabError(f"{ind.name}: {p.name} must be one of {', '.join(p.options)}.")
        else:
            try:
                v = int(round(float(v))) if p.is_int else float(v)
            except (TypeError, ValueError):
                raise MarketLabError(f"{ind.name}: {p.name} must be a number.") from None
            if not p.min <= v <= p.max:
                raise MarketLabError(f"{ind.name}: {p.name} must be between {p.min:g} and {p.max:g}.")
        out[p.name] = v
    return out


def compute(b: Bars, id: str, params: dict | None = None) -> dict[str, A]:
    ind = REGISTRY.get(id)
    if not ind:
        raise MarketLabError(f"Unknown indicator '{id}'.")
    p = clean_params(ind, params)
    if ind.needs_volume and (not len(b) or np.isnan(b.volume).all()):
        raise MarketLabError(f"{ind.name} needs volume, and {b.symbol} has none (indices have no traded volume).")
    out = ind.fn(b, p)
    return out if isinstance(out, dict) else {ind.outputs[0]: out}


def catalog() -> list[dict]:
    return [
        {
            "id": i.id,
            "name": i.name,
            "group": i.group,
            "outputs": list(i.outputs),
            "needs_volume": i.needs_volume,
            "chart": i.chart,
            "params": [
                {
                    "name": p.name, "default": p.default, "min": p.min, "max": p.max,
                    "options": list(p.options), "integer": p.is_int,
                }
                for p in i.params
            ],
        }
        for i in _LIST
    ]  # fmt: skip
