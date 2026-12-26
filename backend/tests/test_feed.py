import asyncio
import time

import pytest
from conftest import NOW, ist

from marketlab import feed as feedmod
from marketlab.errors import MarketLabError
from marketlab.feed import FeedHub, LiveCandle


class FakeFeed:
    def __init__(self, on_tick, fail=0):
        self.on_tick, self.up, self.subs = on_tick, False, set()

    def connect(self):
        self.up = True

    def connected(self):
        return self.up

    def subscribe(self, kind, items):
        self.subs |= {(kind, i.groww_symbol) for i in items}

    def unsubscribe(self, kind, items):
        self.subs -= {(kind, i.groww_symbol) for i in items}

    def close(self):
        self.up = False


async def until(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


def run(history, broker, body, feeds=None):
    feeds = [] if feeds is None else feeds

    def factory(on_tick):
        if broker.down:
            raise MarketLabError("Groww is down.")
        feeds.append(FakeFeed(on_tick))
        return feeds[-1]

    broker.down = getattr(broker, "down", False)
    broker.feed_factory = factory

    async def go():
        hub = FeedHub(broker, history.instruments, history)
        await hub.start()
        try:
            await body(hub, feeds)
        finally:
            await hub.stop()

    asyncio.run(go())


def test_ticks_reach_only_subscribers(history, broker):
    async def body(hub, feeds):
        a, b = hub.join(), hub.join()
        assert hub.subscribe(a, "ltp", ["NSE-TEST", "NSE-NOPE"]) == ["NSE-NOPE"]
        await until(lambda: feeds and ("ltp", "NSE-TEST") in feeds[0].subs)
        feeds[0].on_tick("ltp", "NSE-TEST", {"ts": NOW, "ltp": 101.0})
        await until(lambda: hub.quotes.get("NSE-TEST", {}).get("ltp") == 101.0)
        await asyncio.sleep(0.05)
        got = lambda c: [m for m in list(c.queue._queue) if m["type"] == "quotes"]  # noqa: E731
        q = got(a)[-1]["data"][0]
        assert q["status"] == "LIVE" and q["exchange_time"] == NOW and q["received_time"] != NOW
        assert not got(b)
        hub.leave(a)
        await until(lambda: not feeds[0].subs)

    run(history, broker, body)


def test_reconnects_and_subscribes_again(history, broker):
    async def body(hub, feeds):
        hub._sleep = lambda s: asyncio.sleep(0.02)
        c = hub.join()
        hub.subscribe(c, "ltp", ["NSE-TEST"])
        hub.reconnect()
        await until(lambda: feeds and feeds[-1].subs)
        n = len(feeds)
        feeds[-1].up = False
        await until(lambda: len(feeds) > n and feeds[-1].subs)
        assert hub.reconnects == 1 and hub.state == "connected"
        broker.down = True
        feeds[-1].up = False
        await until(lambda: hub.state == "disconnected" and "down" in hub.message)
        broker.down = False
        await until(lambda: hub.state == "connected")

    run(history, broker, body)


def test_old_prices_are_not_called_live(history, broker):
    hub = FeedHub(broker, history.instruments, history)
    hub.state = "connected"
    q = {"ltp": 1.0, "via": "feed", "received": time.time()}
    assert hub.label(q) == "LIVE"
    q["received"] -= feedmod.STALE_AFTER + 1
    assert hub.label(q) == "DELAYED"
    hub.state = "disconnected"
    q["received"] -= 100
    assert hub.label(q) == "DISCONNECTED"
    broker._now = ist("2026-12-26 12:00")
    assert hub.label(q) == "HISTORICAL"


def test_subscription_limit(history, broker, monkeypatch):
    monkeypatch.setattr(feedmod, "FEED_LIMIT", 1)

    async def body(hub, feeds):
        hub.hold("NSE-TEST")
        hub.hold("NSE-TEST")  # the same instrument counts once
        with pytest.raises(MarketLabError, match="live subscriptions"):
            hub.hold("NSE-TEST", "depth")

    run(history, broker, body)


def test_live_candle():
    c = LiveCandle("5m")
    c.seed([ist("2026-12-24 10:00"), 100, 102, 99, 101, 500])
    assert c.tick(ist("2026-12-24 10:02"), 103, 10_000)[1:] == [100, 103, 99, 103, 500]
    assert c.tick(ist("2026-12-24 10:04"), 98, 10_200)[1:] == [100, 103, 98, 98, 700]
    assert c.tick(ist("2026-12-24 10:05"), 99, 10_250) == [ist("2026-12-24 10:05"), 99, 99, 99, 99, 0.0]
    assert c.tick(ist("2026-12-24 10:03"), 50) is None  # late tick
    assert c.tick(ist("2026-12-24 15:40"), 50) is None  # after the session
