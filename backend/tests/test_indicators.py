"""Indicator maths against an independent implementation: the values in the fixture come from the chart library's own
TypeScript code (frontend/scripts/indicator-fixture.ts), not from MarketLab."""

import json
from pathlib import Path

import numpy as np
import pytest
from conftest import make_bars, random_bars

from marketlab import indicators as ind
from marketlab.errors import MarketLabError
from marketlab.history import Bars

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "vela_indicators.json").read_text())


@pytest.fixture(scope="module")
def bars() -> Bars:
    return Bars.from_rows("NSE-TEST", "15m", [[*r, None] for r in FIXTURE["bars"]])


def arr(study: str, plot: str) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in FIXTURE["values"][study][plot]], dtype=float)


CASES = [
    ("sma", {"length": 20}, {"value": ("sma", "sma")}),
    ("ema", {"length": 20}, {"value": ("ema", "ema")}),
    ("wma", {"length": 20}, {"value": ("moving-average", "ma")}),
    ("vwap", {}, {"value": ("vwap", "vwap")}),
    ("ichimoku", {}, {"conversion": ("ichimoku-cloud", "conversion"), "base": ("ichimoku-cloud", "base")}),
    ("psar", {}, {"value": ("parabolic-sar", "sar")}),
    ("adx", {}, {"adx": ("average-directional-index", "adx"), "plus_di": ("average-directional-index", "plusDi"), "minus_di": ("average-directional-index", "minusDi")}),
    ("rsi", {}, {"value": ("rsi", "rsi")}),
    ("macd", {}, {"macd": ("macd", "macd"), "signal": ("macd", "signal"), "histogram": ("macd", "hist")}),
    ("stochastic", {"smooth": 3}, {"k": ("stochastic", "k"), "d": ("stochastic", "d")}),
    ("stoch_rsi", {}, {"k": ("stochastic-rsi", "k"), "d": ("stochastic-rsi", "d")}),
    ("cci", {}, {"value": ("commodity-channel-index", "cci")}),
    ("williams_r", {}, {"value": ("williams-percent-r", "wr")}),
    ("roc", {}, {"value": ("rate-of-change", "roc")}),
    ("bollinger", {}, {"upper": ("bollinger-bands", "upper"), "middle": ("bollinger-bands", "basis"), "lower": ("bollinger-bands", "lower")}),
    ("atr", {}, {"value": ("average-true-range", "atr")}),
    ("keltner", {}, {"upper": ("keltner-channels", "upper"), "middle": ("keltner-channels", "basis"), "lower": ("keltner-channels", "lower")}),
    ("donchian", {}, {"upper": ("donchian-channels", "upper"), "middle": ("donchian-channels", "middle"), "lower": ("donchian-channels", "lower")}),
    ("mfi", {}, {"value": ("money-flow-index", "mfi")}),
]  # fmt: skip


@pytest.mark.parametrize("id,params,plots", CASES, ids=[c[0] for c in CASES])
def test_matches_the_chart_library(bars, id, params, plots):
    out = ind.compute(bars, id, params)
    for name, (study, plot) in plots.items():
        ours, theirs = out[name], arr(study, plot)
        both = np.isfinite(ours) & np.isfinite(theirs)
        assert both.sum() > 200, f"{id}.{name}: only {both.sum()} comparable values"
        # The two may seed the first values differently, so compare after the start-up has faded.
        both[:150] = False
        np.testing.assert_allclose(ours[both], theirs[both], rtol=1e-6, atol=1e-4, err_msg=f"{id}.{name}")


def test_supertrend_matches(bars):
    out = ind.compute(bars, "supertrend", {})
    up, down = arr("supertrend", "up"), arr("supertrend", "down")
    line = np.where(np.isfinite(up), up, down)
    ok = np.isfinite(line) & np.isfinite(out["line"])
    ok[:100] = False
    np.testing.assert_allclose(out["line"][ok], line[ok], rtol=1e-6)
    # +1 where the chart draws the line under price.
    single = ok & (np.isfinite(up) != np.isfinite(down))
    assert ((out["direction"][single] > 0) == np.isfinite(up[single])).all()


def test_obv_changes_match(bars):
    # OBV's level depends on where it starts; its steps do not.
    np.testing.assert_allclose(np.diff(ind.compute(bars, "obv")["value"])[1:], np.diff(arr("on-balance-volume", "obv"))[1:])


@pytest.mark.parametrize("id", list(ind.REGISTRY))
def test_no_look_ahead_and_no_repainting(id):
    """A value may never change when later candles arrive."""
    b = random_bars(320)
    full = ind.compute(b, id)
    for cut in (60, 151, 257):
        part = ind.compute(b.slice(0, cut), id)
        for k in full:
            np.testing.assert_allclose(part[k], full[k][:cut], rtol=1e-9, atol=1e-9, err_msg=f"{id}.{k} at {cut}")


def test_by_hand():
    b = make_bars([(f"2026-12-01 {h:02d}:15", c, c + 1, c - 1, c) for h, c in zip(range(9, 15), (10, 11, 12, 11, 13, 15), strict=True)])
    assert ind.compute(b, "sma", {"length": 3})["value"].tolist()[2:] == pytest.approx([11, 34 / 3, 12, 13])
    assert np.isnan(ind.compute(b, "sma", {"length": 3})["value"][:2]).all()
    assert ind.compute(b, "wma", {"length": 3})["value"][2] == pytest.approx((10 + 22 + 36) / 6)
    assert ind.compute(b, "roc", {"length": 2})["value"][2] == pytest.approx(20)
    assert ind.compute(b, "obv")["value"].tolist()[-1] == pytest.approx(ind.compute(b, "obv")["value"][0] + 3000)


def test_vwap_restarts_each_day():
    b = make_bars([("2026-12-01 15:15", 10, 10, 10, 10), ("2026-12-02 09:15", 20, 20, 20, 20)])
    assert ind.compute(b, "vwap")["value"].tolist() == [10, 20]


def test_not_enough_history_gives_nothing_rather_than_a_guess():
    b = random_bars(9)
    for id in ("sma", "rsi", "atr", "bollinger", "adx", "supertrend"):
        assert all(np.isnan(v).all() for k, v in ind.compute(b, id).items() if k != "direction"), id


def test_zero_volume_and_no_volume():
    b = random_bars(60)
    b.volume[:] = 0
    for id in ("vwap", "mfi", "obv", "relative_volume"):
        for v in ind.compute(b, id).values():
            assert not np.isinf(v).any()
    b.volume[:] = np.nan
    with pytest.raises(MarketLabError, match="no traded volume"):
        ind.compute(b, "vwap")


def test_bad_parameters():
    with pytest.raises(MarketLabError):
        ind.compute(random_bars(30), "sma", {"length": 0})
    with pytest.raises(MarketLabError):
        ind.compute(random_bars(30), "nope")
