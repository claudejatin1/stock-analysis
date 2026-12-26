"""Statutory charges and brokerage per executed order, from a dated fee schedule (data/charges.json). The person
can override any rate in Settings; each result names the schedule it used."""

from __future__ import annotations

import copy
import json
from datetime import date
from functools import lru_cache
from pathlib import Path

from .broker.base import Instrument
from .errors import MarketLabError

KINDS = ("delivery", "intraday", "futures", "options")


@lru_cache
def default_schedule() -> dict:
    return json.loads((Path(__file__).parent / "data" / "charges.json").read_text())


def kind_for(inst: Instrument, intraday: bool) -> str | None:
    """Which column of the schedule applies. None for an index, which cannot be traded."""
    if inst.is_index:
        return None
    if inst.is_option:
        return "options"
    if inst.is_future:
        return "futures"
    return "intraday" if intraday else "delivery"


def merge(base: dict, override: dict | None) -> dict:
    out = copy.deepcopy(base)

    def walk(a: dict, b: dict) -> None:
        for k, v in b.items():
            if isinstance(v, dict) and isinstance(a.get(k), dict):
                walk(a[k], v)
            else:
                a[k] = v

    walk(out, override or {})
    return out


class ChargeModel:
    def __init__(self, schedule: dict | None = None, enabled: bool = True):
        self.schedule = schedule or default_schedule()
        self.enabled = enabled
        self._periods = sorted(self.schedule["schedules"], key=lambda s: s["effective_from"])
        if not self._periods:
            raise MarketLabError("The charge schedule has no STT periods.")
        self._starts = [date.fromisoformat(p["effective_from"]) for p in self._periods]

    def period(self, day: date) -> dict:
        chosen = self._periods[0]
        for start, p in zip(self._starts, self._periods, strict=True):
            if start <= day:
                chosen = p
        return chosen

    def order(self, kind: str | None, exchange: str, side: str, price: float, qty: float, day: date) -> dict:
        """Charges of one executed order. `side` is BUY or SELL; option prices are premiums."""
        zero = dict.fromkeys(
            ("brokerage", "stt", "exchange", "sebi", "ipft", "stamp_duty", "dp", "gst", "total"), 0.0
        )
        if not self.enabled or kind is None or qty <= 0:
            return zero
        s = self.schedule
        turnover = price * qty
        b = s["brokerage"][kind]
        if "flat" in b:
            brokerage = b["flat"]
        else:
            brokerage = max(min(turnover * b["percent"] / 100, b["max"]), b.get("min", 0))
        pct = lambda rate: turnover * rate / 100  # noqa: E731
        stt = pct(self.period(day)["stt"][kind][0 if side == "BUY" else 1])
        exch = pct(s["exchange_txn"].get(exchange, s["exchange_txn"]["NSE"])[kind])
        ipft = pct(s["ipft"].get(exchange, s["ipft"]["NSE"])[kind])
        sebi = pct(s["sebi"])
        stamp = pct(s["stamp_duty_buy"][kind]) if side == "BUY" else 0.0
        dp = s["dp_per_sell"] if kind == "delivery" and side == "SELL" and turnover >= 100 else 0.0
        gst = (brokerage + exch + ipft + sebi + dp) * s["gst"] / 100
        out = {
            "brokerage": brokerage, "stt": stt, "exchange": exch, "sebi": sebi,
            "ipft": ipft, "stamp_duty": stamp, "dp": dp, "gst": gst,
        }  # fmt: skip
        return {**out, "total": sum(out.values())}

    def describe(self) -> dict:
        return {
            "source": self.schedule.get("source"),
            "note": self.schedule.get("note"),
            "enabled": self.enabled,
            "periods": [{"from": p["effective_from"], "label": p["label"]} for p in self._periods],
        }


def add(total: dict, part: dict) -> dict:
    return {k: total.get(k, 0) + v for k, v in part.items()}
