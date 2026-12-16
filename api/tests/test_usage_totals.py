"""Lifetime per-server usage totals: ingest upsert + migration backfill."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import BigInteger, create_engine, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401 - register tables on Base.metadata
from app.db import Base
from app.models import RequestEvent, ServerOwner, ServerUsageTotal, User
from app.routes.ingest import IngestBatch, IngestEvent, ingest_events
from app.services.metrics_auth import metrics_token_for

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


# SQLite only auto-increments an INTEGER PRIMARY KEY (still 64-bit); Postgres is unaffected.
@compiles(BigInteger, "sqlite")
def _sqlite_bigint(type_, compiler, **kw):
    return "INTEGER"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(engine, autoflush=False, future=True)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def _batch(server, *offsets_and_errors):
    return IngestBatch(server=server, events=[
        IngestEvent(ts=(T0 + timedelta(minutes=m)).timestamp(), kind="tool", name="t",
                    duration_ms=1.0, error=err)
        for m, err in offsets_and_errors
    ])


def _ingest(db, batch):
    return ingest_events(batch, authorization="Bearer " + metrics_token_for(batch.server), db=db)


def _naive(dt):
    # SQLite drops tzinfo on read; compare wall-clock UTC.
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def test_ingest_accumulates_lifetime_totals(db):
    assert _ingest(db, _batch("srv", (5, None), (6, "ToolError"), (7, None))) == {"accepted": 3}
    # A later batch arriving with an older event must not move last_call_at back.
    _ingest(db, _batch("srv", (1, None), (2, None)))
    row = db.get(ServerUsageTotal, "srv")
    assert (row.total_calls, row.total_errors) == (5, 1)
    assert _naive(row.first_call_at) == _naive(T0 + timedelta(minutes=1))
    assert _naive(row.last_call_at) == _naive(T0 + timedelta(minutes=7))


def test_totals_are_per_server_and_survive_event_pruning(db):
    _ingest(db, _batch("a", (0, None)))
    _ingest(db, _batch("b", (0, None), (1, None)))
    db.query(RequestEvent).delete()  # what the retention loop does
    assert db.get(ServerUsageTotal, "a").total_calls == 1
    assert db.get(ServerUsageTotal, "b").total_calls == 2


def test_empty_batch_creates_no_row(db):
    assert _ingest(db, IngestBatch(server="srv", events=[])) == {"accepted": 0}
    assert db.get(ServerUsageTotal, "srv") is None


def test_migration_backfill_only_registered_servers(db):
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "f4a8c2d1b7e3_server_usage_totals.py"
    spec = importlib.util.spec_from_file_location("usage_migration", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    owner = User(email="o@x", display_name="o", role="user", auth_source="local", password_hash="x")
    db.add(owner)
    db.flush()
    db.add(ServerOwner(server_name="live", owner_id=owner.id))
    for name, minute, status in [("live", 0, "ok"), ("live", 3, "error"), ("deleted", 1, "ok")]:
        db.add(RequestEvent(server_name=name, ts=T0 + timedelta(minutes=minute), kind="tool",
                            name="t", duration_ms=1.0, status=status))
    db.flush()

    db.execute(text(mod.BACKFILL_SQL))
    rows = {r.server_name: r for r in db.query(ServerUsageTotal).all()}
    assert set(rows) == {"live"}
    assert (rows["live"].total_calls, rows["live"].total_errors) == (2, 1)
