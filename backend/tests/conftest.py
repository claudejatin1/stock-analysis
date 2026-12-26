"""Shared pieces: a small scripted broker, so each test decides exactly what "Groww" answers, and the demo app."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from marketlab import timeutil
from marketlab.broker.base import Instrument
from marketlab.config import Settings
from marketlab.db import Database
from marketlab.errors import MarketLabError
from marketlab.history import Bars, HistoryService
from marketlab.instruments import InstrumentManager
from marketlab.main import create_app

NOW = 1798097000.0  # Thu 24 Dec 2026, 12:53 IST: a trading day, market open


def ist(text: str) -> int:
    return timeutil.parse_time(text)


def stock(symbol: str = "NSE-TEST", **kw) -> Instrument:
    base = dict(
        groww_symbol=symbol, exchange="NSE", segment="CASH", trading_symbol=symbol.split("-", 1)[1], exchange_token="1",
        name="Test", instrument_type="EQ", series="EQ", isin=None, underlying_symbol=None, expiry_date=None,
        strike_price=None, lot_size=1, tick_size=0.05, freeze_quantity=None, buy_allowed=True, sell_allowed=True,
        expired=False,
    )  # fmt: skip
    return Instrument(**{**base, **kw})


class ScriptedBroker:
    """Plays Groww. `answer(interval, start, end)` returns raw rows or raises."""

    source = "groww"
    simulated = False

    def __init__(self, items: list[Instrument] | None = None, now: float = NOW):
        self.items, self._now = items or [stock()], now
        self.calls: list[tuple[str, int, int]] = []
        self.answer = lambda interval, start, end: []
        self.feed_factory = None

    def now(self) -> float:
        return self._now

    def connect(self) -> None: ...

    def status(self) -> dict:
        return {"state": "connected", "message": "", "needs_user": False}

    def instruments(self) -> list[Instrument]:
        return self.items

    def candles(self, inst, interval, start, end) -> list:
        self.calls.append((interval, start, end))
        return self.answer(interval, start, end)

    def quote(self, inst) -> dict:
        return {}

    def ltp(self, items) -> dict[str, float]:
        return {}

    def expiries(self, *a) -> list[str]:
        return []

    def contracts(self, *a) -> list[str]:
        return []

    def make_feed(self, on_tick):
        if not self.feed_factory:
            raise MarketLabError("no feed")
        return self.feed_factory(on_tick)


@pytest.fixture
def broker() -> ScriptedBroker:
    return ScriptedBroker()


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{tmp_path / 't.db'}")
    yield d
    d.close()


@pytest.fixture
def history(db, broker) -> HistoryService:
    im = InstrumentManager(db, broker)
    im.refresh()
    return HistoryService(db, broker, im, sleep=lambda s: None)


def make_bars(rows: list[tuple], interval: str = "15m", symbol: str = "NSE-TEST") -> Bars:
    """rows: (ist time text, open, high, low, close[, volume])."""
    return Bars.from_rows(symbol, interval, [[ist(r[0]), *r[1:5], r[5] if len(r) > 5 else 1000, None] for r in rows])


def random_bars(n: int = 400, seed: int = 7, interval: str = "15m") -> Bars:
    rng = np.random.default_rng(seed)
    day, ts = ist("2026-11-02 09:15"), []
    while len(ts) < n:
        if timeutil.is_trading_day(timeutil.ist_date(day)):
            ts += [day + k * 900 for k in range(25)]
        day += timeutil.DAY
    close = 500 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.0005, n))
    high = np.maximum(open_, close) * (1 + rng.random(n) * 0.002)
    low = np.minimum(open_, close) * (1 - rng.random(n) * 0.002)
    vol = rng.integers(100, 10_000, n).astype(float)
    return Bars("NSE-TEST", interval, np.array(ts[:n]), open_, high, low, close, vol, np.full(n, np.nan))


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    """The whole app on the simulated broker, over HTTP and WebSocket."""
    settings = Settings(_env_file=None, data_dir=tmp_path_factory.mktemp("data"))
    with TestClient(create_app(settings, force_demo=True), base_url="http://127.0.0.1:8000") as client:
        yield client


def wait_job(client: TestClient, started: dict, seconds: float = 60) -> dict:
    import time

    end = time.time() + seconds
    while time.time() < end:
        job = client.get(f"/api/jobs/{started['id']}").json()
        if job["state"] == "done":
            return job["result"]
        assert job["state"] in ("queued", "running"), job
        time.sleep(0.05)
    raise AssertionError("job did not finish")
