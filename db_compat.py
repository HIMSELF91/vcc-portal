"""Database connection layer.

Uses Neon Postgres when DATABASE_URL is set (required on Vercel, where the
filesystem is ephemeral), otherwise falls back to a local SQLite file.
The Postgres wrapper accepts the app's existing SQLite-style SQL.
"""
import os
import re
import sqlite3

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = bool(DATABASE_URL)

# Primary keys used to turn SQLite's INSERT OR REPLACE into a Postgres upsert.
_UPSERT_KEYS = {"settings": ["key"], "certificates": ["cert_id"]}

_INSERT_OR = re.compile(r"^\s*INSERT\s+OR\s+(REPLACE|IGNORE)\s+INTO\s+(\w+)\s*\(([^)]*)\)", re.I)
_CREATE_TABLE = re.compile(r"(CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+\w+\s*\()", re.I)


def _translate(sql: str) -> str:
    sql = sql.replace("%", "%%").replace("?", "%s")
    m = _INSERT_OR.match(sql)
    if m:
        mode, table, cols = m.group(1).upper(), m.group(2), [c.strip() for c in m.group(3).split(",")]
        sql = _INSERT_OR.sub(f"INSERT INTO {table}({', '.join(cols)})", sql, count=1).rstrip().rstrip(";")
        keys = _UPSERT_KEYS.get(table.lower())
        if mode == "IGNORE" or not keys:
            sql += " ON CONFLICT DO NOTHING"
        else:
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in keys)
            sql += f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}"
    return sql


def _params(params):
    return tuple(int(p) if isinstance(p, bool) else p for p in (params or ()))


class Row:
    """Mimics sqlite3.Row: index or column-name access, and dict(row)."""

    __slots__ = ("_keys", "_vals")

    def __init__(self, keys, vals):
        self._keys = keys
        self._vals = vals

    def __getitem__(self, k):
        if isinstance(k, (int, slice)):
            return self._vals[k]
        return self._vals[self._keys.index(k)]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)


class _Cursor:
    def __init__(self, cur):
        self._cur = cur
        desc = cur.description
        self._cols = [d.name for d in desc] if desc else []
        # The synthetic rowid column (used only for ordering) is hidden like in SQLite.
        self._keep = [i for i, c in enumerate(self._cols) if c != "rowid"]
        self._keys = [self._cols[i] for i in self._keep]

    def _wrap(self, raw):
        return None if raw is None else Row(self._keys, tuple(raw[i] for i in self._keep))

    def fetchone(self):
        return self._wrap(self._cur.fetchone()) if self._cols else None

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()] if self._cols else []

    def __iter__(self):
        return iter(self.fetchall())


class PgConnection:
    def __init__(self):
        import psycopg

        # prepare_threshold=None: Neon's pooled endpoint runs PgBouncer in transaction mode.
        self._conn = psycopg.connect(DATABASE_URL, prepare_threshold=None, connect_timeout=10)

    def execute(self, sql, params=()):
        cur = self._conn.cursor()
        cur.execute(_translate(sql), _params(params))
        return _Cursor(cur)

    def executemany(self, sql, seq):
        with self._conn.cursor() as cur:
            cur.executemany(_translate(sql), [_params(p) for p in seq])

    def executescript(self, script):
        # Postgres has no implicit rowid; add one so "ORDER BY rowid" keeps insertion order.
        script = _CREATE_TABLE.sub(r"\1 rowid BIGSERIAL,", script)
        for stmt in script.split(";"):
            if stmt.strip():
                self._conn.execute(stmt)

    def table_columns(self, table):
        rows = self.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ?",
            (table,),
        ).fetchall()
        return {r[0] for r in rows}

    def lock_for_init(self):
        # Serialize schema setup across concurrent cold starts.
        self.execute("SELECT pg_advisory_xact_lock(7210431)")

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


class SqliteConnection(sqlite3.Connection):
    def table_columns(self, table):
        return {r[1] for r in self.execute(f"PRAGMA table_info({table})").fetchall()}

    def lock_for_init(self):
        pass


def connect(sqlite_path: str):
    if USE_POSTGRES:
        return PgConnection()
    conn = sqlite3.connect(sqlite_path, timeout=15, factory=SqliteConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn
