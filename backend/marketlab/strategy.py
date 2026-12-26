"""Rule-based strategies as data: condition groups over prices, indicators, volume and time, evaluated on closed
candles. The scanner and indicator alerts use the same conditions."""

from __future__ import annotations

import copy
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, field_validator, model_validator

from . import indicators
from .errors import MarketLabError
from .history import Bars
from .timeutil import DAY, IST_OFFSET

PRICE_FIELDS = ("open", "high", "low", "close", "volume", "oi", "hl2", "hlc3", "ohlc4")
OPS = {
    ">": "is above",
    "<": "is below",
    ">=": "is at or above",
    "<=": "is at or below",
    "==": "equals",
    "crosses_above": "crosses above",
    "crosses_below": "crosses below",
}


class Operand(BaseModel):
    kind: Literal["price", "indicator", "value", "time", "weekday"]
    field: str = "close"  # price
    id: str = ""  # indicator
    params: dict[str, Any] = {}
    output: str = ""
    value: float | str = 0  # value; for a time comparison "HH:MM"
    offset: int = Field(0, ge=0, le=500)  # bars back
    multiplier: float = 1.0

    @model_validator(mode="after")
    def _known(self):
        if self.kind == "price" and self.field not in PRICE_FIELDS:
            raise ValueError(f"unknown price field '{self.field}'")
        if self.kind == "indicator":
            ind = indicators.REGISTRY.get(self.id)
            if not ind:
                raise ValueError(f"unknown indicator '{self.id}'")
            self.output = self.output or ind.outputs[0]
            if self.output not in ind.outputs:
                raise ValueError(f"{ind.name} has no output '{self.output}'")
            try:
                self.params = indicators.clean_params(ind, self.params)
            except MarketLabError as e:
                raise ValueError(e.message) from None
        if self.kind == "value":
            self.number()
        return self

    def number(self) -> float:
        """A plain number, or minutes since midnight for "HH:MM"."""
        if isinstance(self.value, str) and ":" in self.value:
            h, m = self.value.split(":")[:2]
            return int(h) * 60 + int(m)
        return float(self.value)

    def text(self) -> str:
        if self.kind == "price":
            s = self.field.upper() if self.field == "oi" else self.field.capitalize()
        elif self.kind == "indicator":
            ind = indicators.REGISTRY[self.id]
            args = ", ".join(str(v) for k, v in self.params.items() if v != "close")
            s = ind.name + (f"({args})" if args else "") + (f" {self.output}" if len(ind.outputs) > 1 else "")
        elif self.kind == "value":
            s = str(self.value)
        else:
            s = {"time": "Time", "weekday": "Weekday"}[self.kind]
        s = f"{self.multiplier:g} x {s}" if self.multiplier != 1 else s
        return f"{s} [{self.offset} back]" if self.offset else s


class Condition(BaseModel):
    left: Operand
    op: Literal[">", "<", ">=", "<=", "==", "crosses_above", "crosses_below"]
    right: Operand

    def text(self) -> str:
        return f"{self.left.text()} {OPS[self.op]} {self.right.text()}"


class Group(BaseModel):
    op: Literal["AND", "OR"] = "AND"
    items: list[Condition | Group] = Field([], max_length=30)

    @property
    def empty(self) -> bool:
        return not any(not i.empty if isinstance(i, Group) else True for i in self.items)

    def text(self) -> str:
        parts = [f"({i.text()})" if isinstance(i, Group) else i.text() for i in self.items]
        return f" {self.op} ".join(parts)


class Level(BaseModel):
    type: Literal["none", "percent", "points", "atr"] = "none"
    value: float = Field(0, ge=0)

    @model_validator(mode="after")
    def _positive(self):
        if self.type != "none" and self.value <= 0:
            raise ValueError("a stop, target or trail needs a value above 0")
        return self


class Risk(BaseModel):
    stop_loss: Level = Level()
    target: Level = Level()
    trailing: Level = Level()
    atr_length: int = Field(14, ge=1, le=200)


class Sizing(BaseModel):
    type: Literal["quantity", "value", "percent_equity", "risk_percent"] = "percent_equity"
    value: float = Field(100, gt=0)

    @model_validator(mode="after")
    def _range(self):
        if self.type in ("percent_equity", "risk_percent") and self.value > 100:
            raise ValueError("a percentage cannot be above 100")
        return self


class Session(BaseModel):
    start: str = "09:15"  # first signal candle that may open a trade
    end: str = "15:15"  # last one
    square_off: str = "15:15"  # intraday positions close here
    weekdays: list[int] = [0, 1, 2, 3, 4, 5, 6]

    @field_validator("start", "end", "square_off")
    @classmethod
    def _time(cls, v: str) -> str:
        h, m = v.split(":")
        if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
            raise ValueError("time must be HH:MM")
        return f"{int(h):02d}:{int(m):02d}"

    def minutes(self, which: str) -> int:
        h, m = getattr(self, which).split(":")
        return int(h) * 60 + int(m)


class Strategy(BaseModel):
    name: str = Field("My strategy", max_length=100)
    description: str = Field("", max_length=1000)
    template: str | None = None
    symbol: str = "NSE-RELIANCE"
    segment: str = "CASH"
    interval: str = "15m"
    side: Literal["long", "short", "both"] = "long"
    intraday: bool = True
    entry_long: Group = Group()
    exit_long: Group = Group()
    entry_short: Group = Group()
    exit_short: Group = Group()
    risk: Risk = Risk()
    sizing: Sizing = Sizing()
    max_trades_per_day: int = Field(0, ge=0, le=500)  # 0 = no limit
    session: Session = Session()

    @model_validator(mode="after")
    def _has_entry(self):
        if self.side in ("long", "both") and self.entry_long.empty:
            raise ValueError("add at least one long entry condition")
        if self.side in ("short", "both") and self.entry_short.empty:
            raise ValueError("add at least one short entry condition")
        return self


class Evaluator:
    """Evaluates conditions on one candle series. Indicators are computed once and shared, which is what makes
    optimising exits or stops fast."""

    def __init__(self, bars: Bars):
        self.bars = bars
        self._cache: dict[tuple, dict[str, np.ndarray]] = {}

    def indicator(self, id: str, params: dict) -> dict[str, np.ndarray]:
        key = (id, tuple(sorted(params.items())))
        if key not in self._cache:
            if len(self._cache) > 400:
                self._cache.clear()
            self._cache[key] = indicators.compute(self.bars, id, params)
        return self._cache[key]

    def operand(self, o: Operand) -> np.ndarray:
        b = self.bars
        if o.kind == "value":
            return np.full(len(b), o.number())
        if o.kind == "time":
            x = ((b.ts + IST_OFFSET) % DAY // 60).astype(float)
        elif o.kind == "weekday":
            x = (((b.ts + IST_OFFSET) // DAY + 3) % 7).astype(float)
        elif o.kind == "price":
            x = b.oi if o.field == "oi" else indicators.source(b, o.field)
            if o.field in ("oi", "volume") and len(b) and np.isnan(x).all():
                raise MarketLabError(f"{b.symbol} has no {o.field} data, so this condition cannot be tested on it.")
        else:
            x = self.indicator(o.id, o.params)[o.output]
        return indicators.shift(x, o.offset) * o.multiplier

    def condition(self, c: Condition) -> np.ndarray:
        l, r = self.operand(c.left), self.operand(c.right)
        with np.errstate(invalid="ignore"):
            if c.op == ">":
                return l > r
            if c.op == "<":
                return l < r
            if c.op == ">=":
                return l >= r
            if c.op == "<=":
                return l <= r
            if c.op == "==":
                return np.isclose(l, r, rtol=1e-9, atol=1e-9)
            pl, pr = indicators.shift(l, 1), indicators.shift(r, 1)
            return (l > r) & (pl <= pr) if c.op == "crosses_above" else (l < r) & (pl >= pr)

    def group(self, g: Group) -> np.ndarray:
        parts = [
            self.group(i) if isinstance(i, Group) else self.condition(i)
            for i in g.items
            if not (isinstance(i, Group) and i.empty)
        ]
        if not parts:
            return np.zeros(len(self.bars), dtype=bool)
        return np.logical_and.reduce(parts) if g.op == "AND" else np.logical_or.reduce(parts)

    def signals(self, s: Strategy) -> dict[str, np.ndarray]:
        none = np.zeros(len(self.bars), dtype=bool)
        long, short = s.side in ("long", "both"), s.side in ("short", "both")
        return {
            "entry_long": self.group(s.entry_long) if long else none,
            "exit_long": self.group(s.exit_long) if long else none,
            "entry_short": self.group(s.entry_short) if short else none,
            "exit_short": self.group(s.exit_short) if short else none,
        }


def indicators_used(*groups: Group) -> list[dict]:
    """Distinct indicators in the conditions, for drawing them on the chart."""
    seen: dict[tuple, dict] = {}

    def walk(g: Group) -> None:
        for i in g.items:
            if isinstance(i, Group):
                walk(i)
                continue
            for o in (i.left, i.right):
                if o.kind == "indicator":
                    seen[(o.id, tuple(sorted(o.params.items())))] = {"id": o.id, "params": o.params}

    for g in groups:
        walk(g)
    return list(seen.values())


# ── tunable parameters (optimiser, sensitivity) ──


def tunables(s: Strategy) -> list[dict]:
    """Every number a person may want to vary, with a stable path into the strategy document."""
    out: list[dict] = []

    def add(path: str, label: str, value: Any, integer: bool) -> None:
        out.append({"path": path, "label": label, "value": value, "integer": integer})

    def walk(g: Group, base: str, title: str) -> None:
        for k, item in enumerate(g.items):
            path = f"{base}.items.{k}"
            if isinstance(item, Group):
                walk(item, path, title)
                continue
            for side in ("left", "right"):
                o: Operand = getattr(item, side)
                if o.kind == "indicator":
                    ind = indicators.REGISTRY[o.id]
                    for p in ind.params:
                        if not p.options:
                            add(f"{path}.{side}.params.{p.name}", f"{title}: {ind.name} {p.name}", o.params[p.name], p.is_int)
                elif o.kind == "value" and not isinstance(o.value, str):
                    add(f"{path}.{side}.value", f"{title}: {item.left.text()} {OPS[item.op]} value", o.value, False)

    for key in ("entry_long", "exit_long", "entry_short", "exit_short"):
        if key.split("_")[1] in ("long", "short") and (s.side == "both" or key.endswith(s.side)):
            walk(getattr(s, key), key, key.replace("_", " ").capitalize())
    for key in ("stop_loss", "target", "trailing"):
        level: Level = getattr(s.risk, key)
        if level.type != "none":
            add(f"risk.{key}.value", f"{key.replace('_', ' ').capitalize()} ({level.type})", level.value, False)
    return out


def with_values(s: Strategy, values: dict[str, float]) -> Strategy:
    """A copy of the strategy with the given paths replaced. The same indicator inside entry and exit is a
    separate path; `linked` paths are joined with '|'."""
    doc = copy.deepcopy(s.model_dump())
    for paths, value in values.items():
        for path in paths.split("|"):
            node: Any = doc
            *head, last = path.split(".")
            try:
                for part in head:
                    node = node[int(part)] if isinstance(node, list) else node[part]
                if last not in node:
                    raise KeyError(last)
            except (KeyError, IndexError, ValueError):
                raise MarketLabError(f"'{path}' is not a parameter of this strategy.") from None
            node[last] = value
    return Strategy.model_validate(doc)


# ── templates ──


def _ind(id: str, output: str = "", offset: int = 0, **params) -> dict:
    return {"kind": "indicator", "id": id, "params": params, "output": output, "offset": offset}


def _px(field: str = "close") -> dict:
    return {"kind": "price", "field": field}


def _val(v) -> dict:
    return {"kind": "value", "value": v}


def _c(left: dict, op: str, right: dict) -> dict:
    return {"left": left, "op": op, "right": right}


def _all(*items) -> dict:
    return {"op": "AND", "items": list(items)}


def _any(*items) -> dict:
    return {"op": "OR", "items": list(items)}


def templates() -> list[dict]:
    fast, slow = _ind("ema", length=9), _ind("ema", length=21)
    rsi, macd, sig = _ind("rsi", length=14), _ind("macd", "macd"), _ind("macd", "signal")
    st = _ind("supertrend", "direction", length=10, multiplier=3.0)
    vwap, vsma = _ind("vwap"), _ind("volume_sma", length=20)
    bb_l, bb_m, bb_u = (_ind("bollinger", o) for o in ("lower", "middle", "upper"))
    pct = lambda v: {"type": "percent", "value": v}  # noqa: E731
    raw = [
        {
            "template": "ema_crossover", "name": "EMA crossover", "interval": "15m", "side": "both",
            "description": "Follow the 9 EMA when it crosses the 21 EMA; leave when it crosses back.",
            "entry_long": _all(_c(fast, "crosses_above", slow)), "exit_long": _all(_c(fast, "crosses_below", slow)),
            "entry_short": _all(_c(fast, "crosses_below", slow)), "exit_short": _all(_c(fast, "crosses_above", slow)),
            "risk": {"stop_loss": pct(1.0)},
        },
        {
            "template": "rsi_reversal", "name": "RSI reversal", "interval": "15m",
            "description": "Buy as RSI recovers from oversold on above-average volume; leave when it is overbought.",
            "entry_long": _all(_c(rsi, "crosses_above", _val(30)), _c(_px("volume"), ">", vsma)),
            "exit_long": _any(_c(rsi, "crosses_above", _val(70)), _c(rsi, "crosses_below", _val(25))),
            "risk": {"stop_loss": pct(1.0), "target": pct(2.0)},
        },
        {
            "template": "macd_crossover", "name": "MACD crossover", "interval": "1h", "side": "long", "intraday": False,
            "description": "Buy a MACD signal-line cross while price is above the 100 EMA.",
            "entry_long": _all(_c(macd, "crosses_above", sig), _c(_px(), ">", _ind("ema", length=100))),
            "exit_long": _all(_c(macd, "crosses_below", sig)), "risk": {"stop_loss": {"type": "atr", "value": 2}},
        },
        {
            "template": "supertrend", "name": "Supertrend", "interval": "15m", "side": "both",
            "description": "Trade in the direction of Supertrend and reverse when it flips.",
            "entry_long": _all(_c(st, "crosses_above", _val(0))), "exit_long": _all(_c(st, "crosses_below", _val(0))),
            "entry_short": _all(_c(st, "crosses_below", _val(0))), "exit_short": _all(_c(st, "crosses_above", _val(0))),
        },
        {
            "template": "vwap_breakout", "name": "VWAP breakout", "interval": "5m",
            "description": "Buy a close through session VWAP on 1.5 times normal volume.",
            "entry_long": _all(_c(_px(), "crosses_above", vwap), _c(_ind("relative_volume", length=20), ">", _val(1.5))),
            "exit_long": _all(_c(_px(), "crosses_below", vwap)),
            "risk": {"stop_loss": pct(0.6), "target": pct(1.2)}, "session": {"start": "09:30", "end": "14:45"},
            "max_trades_per_day": 3,
        },
        {
            "template": "opening_range", "name": "Opening range breakout", "interval": "5m", "side": "both",
            "description": "Trade the first close outside the first 15 minutes' range, once a day.",
            "entry_long": _all(_c(_px(), "crosses_above", _ind("opening_range", "high", minutes=15))),
            "exit_long": _all(_c(_px(), "<", _ind("opening_range", "low", minutes=15))),
            "entry_short": _all(_c(_px(), "crosses_below", _ind("opening_range", "low", minutes=15))),
            "exit_short": _all(_c(_px(), ">", _ind("opening_range", "high", minutes=15))),
            "risk": {"stop_loss": pct(0.8), "target": pct(1.6)}, "session": {"start": "09:30", "end": "13:00"},
            "max_trades_per_day": 1,
        },
        {
            "template": "bollinger_reversal", "name": "Bollinger Band reversal", "interval": "15m",
            "description": "Buy a close back inside the lower band; leave at the middle band.",
            "entry_long": _all(_c(_px(), "crosses_above", bb_l)), "exit_long": _any(_c(_px(), ">=", bb_m), _c(_px(), ">=", bb_u)),
            "risk": {"stop_loss": pct(1.0)},
        },
        {
            "template": "ma_pullback", "name": "Moving average pullback", "interval": "1d", "side": "long", "intraday": False,
            "description": "In an uptrend (50 SMA above 200 SMA), buy when price closes back above its 20 SMA.",
            "entry_long": _all(_c(_ind("sma", length=50), ">", _ind("sma", length=200)), _c(_px(), "crosses_above", _ind("sma", length=20))),
            "exit_long": _all(_c(_px(), "<", _ind("sma", length=50))), "risk": {"trailing": {"type": "atr", "value": 3}},
        },
        {
            "template": "custom", "name": "Custom strategy", "interval": "15m",
            "description": "RSI above 30, trend and volume together: a strict combination that trades rarely. Change anything.",
            "entry_long": _all(_c(rsi, "crosses_above", _val(30)), _c(_px(), ">", _ind("ema", length=20)), _c(_px("volume"), ">", vsma)),
            "exit_long": _any(_c(rsi, "crosses_below", _val(70)), _c(_px(), "<", _ind("ema", length=20))),
        },
    ]  # fmt: skip
    return [Strategy.model_validate(t).model_dump() for t in raw]
