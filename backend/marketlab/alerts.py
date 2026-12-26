"""Alerts: price levels on live ticks, indicator conditions on closed candles, and open-interest change between
stored option-chain snapshots."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, model_validator

from . import timeutil
from .db import Database
from .errors import MarketLabError, NotFound
from .feed import FeedHub
from .history import HistoryService, last_closed_boundary
from .instruments import InstrumentManager
from .intervals import get_interval
from .options import OptionsService
from .strategy import Evaluator, Group

log = logging.getLogger("marketlab.alerts")
SETTLE = 6  # seconds after a candle closes before asking for it


class Alert(BaseModel):
    symbol: str
    kind: Literal["price", "condition", "oi_change"] = "price"
    op: Literal["crosses", "above", "below"] = "crosses"
    value: float | None = None
    interval: str = "15m"
    conditions: Group = Group()
    minutes: int = Field(15, ge=1, le=1440)  # oi_change
    repeat: bool = False
    enabled: bool = True
    note: str = Field("", max_length=300)

    @model_validator(mode="after")
    def _complete(self):
        if self.kind == "condition":
            if self.conditions.empty:
                raise ValueError("add at least one condition")
        elif self.value is None:
            raise ValueError("enter a value")
        return self

    def text(self) -> str:
        name = self.symbol
        if self.kind == "condition":
            return f"{name} {self.interval}: {self.conditions.text()}"
        if self.kind == "oi_change":
            return f"{name}: open interest changes {self.value:g}% in {self.minutes} min"
        return f"{name} {({'crosses': 'crosses', 'above': 'is above', 'below': 'is below'})[self.op]} {self.value:g}"


class AlertEngine:
    def __init__(self, db: Database, hub: FeedHub, history: HistoryService, instruments: InstrumentManager, options: OptionsService):
        self.db, self.hub, self.history, self.im, self.options = db, hub, history, instruments, options
        self._items: dict[str, tuple[dict, Alert]] = {}
        self._last: dict[str, float] = {}  # last price seen per alert
        self._checked: dict[str, float] = {}  # last candle boundary or time checked
        self._held: dict[str, str] = {}
        self._task: asyncio.Task | None = None
        hub.listeners.append(self.on_tick)

    def load_all(self) -> None:
        """Read the stored alerts. Run again after the instrument list arrives, so none stays unsubscribed."""
        for doc in self.db.doc_list("alert"):
            self._load(doc)

    def start(self) -> None:
        self.load_all()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def _load(self, doc: dict) -> None:
        self._drop(doc["id"])
        try:
            a = Alert.model_validate(doc)
        except ValueError:
            return
        self._items[doc["id"]] = (doc, a)
        if a.enabled and a.kind == "price":
            try:
                self.hub.hold(a.symbol)
                self._held[doc["id"]] = a.symbol
            except MarketLabError as e:
                log.warning("alert %s: %s", doc["id"], e.message)

    def _drop(self, id: str) -> None:
        self._items.pop(id, None)
        self._last.pop(id, None)
        self._checked.pop(id, None)
        if id in self._held:
            self.hub.release(self._held.pop(id))

    # ── editing (event loop only) ──
    def list(self) -> list[dict]:
        return [{**d, "text": Alert.model_validate(d).text()} for d in self.db.doc_list("alert")]

    def save(self, data: dict, id: str | None = None) -> dict:
        if id and not self.db.doc_get("alert", id):
            raise NotFound("That alert no longer exists.")
        a = Alert.model_validate(data)
        inst = self.im.get(a.symbol)
        a.symbol = inst.groww_symbol
        if a.kind == "oi_change" and not inst.is_option:
            raise MarketLabError("Open-interest alerts need an option contract.")
        doc = self.db.doc_put("alert", {**a.model_dump(), "triggered_at": None}, id)
        self._load(doc)
        return {**doc, "text": a.text()}

    def delete(self, id: str) -> None:
        self._drop(id)
        if not self.db.doc_delete("alert", id):
            raise NotFound("That alert no longer exists.")

    def history_list(self) -> list[dict]:
        return self.db.doc_list("alert_event", 200)

    # ── evaluation ──
    def on_tick(self, symbol: str, q: dict) -> None:
        price = q.get("ltp")
        if not price:
            return
        for id, (_, a) in list(self._items.items()):
            if a.kind != "price" or not a.enabled or a.symbol != symbol:
                continue
            before = self._last.get(id)
            self._last[id] = price
            v = a.value
            if a.op == "crosses":
                hit = before is not None and (before < v <= price or before > v >= price)
            else:
                now = price > v if a.op == "above" else price < v
                was = before is not None and (before > v if a.op == "above" else before < v)
                hit = now and not was
            if hit:
                self._fire(id, a, f"{a.text()} (now {price:g})", price)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(3)
            for id, (_, a) in list(self._items.items()):
                if not a.enabled or a.kind == "price":
                    continue
                try:
                    await self._check(id, a)
                except MarketLabError as e:
                    log.info("alert %s: %s", id, e.message)
                except Exception:  # noqa: BLE001
                    log.exception("alert %s failed", id)

    async def _check(self, id: str, a: Alert) -> None:
        now = self.history.broker.now()
        if a.kind == "oi_change":
            if now - self._checked.get(id, 0) < 60 or timeutil.market_status(now)["state"] == "CLOSED":
                return
            self._checked[id] = now
            change = await asyncio.to_thread(self.options.oi_change, a.symbol, a.minutes)
            if change and (change["value"] >= a.value if a.value >= 0 else change["value"] <= a.value):
                self._fire(id, a, f"{a.symbol}: open interest changed {change['value']:.1f}% since {change['since'][11:16]}", change["value"])
            return
        boundary = last_closed_boundary(now - SETTLE, get_interval(a.interval))
        if id not in self._checked:
            self._checked[id] = boundary  # a new alert waits for the next candle close
            return
        if boundary <= self._checked[id]:
            return
        self._checked[id] = boundary
        hit = await asyncio.to_thread(self.evaluate, a, boundary)
        if hit is not None:
            self._fire(id, a, f"{a.text()} (candle closed at {hit:g})", hit)

    def evaluate(self, a: Alert, boundary: float) -> float | None:
        """Close of the last closed candle when the conditions hold on it."""
        bars, _ = self.history.recent(a.symbol, a.interval, 400)
        bars = bars.slice(0, int(np.searchsorted(bars.ts, boundary)))
        if len(bars) < 2 or not Evaluator(bars).group(a.conditions)[-1]:
            return None
        return float(bars.close[-1])

    def _fire(self, id: str, a: Alert, message: str, value: float) -> None:
        now = time.time()
        event = {
            "alert_id": id, "symbol": a.symbol, "message": message, "note": a.note, "value": value, "time": now,
            "simulated": self.history.broker.simulated,
        }  # fmt: skip
        event = self.db.doc_put("alert_event", event)
        doc = {**self._items[id][0], **a.model_dump(), "triggered_at": now}
        if not a.repeat:
            doc["enabled"] = False
        doc = self.db.doc_put("alert", doc, id)
        last = self._last.get(id)
        checked = self._checked.get(id)
        self._load(doc)
        if last is not None:
            self._last[id] = last
        if checked is not None:
            self._checked[id] = checked
        self.hub.broadcast({"type": "alert", "data": event})
