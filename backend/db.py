"""PostgreSQL access: connection pool + schema."""
import os

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://iot:iot@localhost:5432/iot")

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    type            TEXT NOT NULL,
    fw              TEXT,
    online          BOOLEAN NOT NULL DEFAULT FALSE,
    interval_s      REAL,
    last_seen       TIMESTAMPTZ,
    last_heartbeat  TIMESTAMPTZ,
    last_telemetry  JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS telemetry (
    id          BIGSERIAL PRIMARY KEY,
    device_id   TEXT NOT NULL,
    ts          TIMESTAMPTZ NOT NULL,
    data        JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_telemetry_device_ts ON telemetry (device_id, ts DESC);

CREATE TABLE IF NOT EXISTS rejected_messages (
    id          BIGSERIAL PRIMARY KEY,
    device_id   TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload     TEXT,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS ix_rejected_device ON rejected_messages (device_id, received_at DESC);

CREATE TABLE IF NOT EXISTS commands (
    cmd_id      TEXT PRIMARY KEY,
    device_id   TEXT NOT NULL,
    command     TEXT NOT NULL,
    params      JSONB NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL,          -- sent | ok | failed | timeout
    message     TEXT,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    acked_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_commands_device ON commands (device_id, sent_at DESC);

CREATE TABLE IF NOT EXISTS alerts (
    id           BIGSERIAL PRIMARY KEY,
    device_id    TEXT NOT NULL,
    rule         TEXT NOT NULL,
    severity     TEXT NOT NULL,         -- warning | critical
    message      TEXT NOT NULL,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at  TIMESTAMPTZ,
    acknowledged BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS ix_alerts_active ON alerts (device_id, rule) WHERE resolved_at IS NULL;

CREATE TABLE IF NOT EXISTS events (
    id          BIGSERIAL PRIMARY KEY,
    device_id   TEXT,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    level       TEXT NOT NULL,          -- info | warning | critical
    message     TEXT NOT NULL
);
"""

pool = ConnectionPool(DATABASE_URL, min_size=2, max_size=10, open=False,
                      kwargs={"row_factory": dict_row, "autocommit": True})


def init_db():
    pool.open(wait=True, timeout=60)
    with pool.connection() as conn:
        conn.execute(SCHEMA)


def query(sql, args=None, one=False):
    with pool.connection() as conn:
        cur = conn.execute(sql, args)
        rows = cur.fetchall() if cur.description else []
    return (rows[0] if rows else None) if one else rows


def execute(sql, args=None):
    with pool.connection() as conn:
        conn.execute(sql, args)


__all__ = ["pool", "init_db", "query", "execute", "Jsonb"]
