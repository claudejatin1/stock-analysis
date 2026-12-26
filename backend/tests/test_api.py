import json
import time

import pytest
from conftest import ScriptedBroker, stock, wait_job
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from marketlab.config import Settings
from marketlab.main import create_app

URL = "http://127.0.0.1:8000"


def test_demo_is_always_labelled(demo):
    s = demo.get("/api/state").json()
    assert s["simulated"] and s["mode"] == "demo"
    assert demo.get("/api/candles", params={"symbol": "NSE-NIFTY", "interval": "1d", "limit": 5}).json()["source"] == "simulated"
    assert all("simulated" in i["name"] for i in demo.get("/api/instruments/indices").json())


def test_index_candles_have_no_invented_volume(demo):
    rows = demo.get("/api/candles", params={"symbol": "NSE-NIFTY", "interval": "15m", "limit": 50}).json()["rows"]
    assert len(rows) == 50 and all(r[5] is None and r[6] is None for r in rows)


def test_search_and_contracts(demo):
    r = demo.get("/api/instruments/search", params={"q": "reliance"}).json()
    assert r[0]["groww_symbol"] == "NSE-RELIANCE"
    exp = demo.get("/api/instruments/expiries", params={"exchange": "NSE", "underlying": "NIFTY"}).json()
    c = demo.get("/api/instruments/contracts", params={"exchange": "NSE", "underlying": "NIFTY", "expiry": exp[0]}).json()
    assert {x["instrument_type"] for x in c} >= {"CE", "PE"} and all(x["expiry_date"] == exp[0] for x in c)
    assert demo.get("/api/instruments/detail", params={"symbol": "NSE-NOPE"}).status_code == 404


def test_websocket_prices(demo):
    with demo.websocket_connect("/api/ws", headers={"origin": URL, "host": "127.0.0.1:8000"}) as ws:
        ws.send_json({"op": "subscribe", "kind": "ltp", "symbols": ["NSE-TCS"]})
        ws.send_json({"op": "subscribe", "kind": "depth", "symbols": ["NSE-TCS"]})
        seen, end = {}, time.time() + 8
        while time.time() < end and not {"quotes", "depth"} <= set(seen):
            m = ws.receive_json()
            seen[m["type"]] = m["data"]
    assert seen["quotes"][0]["status"] == "SIMULATED" and seen["quotes"][0]["ltp"] > 0
    assert len(seen["depth"]["buy"]) == 5


def test_paper_order_and_charges(demo):
    demo.post("/api/paper/reset")
    o = demo.post("/api/paper/orders", json={"symbol": "NSE-TCS", "side": "BUY", "quantity": 10}).json()
    for _ in range(60):
        p = demo.get("/api/paper").json()
        if p["positions"]:
            break
        time.sleep(0.1)
    assert o["symbol"] == "NSE-TCS" and p["positions"][0]["quantity"] == 10 and p["charges"] > 0 and p["simulated_prices"]
    fut = next(x for x in demo.get("/api/instruments/search", params={"q": "NIFTY", "kind": "FUT"}).json())
    r = demo.post("/api/paper/orders", json={"symbol": fut["groww_symbol"], "side": "BUY", "quantity": 1, "product": "NRML"})
    assert r.status_code == 400 and "lot" in r.json()["error"]["message"].lower()


def test_alert_fires_once(demo):
    demo.delete("/api/alerts/history")
    a = demo.post("/api/alerts", json={"symbol": "NSE-INFY", "op": "above", "value": 1}).json()
    for _ in range(80):
        r = demo.get("/api/alerts").json()
        if r["history"]:
            break
        time.sleep(0.1)
    time.sleep(0.6)
    r = demo.get("/api/alerts").json()
    assert len(r["history"]) == 1 and r["history"][0]["simulated"]
    assert not next(x for x in r["alerts"] if x["id"] == a["id"])["enabled"]
    demo.delete(f"/api/alerts/{a['id']}")


def test_csv_round_trip(demo):
    demo.get("/api/candles", params={"symbol": "NSE-ITC", "interval": "1d", "limit": 60})
    text = demo.get("/api/data/export", params={"source": "simulated", "symbol": "NSE-ITC", "interval": "1d"}).content
    r = demo.post("/api/data/import", params={"name": "Mine", "interval": "1d"}, files={"file": ("a.csv", text)}).json()
    assert r["symbol"].startswith("CSV-") and r["candles"] >= 60 and not r["rejected"]
    rows = lambda s: demo.get("/api/candles", params={"symbol": s, "interval": "1d", "limit": 20}).json()["rows"]  # noqa: E731
    assert [x[1:5] for x in rows(r["symbol"])][:19] == [x[1:5] for x in rows("NSE-ITC")][:19]
    bad = demo.post("/api/data/import", params={"name": "Bad", "interval": "1d"}, files={"file": ("a.csv", b"a,b\n1,2\n")})
    assert bad.status_code == 400


def test_scan_and_download(demo):
    pre = demo.get("/api/scanner/presets").json()[0]
    r = wait_job(demo, demo.post("/api/scanner/run", json={"universe": "indices", "interval": "1d", "conditions": pre["conditions"]}).json())
    assert r["basis"] == "SIMULATED"
    d = wait_job(demo, demo.post("/api/data/download", json={"symbols": ["NSE-SBIN"], "intervals": ["15m"], "start": "2026-06-01", "end": "2026-10-30"}).json())
    rep = d["reports"][0]
    assert rep["chunks"] == rep["done"] == 2 and not rep["failed"]


def test_messages_for_bad_input(demo):
    r = demo.post("/api/alerts", json={"symbol": "NSE-TCS", "kind": "price"})
    assert r.status_code == 422 and "Enter a value" in r.text
    assert demo.get("/api/candles", params={"symbol": "NSE-TCS", "interval": "7m"}).status_code == 400


# ── safety ──
def test_demo_cannot_send_real_orders(demo):
    r = demo.post("/api/account/orders/preview", json={"symbol": "NSE-TCS", "side": "BUY", "quantity": 1})
    assert r.status_code == 501
    assert demo.post("/api/account/trading/activate", json={"phrase": "ENABLE REAL TRADING"}).status_code == 501


def test_foreign_sites_and_hosts_are_refused(demo):
    assert demo.post("/api/paper/reset", headers={"origin": "https://evil.example"}).status_code == 403
    assert demo.get("/api/state", headers={"host": "evil.example"}).status_code in (400, 403, 421)


SECRETS = {"groww_api_key": "KEY-abc-123", "groww_api_secret": "SECRET-def-456", "groww_totp_secret": "TOTP-ghi-789"}


class LiveBroker(ScriptedBroker):
    def __init__(self):
        super().__init__([stock(), stock("NSE-NIFTY", instrument_type="IDX")])
        self.placed = []

    def ltp(self, items):
        return {i.groww_symbol: 100.0 for i in items}

    def order_margin(self, *a):
        return {"total_requirement": 1000}

    def margin(self):
        return {"equity_margin_details": {"cnc_balance_available": 5000, "mis_balance_available": 5000}}

    def place_order(self, **p):
        self.placed.append(p)
        return {"groww_order_id": "G1", "order_status": "NEW"}


@pytest.fixture
def live(tmp_path):
    def build(**kw):
        b = LiveBroker()
        app = create_app(Settings(_env_file=None, data_dir=tmp_path, **SECRETS, **kw), broker=b)
        return TestClient(app, base_url=URL), b

    return build


ORDER = {"symbol": "NSE-TEST", "side": "BUY", "quantity": 10}


def test_real_orders_are_off_by_default(live):
    c, b = live()
    with c:
        assert not c.get("/api/state").json()["trading"]["allowed"]
        assert c.post("/api/account/trading/activate", json={"phrase": "ENABLE REAL TRADING"}).status_code == 501
        assert c.post("/api/account/orders/preview", json=ORDER).status_code == 501
    assert not b.placed


def test_real_orders_need_every_step(live):
    c, b = live(enable_trading=True)
    with c:
        assert c.post("/api/account/orders/preview", json=ORDER).status_code == 501
        assert c.post("/api/account/trading/activate", json={"phrase": "yes"}).status_code == 400
        assert c.post("/api/account/trading/activate", json={"phrase": "ENABLE REAL TRADING"}).json()["active"]
        assert c.post("/api/account/orders/submit", json={"token": "made-up"}).status_code == 400
        p = c.post("/api/account/orders/preview", json=ORDER).json()
        assert not b.placed and p["order"]["quantity"] == 10
        assert c.post("/api/account/orders/submit", json={"token": p["token"]}).status_code == 200
        assert c.post("/api/account/orders/submit", json={"token": p["token"]}).status_code == 400  # one use
        p = c.post("/api/account/orders/preview", json=ORDER).json()
        c.post("/api/account/trading/disable")
        assert c.post("/api/account/orders/submit", json={"token": p["token"]}).status_code == 501
    assert len(b.placed) == 1


def test_secrets_never_leave_the_server(live):
    c, _ = live()
    with c:
        for path in ("state", "diagnostics", "settings", "session"):
            text = c.get(f"/api/{path}").text
            assert not any(s in text for s in SECRETS.values()), path
        assert c.get("/api/diagnostics").json()["credentials"]["groww_api_key"] is True


def test_live_mode_never_shows_made_up_prices(live):
    c, _ = live()
    with c:
        q = c.get("/api/state").json()
        assert not q["simulated"]
        r = c.get("/api/candles", params={"symbol": "NSE-TEST", "interval": "15m", "limit": 5})
        assert not r.json().get("rows")


def test_app_password(live):
    c, _ = live(app_password="open sesame")
    with c:
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/login", json={"password": "wrong"}).status_code in (400, 401, 403)
        assert c.post("/api/login", json={"password": "open sesame"}).status_code == 200
        assert c.get("/api/state").status_code == 200
        head = {"origin": URL, "host": "127.0.0.1:8000"}
        with pytest.raises(WebSocketDisconnect), c.websocket_connect("/api/ws", headers=head) as ws:
            ws.receive_text()
        cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
        with c.websocket_connect("/api/ws", headers={**head, "cookie": cookie}) as ws:
            assert json.loads(ws.receive_text())["type"] == "feed"
