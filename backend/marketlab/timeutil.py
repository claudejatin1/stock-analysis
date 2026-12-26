"""Indian market time. Candle and tick times are stored as UTC epoch seconds and shown in Asia/Kolkata."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), "IST")
IST_OFFSET = 19800
DAY = 86400
OPEN_MIN = 9 * 60 + 15
CLOSE_MIN = 15 * 60 + 30
SESSION_MINUTES = CLOSE_MIN - OPEN_MIN
DATA_START = date(2020, 1, 1)  # Groww's documented start of historical data


def to_ist(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, IST)


def ist_date(ts: float) -> date:
    return to_ist(ts).date()


def day_start(d: date) -> int:
    return int(datetime.combine(d, time(), IST).timestamp())


def minute_of_day(ts: float) -> int:
    return int((ts + IST_OFFSET) % DAY // 60)


def iso(ts: float | None) -> str | None:
    return None if ts is None else to_ist(ts).isoformat()


def groww_time(ts: float) -> str:
    """`yyyy-MM-dd HH:mm:ss` in IST, the format get_historical_candles takes."""
    return to_ist(ts).strftime("%Y-%m-%d %H:%M:%S")


def parse_time(value) -> int:
    """A Groww timestamp (ISO string without zone = IST, or epoch seconds/milliseconds) to epoch seconds."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"not a timestamp: {value!r}")
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 1e11 else int(value)
    text = str(value).strip()
    if text.replace(".", "", 1).isdigit():
        return parse_time(float(text))
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return int((dt if dt.tzinfo else dt.replace(tzinfo=IST)).timestamp())


@lru_cache
def _calendar() -> dict:
    return json.loads((Path(__file__).parent / "data" / "holidays.json").read_text())


@lru_cache
def holidays() -> dict[date, str]:
    return {date.fromisoformat(d): name for year in _calendar()["holidays"].values() for d, name in year.items()}


def special_sessions() -> dict[date, str]:
    return {date.fromisoformat(d): name for d, name in _calendar()["special_sessions"].items()}


def calendar_years() -> set[int]:
    return {int(y) for y in _calendar()["holidays"]}


def is_trading_day(d: date) -> bool:
    return d in special_sessions() or (d.weekday() < 5 and d not in holidays())


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def market_status(now: float) -> dict:
    """Regular cash-market session state. Only years in holidays.json have their holidays known."""
    dt = to_ist(now)
    d, minute = dt.date(), dt.hour * 60 + dt.minute
    known = d.year in calendar_years()
    if not is_trading_day(d):
        state, reason = "CLOSED", holidays().get(d, "Weekend")
    elif d in special_sessions():
        state, reason = "SPECIAL", special_sessions()[d]
    elif 9 * 60 <= minute < OPEN_MIN:
        state, reason = "PRE-OPEN", "Pre-open session"
    elif OPEN_MIN <= minute < CLOSE_MIN:
        state, reason = "OPEN", "Regular session"
    else:
        state, reason = "CLOSED", "Outside market hours (09:15 to 15:30 IST)"
    nxt = d if is_trading_day(d) and minute < OPEN_MIN else next_trading_day(d)
    return {
        "state": state,
        "reason": reason,
        "time": dt.isoformat(),
        "next_open": datetime.combine(nxt, time(9, 15), IST).isoformat(),
        "calendar_known": known,
    }


def utcnow() -> float:
    return datetime.now(UTC).timestamp()
