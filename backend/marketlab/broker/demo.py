"""SIMULATED market for demo mode and automated tests. Nothing here is market data.

Prices are a seeded random process, so every request for the same range returns the same candles. All
intervals are aggregated from one 1-minute path, and live ticks walk along that same path. Outside market
hours the simulator replays its last session on its own clock, so the demo always moves."""

from __future__ import annotations

import threading
import time
import zlib
from collections.abc import Callable
from datetime import date, timedelta
from functools import lru_cache

import numpy as np

from .. import timeutil
from ..errors import NotFound, Unsupported
from ..intervals import get_interval
from ..pricing import expiry_ts, greeks, price_array
from ..timeutil import CLOSE_MIN, DAY, OPEN_MIN, SESSION_MINUTES, day_start, ist_date, minute_of_day
from .base import Instrument

RATE = 0.065
END = date(2030, 12, 31)
# symbol: (exchange, name, start price in 2020, annual drift, annual volatility, daily volume)
INDICES = {
    "NIFTY": ("NSE", "Nifty 50", 12000, 0.11, 0.15),
    "BANKNIFTY": ("NSE", "Nifty Bank", 31000, 0.09, 0.19),
    "FINNIFTY": ("NSE", "Nifty Financial Services", 14500, 0.10, 0.18),
    "MIDCPNIFTY": ("NSE", "Nifty Midcap Select", 5200, 0.14, 0.19),
    "SENSEX": ("BSE", "S&P BSE Sensex", 41000, 0.11, 0.15),
}
STOCKS = {
    "RELIANCE": 750, "HDFCBANK": 640, "ICICIBANK": 530, "INFY": 730, "TCS": 2150, "ITC": 220, "LT": 1300, "SBIN": 330,
    "BHARTIARTL": 450, "AXISBANK": 740, "KOTAKBANK": 1680, "HINDUNILVR": 1930, "BAJFINANCE": 420, "MARUTI": 7300,
    "SUNPHARMA": 435, "TITAN": 1180, "ASIANPAINT": 1790, "ULTRACEMCO": 4100, "NTPC": 118, "POWERGRID": 108,
    "TATASTEEL": 46, "HINDALCO": 210, "JSWSTEEL": 270, "ONGC": 127, "COALINDIA": 208, "WIPRO": 124, "HCLTECH": 570,
    "TECHM": 770, "ADANIENT": 208, "ADANIPORTS": 375, "M&M": 530, "EICHERMOT": 2150, "BAJAJ-AUTO": 3180, "CIPLA": 478,
    "DRREDDY": 575, "APOLLOHOSP": 1450, "GRASIM": 760, "BEL": 33, "TRENT": 530, "NESTLEIND": 740,
}  # fmt: skip
LOTS = {"NIFTY": 65, "BANKNIFTY": 30, "FINNIFTY": 60, "MIDCPNIFTY": 120, "SENSEX": 20}
OPTION_UNDERLYINGS = ("NIFTY", "BANKNIFTY", "SENSEX", "RELIANCE", "HDFCBANK", "INFY")
WEEKLY = ("NIFTY", "SENSEX")


def seed(*parts) -> int:
    return zlib.crc32("|".join(map(str, parts)).encode())


@lru_cache(maxsize=1)
def trading_days() -> tuple[np.ndarray, dict[date, int]]:
    d, out = timeutil.DATA_START, []
    while d <= END:
        if d.weekday() < 5 and d not in timeutil.holidays():
            out.append(d)
        d += timedelta(days=1)
    return np.array([day_start(x) for x in out]), {x: i for i, x in enumerate(out)}


def params(symbol: str) -> tuple[float, float, float, float]:
    if symbol in INDICES:
        _, _, start, drift, vol = INDICES[symbol]
        return start, drift, vol, 0
    rng = np.random.default_rng(seed("params", symbol))
    return STOCKS[symbol], rng.uniform(0.0, 0.22), rng.uniform(0.2, 0.38), 3e9 / STOCKS[symbol] * rng.uniform(0.4, 2)


@lru_cache(maxsize=128)
def daily_path(symbol: str) -> tuple[np.ndarray, np.ndarray]:
    """(open, close) for every trading day to 2030. Stocks and other indices share a market factor."""
    start, drift, vol, _ = params(symbol)
    n = len(trading_days()[0])
    market = np.random.default_rng(seed("market")).standard_normal(n)
    own = np.random.default_rng(seed("daily", symbol)).standard_normal(n)
    regime = 0.75 + 0.5 * np.abs(np.sin(np.arange(n) / 90 + seed(symbol) % 7))
    beta = 0.95 if symbol in INDICES else 0.6
    z = beta * market + np.sqrt(1 - beta**2) * own
    r = (drift - vol**2 / 2) / 250 + vol / np.sqrt(250) * regime * z
    close = start * np.exp(np.cumsum(r))
    gap = np.random.default_rng(seed("gap", symbol)).standard_normal(n) * vol / np.sqrt(250) * 0.3
    prev = np.concatenate([[start], close[:-1]])
    return prev * np.exp(gap), close


@lru_cache(maxsize=160)
def minute_year(symbol: str, year: int) -> dict[str, np.ndarray]:
    """1-minute candles for one calendar year, ending each day exactly on that day's close."""
    starts, _ = trading_days()
    years = np.array([timeutil.to_ist(s).year for s in starts])
    idx = np.nonzero(years == year)[0]
    o_day, c_day = (a[idx] for a in daily_path(symbol))
    _, _, vol, adv = params(symbol)
    rng = np.random.default_rng(seed("minute", symbol, year))
    n, m = len(idx), SESSION_MINUTES
    step = vol / np.sqrt(250 * m) * 0.9
    walk = np.cumsum(rng.standard_normal((n, m)) * step, axis=1)
    frac = np.arange(1, m + 1) / m
    bridge = walk - frac * walk[:, -1:]
    close = np.exp(np.log(o_day)[:, None] + frac * np.log(c_day / o_day)[:, None] + bridge)
    open_ = np.concatenate([o_day[:, None], close[:, :-1]], axis=1)
    wick = np.abs(rng.standard_normal((2, n, m))) * step * 0.6
    high = np.maximum(open_, close) * np.exp(wick[0])
    low = np.minimum(open_, close) * np.exp(-wick[1])
    shape = 1 + 1.6 * (2 * np.arange(m) / m - 1) ** 2
    volume = adv / m * shape / shape.mean() * rng.lognormal(-0.15, 0.55, (n, m)) * rng.lognormal(-0.05, 0.3, (n, 1))
    ts = starts[idx][:, None] + (OPEN_MIN + np.arange(m)) * 60
    tick = 0.05
    out = {k: np.round(np.round(v / tick) * tick, 2).ravel() for k, v in
           {"o": open_, "h": high, "l": low, "c": close}.items()}  # fmt: skip
    return {"t": ts.ravel(), **out, "v": np.round(volume).ravel() if adv else np.full(n * m, np.nan)}


def minutes(symbol: str, start: float, end: float) -> dict[str, np.ndarray]:
    lo, hi = max(2020, ist_date(start).year), min(END.year, ist_date(end).year)
    parts = [minute_year(symbol, y) for y in range(lo, hi + 1)]
    if not parts:
        return {k: np.array([]) for k in "tohlcv"}
    out = {}
    for k in "tohlcv":
        out[k] = np.concatenate([p[k] for p in parts]) if len(parts) > 1 else parts[0][k]
    a, b = np.searchsorted(out["t"], [start, end])
    return {k: v[a:b] for k, v in out.items()}


def bucket(ts: np.ndarray, code: str) -> np.ndarray:
    """Candle open time for each minute. Intraday candles are anchored to the 09:15 open."""
    iv = get_interval(code)
    ist = ts + timeutil.IST_OFFSET
    day = ist // DAY
    if iv.intraday:
        anchor = day * DAY + OPEN_MIN * 60
        return anchor + (ist - anchor) // iv.seconds * iv.seconds - timeutil.IST_OFFSET
    if code == "1w":
        day = day - (day + 3) % 7
    elif code == "1M":
        months = (day.astype("datetime64[D]")).astype("datetime64[M]")
        day = months.astype("datetime64[D]").astype(np.int64)
    return day * DAY - timeutil.IST_OFFSET


def aggregate(m: dict[str, np.ndarray], code: str) -> list[tuple]:
    if not len(m["t"]):
        return []
    b = bucket(m["t"].astype(np.int64), code)
    first = np.nonzero(np.concatenate([[True], b[1:] != b[:-1]]))[0]
    last = np.concatenate([first[1:], [len(b)]]) - 1
    has_v = not np.isnan(m["v"]).any()
    vol = np.add.reduceat(m["v"], first) if has_v else None
    oi = m.get("oi")
    highs, lows = np.maximum.reduceat(m["h"], first), np.minimum.reduceat(m["l"], first)
    return [
        (int(b[i]), float(m["o"][i]), float(highs[k]), float(lows[k]), float(m["c"][j]),
         float(vol[k]) if has_v else None, float(oi[j]) if oi is not None else None)
        for k, (i, j) in enumerate(zip(first, last, strict=True))
    ]  # fmt: skip


# ── derivatives calendar ──


def _shift_to_trading(d: date) -> date:
    while not timeutil.is_trading_day(d) or d.weekday() > 4:
        d -= timedelta(days=1)
    return d


@lru_cache(maxsize=256)
def expiry_list(symbol: str, year: int, month: int) -> tuple[str, ...]:
    """Sample expiry calendar: Tuesdays for NSE since September 2025 (Thursdays before), Thursdays for BSE."""
    out = []
    d = date(year, month, 1)
    while d.month == month:
        weekday = 1 if symbol != "SENSEX" and d >= date(2025, 9, 1) else 3
        if d.weekday() == weekday:
            out.append(d)
        d += timedelta(days=1)
    if symbol not in WEEKLY:
        out = out[-1:]
    return tuple(_shift_to_trading(x).isoformat() for x in out)


def is_monthly(symbol: str, expiry: str) -> bool:
    d = date.fromisoformat(expiry)
    return expiry == expiry_list(symbol, d.year, d.month)[-1]


def strike_step(symbol: str, spot: float) -> float:
    if symbol in ("BANKNIFTY", "SENSEX"):
        return 100
    if symbol == "NIFTY":
        return 50
    return next(s for lim, s in ((250, 2.5), (500, 5), (1000, 10), (2500, 20), (1e12, 50)) if spot < lim)


def listed_from(symbol: str, expiry: str) -> int:
    days = 90 if is_monthly(symbol, expiry) else 35
    return expiry_ts(expiry) - days * DAY


@lru_cache(maxsize=512)
def strikes_for(symbol: str, expiry: str) -> tuple[float, ...]:
    starts, _ = trading_days()
    lo, hi = np.searchsorted(starts, [listed_from(symbol, expiry), expiry_ts(expiry)])
    close = daily_path(symbol)[1][max(0, lo) : hi + 1]
    if not len(close):
        return ()
    step = strike_step(symbol, close[-1])
    width = 0.045 if symbol in INDICES else 0.12
    low = np.floor(close.min() * (1 - width) / step) * step
    high = np.ceil(close.max() * (1 + width) / step) * step
    return tuple(float(x) for x in np.arange(low, high + step / 2, step))


def fmt_strike(k: float) -> str:
    return str(int(k)) if k == int(k) else str(k)


def contract_symbol(exchange: str, symbol: str, expiry: str, kind: str, strike: float | None = None) -> str:
    d = date.fromisoformat(expiry).strftime("%d%b%y")
    return f"{exchange}-{symbol}-{d}-{fmt_strike(strike)}-{kind}" if strike else f"{exchange}-{symbol}-{d}-FUT"


def exchange_of(symbol: str) -> str:
    return INDICES[symbol][0] if symbol in INDICES else "NSE"


def smile(symbol: str, spot, strike: float, t):
    base = params(symbol)[2] * 0.92
    x = np.log(strike / spot) / np.sqrt(np.maximum(t, 1 / 365))
    return np.clip(base * (1 + 0.35 * x**2 - 0.18 * x), 0.05, 1.5)


def contract_minutes(inst: Instrument, start: float, end: float) -> dict[str, np.ndarray]:
    und, expiry = inst.underlying_symbol, inst.expiry_date
    exp = expiry_ts(expiry)
    m = dict(minutes(und, max(start, listed_from(und, expiry)), min(end, exp)))
    n = len(m["t"])
    if not n:
        return {**m, "oi": np.array([])}
    t = (exp - m["t"]) / (365 * DAY)
    rng = np.random.default_rng(seed(inst.groww_symbol, int(m["t"][0])))
    lot = LOTS.get(und, 500)
    if inst.is_future:
        carry = np.exp(RATE * t)
        for k in "ohlc":
            m[k] = np.round(m[k] * carry / 0.05) * 0.05
        size = 900
        moneyness = np.zeros(n)
    else:
        kind, strike = inst.instrument_type, inst.strike_price
        iv = smile(und, m["c"], strike, t)
        spot_close = m["c"]
        px = {k: price_array(kind, m[k], strike, t, RATE, iv) for k in "ohlc"}
        px["o"] = np.concatenate([px["o"][:1], px["c"][:-1]])
        stack = np.stack([px["o"], px["h"], px["l"], px["c"]])
        px["h"], px["l"] = stack.max(axis=0), stack.min(axis=0)
        for k in "ohlc":
            m[k] = np.maximum(0.05, np.round(px[k] / 0.05) * 0.05)
        moneyness = np.log(strike / spot_close) / 0.02
        round_bonus = 1.8 if strike % (strike_step(und, strike) * 10) == 0 else 1.0
        size = 260 * round_bonus
    decay = np.exp(-0.5 * moneyness**2 / 2.2)
    life = np.clip(1 - t * 365 / 40, 0.08, 1)
    m["v"] = np.round(size * decay * (0.3 + life) * rng.lognormal(0, 0.7, n)) * lot
    wobble = 1 + 0.12 * np.sin(m["t"] / 5400 + seed(inst.groww_symbol) % 11)
    m["oi"] = np.round((size * 95 * decay + 40) * (0.25 + life) * wobble) * lot
    for k in "ohlc":
        m[k] = np.round(m[k], 2)
    return m


class DemoBroker:
    source = "simulated"
    simulated = True

    def __init__(self, clock: Callable[[], float] | None = None):
        self._clock = clock
        self.fail_next: list[Exception] = []  # tests inject upstream failures here
        self.calls: list[tuple] = []
        self._by_symbol: dict[str, Instrument] = {}

    def now(self) -> float:
        """Real time during a real session, else a moment inside a replay of the last session."""
        if self._clock:
            return self._clock()
        real = time.time()
        today = ist_date(real)
        if timeutil.is_trading_day(today) and today.weekday() < 5 and OPEN_MIN <= minute_of_day(real) < CLOSE_MIN:
            return real
        last = today if minute_of_day(real) >= CLOSE_MIN and timeutil.is_trading_day(today) else None
        last = last or timeutil.previous_trading_day(today)
        while last.weekday() > 4:
            last = timeutil.previous_trading_day(last)
        # Start the loop at midday so there is always intraday history behind it.
        length = SESSION_MINUTES * 60 - 9000
        return day_start(last) + OPEN_MIN * 60 + 9000 + real % length

    def connect(self) -> None:
        pass

    def status(self) -> dict:
        return {
            "state": "simulated",
            "method": None,
            "message": "Demo mode: every price is simulated sample data.",
            "needs_user": False,
            "sdk_version": None,
            "connected_at": None,
            "expires_at": None,
            "last_success": None,
            "errors": [],
            "rate_limit_events": [],
            "rate_limit_waits": 0,
            "rate_usage": {},
        }

    # ── instruments ──
    def instruments(self) -> list[Instrument]:
        out = []
        for k, (sym, (ex, name, *_)) in enumerate(INDICES.items()):
            out.append(
                Instrument(f"{ex}-{sym}", ex, "CASH", sym, str(26000 + k), f"{name} (simulated)", "IDX", lot_size=1,
                           buy_allowed=False, sell_allowed=False)
            )  # fmt: skip
        for k, sym in enumerate(STOCKS):
            name = f"{sym.title()} (simulated)"
            out.append(Instrument(f"NSE-{sym}", "NSE", "CASH", sym, str(1000 + k), name, "EQ", "EQ"))
            if k < 10:
                out.append(Instrument(f"BSE-{sym}", "BSE", "CASH", sym, str(500000 + k), name, "EQ", "A"))
        today = ist_date(self.now())
        for und in OPTION_UNDERLYINGS:
            for expiry in self._live_expiries(und, today):
                out.extend(self._contracts(und, expiry))
        self._by_symbol = {i.groww_symbol: i for i in out}
        return out

    @staticmethod
    def _live_expiries(und: str, today: date) -> list[str]:
        out = []
        for k in range(3):
            y, m = divmod(today.year * 12 + today.month - 1 + k, 12)
            out += [e for e in expiry_list(und, y, m + 1) if date.fromisoformat(e) >= today]
        return [e for e in out if listed_from(und, e) <= day_start(today) + DAY]

    @staticmethod
    def _contracts(und: str, expiry: str) -> list[Instrument]:
        ex = exchange_of(und)
        d = date.fromisoformat(expiry)
        code = d.strftime("%y%b").upper() if is_monthly(und, expiry) else f"{d:%y}{d.month:X}{d:%d}"
        base = dict(exchange=ex, segment="FNO", underlying_symbol=und, expiry_date=expiry, lot_size=LOTS.get(und, 500))
        out = []
        if is_monthly(und, expiry):
            sym = contract_symbol(ex, und, expiry, "FUT")
            out.append(Instrument(sym, trading_symbol=f"{und}{code}FUT", exchange_token=str(seed(sym)),
                                  name=f"{und} {d:%d %b %y} FUT (simulated)", instrument_type="FUT", **base))  # fmt: skip
        for k in strikes_for(und, expiry):
            for kind in ("CE", "PE"):
                sym = contract_symbol(ex, und, expiry, kind, k)
                out.append(Instrument(sym, trading_symbol=f"{und}{code}{fmt_strike(k)}{kind}",
                                      exchange_token=str(seed(sym)), strike_price=k, instrument_type=kind,
                                      name=f"{und} {d:%d %b %y} {fmt_strike(k)} {kind} (simulated)", **base))  # fmt: skip
        return out

    # ── market data ──
    def _minutes(self, inst: Instrument, start: float, end: float) -> dict[str, np.ndarray]:
        if self.fail_next:
            raise self.fail_next.pop(0)
        end = min(end, self.now())
        if inst.segment == "FNO":
            if inst.strike_price is not None and inst.strike_price not in strikes_for(
                inst.underlying_symbol, inst.expiry_date
            ):
                raise NotFound(f"{inst.groww_symbol} is not a contract of the simulator.")
            return contract_minutes(inst, start, end)
        if inst.trading_symbol not in INDICES and inst.trading_symbol not in STOCKS:
            raise NotFound(f"{inst.groww_symbol} is not in the simulator.")
        return minutes(inst.trading_symbol, start, end)

    def candles(self, inst: Instrument, interval: str, start: int, end: int) -> list:
        self.calls.append((inst.groww_symbol, interval, start, end))
        if get_interval(interval).intraday:
            start -= start % 60
        return aggregate(self._minutes(inst, start, end + 1), interval)

    def last(self, inst: Instrument) -> tuple[float, dict]:
        """Price at the simulator's clock: inside each minute it moves open, low/high, high/low, close."""
        now = self.now()
        m = self._minutes(inst, day_start(ist_date(now)), now)
        if not len(m["t"]):
            m = self._minutes(inst, now - 7 * DAY, now)
            if not len(m["t"]):
                raise NotFound(f"No simulated price for {inst.groww_symbol}.")
            return float(m["c"][-1]), m
        frac = min(1.0, (now - m["t"][-1]) / 60)
        o, h, l, c = (float(m[k][-1]) for k in "ohlc")
        path = [o, l, h, c] if c >= o else [o, h, l, c]
        px = float(np.interp(frac, [0, 0.33, 0.66, 1], path))
        return round(round(px / 0.05) * 0.05, 2), m

    def _prev_close(self, inst: Instrument) -> float | None:
        today = day_start(ist_date(self.now()))
        m = self._minutes(inst, today - 8 * DAY, today)
        return float(m["c"][-1]) if len(m["t"]) else None

    def quote(self, inst: Instrument) -> dict:
        px, m = self.last(inst)
        prev = self._prev_close(inst)
        depth = self.depth(inst, px)
        has_v = len(m["v"]) and not np.isnan(m["v"]).any()
        oi = m.get("oi")
        return {
            "last_price": px,
            "day_change": None if prev is None else round(px - prev, 2),
            "day_change_perc": None if not prev else (px / prev - 1) * 100,
            "ohlc": {"open": float(m["o"][0]), "high": float(m["h"].max()), "low": float(m["l"].min()), "close": prev},
            "volume": float(m["v"].sum()) if has_v else None,
            "open_interest": float(oi[-1]) if oi is not None and len(oi) else None,
            "last_trade_time": int(self.now() * 1000),
            "depth": {
                "buy": [{"price": r["price"], "quantity": r["qty"]} for r in depth["buy"]],
                "sell": [{"price": r["price"], "quantity": r["qty"]} for r in depth["sell"]],
            },
        }

    def depth(self, inst: Instrument, px: float) -> dict:
        if inst.is_index:
            return {"ts": self.now(), "buy": [], "sell": []}
        rng = np.random.default_rng(seed(inst.groww_symbol, int(self.now())))
        tick = 0.05
        spread = max(1, round(px * 0.0002 / tick))
        lot = inst.lot_size or 1
        side = lambda sgn: [  # noqa: E731
            {"price": round(px + sgn * tick * (spread + k), 2), "qty": int(rng.integers(1, 60) * max(lot, 10))}
            for k in range(5)
        ]
        return {"ts": self.now(), "buy": [r for r in side(-1) if r["price"] > 0], "sell": side(1)}

    def ltp(self, items: list[Instrument]) -> dict[str, float]:
        return {i.groww_symbol: self.last(i)[0] for i in items}

    def expiries(self, exchange: str, underlying: str, year: int | None = None, month: int | None = None) -> list[str]:
        if underlying not in OPTION_UNDERLYINGS or exchange != exchange_of(underlying):
            return []
        today = ist_date(self.now())
        year = year or today.year
        months = [month] if month else range(1, 13)
        out = [e for m in months for e in expiry_list(underlying, year, m)]
        return [e for e in out if listed_from(underlying, e) <= self.now()]

    def contracts(self, exchange: str, underlying: str, expiry: str) -> list[str]:
        d = date.fromisoformat(expiry)
        if expiry not in expiry_list(underlying, d.year, d.month):
            return []
        return [i.groww_symbol for i in self._contracts(underlying, expiry)]

    def option_chain(self, exchange: str, underlying: str, expiry: str) -> dict:
        symbols = [i for i in self._contracts(underlying, expiry) if i.is_option]
        spot_inst = Instrument(f"{exchange}-{underlying}", exchange, "CASH", underlying)
        spot, _ = self.last(spot_inst)
        now = self.now()
        t = max((expiry_ts(expiry) - now) / (365 * DAY), 1e-9)
        day_open = day_start(ist_date(now))
        strikes: dict[str, dict] = {}
        for inst in symbols:
            if abs(inst.strike_price / spot - 1) > (0.06 if underlying in INDICES else 0.15):
                continue
            m = contract_minutes(inst, day_open, now)
            if not len(m["t"]):
                continue
            iv = float(smile(underlying, np.array([spot]), inst.strike_price, np.array([t]))[0])
            g = greeks(inst.instrument_type, spot, inst.strike_price, t, RATE, iv)
            strikes.setdefault(fmt_strike(inst.strike_price), {})[inst.instrument_type] = {
                "greeks": {**g, "iv": iv * 100},
                "trading_symbol": inst.trading_symbol,
                "ltp": float(m["c"][-1]),
                "open_interest": float(m["oi"][-1]),
                "volume": float(m["v"].sum()),
            }
        return {"underlying_ltp": spot, "strikes": strikes}

    # ── account: a demo has none, and says so ──
    def holdings(self) -> list[dict]:
        return []

    def positions(self) -> list[dict]:
        return []

    def orders(self) -> list[dict]:
        return []

    def margin(self) -> dict:
        return {}

    def place_order(self, **_):
        raise Unsupported("Demo mode cannot send orders to Groww. Use paper trading.")

    cancel_order = order_margin = order_status = place_order

    def make_feed(self, on_tick: Callable[[str, str, dict], None]) -> DemoFeed:
        return DemoFeed(self, on_tick)


class DemoFeed:
    """One simulated tick per second for each subscribed instrument."""

    def __init__(self, broker: DemoBroker, on_tick: Callable[[str, str, dict], None]):
        self._broker, self._on_tick = broker, on_tick
        self._subs: dict[tuple[str, str], Instrument] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def connect(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="demo-feed")
        self._thread.start()

    def connected(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def subscribe(self, kind: str, items: list[Instrument]) -> None:
        with self._lock:
            for i in items:
                self._subs[(kind, i.groww_symbol)] = i

    def unsubscribe(self, kind: str, items: list[Instrument]) -> None:
        with self._lock:
            for i in items:
                self._subs.pop((kind, i.groww_symbol), None)

    def _run(self) -> None:
        while not self._stop.wait(1):
            with self._lock:
                subs = list(self._subs.items())
            for (kind, symbol), inst in subs:
                try:
                    px, m = self._broker.last(inst)
                except Exception:  # noqa: BLE001 - e.g. a contract that has just expired
                    continue
                if kind == "depth":
                    self._on_tick("depth", symbol, self._broker.depth(inst, px))
                    continue
                tick = {"ts": self._broker.now(), "ltp": px}
                if len(m["v"]) and not np.isnan(m["v"][-1]):
                    tick["volume"] = float(m["v"].sum())
                if m.get("oi") is not None and len(m["oi"]):
                    tick["oi"] = float(m["oi"][-1])
                self._on_tick("ltp", symbol, tick)

    def close(self) -> None:
        self._stop.set()

