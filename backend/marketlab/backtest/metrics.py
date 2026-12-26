"""Performance measures from the trade list and the marked-to-market equity curve."""

from __future__ import annotations

import math
from datetime import date

import numpy as np

from ..timeutil import DAY, IST_OFFSET, iso
from .engine import Result, Trade

TRADING_DAYS = 252


def _num(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


def daily_equity(ts: np.ndarray, equity: np.ndarray) -> tuple[list[date], np.ndarray]:
    """Equity at each day's last candle."""
    day = (ts + IST_OFFSET) // DAY
    last = np.nonzero(np.concatenate([day[1:] != day[:-1], [True]]))[0] if len(day) else np.array([], dtype=int)
    return [date.fromordinal(719163 + int(day[i])) for i in last], equity[last]


def drawdowns(equity: np.ndarray, start: float) -> tuple[np.ndarray, list[dict]]:
    """Drawdown in percent at each point, and every separate dip from peak to recovery."""
    peak = np.maximum.accumulate(np.maximum(equity, start))
    dd = (equity / peak - 1) * 100
    dips, a = [], None
    for i, v in enumerate(dd.tolist()):
        if v < -1e-9 and a is None:
            a = i
        elif v >= -1e-9 and a is not None:
            dips.append((a, i))
            a = None
    if a is not None:
        dips.append((a, len(dd)))
    return dd, [
        {"start": s, "end": e, "depth": float(dd[s:e].min()), "amount": float((peak[s:e] - equity[s:e]).max())}
        for s, e in dips
    ]


def _streak(flags: list[bool], want: bool) -> int:
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f == want else 0
        best = max(best, cur)
    return best


def side_stats(trades: list[Trade]) -> dict:
    wins = [t.net for t in trades if t.net > 0]
    losses = [t.net for t in trades if t.net <= 0]
    return {
        "trades": len(trades),
        "net": sum(t.net for t in trades),
        "win_rate": 100 * len(wins) / len(trades) if trades else None,
        "average": sum(t.net for t in trades) / len(trades) if trades else None,
        "profit_factor": _num(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
    }


def summarize(r: Result, capital: float, risk_free_percent: float) -> dict:
    trades = r.trades
    nets = [t.net for t in trades]
    wins, losses = [n for n in nets if n > 0], [n for n in nets if n <= 0]
    net, gross = sum(nets), sum(t.gross for t in trades)
    final = float(r.equity[-1]) if len(r.equity) else capital
    days, eq = daily_equity(r.equity_ts, r.equity)
    years = (days[-1] - days[0]).days / 365.25 if len(days) > 1 else 0
    growth = final / capital
    rets = np.diff(np.concatenate([[capital], eq])) / np.concatenate([[capital], eq[:-1]]) if len(eq) else np.array([])
    rf = risk_free_percent / 100 / TRADING_DAYS
    excess = rets - rf
    sd = excess.std(ddof=1) if len(rets) > 2 else 0
    downside = math.sqrt(np.mean(np.minimum(excess, 0) ** 2)) if len(rets) > 2 else 0
    _, dips = drawdowns(r.equity, capital)
    max_dd = min((d["depth"] for d in dips), default=0.0)
    max_dd_amount = max((d["amount"] for d in dips), default=0.0)
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    flags = [n > 0 for n in nets]
    charge_parts: dict[str, float] = {}
    for t in trades:
        for k, v in t.charge_parts.items():
            charge_parts[k] = charge_parts.get(k, 0) + v
    return {
        "net_pnl": net,
        "gross_pnl": gross,
        "charges": sum(t.charges for t in trades),
        "charge_parts": charge_parts,
        "slippage": sum(t.slippage for t in trades),
        "final_equity": final,
        "return_percent": (growth - 1) * 100,
        # A yearly rate from a few weeks of data is noise, so CAGR needs at least 90 days.
        "cagr_percent": _num((growth ** (1 / years) - 1) * 100) if years >= 90 / 365.25 and growth > 0 else None,
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": 100 * len(wins) / len(trades) if trades else None,
        "average_profit": avg_win,
        "average_loss": avg_loss,
        "profit_factor": _num(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
        "max_drawdown_percent": max_dd,
        "max_drawdown_amount": max_dd_amount,
        "average_drawdown_percent": float(np.mean([d["depth"] for d in dips])) if dips else 0.0,
        "sharpe": _num(excess.mean() / sd * math.sqrt(TRADING_DAYS)) if sd > 1e-9 and trades else None,
        "sortino": _num(excess.mean() / downside * math.sqrt(TRADING_DAYS)) if downside > 1e-9 and trades else None,
        "expectancy": net / len(trades) if trades else None,
        "risk_reward": _num(avg_win / -avg_loss) if avg_win and avg_loss else None,
        "recovery_factor": _num(net / max_dd_amount) if max_dd_amount > 0 else None,
        "max_consecutive_wins": _streak(flags, True),
        "max_consecutive_losses": _streak(flags, False),
        "average_holding_minutes": sum(t.exit_ts - t.entry_ts for t in trades) / len(trades) / 60 if trades else None,
        "exposure_percent": r.exposure * 100,
        "trading_days": len(days),
        "years": years,
        "long": side_stats([t for t in trades if t.side > 0]),
        "short": side_stats([t for t in trades if t.side < 0]),
    }


def monthly_returns(days: list[date], eq: np.ndarray, capital: float) -> list[dict]:
    out, prev = [], capital
    for i, d in enumerate(days):
        if i + 1 == len(days) or days[i + 1].month != d.month:
            out.append({"year": d.year, "month": d.month, "return": (float(eq[i]) / prev - 1) * 100 if prev else 0})
            prev = float(eq[i])
    return out


def histogram(values: list[float], bins: int = 24) -> list[dict]:
    """Bins of a round width with an edge at zero, so no bar mixes wins and losses."""
    if not values:
        return []
    span = max(values) - min(values) or abs(values[0]) or 1
    raw = span / bins
    mag = 10 ** math.floor(math.log10(raw))
    width = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    lo, hi = math.floor(min(values) / width), math.floor(max(values) / width)
    counts = {k: 0 for k in range(lo, hi + 1)}
    for v in values:
        counts[math.floor(v / width)] += 1
    return [{"from": k * width, "to": (k + 1) * width, "count": n} for k, n in counts.items()]


def thin(ts: np.ndarray, *cols: np.ndarray, limit: int = 1500) -> list[list]:
    """At most `limit` points for drawing, always keeping each stretch's lowest point and the last one."""
    n = len(ts)
    if n <= limit:
        keep = np.arange(n)
    else:
        edges = np.linspace(0, n, limit // 2 + 1).astype(int)
        picks = {0, n - 1}
        for a, b in zip(edges[:-1], edges[1:], strict=True):
            picks.add(b - 1)
            picks.add(a + int(np.argmin(cols[0][a:b])))
        keep = np.array(sorted(picks))
    return [[int(ts[i]), *(round(float(c[i]), 4) for c in cols)] for i in keep]


def trade_dict(t: Trade, n: int, strategy: str) -> dict:
    return {
        "n": n,
        "symbol": t.symbol,
        "strategy": strategy,
        "side": "LONG" if t.side > 0 else "SHORT",
        "entry_time": iso(t.entry_ts),
        "entry_ts": t.entry_ts,
        "entry_price": round(t.entry, 4),
        "exit_time": iso(t.exit_ts),
        "exit_ts": t.exit_ts,
        "exit_price": round(t.exit, 4),
        "quantity": t.qty,
        "gross": round(t.gross, 2),
        "charges": round(t.charges, 2),
        "charge_parts": {k: round(v, 2) for k, v in t.charge_parts.items()},
        "net": round(t.net, 2),
        "return_percent": round(t.net / (t.entry * t.qty) * 100, 3) if t.entry * t.qty else None,
        "exit_reason": t.reason,
        "holding_minutes": round((t.exit_ts - t.entry_ts) / 60),
        "mae": round(t.mae * t.qty, 2),
        "mfe": round(t.mfe * t.qty, 2),
    }


def report(r: Result, capital: float, risk_free: float, strategy: str) -> dict:
    """Everything the results screen shows."""
    dd, _ = drawdowns(r.equity, capital) if len(r.equity) else (np.array([]), [])
    days, eq = daily_equity(r.equity_ts, r.equity)
    prev = np.concatenate([[capital], eq[:-1]]) if len(eq) else eq
    return {
        "metrics": summarize(r, capital, risk_free),
        "equity": thin(r.equity_ts, r.equity, dd),
        "monthly": monthly_returns(days, eq, capital),
        "daily": [[d.isoformat(), round(float(a - b), 2)] for d, a, b in zip(days, eq, prev, strict=True)],
        "distribution": histogram([t.net for t in r.trades]),
        "trades": [trade_dict(t, i + 1, strategy) for i, t in enumerate(r.trades)],
        "skipped": r.skipped,
        "notes": list(dict.fromkeys(r.notes)),
    }
