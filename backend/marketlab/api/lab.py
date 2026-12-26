"""Strategies and backtests."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .. import indicators
from ..backtest import metrics as mt
from ..backtest.advanced import Lab, Range, Search, monte_carlo
from ..backtest.engine import Execution, run_backtest
from ..backtest.options import OptionsBacktester, OptionTest
from ..errors import MarketLabError, NotFound
from ..strategy import Strategy, indicators_used, templates, tunables
from ..timeutil import DAY, day_start, iso
from .deps import C, R

router = APIRouter()


@router.get("/strategies/catalog")
def catalog():
    return {"indicators": indicators.catalog(), "templates": [Strategy.model_validate(t).model_dump() for t in templates()]}


@router.get("/strategies")
def strategies(core: C):
    return core.db.doc_list("strategy")


@router.post("/strategies")
def create(body: Strategy, core: C):
    return core.db.doc_put("strategy", body.model_dump())


@router.put("/strategies/{id}")
def save(id: str, body: Strategy, core: C):
    if not core.db.doc_get("strategy", id):
        raise NotFound("That strategy no longer exists.")
    return core.db.doc_put("strategy", body.model_dump(), id)


@router.delete("/strategies/{id}")
def delete(id: str, core: C):
    core.db.doc_delete("strategy", id)
    return {"ok": True}


@router.post("/strategies/describe")
def describe(body: Strategy):
    """Checks a strategy and says in words what it does."""
    groups = {k: getattr(body, k).text() for k in ("entry_long", "exit_long", "entry_short", "exit_short")}
    used = indicators_used(body.entry_long, body.exit_long, body.entry_short, body.exit_short)
    return {"text": groups, "tunables": tunables(body), "indicators": used}


class Test(BaseModel):
    strategy: Strategy
    symbols: list[str] = Field([], max_length=60)  # default: the strategy's own instrument
    start: date
    end: date
    execution: Execution = Execution()


class Advanced(Test):
    kind: Literal["optimize", "out_of_sample", "walk_forward", "sensitivity"]
    search: Search | None = None
    ranges: list[Range] = Field([], max_length=8)
    percent: float = Field(70, ge=20, le=90)
    train_days: int = Field(180, ge=5, le=1500)
    test_days: int = Field(60, ge=2, le=700)


def load(rt, job, t: Test) -> tuple[list, list[dict], list[str]]:
    if t.end < t.start:
        raise MarketLabError("The end date is before the start date.")
    symbols = t.symbols or [t.strategy.symbol]
    a, z = day_start(t.start), day_start(t.end) + DAY
    data, reports, notes = [], [], []
    for n, s in enumerate(symbols):
        inst = rt.instruments.get(s)

        def progress(r, n=n, inst=inst):
            part = r.done / r.chunks if r.chunks else 1
            job.update(0.6 * (n + part) / len(symbols), f"Loading {inst.trading_symbol}: piece {r.done} of {r.chunks}")

        bars, r = rt.history.load(inst.groww_symbol, t.strategy.interval, a, z, on_progress=progress, cancelled=job.cancelled)
        reports.append(r.dict() | {"candles": len(bars), "first": iso(int(bars.ts[0])) if len(bars) else None, "last": iso(int(bars.ts[-1])) if len(bars) else None})
        if r.failed:
            notes.append(f"{inst.trading_symbol}: {len(r.failed)} of {r.chunks} pieces of history could not be downloaded; those dates were not tested.")
        if not len(bars):
            notes.append(f"{inst.trading_symbol} has no candles in this period and was left out.")
            continue
        if bars.ts[0] - a > 10 * DAY:
            notes.append(f"{inst.trading_symbol} candles start on {iso(int(bars.ts[0]))[:10]}, later than requested.")
        data.append((inst, bars))
    if not data:
        raise MarketLabError("There are no candles for this period.")
    if len(symbols) > 1:
        notes.append("The instruments were chosen today. Companies that have since fallen out or delisted are missing, which flatters results (survivorship bias).")
    if any(i.is_index for i, _ in data):
        notes.append("An index cannot be traded directly. These results use index prices without charges and only show how the signals behave.")
    if any(i.is_future for i, _ in data):
        notes.append("Only this futures contract is tested, over its own life. Contracts are not joined into a continuous series.")
    return data, reports, notes


@router.post("/backtest/run")
def run(body: Test, core: C, rt: R):
    def work(job):
        data, reports, notes = load(rt, job, body)
        job.update(0.7, "Running candle by candle")
        r = run_backtest(body.strategy, data, body.execution, core.prefs.charges(body.execution.charges), check=job.check)
        out = mt.report(r, body.execution.capital, body.execution.risk_free_percent, body.strategy.name)
        s = body.strategy
        out.update(
            data=reports,
            source=reports[0]["source"],
            request=body.model_dump(mode="json"),
            indicators=indicators_used(s.entry_long, s.exit_long, s.entry_short, s.exit_short),
        )
        out["notes"] = [*notes, *(out.get("notes") or [])]
        return out

    return core.jobs.start("backtest", f"Backtest {body.strategy.name}", work).dict()


@router.post("/backtest/advanced")
def advanced(body: Advanced, core: C, rt: R):
    if body.kind in ("optimize", "walk_forward") and not body.search:
        raise MarketLabError("Choose at least one parameter to vary.")
    if body.kind == "sensitivity" and not body.ranges:
        raise MarketLabError("Choose at least one parameter to vary.")

    def work(job):
        data, reports, notes = load(rt, job, body)
        lab = Lab(body.strategy, data, body.execution, core.prefs.charges(body.execution.charges), job)
        if body.kind == "optimize":
            out = lab.optimize(body.search)
        elif body.kind == "out_of_sample":
            out = lab.out_of_sample(body.search, body.percent)
        elif body.kind == "walk_forward":
            out = lab.walk_forward(body.search, body.train_days, body.test_days)
        else:
            out = lab.sensitivity(body.ranges)
        return out | {"kind": body.kind, "data": reports, "source": reports[0]["source"], "notes": notes}

    return core.jobs.start("advanced", f"{body.kind.replace('_', ' ').capitalize()}: {body.strategy.name}", work).dict()


class MonteCarlo(BaseModel):
    nets: list[float] = Field(max_length=100_000)
    capital: float = Field(gt=0)
    runs: int = Field(2000, ge=100, le=5000)
    method: Literal["bootstrap", "shuffle"] = "bootstrap"


@router.post("/backtest/monte-carlo")
def mc(body: MonteCarlo):
    if len(body.nets) * body.runs > 20_000_000:
        raise MarketLabError("Too many trades for that many runs. Lower the number of runs.")
    return monte_carlo(body.nets, body.capital, body.runs, method=body.method)


class OptionsRun(BaseModel):
    test: OptionTest
    start: date
    end: date
    execution: Execution = Execution(capital=500_000)


@router.post("/backtest/options")
def options(body: OptionsRun, core: C, rt: R):
    if body.end < body.start:
        raise MarketLabError("The end date is before the start date.")
    if body.end - body.start > timedelta(days=1100):
        raise MarketLabError("Test at most three years of options at a time.")

    def work(job):
        bt = OptionsBacktester(rt.history, rt.instruments, body.execution, core.prefs.charges(body.execution.charges), job)
        out = bt.run(body.test, body.start, body.end)
        return out | {"source": rt.broker.source, "request": body.model_dump(mode="json")}

    return core.jobs.start("options-backtest", f"Options backtest {body.test.name}", work).dict()


# ── saved results ──
class SaveResult(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["strategy", "options"] = "strategy"
    job: str


@router.get("/backtest/saved")
def saved(core: C):
    keep = ("id", "name", "kind", "created_at", "source", "summary")
    return [{k: d.get(k) for k in keep} for d in core.db.doc_list("backtest")]


@router.post("/backtest/saved")
def save_result(body: SaveResult, core: C):
    j = core.jobs.get(body.job)
    if j.state != "done":
        raise MarketLabError("That backtest has not finished.")
    m = j.result["metrics"]
    summary = {k: m.get(k) for k in ("net_pnl", "return_percent", "trades", "win_rate", "max_drawdown_percent", "sharpe")}
    doc = core.db.doc_put("backtest", {"name": body.name, "kind": body.kind, "source": j.result["source"], "summary": summary, "result": j.result})
    return {"id": doc["id"], "name": body.name}


@router.get("/backtest/saved/{id}")
def saved_one(id: str, core: C):
    doc = core.db.doc_get("backtest", id)
    if not doc:
        raise NotFound("That saved backtest no longer exists.")
    return doc


@router.delete("/backtest/saved/{id}")
def delete_saved(id: str, core: C):
    core.db.doc_delete("backtest", id)
    return {"ok": True}
