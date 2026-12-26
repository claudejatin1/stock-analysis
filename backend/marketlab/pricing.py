"""Black-Scholes-Merton prices, Greeks and implied volatility for European options (NSE/BSE index and stock
options are European style). Every number from here is a model estimate, and the app labels it that way."""

from __future__ import annotations

import math
from datetime import date

import numpy as np

from .timeutil import CLOSE_MIN, day_start

YEAR_SECONDS = 365 * 86400
SQRT2 = math.sqrt(2)


def expiry_ts(expiry: str) -> int:
    """Contracts stop trading at 15:30 IST on the expiry date (which exchanges already move off holidays)."""
    return day_start(date.fromisoformat(expiry)) + CLOSE_MIN * 60


def years_to_expiry(now: float, expiry: str) -> float:
    return max(0.0, (expiry_ts(expiry) - now) / YEAR_SECONDS)


def _cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / SQRT2)


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def price(kind: str, spot: float, strike: float, t: float, rate: float, vol: float, div: float = 0.0) -> float:
    call = kind == "CE"
    if t <= 0 or vol <= 0:
        fwd = spot * math.exp(-div * max(t, 0)) - strike * math.exp(-rate * max(t, 0))
        return max(0.0, fwd if call else -fwd)
    sd = vol * math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate - div + 0.5 * vol * vol) * t) / sd
    d2 = d1 - sd
    s, k = spot * math.exp(-div * t), strike * math.exp(-rate * t)
    return s * _cdf(d1) - k * _cdf(d2) if call else k * _cdf(-d2) - s * _cdf(-d1)


def greeks(kind: str, spot: float, strike: float, t: float, rate: float, vol: float, div: float = 0.0) -> dict:
    """Theta is per calendar day; vega and rho are per one percentage point, the usual market convention."""
    if t <= 0 or vol <= 0:
        itm = spot > strike if kind == "CE" else spot < strike
        return {"delta": (1.0 if kind == "CE" else -1.0) if itm else 0.0, "gamma": 0, "theta": 0, "vega": 0, "rho": 0}
    sign = 1 if kind == "CE" else -1
    sd = vol * math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate - div + 0.5 * vol * vol) * t) / sd
    d2 = d1 - sd
    dq, dr = math.exp(-div * t), math.exp(-rate * t)
    theta = (
        -spot * dq * _pdf(d1) * vol / (2 * math.sqrt(t))
        - sign * rate * strike * dr * _cdf(sign * d2)
        + sign * div * spot * dq * _cdf(sign * d1)
    )
    return {
        "delta": sign * dq * _cdf(sign * d1),
        "gamma": dq * _pdf(d1) / (spot * sd),
        "theta": theta / 365,
        "vega": spot * dq * _pdf(d1) * math.sqrt(t) / 100,
        "rho": sign * strike * t * dr * _cdf(sign * d2) / 100,
    }


def implied_vol(
    kind: str, premium: float, spot: float, strike: float, t: float, rate: float, div: float = 0.0
) -> float | None:
    """Volatility that reproduces `premium`, or None when no volatility can (stale or below-intrinsic price)."""
    if premium <= 0 or spot <= 0 or strike <= 0 or t <= 0:
        return None
    lo, hi = 1e-4, 5.0
    if premium < price(kind, spot, strike, t, rate, lo, div) - 1e-9 or premium > price(
        kind, spot, strike, t, rate, hi, div
    ):
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if price(kind, spot, strike, t, rate, mid, div) < premium:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-7:
            break
    vol = (lo + hi) / 2
    return vol if vol > 2e-4 else None


def price_array(kind: str, spot: np.ndarray, strike: float, t: np.ndarray, rate: float, vol: np.ndarray) -> np.ndarray:
    """Vectorised `price` (used by the simulator)."""
    t = np.maximum(t, 1e-9)
    sd = vol * np.sqrt(t)
    d1 = (np.log(spot / strike) + (rate + 0.5 * vol * vol) * t) / sd
    d2 = d1 - sd
    k = strike * np.exp(-rate * t)
    if kind == "CE":
        return spot * _cdf_array(d1) - k * _cdf_array(d2)
    return k * _cdf_array(-d2) - spot * _cdf_array(-d1)


def _cdf_array(x: np.ndarray) -> np.ndarray:
    # Abramowitz & Stegun 7.1.26, absolute error below 1e-7: plenty for sample data.
    z = np.abs(x) / SQRT2
    t = 1 / (1 + 0.3275911 * z)
    poly = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))))
    erf = 1 - poly * np.exp(-z * z)
    return np.where(x >= 0, 0.5 * (1 + erf), 0.5 * (1 - erf))
