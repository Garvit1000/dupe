"""Postgres snapshot/restore and read-only observation of scoped application state.

Reset strategy: a seed state is stored as a template database; restoring blocks new
connections to the app database, terminates existing ones, drops it and clones the
template. The app reconnects on its own (verified for Medusa 2.24.1, about 2.4 s per reset).
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row


@dataclass(frozen=True)
class TableScope:
    columns: tuple[str, ...]
    key: tuple[str, ...] = ("id",)  # row identity used by diffs
    latest_version_of: tuple[str, ...] = ()  # for versioned tables: keep the highest `version` per these columns


@dataclass
class PgDatabase:
    admin_dsn: str  # DSN to the maintenance DB ("postgres") with rights to create databases
    app_db: str
    scope: dict[str, TableScope] = field(default_factory=dict)

    # -- connections -------------------------------------------------------
    def _admin(self) -> psycopg.Connection:
        return psycopg.connect(self.admin_dsn, autocommit=True)

    def app_dsn(self) -> str:
        return psycopg.conninfo.make_conninfo(self.admin_dsn, dbname=self.app_db)

    # -- snapshots ---------------------------------------------------------
    def _clone(self, source: str, target: str) -> None:
        with self._admin() as c:
            existing = [db for db in (source, target) if self._exists(c, db)]
            try:
                for db in existing:  # neither may have other sessions during CREATE ... TEMPLATE
                    c.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(db)))
                    c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                              " WHERE datname = %s AND pid <> pg_backend_pid()", (db,))
                c.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(target)))
                c.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(target), sql.Identifier(source)))
            finally:
                for db in (source, target):
                    if self._exists(c, db):
                        c.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(sql.Identifier(db)))

    @staticmethod
    def _exists(c: psycopg.Connection, db: str) -> bool:
        return c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,)).fetchone() is not None

    def snapshot(self, template: str) -> None:
        """Save the current app database as a template."""
        self._clone(self.app_db, template)

    def restore(self, template: str) -> None:
        """Replace the app database with a copy of the template."""
        with self._admin() as c:
            if not self._exists(c, template):
                raise LookupError(f"snapshot {template!r} does not exist")
        self._clone(template, self.app_db)

    def has_snapshot(self, template: str) -> bool:
        with self._admin() as c:
            return self._exists(c, template)

    # -- observation -------------------------------------------------------
    def query(self, statement: str, params: tuple = ()) -> list[dict[str, Any]]:
        with psycopg.connect(self.app_dsn(), row_factory=dict_row) as c:
            c.read_only = True
            return [dict(r) for r in c.execute(statement, params).fetchall()]

    def last_numbers(self) -> dict[str, int]:
        """Per watched table with a numbered `id`: the last number the database gave out (also to rows that are gone)."""
        out: dict[str, int] = {}
        with psycopg.connect(self.app_dsn(), row_factory=dict_row) as c:
            c.read_only = True
            for table, ts in self.scope.items():
                if "id" not in ts.columns:
                    continue
                seq = c.execute("SELECT pg_get_serial_sequence(%s, 'id') AS s", (f'"{table}"',)).fetchone()["s"]
                if seq:
                    r = c.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(sql.SQL(seq))).fetchone()
                    out[table] = r["last_value"] if r["is_called"] else r["last_value"] - 1
        return out

    def full_rows(self) -> dict[str, list[dict[str, Any]]]:
        """Every column of the watched tables, for what never changes during a sequence (titles, owners, addresses)."""
        out: dict[str, list[dict[str, Any]]] = {}
        with psycopg.connect(self.app_dsn(), row_factory=dict_row) as c:
            c.read_only = True
            for table, ts in self.scope.items():
                order = sql.SQL(", ").join(sql.Identifier(col) for col in ts.key)
                rows = c.execute(sql.SQL("SELECT * FROM {t} ORDER BY {o}").format(t=sql.Identifier(table), o=order)).fetchall()
                out[table] = [{k: normalize(v) for k, v in r.items()} for r in rows]
        return out

    def observe(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        with psycopg.connect(self.app_dsn(), row_factory=dict_row) as c:
            c.read_only = True
            for table, ts in self.scope.items():
                cols = sql.SQL(", ").join(sql.Identifier(col) for col in ts.columns)
                order = sql.SQL(", ").join(sql.Identifier(col) for col in ts.key)
                if ts.latest_version_of:
                    part = sql.SQL(", ").join(sql.Identifier(col) for col in ts.latest_version_of)
                    q = sql.SQL("SELECT DISTINCT ON ({p}) {c} FROM {t} ORDER BY {p}, version DESC").format(
                        p=part, c=cols, t=sql.Identifier(table))
                    rows = c.execute(q).fetchall()
                    rows.sort(key=lambda r: tuple(str(r[k]) for k in ts.key))
                else:
                    q = sql.SQL("SELECT {c} FROM {t} ORDER BY {o}").format(c=cols, t=sql.Identifier(table), o=order)
                    rows = c.execute(q).fetchall()
                out[table] = [{k: normalize(v) for k, v in r.items()} for r in rows]
        return out


def normalize(value: Any) -> Any:
    """Make DB values JSON-friendly and comparable across systems."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        number = float(value)  # as apps answer it in JSON; text only if digits would get lost
        return number if Decimal(str(number)) == value else str(value.normalize())
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value
