"""The market-data and brokerage interface both adapters implement (official Groww SDK, and the simulator)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any, Protocol


@dataclass(slots=True)
class Instrument:
    groww_symbol: str
    exchange: str
    segment: str
    trading_symbol: str
    exchange_token: str | None = None
    name: str | None = None
    instrument_type: str | None = None  # EQ, IDX, FUT, CE, PE
    series: str | None = None
    isin: str | None = None
    underlying_symbol: str | None = None
    expiry_date: str | None = None  # YYYY-MM-DD
    strike_price: float | None = None
    lot_size: int | None = 1
    tick_size: float | None = 0.05
    freeze_quantity: int | None = None
    buy_allowed: bool | None = True
    sell_allowed: bool | None = True
    expired: bool | None = False

    @property
    def is_index(self) -> bool:
        return self.instrument_type == "IDX"

    @property
    def is_option(self) -> bool:
        return self.instrument_type in ("CE", "PE")

    @property
    def is_future(self) -> bool:
        return self.instrument_type == "FUT"

    @property
    def quote_key(self) -> str:
        """`NSE_RELIANCE`, the key get_ltp and get_ohlc use."""
        return f"{self.exchange}_{self.trading_symbol}"

    def dict(self) -> dict[str, Any]:
        return asdict(self)


# Raw candle as returned by an adapter: (epoch seconds, open, high, low, close, volume | None, oi | None)
Candle = tuple[int, float, float, float, float, float | None, float | None]


class Feed(Protocol):
    def connect(self) -> None: ...
    def connected(self) -> bool: ...
    def subscribe(self, kind: str, items: list[Instrument]) -> None: ...
    def unsubscribe(self, kind: str, items: list[Instrument]) -> None: ...
    def close(self) -> None: ...


class Broker(Protocol):
    source: str  # "groww" or "simulated"; stored with every candle
    simulated: bool

    def now(self) -> float: ...
    def connect(self) -> None: ...
    def status(self) -> dict: ...
    def instruments(self) -> list[Instrument]: ...
    def quote(self, inst: Instrument) -> dict: ...
    def ltp(self, items: list[Instrument]) -> dict[str, float]: ...
    def candles(self, inst: Instrument, interval: str, start: int, end: int) -> list: ...
    def expiries(self, exchange: str, underlying: str, year: int | None, month: int | None) -> list[str]: ...
    def contracts(self, exchange: str, underlying: str, expiry: str) -> list[str]: ...
    def option_chain(self, exchange: str, underlying: str, expiry: str) -> dict: ...
    def make_feed(self, on_tick: Callable[[str, str, dict], None]) -> Feed: ...


_CONTRACT = re.compile(
    r"^(?P<ex>[A-Z]+)-(?P<und>.+)-(?P<exp>\d{1,2}[A-Za-z]{3}\d{2})-(?:(?P<strike>\d+(?:\.\d+)?)-)?(?P<type>CE|PE|FUT)$"
)


def describe_contract(groww_symbol: str, expiry: str | None = None) -> Instrument | None:
    """Split a contract symbol *returned by Groww* (get_contracts) into its parts. Used for expired contracts,
    which the instrument file no longer lists. Never used to invent a symbol."""
    m = _CONTRACT.match(groww_symbol)
    if not m:
        return None
    exp = expiry or datetime.strptime(m["exp"].title(), "%d%b%y").date().isoformat()
    return Instrument(
        groww_symbol=groww_symbol,
        exchange=m["ex"],
        segment="FNO",
        trading_symbol=groww_symbol,
        name=groww_symbol,
        instrument_type=m["type"],
        underlying_symbol=m["und"],
        expiry_date=exp,
        strike_price=float(m["strike"]) if m["strike"] else None,
        lot_size=None,
        expired=True,
        buy_allowed=False,
        sell_allowed=False,
    )


def days_to(expiry: str, today: date) -> int:
    return (date.fromisoformat(expiry) - today).days
