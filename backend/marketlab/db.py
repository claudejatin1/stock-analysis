"""Storage. SQLite by default; any SQLAlchemy URL works, and upserts are written for SQLite and PostgreSQL.

`source` is part of every market-data key ("groww", "simulated", "csv"), so sample data can never be read
back as real data."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

meta = sa.MetaData()

instruments = sa.Table(
    "instruments",
    meta,
    sa.Column("source", sa.String(12), primary_key=True),
    sa.Column("groww_symbol", sa.String(80), primary_key=True),
    sa.Column("exchange", sa.String(8), nullable=False),
    sa.Column("segment", sa.String(12), nullable=False),
    sa.Column("trading_symbol", sa.String(80), nullable=False),
    sa.Column("exchange_token", sa.String(32)),
    sa.Column("name", sa.String(200)),
    sa.Column("instrument_type", sa.String(8)),
    sa.Column("series", sa.String(12)),
    sa.Column("isin", sa.String(20)),
    sa.Column("underlying_symbol", sa.String(40)),
    sa.Column("expiry_date", sa.String(10)),
    sa.Column("strike_price", sa.Float),
    sa.Column("lot_size", sa.Integer),
    sa.Column("tick_size", sa.Float),
    sa.Column("freeze_quantity", sa.Integer),
    sa.Column("buy_allowed", sa.Boolean),
    sa.Column("sell_allowed", sa.Boolean),
    sa.Column("expired", sa.Boolean, default=False),
    sa.Index("ix_inst_symbol", "source", "trading_symbol"),
    sa.Index("ix_inst_underlying", "source", "underlying_symbol", "expiry_date"),
)

candles = sa.Table(
    "candles",
    meta,
    sa.Column("source", sa.String(12), primary_key=True),
    sa.Column("symbol", sa.String(80), primary_key=True),
    sa.Column("interval", sa.String(8), primary_key=True),
    sa.Column("ts", sa.BigInteger, primary_key=True),
    sa.Column("open", sa.Float, nullable=False),
    sa.Column("high", sa.Float, nullable=False),
    sa.Column("low", sa.Float, nullable=False),
    sa.Column("close", sa.Float, nullable=False),
    sa.Column("volume", sa.Float),
    sa.Column("oi", sa.Float),
    sqlite_with_rowid=False,
)

# Which time ranges were asked for and answered, so gaps are known rather than guessed.
coverage = sa.Table(
    "coverage",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("source", sa.String(12), nullable=False),
    sa.Column("symbol", sa.String(80), nullable=False),
    sa.Column("interval", sa.String(8), nullable=False),
    sa.Column("start_ts", sa.BigInteger, nullable=False),
    sa.Column("end_ts", sa.BigInteger, nullable=False),
    sa.Column("candles", sa.Integer, nullable=False),
    sa.Column("fetched_at", sa.BigInteger, nullable=False),
    sa.Index("ix_cov", "source", "symbol", "interval"),
)

oi_snapshots = sa.Table(
    "oi_snapshots",
    meta,
    sa.Column("source", sa.String(12), primary_key=True),
    sa.Column("underlying", sa.String(48), primary_key=True),
    sa.Column("expiry", sa.String(10), primary_key=True),
    sa.Column("ts", sa.BigInteger, primary_key=True),
    sa.Column("strike", sa.Float, primary_key=True),
    sa.Column("ce_oi", sa.Float),
    sa.Column("pe_oi", sa.Float),
    sa.Column("ce_ltp", sa.Float),
    sa.Column("pe_ltp", sa.Float),
)

# Watchlists, strategies, alerts, saved backtests, settings, paper orders: small JSON documents by kind.
docs = sa.Table(
    "docs",
    meta,
    sa.Column("kind", sa.String(24), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("data", sa.Text, nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)


class Database:
    def __init__(self, url: str):
        self.url = url
        self.engine = sa.create_engine(url)
        self.dialect = self.engine.dialect.name
        if self.dialect == "sqlite":

            @sa.event.listens_for(self.engine, "connect")
            def _pragmas(conn, _):
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=15000")

        meta.create_all(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    # ── generic helpers ──
    def upsert(self, table: sa.Table, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        insert = (postgresql if self.dialect == "postgresql" else sqlite).insert
        keys = [c.name for c in table.primary_key]
        stmt = insert(table)
        updates = {c: stmt.excluded[c] for c in rows[0] if c not in keys}
        stmt = stmt.on_conflict_do_update(index_elements=keys, set_=updates)
        with self.engine.begin() as conn:
            for i in range(0, len(rows), 5000):
                conn.execute(stmt, rows[i : i + 5000])

    def all(self, stmt) -> list[dict]:
        with self.engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(stmt)]

    def one(self, stmt) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(stmt).first()
            return dict(row._mapping) if row else None

    def run(self, stmt) -> int:
        with self.engine.begin() as conn:
            return conn.execute(stmt).rowcount

    # ── JSON documents ──
    def doc_list(self, kind: str, limit: int | None = None) -> list[dict]:
        stmt = sa.select(docs).where(docs.c.kind == kind).order_by(docs.c.created_at.desc())
        return [self._doc(r) for r in self.all(stmt.limit(limit) if limit else stmt)]

    def doc_get(self, kind: str, id: str) -> dict | None:
        row = self.one(sa.select(docs).where(docs.c.kind == kind, docs.c.id == id))
        return self._doc(row) if row else None

    def doc_put(self, kind: str, data: dict, id: str | None = None) -> dict:
        id = id or data.get("id") or uuid.uuid4().hex[:12]
        now = time.time()
        old = self.one(sa.select(docs.c.created_at).where(docs.c.kind == kind, docs.c.id == id))
        created = old["created_at"] if old else now
        body = {k: v for k, v in data.items() if k not in ("id", "created_at", "updated_at")}
        row = {"kind": kind, "id": id, "data": json.dumps(body), "created_at": created, "updated_at": now}
        self.upsert(docs, [row])
        return {**body, "id": id, "created_at": created, "updated_at": now}

    def doc_delete(self, kind: str, id: str) -> bool:
        return self.run(sa.delete(docs).where(docs.c.kind == kind, docs.c.id == id)) > 0

    def doc_clear(self, kind: str) -> None:
        self.run(sa.delete(docs).where(docs.c.kind == kind))

    @staticmethod
    def _doc(row: dict) -> dict:
        return {
            **json.loads(row["data"]),
            "id": row["id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def chunks(items: Sequence, size: int) -> Iterable[Sequence]:
    for i in range(0, len(items), size):
        yield items[i : i + size]
