"""Instrument master: Groww's official instrument file in a searchable table, plus expired contracts that were
returned by the documented contract discovery API."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import fields

import sqlalchemy as sa

from .broker.base import Broker, Instrument, describe_contract
from .db import Database, instruments
from .errors import MarketLabError, NotFound
from .timeutil import ist_date

_FIELDS = [f.name for f in fields(Instrument)]
MAX_AGE = 20 * 3600


def to_instrument(row: dict) -> Instrument:
    return Instrument(**{k: row[k] for k in _FIELDS})


class InstrumentManager:
    def __init__(self, db: Database, broker: Broker):
        self.db, self.broker = db, broker
        self._cache: dict[str, Instrument] = {}
        self._lock = threading.Lock()
        self._expiries: dict[tuple, tuple[float, list[str]]] = {}
        self.refreshed_at: float | None = None

    @property
    def source(self) -> str:
        return self.broker.source

    def count(self) -> int:
        stmt = sa.select(sa.func.count()).select_from(instruments).where(instruments.c.source == self.source)
        return next(iter(self.db.one(stmt).values()))

    def meta(self) -> dict:
        doc = self.db.doc_get("meta", f"instruments-{self.source}") or {}
        return {"count": self.count(), "refreshed_at": doc.get("refreshed_at")}

    def ensure(self) -> None:
        meta = self.meta()
        if not meta["count"] or time.time() - (meta["refreshed_at"] or 0) > MAX_AGE:
            self.refresh()

    def refresh(self) -> dict:
        """Download and swap in the current list. The old list stays if the download fails or looks truncated."""
        with self._lock:
            rows = self.broker.instruments()
            if not rows:
                raise MarketLabError("The instrument file was empty; the existing list was kept.")
            live = sa.and_(instruments.c.source == self.source, instruments.c.expired.is_(False))
            old = self.db.one(sa.select(sa.func.count().label("n")).select_from(instruments).where(live))["n"]
            if len(rows) < old * 0.5:
                raise MarketLabError(
                    f"The new instrument file has only {len(rows)} rows against {old} stored; the old list was kept."
                )
            unique = {r.groww_symbol: {"source": self.source, **r.dict()} for r in rows}
            values = list(unique.values())
            with self.db.engine.begin() as conn:
                conn.execute(sa.delete(instruments).where(live))
            self.db.upsert(instruments, values)
            self._cache.clear()
            self.db.doc_put("meta", {"refreshed_at": time.time()}, f"instruments-{self.source}")
            return {"count": len(values), "refreshed_at": time.time()}

    # ── lookups ──
    def get(self, symbol: str, discover: bool = True) -> Instrument:
        """By groww_symbol (any letter case), else by trading symbol, preferring NSE. An unknown expired contract is
        looked up at the broker unless `discover` is off (for callers that must not wait for the network)."""
        key = symbol.strip().upper()
        if key in self._cache:
            return self._cache[key]
        c = instruments.c
        row = self.db.one(sa.select(instruments).where(c.source == self.source, c.groww_symbol == symbol.strip()))
        if not row:
            row = self.db.one(
                sa.select(instruments).where(c.source == self.source, sa.func.upper(c.groww_symbol) == key)
            )
        if not row and key.startswith("CSV-"):
            row = self.db.one(
                sa.select(instruments).where(c.source == "csv", sa.func.upper(c.groww_symbol) == key)
            )
        if not row:
            row = self.db.one(
                sa.select(instruments)
                .where(c.source == self.source, c.trading_symbol == key, c.expired.is_(False))
                .order_by(c.exchange.desc())
            )
        if not row and discover and (found := self._discover(symbol.strip())):
            self._cache[key] = found
            return found
        if not row:
            raise NotFound(f"'{symbol}' is not in the instrument list. Search for it, or refresh the list in Data.")
        inst = to_instrument(row)
        self._cache[key] = inst
        return inst

    def _discover(self, symbol: str) -> Instrument | None:
        """An expired contract this database has not seen yet. Only a symbol that the contract discovery API itself
        returns for that expiry is accepted."""
        try:
            asked = describe_contract(symbol)
        except ValueError:  # not a date
            return None
        if not asked or asked.expiry_date >= ist_date(self.broker.now()).isoformat():
            return None
        listed = self.contracts(asked.exchange, asked.underlying_symbol, asked.expiry_date)
        return next((i for i in listed if i.groww_symbol.upper() == symbol.upper()), None)

    def search(
        self,
        q: str = "",
        exchange: str | None = None,
        segment: str | None = None,
        kind: str | None = None,
        underlying: str | None = None,
        expiry: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> list[dict]:
        c = instruments.c
        stmt = sa.select(instruments).where(
            sa.or_(c.source == self.source, c.source == "csv"), c.expired.is_(False)
        )
        today = ist_date(self.broker.now()).isoformat()
        stmt = stmt.where(sa.or_(c.expiry_date.is_(None), c.expiry_date >= today))
        for col, value in (
            (c.exchange, exchange),
            (c.segment, segment),
            (c.instrument_type, kind),
            (c.underlying_symbol, underlying),
            (c.expiry_date, expiry),
        ):
            if value:
                stmt = stmt.where(col == value)
        text = q.strip().upper()
        for word in re.split(r"[\s]+", text):
            if word:
                like = f"%{word.replace('%', '').replace('_', '')}%"
                stmt = stmt.where(
                    sa.or_(
                        sa.func.upper(c.trading_symbol).like(like),
                        sa.func.upper(c.name).like(like),
                        sa.func.upper(c.groww_symbol).like(like),
                    )
                )
        first = text.split()[0] if text else ""
        rank = sa.case(
            (sa.func.upper(c.trading_symbol) == first, 0),
            (sa.func.upper(c.trading_symbol).like(f"{first}%"), 1),
            else_=2,
        )
        kind_rank = sa.case(
            (c.instrument_type == "IDX", 0), (c.segment == "CASH", 1), (c.instrument_type == "FUT", 2), else_=3
        )
        stmt = stmt.order_by(
            rank, kind_rank, c.expiry_date, sa.func.length(c.trading_symbol), c.exchange.desc(), c.trading_symbol
        )
        return [to_instrument(r).dict() for r in self.db.all(stmt.limit(min(limit, 500)).offset(offset))]

    def cash_symbols(self) -> list[dict]:
        """Compact list of every index, stock and future for the chart's own symbol search."""
        c = instruments.c
        stmt = sa.select(c.groww_symbol, c.name, c.trading_symbol, c.exchange, c.instrument_type).where(
            c.source.in_([self.source, "csv"]),
            c.expired.is_(False),
            sa.or_(c.segment == "CASH", c.instrument_type == "FUT"),
        )
        return self.db.all(stmt.order_by(c.segment, c.exchange.desc(), c.trading_symbol))

    def indices(self) -> list[Instrument]:
        c = instruments.c
        rows = self.db.all(
            sa.select(instruments).where(c.source == self.source, c.instrument_type == "IDX").order_by(c.groww_symbol)
        )
        major = ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY", "NIFTYMIDSELECT", "BANKEX", "INDIAVIX"]
        order = {s: i for i, s in enumerate(major)}
        out = [to_instrument(r) for r in rows]
        return sorted(out, key=lambda i: (order.get(i.trading_symbol, 99), i.trading_symbol))

    def underlyings(self) -> list[dict]:
        c = instruments.c
        stmt = (
            sa.select(c.exchange, c.underlying_symbol, sa.func.count().label("contracts"))
            .where(c.source == self.source, c.segment == "FNO", c.instrument_type.in_(["CE", "PE"]))
            .where(c.expired.is_(False))
            .group_by(c.exchange, c.underlying_symbol)
        )
        rows = [r for r in self.db.all(stmt) if r["underlying_symbol"]]
        first = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX"]
        return sorted(
            rows,
            key=lambda r: (
                first.index(r["underlying_symbol"]) if r["underlying_symbol"] in first else 99,
                r["underlying_symbol"],
            ),
        )

    def underlying_instrument(self, exchange: str, underlying: str) -> Instrument:
        c = instruments.c
        row = self.db.one(
            sa.select(instruments)
            .where(c.source == self.source, c.segment == "CASH", c.trading_symbol == underlying)
            .order_by(sa.case((c.exchange == exchange, 0), else_=1), sa.case((c.instrument_type == "IDX", 0), else_=1))
        )
        if not row:
            raise NotFound(f"The underlying {underlying} is not in the instrument list.")
        return to_instrument(row)

    # ── derivative discovery (official methods only) ──
    def live_expiries(self, exchange: str, underlying: str) -> list[str]:
        c = instruments.c
        today = ist_date(self.broker.now()).isoformat()
        stmt = (
            sa.select(c.expiry_date)
            .distinct()
            .where(c.source == self.source, c.exchange == exchange, c.underlying_symbol == underlying)
            .where(c.instrument_type.in_(["CE", "PE"]), c.expiry_date >= today, c.expired.is_(False))
        )
        return sorted(r["expiry_date"] for r in self.db.all(stmt))

    def expiries(self, exchange: str, underlying: str, year: int | None = None, month: int | None = None) -> list[str]:
        """get_expiries, cached for the day (past years do not change)."""
        key = (self.source, exchange, underlying, year, month)
        hit = self._expiries.get(key)
        if hit and time.time() - hit[0] < 6 * 3600:
            return hit[1]
        out = self.broker.expiries(exchange, underlying, year, month)
        self._expiries[key] = (time.time(), out)
        return out

    def contracts(self, exchange: str, underlying: str, expiry: str) -> list[Instrument]:
        """All contracts of one expiry. Current ones come from the instrument file; expired ones from get_contracts,
        and are remembered."""
        c = instruments.c
        stmt = sa.select(instruments).where(
            c.source == self.source,
            c.exchange == exchange,
            c.underlying_symbol == underlying,
            c.expiry_date == expiry,
        )
        rows = self.db.all(stmt.order_by(c.strike_price, c.instrument_type))
        if rows:
            return [to_instrument(r) for r in rows]
        symbols = self.broker.contracts(exchange, underlying, expiry)
        found = [i for i in (describe_contract(s, expiry) for s in symbols) if i]
        for i in found:
            i.exchange, i.underlying_symbol = exchange, underlying
            i.lot_size = self._known_lot(exchange, underlying)
        self.db.upsert(instruments, [{"source": self.source, **i.dict()} for i in found])
        return sorted(found, key=lambda i: (i.strike_price or 0, i.instrument_type or ""))

    def _known_lot(self, exchange: str, underlying: str) -> int | None:
        """Groww's contract list has no lot size for expired contracts; today's lot is the best available value
        and callers say so."""
        c = instruments.c
        row = self.db.one(
            sa.select(c.lot_size)
            .where(c.source == self.source, c.exchange == exchange, c.underlying_symbol == underlying)
            .where(c.segment == "FNO", c.expired.is_(False))
            .limit(1)
        )
        return row["lot_size"] if row else None
