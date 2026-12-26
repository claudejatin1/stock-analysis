from datetime import date

import pytest
from conftest import NOW, ScriptedBroker, ist

from marketlab import timeutil
from marketlab.errors import AuthRequired, Cancelled, NotFound, NotPermitted, RateLimited, UpstreamError
from marketlab.history import HistoryService, Report, normalize, split_range, subtract
from marketlab.instruments import InstrumentManager
from marketlab.intervals import INTERVALS, get_interval

DAY = 86400


def candles(interval, start, end):
    """One flat candle per bar for every trading minute in the range, as Groww sends them."""
    step = {"5m": 300, "15m": 900, "1h": 3600}[interval]
    out = []
    d = timeutil.day_start(timeutil.ist_date(start))
    while d < end:
        if timeutil.is_trading_day(timeutil.ist_date(d)):
            t = d + 555 * 60
            while t < d + 930 * 60:
                if start <= t <= end:
                    out.append([timeutil.to_ist(t).strftime("%Y-%m-%dT%H:%M:%S"), 100, 101, 99, 100.5, 10, None])
                t += step
        d += DAY
    return out


@pytest.mark.parametrize("code", list(INTERVALS))
def test_chunks_respect_groww_limits_and_leave_no_gap(code):
    iv = get_interval(code)
    a, z = ist("2021-01-04 00:00"), ist("2026-01-04 00:00")
    parts = split_range(a, z, iv)
    assert parts[0][0] == a and parts[-1][1] == z
    assert all(x[1] == y[0] for x, y in zip(parts, parts[1:], strict=False))
    limit = 30 if iv.minutes <= 5 else 90 if iv.minutes <= 30 else 180
    assert iv.max_days == limit
    assert max(b - a for a, b in parts) <= limit * DAY


def test_five_years_of_five_minutes_is_split():
    n = len(split_range(ist("2021-01-01"), ist("2026-01-01"), get_interval("5m")))
    assert 61 <= n <= 66


def test_normalize_sorts_dedupes_and_rejects():
    r = Report("X", "5m", "groww", (0, 1))
    rows = normalize(
        [
            ["2026-12-01T09:20:00", 10, 11, 9, 10, 5, None],
            ["2026-12-01T09:15:00", 10, 11, 9, 10, None, 7],
            ["2026-12-01T09:20:00", 10, 12, 9, 11, 6, None],  # sent twice
            ["2026-12-01T09:25:00", 10, 9, 9, 10, 5, None],  # high below open
            ["2026-12-01T09:30:00", 0, 1, 0, 1, 5, None],
            ["2026-12-01T09:35:00", None, 1, 1, 1, 5, None],
            ["2026-12-01T09:40:00", 10, 11, 9, 10, -5, None],
        ],
        r,
    )
    assert [x[0] for x in rows] == [ist("2026-12-01 09:15"), ist("2026-12-01 09:20")]
    assert rows[0][5] is None and rows[0][6] == 7  # missing volume stays missing, OI is kept
    assert rows[1][4] == 11 and r.duplicates == 1 and r.rejected_count == 4


def test_timestamps_in_every_documented_form():
    want = ist("2026-12-01 09:15")
    assert [timeutil.parse_time(x) for x in ("2026-12-01T09:15:00", want, want * 1000, "2026-12-01T03:45:00Z")] == [want] * 4


def test_download_joins_chunks_then_serves_from_storage(history, broker):
    broker.answer = candles
    a, z = ist("2026-06-01"), ist("2026-09-01")
    bars, r = history.load("NSE-TEST", "5m", a, z)
    assert r.chunks == r.done == 4 and not r.failed
    days = {timeutil.ist_date(t) for t in bars.ts.tolist()}
    assert len(bars) == 75 * len(days) and (bars.ts[1:] > bars.ts[:-1]).all()
    assert all(z - a <= 30 * DAY for _, a, z in broker.calls)
    n = len(broker.calls)
    _, r2 = history.load("NSE-TEST", "5m", a, z)
    assert r2.from_cache and len(broker.calls) == n


def test_only_the_missing_part_is_asked_for(history, broker):
    broker.answer = candles
    history.load("NSE-TEST", "15m", ist("2026-06-01"), ist("2026-07-01"))
    broker.calls.clear()
    history.load("NSE-TEST", "15m", ist("2026-05-01"), ist("2026-07-01"))
    assert len(broker.calls) == 1 and broker.calls[0][2] < ist("2026-06-01")
    assert subtract(0, 10, [(2, 4), (3, 6)]) == [(0, 2), (6, 10)]


def test_timeout_is_retried(history, broker):
    fails = iter([UpstreamError("slow", retryable=True), RateLimited("slow down")])

    def answer(*a):
        for e in fails:
            raise e
        return candles(*a)

    broker.answer = answer
    bars, r = history.load("NSE-TEST", "15m", ist("2026-06-01"), ist("2026-06-10"))
    assert len(bars) and not r.failed and len(broker.calls) == 3


def test_a_failed_piece_is_reported_and_tried_again_next_time(history, broker):
    bad = {"on": True}

    def answer(interval, a, z):
        if bad["on"] and a < ist("2026-07-01"):
            raise UpstreamError("down", retryable=False)
        return candles(interval, a, z)

    broker.answer = answer
    bars, r = history.load("NSE-TEST", "5m", ist("2026-06-01"), ist("2026-08-01"))
    assert r.failed and len(bars)
    bad["on"] = False
    _, r2 = history.load("NSE-TEST", "5m", ist("2026-06-01"), ist("2026-08-01"))
    assert not r2.failed and r2.downloaded > 0


def test_a_short_answer_never_removes_stored_candles(history, broker):
    broker.answer = candles
    span = ("NSE-TEST", "15m", ist("2026-06-01"), ist("2026-06-20"))
    before = len(history.load(*span)[0])
    broker.answer = lambda *a: []
    after, r = history.load(*span, force=True)
    assert len(after) == before and r.empty


@pytest.mark.parametrize("error", [AuthRequired("sign in again"), NotPermitted("no market data")])
def test_a_refused_login_or_key_stops_the_download(history, broker, error):
    def answer(*a):
        raise error

    broker.answer = answer
    with pytest.raises(type(error)):
        history.load("NSE-TEST", "5m", ist("2026-01-01"), ist("2026-06-20"))
    assert len(broker.calls) == 1


def test_cancel_keeps_what_arrived(history, broker):
    broker.answer = candles
    with pytest.raises(Cancelled):
        history.load("NSE-TEST", "5m", ist("2026-01-01"), ist("2026-08-01"), cancelled=lambda: len(broker.calls) >= 2)
    assert len(history.stored("groww", "NSE-TEST", "5m"))


def test_the_forming_candle_is_never_final(history, broker):
    broker.answer = candles
    history.load("NSE-TEST", "15m", NOW - 5 * DAY, NOW)
    n = len(broker.calls)
    broker._now = NOW + 1800
    history.load("NSE-TEST", "15m", NOW - 5 * DAY, NOW + 1800)
    assert len(broker.calls) == n + 1 and broker.calls[-1][1] <= NOW


def test_nothing_before_2020(history, broker):
    broker.answer = candles
    r = history.ensure("NSE-TEST", "1h", ist("2018-01-01"), ist("2020-03-01"))
    assert r.notes and min(c[1] for c in broker.calls) >= ist("2020-01-01")


def test_integrity_finds_missing_and_short_days(history, broker):
    gone = {date(2026, 6, 10)}

    def answer(*a):
        rows = [r for r in candles(*a) if date.fromisoformat(r[0][:10]) not in gone]
        return [r for r in rows if not r[0].startswith("2026-06-11T14")]

    broker.answer = answer
    history.load("NSE-TEST", "15m", ist("2026-06-01"), ist("2026-06-20"))
    r = history.integrity("groww", "NSE-TEST", "15m")
    assert [d["date"] for d in r["missing_days"]] == ["2026-06-10"]
    assert [(d["date"], d["candles"], d["expected"]) for d in r["short_days"]] == [("2026-06-11", 21, 25)]


def test_market_calendar():
    s = lambda t: timeutil.market_status(ist(t))["state"]  # noqa: E731
    assert s("2026-12-24 10:00") == "OPEN" and s("2026-12-24 09:05") == "PRE-OPEN" and s("2026-12-24 15:30") == "CLOSED"
    assert s("2026-12-25 11:00") == "CLOSED" and s("2026-12-26 11:00") == "CLOSED"  # Christmas, Saturday
    assert timeutil.next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)


def test_expired_contract_never_seen_before(db):
    """A chart link to an expired contract works on a fresh database, and its last candles are found at its expiry."""
    symbol = "NSE-NIFTY-07Jan25-24100-CE"

    class Broker(ScriptedBroker):
        def contracts(self, exchange, underlying, expiry):
            asked.append((exchange, underlying, expiry))
            return [symbol] if expiry == "2025-01-07" else []

    asked = []
    broker = Broker()
    im = InstrumentManager(db, broker)
    im.refresh()
    broker.answer = lambda interval, start, end: [[ist("2025-01-07 15:15"), 5, 6, 4, 5, 10, 100]] if start <= ist("2025-01-07 15:15") <= end else []
    with pytest.raises(NotFound):
        im.get(symbol, discover=False)
    bars, _ = HistoryService(db, broker, im, sleep=lambda s: None).recent(symbol, "15m", 1)
    assert len(bars) == 1 and im.get(symbol).expired and asked == [("NSE", "NIFTY", "2025-01-07")]
    assert len(broker.calls) == 1
    for wrong in ("NSE-NIFTY-07Jan25-99999-CE", "NSE-NIFTY-99Jan25-24100-CE", "NSE-NIFTY-07Jan30-24100-CE"):
        with pytest.raises(NotFound):
            im.get(wrong)
