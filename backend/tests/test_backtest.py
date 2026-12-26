from datetime import date

import numpy as np
import pytest
from conftest import make_bars, random_bars, stock

from marketlab.backtest import metrics as mt
from marketlab.backtest.advanced import Lab, Range, Search, monte_carlo
from marketlab.backtest.engine import Execution, run_backtest
from marketlab.charges import ChargeModel, default_schedule, merge
from marketlab.strategy import Evaluator, Strategy, templates, tunables, with_values
from marketlab.timeutil import parse_time

DAY = date(2026, 12, 1)
FREE = ChargeModel(enabled=False)
PLAIN = dict(slippage_percent=0, charges=False, capital=100_000)


def cond(left, op, right):
    side = lambda x: {"kind": "price", "field": x} if isinstance(x, str) else {"kind": "value", "value": x}  # noqa: E731
    return {"items": [{"left": side(left), "op": op, "right": side(right)}]}


def strat(**kw) -> Strategy:
    base = dict(side="long", entry_long=cond("close", ">", 100), exit_long=cond("close", "<", 100), sizing={"type": "quantity", "value": 10})
    return Strategy.model_validate({**base, **kw})


def day(*rows, start=(9, 15), d="2026-12-01"):
    out, m = [], start[0] * 60 + start[1]
    for r in rows:
        out.append((f"{d} {m // 60:02d}:{m % 60:02d}", *r))
        m += 15
    return out


def run(s, rows, inst=None, model=FREE, **cfg):
    return run_backtest(s, [(inst or stock(), make_bars(rows))], Execution(**{**PLAIN, **cfg}), model)


# ── execution ──
def test_a_signal_fills_at_the_next_open_not_its_own_close():
    r = run(strat(), day((99, 100, 98, 99), (99, 106, 99, 105), (107, 108, 106, 107), (107, 107, 98, 99), (97, 98, 96, 97), (97, 97, 97, 97)))
    t = r.trades[0]
    assert (t.entry, t.exit, t.reason) == (107, 97, "exit signal")
    assert t.net == -100


def test_no_entry_from_the_last_candle():
    assert run(strat(), day((99, 100, 98, 99), (99, 106, 99, 105))).trades == []


STOPS = {"stop_loss": {"type": "points", "value": 5}, "target": {"type": "points", "value": 5}}


@pytest.mark.parametrize("rule,price,reason", [("stop_first", 105, "stop loss"), ("target_first", 115, "target")])
def test_stop_and_target_in_one_candle(rule, price, reason):
    rows = day((99, 101, 98, 101), (110, 111, 109, 110), (110, 120, 100, 110), (110, 110, 110, 110))
    t = run(strat(risk=STOPS), rows, same_bar=rule).trades[0]
    assert (t.exit, t.reason) == (price, reason)


def test_a_gap_through_the_stop_fills_at_the_open():
    t = run(strat(risk=STOPS), day((99, 101, 98, 101), (110, 111, 109, 110), (95, 96, 94, 95), (95, 95, 95, 95))).trades[0]
    assert t.exit == 95 and "gap" in t.reason


def test_trailing_stop_uses_only_earlier_highs():
    risk = {"trailing": {"type": "points", "value": 4}}
    # Bar 3 makes a new high of 120 and a low of 113. The trail there is still 111 - 4, since the order is unknown.
    rows = day((99, 101, 98, 101), (110, 111, 109, 110), (114, 120, 113, 119), (118, 118, 115, 117), (117, 117, 117, 117))
    t = run(strat(risk=risk), rows).trades[0]
    assert t.exit == 116 and t.exit_index == 3 and t.reason == "trailing stop"


def test_intraday_positions_close_the_same_day():
    rows = day((99, 101, 98, 101), (110, 111, 109, 110), (110, 111, 109, 110), start=(14, 45)) + day((130, 131, 129, 130), (130, 130, 130, 130), d="2026-12-02")
    t = run(strat(), rows).trades[0]
    assert t.reason == "square-off" and t.exit == 110 and t.exit_ts < make_bars(rows).ts[3]


def test_short_side_and_direction_rules():
    s = strat(side="short", entry_short=cond("close", "<", 100), exit_short=cond("close", ">", 100), entry_long={}, exit_long={})
    t = run(s, day((99, 100, 98, 99), (98, 99, 97, 98), (90, 102, 89, 101), (100, 101, 99, 100), (100, 100, 100, 100))).trades[0]
    assert (t.side, t.entry, t.exit, t.gross) == (-1, 98, 100, -20)
    with pytest.raises(Exception, match="sold short overnight"):
        run(s.model_copy(update={"intraday": False}), day((1, 1, 1, 1), (1, 1, 1, 1)))


def test_slippage_always_costs():
    rows = day((99, 101, 98, 101), (100, 111, 99, 110), (110, 111, 90, 95), (100, 100, 100, 100), (100, 100, 100, 100))
    t = run(strat(), rows, slippage_percent=1).trades[0]
    assert t.entry == pytest.approx(101) and t.exit == pytest.approx(99)
    assert t.net == pytest.approx(-20) and t.slippage == pytest.approx(20)


def test_futures_trade_whole_lots_and_close_at_expiry():
    fut = stock("NSE-TEST-01Dec26-FUT", segment="FNO", instrument_type="FUT", lot_size=75, expiry_date="2026-12-01")
    s = strat(intraday=False, exit_long={}, sizing={"type": "value", "value": 10_000})
    rows = day((99, 101, 98, 101), (100, 111, 99, 110), (112, 113, 111, 112))
    t = run(s, rows, inst=fut).trades[0]
    assert t.qty == 75 and t.reason == "expiry" and t.exit == 112
    r = run(s, rows, inst=fut, capital=500)
    assert not r.trades and "not enough capital for one lot" in r.skipped


def test_daily_trade_limit():
    rows = day(*[(99, 101, 98, 101), (100, 101, 95, 96)] * 6)
    assert len(run(strat(), rows).trades) > 2
    assert len(run(strat(max_trades_per_day=2), rows).trades) == 2


def test_missing_candles_do_not_break_the_clock():
    rows = [r for i, r in enumerate(day(*[(99, 101, 98, 101)] * 10)) if i not in (3, 4, 5)]
    r = run(strat(), rows)
    assert len(r.trades) == 1 and r.trades[0].entry_ts in make_bars(rows).ts


def test_results_do_not_depend_on_later_candles():
    b = random_bars(600)
    s = Strategy.model_validate(next(t for t in templates() if "EMA" in t["name"]))
    cfg = Execution(**PLAIN)
    full = run_backtest(s, [(stock(), b)], cfg, FREE).trades
    part = run_backtest(s, [(stock(), b.slice(0, 400))], cfg, FREE).trades
    done = [t for t in part if t.reason != "end of data" and t.exit_index < 399]
    assert done and [(t.entry_ts, t.exit_ts, t.net) for t in done] == [(t.entry_ts, t.exit_ts, t.net) for t in full[: len(done)]]


@pytest.mark.parametrize("t", templates(), ids=lambda t: t["name"])
def test_every_template_runs_and_adds_up(t):
    s = Strategy.model_validate({**t, "sizing": {"type": "quantity", "value": 5}})
    b = random_bars(1200)
    if s.interval in ("1d", "1w", "1M"):
        pytest.skip("daily template")
    r = run_backtest(s, [(stock(), b)], Execution(capital=100_000), ChargeModel())
    assert r.final_cash == pytest.approx(100_000 + sum(x.net for x in r.trades))
    assert r.equity[-1] == pytest.approx(r.final_cash)
    assert all(x.exit_ts >= x.entry_ts and x.charges > 0 for x in r.trades)


# ── signals ──
def test_and_or_and_crosses():
    b = make_bars(day((1, 9, 1, 5), (1, 9, 1, 7), (1, 9, 1, 6), (1, 9, 1, 8)))
    ev = Evaluator(b)
    grp = lambda op, *c: Strategy.model_validate({"entry_long": {"op": op, "items": [x["items"][0] for x in c]}}).entry_long  # noqa: E731
    assert ev.group(grp("AND", cond("close", ">", 5), cond("close", "<", 8))).tolist() == [False, True, True, False]
    assert ev.group(grp("OR", cond("close", "<", 6), cond("close", ">", 7))).tolist() == [True, False, False, True]
    assert ev.group(grp("AND", cond("close", "crosses_above", 6.5))).tolist() == [False, True, False, True]


# ── charges ──
def test_intraday_charges_by_hand():
    m = ChargeModel()
    buy, sell = m.order("intraday", "NSE", "BUY", 1000, 100, DAY), m.order("intraday", "NSE", "SELL", 1000, 100, DAY)
    assert buy["brokerage"] == 20 and buy["stt"] == 0 and sell["stt"] == pytest.approx(25)
    assert buy["stamp_duty"] == pytest.approx(3) and sell["stamp_duty"] == 0
    assert buy["exchange"] == pytest.approx(3.07) and buy["sebi"] == pytest.approx(0.1)
    assert buy["gst"] == pytest.approx((20 + 3.07 + 0.1 + 0.1) * 0.18)
    assert buy["total"] == pytest.approx(sum(v for k, v in buy.items() if k != "total"))


def test_stt_follows_the_trade_date_and_rates_can_be_changed():
    m = ChargeModel()
    rate = lambda d: m.order("options", "NSE", "SELL", 100, 1000, d)["stt"] / 100_000 * 100  # noqa: E731
    assert [round(rate(date(*d)), 4) for d in ((2024, 9, 30), (2024, 10, 1), (2026, 4, 1))] == [0.0625, 0.1, 0.15]
    mine = ChargeModel(merge(default_schedule(), {"brokerage": {"options": {"flat": 5}}}))
    assert mine.order("options", "NSE", "BUY", 1, 1, DAY)["brokerage"] == 5
    assert m.order(None, "NSE", "BUY", 100, 10, DAY)["total"] == 0  # an index is not traded


# ── metrics ──
def test_metrics_by_hand():
    rows = day((99, 101, 98, 101), (100, 111, 99, 110), (110, 111, 90, 95), (120, 121, 119, 120), (120, 121, 90, 95), (100, 101, 99, 99), (99, 99, 99, 99))
    r = run(strat(), rows)
    assert [t.gross for t in r.trades] == [200, -200]
    m = mt.report(r, 100_000, 6.5, "x")["metrics"]
    assert m["trades"] == 2 and m["win_rate"] == 50 and m["profit_factor"] == 1 and m["net_pnl"] == 0 and m["expectancy"] == 0
    assert m["max_consecutive_wins"] == 1 and m["max_consecutive_losses"] == 1


def test_drawdown():
    curve, _ = mt.drawdowns(np.array([100.0, 120, 90, 130, 117]), 100)
    assert min(curve) == pytest.approx(-25)


def test_no_trades_gives_no_ratios():
    m = mt.report(run(strat(entry_long=cond("close", ">", 1e9)), day((1, 2, 1, 1), (1, 2, 1, 1))), 1000, 6.5, "x")["metrics"]
    assert m["trades"] == 0 and m["sharpe"] is None and m["win_rate"] is None


# ── advanced ──
def test_walk_forward_never_trains_on_what_it_trades():
    s = Strategy.model_validate({**next(t for t in templates() if "EMA" in t["name"]), "sizing": {"type": "quantity", "value": 5}})
    lab = Lab(s, [(stock(), random_bars(2500))], Execution(**PLAIN), FREE)
    seen, search = [], lab.search
    lab.search = lambda s, data, start=None: (seen.append(max(int(b.ts[-1]) for _, b in data)), search(s, data, start))[1]
    paths = [t["path"] for t in tunables(s)][:1]
    r = lab.walk_forward(Search(ranges=[Range(path=paths[0], start=5, stop=13, step=4)], min_trades=1), 60, 20)
    assert len(r["windows"]) >= 2
    for w, last in zip(r["windows"], seen, strict=True):
        assert last < parse_time(w["test_start"])
    assert with_values(s, {paths[0]: 7}) != s


def test_monte_carlo_is_repeatable():
    a, b = (monte_carlo([10, -5, 7, -3] * 10, 1000, runs=200) for _ in range(2))
    assert a == b
    shuffled = monte_carlo([10, -5, 7, -3] * 10, 1000, runs=200, method="shuffle")
    assert shuffled != a
