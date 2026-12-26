"""The real Groww account: read-only views, and an order path that is off unless a person turns it on, twice.

Order placement needs MARKETLAB_ENABLE_TRADING=true on the server *and* activation in the app for this run. Every
order is previewed first and sent only with that preview's one-time token. Nothing else in MarketLab (strategies,
backtests, alerts, scanners) can reach this module's `submit`."""

from __future__ import annotations

import secrets
import time
from typing import Literal

from pydantic import BaseModel, Field

from .broker.base import Broker
from .db import Database
from .errors import MarketLabError, Unsupported
from .instruments import InstrumentManager
from .paper import PaperOrder, check_order

ACTIVATION_PHRASE = "ENABLE REAL TRADING"
PREVIEW_SECONDS = 60


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


class RealOrder(PaperOrder):
    validity: Literal["DAY", "IOC"] = "DAY"
    quantity: int = Field(gt=0)


class RealOrderToken(BaseModel):
    token: str


class Account:
    def __init__(self, broker: Broker, instruments: InstrumentManager, db: Database, trading_allowed: bool):
        self.broker, self.im, self.db = broker, instruments, db
        self.allowed = trading_allowed and not broker.simulated
        self.active = False
        self._previews: dict[str, tuple[float, dict, RealOrder]] = {}

    # ── read-only ──
    def _price(self, rows: list[dict]) -> dict[str, float]:
        """Last prices by trading symbol, looked up in one request per segment."""
        found = {}
        for r in rows:
            try:
                ex = r.get("exchange") or "NSE"
                found[r["trading_symbol"]] = self._find(ex, r["trading_symbol"])
            except MarketLabError:
                continue
        try:
            prices = self.broker.ltp(list(found.values())) if found else {}
        except MarketLabError:  # holdings are still worth showing; each one says it has no price
            prices = {}
        return {k: prices[i.groww_symbol] for k, i in found.items() if i.groww_symbol in prices}

    def _find(self, exchange: str, trading_symbol: str):
        hits = [
            h for h in (self.im.search(trading_symbol, exchange=exchange, limit=5)) if h["trading_symbol"] == trading_symbol
        ]
        return self.im.get(hits[0]["groww_symbol"] if hits else trading_symbol)

    def portfolio(self) -> dict:
        holdings, positions = self.broker.holdings(), self.broker.positions()
        prices = self._price([*holdings, *positions])
        out_h, out_p = [], []
        for h in holdings:
            qty, avg, ltp = _f(h.get("quantity")), _f(h.get("average_price")), prices.get(h.get("trading_symbol"))
            cost = qty * avg
            out_h.append({
                "trading_symbol": h.get("trading_symbol"), "isin": h.get("isin"), "quantity": qty, "average": avg,
                "ltp": ltp, "cost": cost, "value": qty * ltp if ltp else None, "pnl": qty * ltp - cost if ltp else None,
                "pnl_percent": (ltp / avg - 1) * 100 if ltp and avg else None,
                "t1_quantity": h.get("t1_quantity"), "pledged": h.get("pledge_quantity"),
            })  # fmt: skip
        for p in positions:
            qty, net = _f(p.get("quantity")), _f(p.get("net_price"))
            ltp = prices.get(p.get("trading_symbol"))
            out_p.append({
                "trading_symbol": p.get("trading_symbol"), "exchange": p.get("exchange"), "segment": p.get("segment"),
                "product": p.get("product"), "quantity": qty, "average": net, "ltp": ltp,
                "realized": p.get("realised_pnl"), "unrealized": (ltp - net) * qty if ltp and qty else (0.0 if not qty else None),
                "exposure": abs(qty * ltp) if ltp else None,
            })  # fmt: skip
        total = sum(h["value"] or h["cost"] for h in out_h)
        for h in out_h:
            h["weight"] = (h["value"] or h["cost"]) / total * 100 if total else None
        priced = [h for h in out_h if h["value"] is not None]
        return {
            "holdings": sorted(out_h, key=lambda h: -(h["value"] or h["cost"])),
            "positions": out_p,
            "totals": {
                "invested": sum(h["cost"] for h in out_h),
                "value": sum(h["value"] for h in priced) if priced else None,
                "pnl": sum(h["pnl"] for h in priced) if priced else None,
                "unpriced": len(out_h) - len(priced),
                "positions_unrealized": sum(p["unrealized"] or 0 for p in out_p),
                "positions_realized": sum(_f(p["realized"]) for p in out_p),
            },
            "simulated": self.broker.simulated,
        }

    def orders(self) -> dict:
        return {"orders": self.broker.orders(), "audit": self.db.doc_list("real_order", 100)}

    def margin(self) -> dict:
        return self.broker.margin()

    # ── real orders ──
    def trading_state(self) -> dict:
        if self.broker.simulated:
            why = "Demo mode never sends orders."
        elif not self.allowed:
            why = "Real orders are switched off on the server (MARKETLAB_ENABLE_TRADING is not true)."
        elif not self.active:
            why = "Real orders are allowed by the server but not activated."
        else:
            why = "Real orders are ON for this run. They go to your Groww account."
        return {"allowed": self.allowed, "active": self.active, "message": why, "phrase": ACTIVATION_PHRASE}

    def activate(self, phrase: str) -> dict:
        if not self.allowed:
            raise Unsupported(self.trading_state()["message"])
        if phrase != ACTIVATION_PHRASE:
            raise MarketLabError(f"Type {ACTIVATION_PHRASE} exactly to turn real orders on.")
        self.active = True
        self.db.doc_put("real_order", {"event": "activated", "time": time.time()})
        return self.trading_state()

    def disable(self) -> dict:
        """Emergency stop: no further order can be sent until a person activates trading again."""
        was, self.active = self.active, False
        self._previews.clear()
        if was:
            self.db.doc_put("real_order", {"event": "disabled", "time": time.time()})
        return self.trading_state()

    def _require(self) -> None:
        if not (self.allowed and self.active):
            raise Unsupported(self.trading_state()["message"])

    def preview(self, o: RealOrder) -> dict:
        self._require()
        inst = self.im.get(o.symbol)
        if inst.expired or (o.side == "BUY" and not inst.buy_allowed) or (o.side == "SELL" and not inst.sell_allowed):
            raise MarketLabError("Groww does not allow that side for this instrument now.")
        check_order(inst, o.quantity, [o.price, o.trigger_price], o.product)
        ltp = self.broker.ltp([inst]).get(inst.groww_symbol)
        price = o.price or ltp
        if not price:
            raise MarketLabError("There is no current price to check this order against.")
        params = {
            "trading_symbol": inst.trading_symbol, "exchange": inst.exchange, "segment": inst.segment, "product": o.product,
            "order_type": o.type, "transaction_type": o.side, "quantity": o.quantity, "validity": o.validity,
            "price": o.price if o.type in ("LIMIT", "SL") else 0.0,
            "trigger_price": o.trigger_price if o.type in ("SL", "SL_M") else None,
        }  # fmt: skip
        margin = self.broker.order_margin(inst.segment, [{**params, "price": price}])
        balance = self.broker.margin()
        need = _f(margin.get("total_requirement"))
        free = self._balance(balance, inst, o)
        if free is not None and need > free:
            raise MarketLabError(f"This order needs about {need:,.0f} and {free:,.0f} is available in Groww.")
        token = secrets.token_urlsafe(24)
        self._previews = {k: v for k, v in self._previews.items() if v[0] > time.time()}
        self._previews[token] = (time.time() + PREVIEW_SECONDS, params, o)
        return {
            "token": token, "expires_in": PREVIEW_SECONDS, "order": params, "instrument": inst.dict(), "ltp": ltp,
            "value": price * o.quantity, "margin_required": need, "available": free,
        }  # fmt: skip

    @staticmethod
    def _balance(m: dict, inst, o: RealOrder) -> float | None:
        if inst.segment == "FNO":
            d = m.get("fno_margin_details") or {}
            key = "future_balance_available" if inst.is_future else (
                "option_buy_balance_available" if o.side == "BUY" else "option_sell_balance_available"
            )
        else:
            d = m.get("equity_margin_details") or {}
            key = "mis_balance_available" if o.product == "MIS" else "cnc_balance_available"
            if o.product == "CNC" and o.side == "SELL":
                return None  # selling holdings needs shares, not cash; Groww checks that
        return _f(d[key]) if key in d else None

    def submit(self, token: str) -> dict:
        self._require()
        until, params, _ = self._previews.pop(token, (0, None, None))
        if not params or until < time.time():
            raise MarketLabError("That confirmation expired. Review the order again.")
        reference = f"ML{int(time.time())}{secrets.token_hex(3)}"
        doc = self.db.doc_put("real_order", {"event": "order", "time": time.time(), "order": params, "reference": reference, "status": "SENDING"})
        try:
            r = self.broker.place_order(**params, order_reference_id=reference)
        except MarketLabError as e:
            self.db.doc_put("real_order", {**doc, "status": "UNKNOWN OR FAILED", "error": e.message}, doc["id"])
            raise MarketLabError(
                f"{e.message} Check the order list in Groww before trying again: the order may have been received."
            ) from e
        return self.db.doc_put(
            "real_order",
            {**doc, "status": r.get("order_status"), "groww_order_id": r.get("groww_order_id"), "remark": r.get("remark")},
            doc["id"],
        )

    def cancel(self, groww_order_id: str, segment: str) -> dict:
        self._require()
        r = self.broker.cancel_order(groww_order_id, segment)
        self.db.doc_put("real_order", {"event": "cancel", "time": time.time(), "groww_order_id": groww_order_id, "status": r.get("order_status")})
        return r
