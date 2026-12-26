"""Paper trading against the prices the app receives. No order leaves this program."""

from __future__ import annotations

import logging
import time
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from . import charges as ch
from . import timeutil
from .appsettings import SettingsService
from .db import Database
from .errors import MarketLabError, NotFound
from .feed import FeedHub
from .instruments import InstrumentManager
from .timeutil import ist_date

log = logging.getLogger("marketlab.paper")
FRESH = 30
SQUARE_OFF = 15 * 60 + 20


class PaperOrder(BaseModel):
    symbol: str
    side: Literal["BUY", "SELL"]
    quantity: int = Field(gt=0)
    type: Literal["MARKET", "LIMIT", "SL", "SL_M"] = "MARKET"
    product: Literal["CNC", "MIS", "NRML"] = "CNC"
    price: float | None = Field(None, gt=0)
    trigger_price: float | None = Field(None, gt=0)

    @model_validator(mode="after")
    def _prices(self):
        if self.type in ("LIMIT", "SL") and not self.price:
            raise ValueError("this order type needs a price")
        if self.type in ("SL", "SL_M") and not self.trigger_price:
            raise ValueError("this order type needs a trigger price")
        return self


def check_order(inst, quantity: int, prices: list[float | None], product: str) -> None:
    """Rules shared by paper and real orders."""
    if inst.is_index:
        raise MarketLabError("An index cannot be bought or sold. Choose a stock, future or option.")
    lot = inst.lot_size or 1
    if quantity % lot:
        raise MarketLabError(f"Quantity must be a multiple of the lot size, {lot}.")
    if inst.freeze_quantity and quantity > inst.freeze_quantity:
        raise MarketLabError(f"Quantity is above the exchange's freeze limit of {inst.freeze_quantity}.")
    if inst.segment == "FNO" and product == "CNC":
        raise MarketLabError("Futures and options use NRML or MIS, not CNC.")
    if inst.segment == "CASH" and product == "NRML":
        raise MarketLabError("Shares use CNC or MIS, not NRML.")
    tick = inst.tick_size or 0.05
    for p in prices:
        if p and abs(p / tick - round(p / tick)) > 1e-6:
            raise MarketLabError(f"Price {p:g} is not a multiple of the tick size, {tick:g}.")


class PaperBroker:
    """Runs on the event loop, driven by ticks."""

    def __init__(self, db: Database, hub: FeedHub, instruments: InstrumentManager, settings: SettingsService):
        self.db, self.hub, self.im, self.settings = db, hub, instruments, settings
        src = "sim" if hub.broker.simulated else "live"  # demo and real-price paper accounts stay apart
        self.kinds = {k: f"paper_{k}_{src}" for k in ("order", "position", "trade")}
        self.meta = f"paper-{src}"
        self.account = db.doc_get("meta", self.meta) or self._new_account()
        self.orders = {o["id"]: o for o in db.doc_list(self.kinds["order"]) if o["status"] == "OPEN"}
        self.positions = {p["id"]: p for p in db.doc_list(self.kinds["position"])}
        self._held: set[str] = set()
        hub.listeners.append(self.on_tick)

    def start(self) -> None:
        self._hold()

    def _new_account(self) -> dict:
        capital = self.settings.value.paper_capital
        return self.db.doc_put("meta", {"capital": capital, "cash": capital, "realized": 0.0, "charges": 0.0}, self.meta)

    def _hold(self) -> None:
        want = {o["symbol"] for o in self.orders.values()} | {p["symbol"] for p in self.positions.values()}
        for s in want - self._held:
            try:
                self.hub.hold(s)
                self._held.add(s)
            except MarketLabError as e:
                log.warning("cannot follow %s: %s", s, e.message)
        for s in self._held - want:
            self.hub.release(s)
        self._held &= want

    def reset(self) -> dict:
        for k in self.kinds.values():
            self.db.doc_clear(k)
        self.orders, self.positions = {}, {}
        self.account = self._new_account()
        self._hold()
        return self.state()

    # ── money ──
    def _need(self, inst, side: str, price: float, product: str) -> float:
        e = self.settings.value.execution
        if inst.is_future:
            return price * e.futures_margin_percent / 100
        if inst.is_option:
            return price if side == "BUY" else (inst.strike_price or price) * e.short_option_margin_percent / 100
        return price * (e.intraday_margin_percent / 100 if product == "MIS" else 1)

    def _ltp(self, symbol: str) -> float | None:
        return self.hub.quotes.get(symbol, {}).get("ltp")

    def blocked(self) -> float:
        return sum(p["margin"] for p in self.positions.values())

    def unrealized(self) -> float:
        return sum((p["ltp"] - p["average"]) * p["quantity"] for p in self._marked() if p["ltp"])

    def available(self) -> float:
        """Cash after margin, with open losses held back but open gains not spendable."""
        return self.account["cash"] - self.blocked() + min(0.0, self.unrealized())

    # ── orders ──
    def place(self, data: PaperOrder) -> dict:
        inst = self.im.get(data.symbol)
        if inst.expired or inst.groww_symbol.startswith("CSV-"):
            raise MarketLabError("That instrument has no live price to trade against.")
        check_order(inst, data.quantity, [data.price, data.trigger_price], data.product)
        pos = self.positions.get(f"{inst.groww_symbol}|{data.product}")
        held = pos["quantity"] if pos else 0
        if data.product == "CNC" and data.side == "SELL" and held < data.quantity:
            raise MarketLabError(f"You hold {held} in the paper account. Selling more than you hold needs MIS (intraday).")
        order = {
            **data.model_dump(), "symbol": inst.groww_symbol, "status": "OPEN", "triggered": False, "fill_price": None,
            "message": "Waiting for the next price.", "placed_at": time.time(), "filled_at": None,
        }  # fmt: skip
        order = self.db.doc_put(self.kinds["order"], order)
        self.orders[order["id"]] = order
        self._hold()
        q = self.hub.quotes.get(inst.groww_symbol, {})
        open_ = self.hub.broker.simulated or timeutil.market_status(time.time())["state"] in ("OPEN", "SPECIAL")
        if q.get("ltp") and time.time() - q.get("received", 0) < FRESH and open_:
            self.on_tick(inst.groww_symbol, q)
        return self.db.doc_get(self.kinds["order"], order["id"])

    def cancel(self, id: str) -> dict:
        o = self.orders.pop(id, None)
        if not o:
            raise NotFound("That order is not open any more.")
        o.update(status="CANCELLED", message="Cancelled by you.")
        self._hold()
        return self.db.doc_put(self.kinds["order"], o, id)

    def on_tick(self, symbol: str, q: dict) -> None:
        price = q.get("ltp")
        if not price:
            return
        if not self.hub.broker.simulated and timeutil.market_status(time.time())["state"] not in ("OPEN", "SPECIAL"):
            return
        changed = False
        for o in [o for o in self.orders.values() if o["symbol"] == symbol]:
            fill = self._fill_price(o, price)
            if fill is not None:
                self._execute(o, fill)
                changed = True
        minute = timeutil.minute_of_day(self.hub.broker.now())
        for p in [p for p in self.positions.values() if p["symbol"] == symbol]:
            inst = self.im.get(symbol)
            expiring = inst.expiry_date and inst.expiry_date <= ist_date(self.hub.broker.now()).isoformat()
            if (p["product"] == "MIS" and minute >= SQUARE_OFF) or (expiring and minute >= timeutil.CLOSE_MIN - 1):
                self._auto_close(p, price, "Expiry" if expiring else "Intraday square-off at 15:20")
                changed = True
        if changed:
            self._hold()
            self.hub.broadcast({"type": "paper", "data": {}})

    @staticmethod
    def _fill_price(o: dict, ltp: float) -> float | None:
        buy = o["side"] == "BUY"
        if o["type"] in ("SL", "SL_M") and not o["triggered"]:
            if (ltp < o["trigger_price"]) if buy else (ltp > o["trigger_price"]):
                return None
            o["triggered"] = True
        if o["type"] in ("MARKET", "SL_M"):
            return ltp
        if (ltp <= o["price"]) if buy else (ltp >= o["price"]):
            return min(ltp, o["price"]) if buy else max(ltp, o["price"])
        return None

    def _execute(self, o: dict, price: float) -> None:
        inst = self.im.get(o["symbol"])
        e = self.settings.value.execution
        buy = o["side"] == "BUY"
        if o["type"] in ("MARKET", "SL_M"):
            slip = price * e.slippage_percent / 100 + e.slippage_points
            price = round(max(inst.tick_size or 0.05, price + slip if buy else price - slip), 2)
        self.orders.pop(o["id"], None)
        key = f"{o['symbol']}|{o['product']}"
        pos = self.positions.get(key)
        held = pos["quantity"] if pos else 0
        signed = o["quantity"] if buy else -o["quantity"]
        opening = max(0, abs(held + signed) - abs(held)) if held * signed >= 0 else max(0, abs(signed) - abs(held))
        need = self._need(inst, o["side"], price, o["product"]) * opening
        fees = self._charges(inst, o["product"], o["side"], price, o["quantity"])
        freed = pos["margin"] * min(1, abs(signed) / abs(held)) if pos and held * signed < 0 else 0
        if o["product"] == "CNC" and held + signed < 0:
            return self._reject(o, "You no longer hold that many shares in the paper account.")
        if opening and need + fees["total"] > self.available() + freed:
            return self._reject(o, f"Needs {need + fees['total']:,.0f}; {self.available() + freed:,.0f} is available.")
        realized = self._apply(key, inst, o, signed, price, need)
        self.account["cash"] += realized - fees["total"]
        self.account["realized"] += realized
        self.account["charges"] += fees["total"]
        self.account = self.db.doc_put("meta", self.account, self.meta)
        o.update(status="FILLED", fill_price=price, filled_at=time.time(), charges=round(fees["total"], 2), message="Filled.")
        self.db.doc_put(self.kinds["order"], o, o["id"])
        self.db.doc_put(
            self.kinds["trade"],
            {
                "symbol": o["symbol"], "side": o["side"], "quantity": o["quantity"], "price": price, "product": o["product"],
                "charges": round(fees["total"], 2), "realized": round(realized, 2), "time": time.time(), "note": o.get("note", ""),
            },
        )  # fmt: skip

    def _reject(self, o: dict, why: str) -> None:
        o.update(status="REJECTED", message=why)
        self.db.doc_put(self.kinds["order"], o, o["id"])

    def _charges(self, inst, product: str, side: str, price: float, qty: int) -> dict:
        kind = ch.kind_for(inst, product == "MIS")
        return self.settings.charges().order(kind, inst.exchange, side, price, qty, ist_date(self.hub.broker.now()))

    def _apply(self, key: str, inst, o: dict, signed: int, price: float, need: float) -> float:
        """Net the fill into the position; returns realized P&L before charges."""
        pos = self.positions.get(key)
        held, avg = (pos["quantity"], pos["average"]) if pos else (0, 0.0)
        margin = pos["margin"] if pos else 0.0
        realized = 0.0
        if held * signed < 0:
            closing = min(abs(held), abs(signed))
            realized = (price - avg) * closing * (1 if held > 0 else -1)
            margin *= 1 - closing / abs(held)
        qty = held + signed
        if held * signed >= 0:
            avg = (avg * abs(held) + price * abs(signed)) / abs(qty)
        elif abs(signed) > abs(held):
            avg = price
        if qty == 0:
            self.positions.pop(key, None)
            self.db.doc_delete(self.kinds["position"], key)
        else:
            row = {
                "symbol": inst.groww_symbol, "product": o["product"], "quantity": qty, "average": avg,
                "margin": margin + need, "opened_at": pos["opened_at"] if pos else time.time(),
            }  # fmt: skip
            self.positions[key] = self.db.doc_put(self.kinds["position"], row, key)
        return realized

    def _auto_close(self, p: dict, price: float, note: str) -> None:
        side = "SELL" if p["quantity"] > 0 else "BUY"
        o = {
            "symbol": p["symbol"], "side": side, "quantity": abs(p["quantity"]), "type": "MARKET", "product": p["product"],
            "price": None, "trigger_price": None, "status": "OPEN", "placed_at": time.time(), "note": note,
        }  # fmt: skip
        self._execute(self.db.doc_put(self.kinds["order"], o), price)

    # ── views ──
    def _marked(self) -> list[dict]:
        out = []
        for p in self.positions.values():
            ltp = self._ltp(p["symbol"])
            pnl = (ltp - p["average"]) * p["quantity"] if ltp else None
            out.append({**p, "ltp": ltp, "unrealized": pnl, "value": ltp * p["quantity"] if ltp else None})
        return out

    def state(self) -> dict:
        a = self.account
        unreal = self.unrealized()
        return {
            "simulated_prices": self.hub.broker.simulated,
            "capital": a["capital"],
            "cash": a["cash"],
            "realized": a["realized"],
            "charges": a["charges"],
            "unrealized": unreal,
            "equity": a["cash"] + unreal,
            "blocked": self.blocked(),
            "available": self.available(),
            "positions": self._marked(),
            "orders": self.db.doc_list(self.kinds["order"], 200),
            "trades": self.db.doc_list(self.kinds["trade"], 200),
        }
