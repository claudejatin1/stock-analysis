"""Alerts, paper trading and the real account. Handlers that touch the live hub are async, so they run on its loop."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from ..account import RealOrder, RealOrderToken
from ..alerts import Alert
from ..paper import PaperOrder
from .deps import C, R

router = APIRouter()


@router.get("/alerts")
async def alerts(rt: R):
    return {"alerts": rt.alerts.list(), "history": rt.alerts.history_list()}


@router.post("/alerts")
async def create_alert(body: Alert, rt: R):
    return rt.alerts.save(body.model_dump())


@router.put("/alerts/{id}")
async def edit_alert(id: str, body: Alert, rt: R):
    return rt.alerts.save(body.model_dump(), id)


@router.delete("/alerts/history")
async def clear_history(core: C):
    core.db.doc_clear("alert_event")
    return {"ok": True}


@router.delete("/alerts/{id}")
async def delete_alert(id: str, rt: R):
    rt.alerts.delete(id)
    return {"ok": True}


@router.get("/paper")
async def paper(rt: R):
    return rt.paper.state()


@router.post("/paper/orders")
async def paper_order(body: PaperOrder, rt: R):
    return rt.paper.place(body)


@router.delete("/paper/orders/{id}")
async def paper_cancel(id: str, rt: R):
    return rt.paper.cancel(id)


@router.post("/paper/reset")
async def paper_reset(rt: R):
    return rt.paper.reset()


# ── the real account ──
@router.get("/account/portfolio")
def portfolio(rt: R):
    return rt.account.portfolio()


@router.get("/account/orders")
def orders(rt: R):
    return rt.account.orders()


@router.get("/account/margin")
def margin(rt: R):
    return rt.account.margin()


@router.get("/account/trading")
def trading(rt: R):
    return rt.account.trading_state()


class Activation(BaseModel):
    phrase: str


@router.post("/account/trading/activate")
def activate(body: Activation, rt: R):
    return rt.account.activate(body.phrase)


@router.post("/account/trading/disable")
def disable(rt: R):
    return rt.account.disable()


@router.post("/account/orders/preview")
def preview(body: RealOrder, rt: R):
    return rt.account.preview(body)


@router.post("/account/orders/submit")
def submit(body: RealOrderToken, rt: R):
    return rt.account.submit(body.token)


class CancelOrder(BaseModel):
    groww_order_id: str
    segment: str


@router.post("/account/orders/cancel")
def cancel(body: CancelOrder, rt: R):
    return rt.account.cancel(body.groww_order_id, body.segment)
