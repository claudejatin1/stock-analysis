from datetime import date

import pytest
from conftest import NOW, wait_job

from marketlab import pricing
from marketlab.backtest.options import OptionsBacktester, OptionTest
from marketlab.charges import ChargeModel
from marketlab.options import PayoffRequest, analytics, payoff

T = 30 / 365


def test_black_scholes_textbook_value():
    # Hull, Options, Futures and Other Derivatives: S=42, K=40, r=10%, sigma=20%, T=0.5: call 4.76, put 0.81
    assert pricing.price("CE", 42, 40, 0.5, 0.10, 0.20) == pytest.approx(4.76, abs=0.005)
    assert pricing.price("PE", 42, 40, 0.5, 0.10, 0.20) == pytest.approx(0.81, abs=0.005)


@pytest.mark.parametrize("kind", ["CE", "PE"])
@pytest.mark.parametrize("strike", [23000, 24000, 25000])
def test_greeks_match_finite_differences(kind, strike):
    s, r, v = 24000.0, 0.065, 0.14
    f = lambda **k: pricing.price(kind, k.get("s", s), strike, k.get("t", T), k.get("r", r), k.get("v", v))  # noqa: E731
    g = pricing.greeks(kind, s, strike, T, r, v)
    assert g["delta"] == pytest.approx((f(s=s + 1) - f(s=s - 1)) / 2, abs=1e-4)
    assert g["gamma"] == pytest.approx(f(s=s + 1) - 2 * f() + f(s=s - 1), abs=1e-5)
    assert g["vega"] == pytest.approx((f(v=v + 0.0001) - f(v=v - 0.0001)) / 0.02, rel=1e-3)
    assert g["theta"] == pytest.approx((f(t=T - 1e-5) - f(t=T + 1e-5)) / 2e-5 / 365, rel=1e-3)
    assert g["rho"] == pytest.approx((f(r=r + 0.0001) - f(r=r - 0.0001)) / 0.02, rel=1e-3)


def test_implied_volatility_round_trip_and_impossible_prices():
    p = pricing.price("PE", 24000, 23800, T, 0.065, 0.173)
    assert pricing.implied_vol("PE", p, 24000, 23800, T, 0.065) == pytest.approx(0.173, abs=1e-5)
    assert pricing.implied_vol("CE", 10, 24000, 23000, T, 0.065) is None  # below what it is worth exercised
    assert pricing.implied_vol("CE", 100, 24000, 24000, 0, 0.065) is None


def leg(side, type, strike, premium):
    return dict(side=side, type=type, strike=strike, premium=premium, lots=1, lot_size=65, expiry="2026-12-29")


def pay(*legs):
    return payoff(PayoffRequest(spot=24000, legs=list(legs)), NOW, ChargeModel())


def test_payoffs():
    r = pay(leg("BUY", "CE", 24000, 100))
    assert r["max_profit"] is None and r["max_loss"] == -6500 and r["breakevens"] == [24100]
    r = pay(leg("BUY", "CE", 24000, 100), leg("SELL", "CE", 24200, 40))
    assert (r["max_profit"], r["max_loss"], r["breakevens"]) == (140 * 65, -60 * 65, [24060])
    r = pay(leg("SELL", "CE", 24000, 100), leg("SELL", "PE", 24000, 90))
    assert r["max_loss"] is None and r["max_profit"] == 190 * 65 and r["breakevens"] == [23810, 24190]
    r = pay(leg("SELL", "CE", 24100, 50), leg("BUY", "CE", 24200, 20), leg("SELL", "PE", 23900, 50), leg("BUY", "PE", 23800, 20))
    assert (r["max_profit"], r["max_loss"], r["breakevens"]) == (60 * 65, -40 * 65, [23840, 24160])


def test_analytics():
    side = lambda oi, ltp: {"oi": oi, "volume": 1, "ltp": ltp, "oi_change": None, "model": None}  # noqa: E731
    rows = [{"strike": k, "CE": side(c, 1), "PE": side(p, 1)} for k, c, p in ((90, 10, 40), (100, 20, 30), (110, 70, 5))]
    a = analytics(rows, 101)
    assert a["atm_strike"] == 100 and a["total_ce_oi"] == 100 and a["total_pe_oi"] == 75 and a["pcr_oi"] == 0.75


def test_expiry_choice_uses_the_calendar_of_that_day():
    all_ = ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24", "2026-12-01", "2026-12-29"]
    pick = lambda e, d: OptionsBacktester.pick_expiry(OptionTest(expiry=e, legs=[{"side": "SELL", "type": "CE"}]), all_, date.fromisoformat(d))  # noqa: E731
    assert pick("nearest", "2026-11-04") == "2026-11-10" and pick("nearest", "2026-11-10") == "2026-11-10"
    assert pick("next", "2026-11-10") == "2026-11-17"
    assert pick("monthly", "2026-11-04") == "2026-11-24" and pick("monthly", "2026-11-25") == "2026-12-29"
    assert pick("nearest", "2027-01-01") is None


def test_options_backtest_uses_contract_candles(demo):
    test = {"legs": [{"side": "SELL", "type": "CE"}, {"side": "SELL", "type": "PE"}]}
    r = wait_job(demo, demo.post("/api/backtest/options", json={"test": test, "start": "2026-11-02", "end": "2026-11-13"}).json())
    assert r["trades"]
    for t in r["trades"][:4]:
        assert t["symbol"].endswith(("-CE", "-PE"))
        c = demo.get("/api/candles", params={"symbol": t["symbol"], "interval": "5m", "limit": 5000}).json()["rows"]
        at = {row[0]: row for row in c}[t["entry_ts"]]
        assert t["entry_price"] == pytest.approx(at[1], rel=0.01)  # the contract's own open, less slippage


def test_missing_contracts_are_skipped_with_a_reason(demo, monkeypatch):
    rt = demo.app.state.core.rt
    from marketlab.errors import UpstreamError

    def gone(*a, **k):
        raise UpstreamError("Groww has no contracts for this expiry.")

    monkeypatch.setattr(rt.instruments, "contracts", gone)
    test = {"legs": [{"side": "BUY", "type": "CE"}]}
    r = wait_job(demo, demo.post("/api/backtest/options", json={"test": test, "start": "2026-11-02", "end": "2026-11-06"}).json())
    assert not r["trades"] and any("no contracts" in d["reason"] for d in r["skipped_days"])
