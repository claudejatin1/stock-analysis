"""State, sign-in to Groww, diagnostics, settings, jobs and small stored documents."""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from .. import __version__, timeutil
from ..charges import default_schedule, merge
from ..errors import NotFound
from ..intervals import INTERVALS
from .deps import C, R

router = APIRouter()


@router.get("/state")
def state(core: C, rt: R):
    b = rt.broker.status()
    return {
        "version": __version__,
        "mode": rt.mode,
        "simulated": rt.broker.simulated,
        "time": rt.broker.now(),
        "server_time": time.time(),
        "market": timeutil.market_status(rt.broker.now()),
        "auth": {k: b.get(k) for k in ("state", "method", "message", "needs_user", "expires_at")},
        "feed": rt.hub.status(),
        "instruments": rt.instruments.meta() | {"error": rt.instrument_error},
        "trading": rt.account.trading_state(),
        "settings": core.prefs.value,
        "intervals": [{"code": i.code, "vela": i.vela, "minutes": i.minutes} for i in INTERVALS.values()],
        "database": core.db.dialect,
    }


class Mode(BaseModel):
    mode: Literal["live", "demo"]


@router.post("/mode")
async def set_mode(body: Mode, core: C):
    await core.switch(body.mode)
    return {"mode": core.rt.mode}


@router.post("/connect")
async def connect(rt: R):
    await rt.connect()
    return rt.broker.status()


@router.post("/feed/reconnect")
async def feed_reconnect(rt: R):
    rt.hub.reconnect()
    return rt.hub.status()


@router.get("/diagnostics")
def diagnostics(core: C, rt: R):
    s = core.settings
    return {
        "mode": rt.mode,
        "broker": rt.broker.status(),
        "feed": rt.hub.status(),
        "instruments": rt.instruments.meta() | {"error": rt.instrument_error},
        # Only whether each credential is set. Values never leave the server.
        "credentials": {f: bool(s.secret(f)) for f in ("groww_api_key", "groww_api_secret", "groww_totp_token", "groww_totp_secret", "groww_access_token")},
        "trading": rt.account.trading_state(),
        "server": {"version": __version__, "database": core.db.dialect, "password_set": bool(s.app_password), "host": s.host},
    }


@router.get("/settings")
def get_settings(core: C):
    return {"settings": core.prefs.value, "charges": merge(default_schedule(), core.prefs.value.charges_override)}


@router.put("/settings")
def put_settings(patch: dict[str, Any], core: C):
    core.prefs.update({k: v for k, v in patch.items() if k != "mode"})
    return get_settings(core)


@router.get("/jobs")
def jobs(core: C, kind: str | None = None):
    return core.jobs.list(kind)


@router.get("/jobs/{id}")
def job(id: str, core: C):
    j = core.jobs.get(id)
    return j.dict(with_result=j.state == "done")


@router.delete("/jobs/{id}")
def cancel(id: str, core: C):
    return core.jobs.cancel(id)


# ── stored interface state (chart workspace, recents, favourites) ──
@router.get("/store/{key}")
def store_get(key: str, core: C):
    doc = core.db.doc_get("ui", key)
    return {"value": doc["value"] if doc else None}


class Value(BaseModel):
    value: Any


@router.put("/store/{key}")
def store_put(key: str, body: Value, core: C):
    if len(key) > 60:
        raise NotFound("Unknown key.")
    core.db.doc_put("ui", {"value": body.value}, key)
    return {"ok": True}


@router.delete("/store/{key}")
def store_delete(key: str, core: C):
    core.db.doc_delete("ui", key)
    return {"ok": True}
