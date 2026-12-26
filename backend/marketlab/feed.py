"""Live prices: one upstream feed shared by every browser, with reference counting, stale detection, reconnection
and honest status labels. Nothing here ever invents a price."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable

from . import timeutil
from .broker.base import Broker, Instrument
from .broker.groww import FEED_LIMIT
from .errors import AuthRequired, MarketLabError
from .history import HistoryService, bucket_start
from .instruments import InstrumentManager
from .intervals import get_interval

log = logging.getLogger("marketlab.feed")
STALE_AFTER = 20  # seconds without a tick while the market is open
FLUSH = 0.25


class LiveCandle:
    """The candle being formed, from ticks. It starts from the candle already in history, so the open, high and
    low before this app connected are right."""

    def __init__(self, interval: str):
        self.interval = get_interval(interval)
        self.bar: list | None = None  # [ts, o, h, l, c, v]
        self._day_volume: float | None = None  # cumulative day volume when the current bar started

    def seed(self, bar: list | None) -> None:
        self.bar = list(bar[:6]) if bar else None
        self._day_volume = None

    def tick(self, ts: float, price: float, day_volume: float | None = None) -> list | None:
        minute = timeutil.minute_of_day(ts)
        if self.interval.intraday and not timeutil.OPEN_MIN <= minute < timeutil.CLOSE_MIN:
            return None  # pre-open and closing-session prints are not part of an intraday candle
        start = bucket_start(ts, self.interval)
        bar = self.bar
        if bar and start < bar[0]:
            return None  # an out-of-order tick
        if not bar or start > bar[0]:
            self.bar = bar = [start, price, price, price, price, 0.0 if day_volume is not None else None]
            self._day_volume = day_volume
        else:
            bar[2], bar[3], bar[4] = max(bar[2], price), min(bar[3], price), price
            if day_volume is not None:
                if self._day_volume is None:
                    self._day_volume = day_volume - (bar[5] or 0)
                bar[5] = max(bar[5] or 0, day_volume - self._day_volume)
        return list(bar)


class Client:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs: set[tuple[str, str]] = set()  # ("ltp"|"depth", symbol) or ("candle:5m", symbol)

    def send(self, message: dict) -> None:
        if self.queue.full():  # a slow browser loses old updates, never the connection
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
        self.queue.put_nowait(message)


class FeedHub:
    def __init__(self, broker: Broker, instruments: InstrumentManager, history: HistoryService):
        self.broker, self.instruments, self.history = broker, instruments, history
        self.clients: set[Client] = set()
        self.quotes: dict[str, dict] = {}
        self.depth: dict[str, dict] = {}
        self.listeners: list[Callable[[str, dict], None]] = []  # alerts and paper trading, called on the loop
        self.state = "disconnected"  # connecting, connected, disconnected
        self.message = "Not connected."
        self.last_tick: float | None = None
        self.reconnects = 0
        self.ticks = 0
        self.events: deque[dict] = deque(maxlen=50)
        self._refs: dict[tuple[str, str], int] = defaultdict(int)  # ("ltp"|"depth", symbol)
        self._active: set[tuple[str, str]] = set()  # subscribed upstream
        self._candles: dict[tuple[str, str], LiveCandle] = {}
        self._dirty: set[str] = set()
        self._dirty_depth: set[str] = set()
        self._feed = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task] = []
        self._wake = asyncio.Event()
        self._tick_lock = threading.Lock()
        self._inbox: list[tuple[str, str, dict]] = []
        self._ref_queue: set[str] = set()
        self._closing = False

    # ── lifecycle ──
    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._tasks = [asyncio.create_task(f()) for f in (self._connection, self._flusher, self._references)]

    async def stop(self) -> None:
        self._closing = True
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.to_thread(self._drop_feed)

    def _drop_feed(self) -> None:
        feed, self._feed = self._feed, None
        self._active.clear()
        if feed:
            feed.close()

    def _set_state(self, state: str, message: str) -> None:
        if (state, message) != (self.state, self.message):
            self.events.append({"time": time.time(), "state": state, "message": message})
        self.state, self.message = state, message
        self.broadcast({"type": "feed", "data": self.status()})

    def reconnect(self) -> None:
        """Manual reconnect from the app."""
        self._force = True
        self._wake.set()

    _force = False

    async def _connection(self) -> None:
        """Keep one upstream feed alive. Backs off between attempts; a login problem waits for the person."""
        delay = 2.0
        while not self._closing:
            if self._force:
                self._force = False
                delay = 2.0
                await asyncio.to_thread(self._drop_feed)
            if self._feed is None:
                self._set_state("connecting", "Connecting to the live feed.")
                try:
                    feed = self.broker.make_feed(self._on_tick)
                    await asyncio.wait_for(asyncio.to_thread(feed.connect), 60)
                    self._feed = feed
                    delay = 2.0
                    simulated = "Simulated feed running." if self.broker.simulated else "Connected to Groww's live feed."
                    self._set_state("connected", simulated)
                except AuthRequired as e:
                    self._set_state("disconnected", e.message)
                    await self._sleep(3600)
                    continue
                except Exception as e:  # noqa: BLE001
                    text = e.message if isinstance(e, MarketLabError) else "The live feed could not connect."
                    if not isinstance(e, MarketLabError):
                        log.warning("feed connect failed: %s", type(e).__name__)
                    self._set_state("disconnected", f"{text} Trying again in {int(delay)} s.")
                    await self._sleep(delay)
                    delay = min(delay * 2, 120)
                    continue
            elif not await asyncio.to_thread(self._feed.connected):
                self.reconnects += 1
                self._set_state("disconnected", "The live feed dropped. Reconnecting.")
                await asyncio.to_thread(self._drop_feed)
                await self._sleep(delay)
                continue
            await self._sync_upstream()
            await self._sleep(5)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)
        self._wake.clear()

    async def _sync_upstream(self) -> None:
        """Make the upstream subscriptions match what clients want."""
        if not self._feed:
            return
        want = {k for k, n in self._refs.items() if n > 0}
        if len(want) > FEED_LIMIT:
            keep = sorted(want, key=lambda k: k[0] != "ltp")[:FEED_LIMIT]
            want = set(keep)
        for action, keys in (("unsubscribe", self._active - want), ("subscribe", want - self._active)):
            groups: dict[str, list[Instrument]] = defaultdict(list)
            for kind, symbol in keys:
                with contextlib.suppress(MarketLabError):
                    groups[kind].append(self.instruments.get(symbol))
            for kind, items in groups.items():
                try:
                    await asyncio.to_thread(getattr(self._feed, action), kind, items)
                    done = {(kind, i.groww_symbol) for i in items}
                    self._active = self._active | done if action == "subscribe" else self._active - done
                except Exception as e:  # noqa: BLE001 - retried on the next pass
                    log.warning("feed %s failed: %s", action, type(e).__name__)

    # ── subscriptions ──
    def _ref(self, key: tuple[str, str], n: int) -> None:
        if n > 0 and self._refs[key] == 0:
            if sum(1 for v in self._refs.values() if v > 0) >= FEED_LIMIT:
                raise MarketLabError(f"Groww allows {FEED_LIMIT} live subscriptions at a time. Close some charts or watchlists first.")
            self._ref_queue.add(key[1])
        self._refs[key] += n
        if self._refs[key] <= 0:
            self._refs.pop(key)
        self._wake.set()

    def hold(self, symbol: str, kind: str = "ltp") -> None:
        """Keep an instrument subscribed for the server itself (alerts, paper positions)."""
        self._ref((kind, symbol), 1)

    def release(self, symbol: str, kind: str = "ltp") -> None:
        self._ref((kind, symbol), -1)

    def subscribe(self, client: Client, kind: str, symbols: list[str]) -> list[str]:
        """Returns the symbols that could not be found."""
        unknown = []
        for s in symbols:
            try:
                inst = self.instruments.get(s, discover=False)
            except MarketLabError:
                unknown.append(s)
                continue
            if inst.expired:  # history only; nothing trades any more
                continue
            symbol = inst.groww_symbol
            if symbol.startswith("CSV-") or (kind, symbol) in client.subs:
                continue
            self._ref(("depth" if kind == "depth" else "ltp", symbol), 1)
            client.subs.add((kind, symbol))
            if kind.startswith("candle:"):
                self._start_candle(symbol, kind[7:])
            elif kind == "ltp" and symbol in self.quotes:
                client.send({"type": "quotes", "data": [self.quote(symbol)]})
            elif kind == "depth" and symbol in self.depth:
                client.send({"type": "depth", "data": self.depth[symbol]})
        return unknown

    def unsubscribe(self, client: Client, kind: str, symbols: list[str]) -> None:
        for s in symbols:
            with contextlib.suppress(MarketLabError):
                symbol = self.instruments.get(s, discover=False).groww_symbol
                if (kind, symbol) in client.subs:
                    client.subs.discard((kind, symbol))
                    self._ref(("depth" if kind == "depth" else "ltp", symbol), -1)
                    if kind.startswith("candle:") and not any((kind, symbol) in c.subs for c in self.clients):
                        self._candles.pop((symbol, kind[7:]), None)

    def join(self) -> Client:
        c = Client()
        self.clients.add(c)
        c.send({"type": "feed", "data": self.status()})
        return c

    def leave(self, client: Client) -> None:
        self.clients.discard(client)
        for kind, symbol in list(client.subs):
            self.unsubscribe(client, kind, [symbol])

    def _start_candle(self, symbol: str, interval: str) -> None:
        key = (symbol, interval)
        if key in self._candles:
            return
        candle = self._candles[key] = LiveCandle(interval)

        def load() -> list | None:
            bars, _ = self.history.recent(symbol, interval, 1)
            return bars.rows()[-1] if len(bars) else None

        async def seed() -> None:
            try:
                candle.seed(await asyncio.to_thread(load))
            except MarketLabError as e:
                log.info("no starting candle for %s: %s", symbol, e.message)

        assert self._loop
        self._loop.create_task(seed())

    # ── ticks ──
    def _on_tick(self, kind: str, symbol: str, tick: dict) -> None:
        """Called from the feed's thread."""
        with self._tick_lock:
            self._inbox.append((kind, symbol, tick))

    async def _flusher(self) -> None:
        while True:
            await asyncio.sleep(FLUSH)
            with self._tick_lock:
                batch, self._inbox = self._inbox, []
            if not batch:
                continue
            now = time.time()
            self.last_tick = now
            self.ticks += len(batch)
            touched: dict[str, dict] = {}
            bars: dict[tuple[str, str], list] = {}
            for kind, symbol, tick in batch:
                if kind == "account":
                    self.broadcast({"type": "account", "data": {"changed": symbol}})
                elif kind == "depth":
                    self.depth[symbol] = {"symbol": symbol, **tick, "received": now}
                    self._to_subscribers(("depth", symbol), {"type": "depth", "data": self.depth[symbol]})
                else:
                    q = self.quotes.setdefault(symbol, {"symbol": symbol})
                    q.update({k: v for k, v in tick.items() if v is not None}, received=now, via="feed")
                    touched[symbol] = q
                    ts = tick.get("ts") or self.broker.now()
                    for (s, interval), candle in self._candles.items():
                        if s == symbol:
                            bar = candle.tick(ts, tick["ltp"], tick.get("volume"))
                            if bar:
                                bars[(s, interval)] = bar
            self._send_quotes(touched)
            for (symbol, interval), bar in bars.items():
                self._to_subscribers(
                    (f"candle:{interval}", symbol),
                    {"type": "candle", "data": {"symbol": symbol, "interval": interval, "bar": bar}},
                )
            for symbol in touched:
                for fn in self.listeners:
                    try:
                        fn(symbol, touched[symbol])
                    except Exception:  # noqa: BLE001
                        log.exception("tick listener failed")

    def _send_quotes(self, symbols) -> None:
        for c in list(self.clients):
            mine = [self.quote(s) for s in symbols if ("ltp", s) in c.subs]
            if mine:
                c.send({"type": "quotes", "data": mine})

    def _to_subscribers(self, key: tuple[str, str], message: dict) -> None:
        for c in list(self.clients):
            if key in c.subs:
                c.send(message)

    def broadcast(self, message: dict) -> None:
        for c in list(self.clients):
            c.send(message)

    # ── quotes ──
    def label(self, q: dict) -> str:
        """LIVE only for a fresh tick from the exchange feed; everything else says what it is."""
        if self.broker.simulated:
            return "SIMULATED"
        if not q.get("ltp"):
            return "DISCONNECTED" if self.state != "connected" else "DELAYED"
        if timeutil.market_status(self.broker.now())["state"] == "CLOSED":
            return "HISTORICAL"
        fresh = q.get("via") == "feed" and time.time() - q.get("received", 0) < STALE_AFTER
        if self.state != "connected" and not fresh and time.time() - q.get("received", 0) > 60:
            return "DISCONNECTED"
        return "LIVE" if fresh else "DELAYED"

    def quote(self, symbol: str) -> dict:
        q = self.quotes.get(symbol, {"symbol": symbol})
        ltp, prev = q.get("ltp"), q.get("prev_close")
        change = ltp - prev if ltp and prev else None
        return {
            "symbol": symbol,
            "ltp": ltp,
            "prev_close": prev,
            "change": round(change, 4) if change is not None else None,
            "change_pct": round(change / prev * 100, 4) if change is not None else None,
            "volume": q.get("volume"),
            "oi": q.get("oi"),
            "open": q.get("open"),
            "high": q.get("high"),
            "low": q.get("low"),
            "exchange_time": q.get("ts"),
            "received_time": q.get("received"),
            "status": self.label(q),
        }

    async def _references(self) -> None:
        """Previous close and day statistics for newly subscribed instruments (get_quote), and polled prices for
        those the feed is silent on. Percent change is only shown once a real previous close is known."""
        failed: dict[str, float] = {}
        last_poll = 0.0
        while True:
            await asyncio.sleep(0.2)
            day = timeutil.ist_date(self.broker.now())
            for symbol in list(self._ref_queue)[:8]:
                self._ref_queue.discard(symbol)
                q = self.quotes.setdefault(symbol, {"symbol": symbol})
                if q.get("ref_day") == day or time.time() - failed.get(symbol, 0) < 60:
                    continue
                try:
                    await self._reference(symbol, q)
                    q["ref_day"] = day
                except MarketLabError as e:
                    failed[symbol] = time.time()
                    log.info("no reference quote for %s: %s", symbol, e.message)
                except Exception:  # noqa: BLE001
                    failed[symbol] = time.time()
                    log.exception("reference quote failed")
                self._send_quotes([symbol])
            if self.broker.simulated or time.time() - last_poll < 5:
                continue
            last_poll = time.time()
            wanted = {s for k, s in self._refs if k == "ltp"}
            stale_day = [s for s in wanted if self.quotes.get(s, {}).get("ref_day") not in (None, day)]
            self._ref_queue.update(stale_day)
            self._ref_queue.update(
                s for s in wanted if "ref_day" not in self.quotes.get(s, {}) and time.time() - failed.get(s, 0) > 60
            )
            if timeutil.market_status(self.broker.now())["state"] == "CLOSED":
                continue
            silent = [s for s in wanted if time.time() - self.quotes.get(s, {}).get("received", 0) > STALE_AFTER][:200]
            if silent:
                with contextlib.suppress(MarketLabError):
                    items = [self.instruments.get(s) for s in silent]
                    prices = await asyncio.to_thread(self.broker.ltp, items)
                    for s, p in prices.items():
                        self.quotes.setdefault(s, {"symbol": s}).update(ltp=p, received=time.time(), via="poll", ts=None)
                    self._send_quotes(prices)

    async def _reference(self, symbol: str, q: dict) -> None:
        data = await asyncio.to_thread(self.broker.quote, self.instruments.get(symbol))
        apply_reference(q, data)

    def status(self) -> dict:
        return {
            "state": self.state,
            "message": self.message,
            "simulated": self.broker.simulated,
            "subscriptions": len(self._active),
            "requested": sum(1 for v in self._refs.values() if v > 0),
            "limit": FEED_LIMIT,
            "clients": len(self.clients),
            "last_tick": self.last_tick,
            "ticks": self.ticks,
            "reconnects": self.reconnects,
            "events": list(self.events)[::-1][:20],
        }


def apply_reference(q: dict, data: dict) -> None:
    """Merge a get_quote answer. The previous close is last price minus day change: the quote's own `close` can be
    today's close once the market has shut."""

    def num(v) -> float | None:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f == f else None

    ohlc = data.get("ohlc")
    ohlc = ohlc if isinstance(ohlc, dict) else {}
    last, change = num(data.get("last_price")), num(data.get("day_change"))
    if last and change is not None:
        q["prev_close"] = round(last - change, 4)
    for key in ("open", "high", "low"):
        value = num(ohlc.get(key)) or num(data.get(key))
        if value:
            q[key] = value
    if num(data.get("volume")):
        q["volume"] = num(data["volume"])
    if num(data.get("open_interest")):
        q["oi"] = num(data["open_interest"])
    if last and q.get("via") != "feed":
        ts = num(data.get("last_trade_time"))
        q.update(ltp=last, received=time.time(), via="quote", ts=ts / 1000 if ts and ts > 1e11 else ts)
