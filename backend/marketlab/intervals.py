"""Candle intervals, exactly the constants of growwapi 1.5.0, with Groww's documented per-request limits."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Interval:
    code: str  # used in MarketLab's API and storage
    groww: str  # GrowwAPI.CANDLE_INTERVAL_* value
    minutes: int  # nominal length; day and longer use calendar rules
    max_days: int  # longest range one request may span
    vela: str  # the chart's timeframe id

    @property
    def seconds(self) -> int:
        return self.minutes * 60

    @property
    def intraday(self) -> bool:
        return self.minutes < 1440


INTERVALS: dict[str, Interval] = {
    i.code: i
    for i in (
        Interval("1m", "1minute", 1, 30, "1"),
        Interval("2m", "2minute", 2, 30, "2"),
        Interval("3m", "3minute", 3, 30, "3"),
        Interval("5m", "5minute", 5, 30, "5"),
        Interval("10m", "10minute", 10, 90, "10"),
        Interval("15m", "15minute", 15, 90, "15"),
        Interval("30m", "30minute", 30, 90, "30"),
        Interval("1h", "1hour", 60, 180, "60"),
        Interval("4h", "4hour", 240, 180, "240"),
        Interval("1d", "1day", 1440, 180, "D"),
        Interval("1w", "1week", 10080, 180, "W"),
        Interval("1M", "1month", 43200, 180, "M"),
    )
}


def get_interval(code: str) -> Interval:
    from .errors import MarketLabError

    if code not in INTERVALS:
        raise MarketLabError(f"Unknown interval '{code}'. Use one of {', '.join(INTERVALS)}.")
    return INTERVALS[code]
