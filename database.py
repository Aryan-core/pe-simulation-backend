"""
Database access with connection pooling.

The Supabase instance is remote (ap-southeast-1), so a fresh TCP+TLS+auth
handshake per request costs the better part of a second. We keep a pool of warm
connections and hand them out instead, which removes that cost from every
request after the first.

get_connection() returns a pooled connection wrapped so that .close() returns it
to the pool rather than actually closing it — existing call sites keep working
unchanged.
"""

import os
import threading
import psycopg2
from psycopg2 import pool as pgpool
from dotenv import load_dotenv

load_dotenv()

_POOL = None
_LOCK = threading.Lock()

MIN_CONN = 1
MAX_CONN = 12


def _dsn():
    return os.getenv("DATABASE_URL")


def _get_pool():
    global _POOL
    if _POOL is None:
        with _LOCK:
            if _POOL is None:
                _POOL = pgpool.ThreadedConnectionPool(
                    MIN_CONN, MAX_CONN, dsn=_dsn(), sslmode="require",
                    # keep sockets alive so idle connections aren't silently dropped
                    keepalives=1, keepalives_idle=30,
                    keepalives_interval=10, keepalives_count=3,
                )
    return _POOL


class PooledConnection:
    """Proxy that returns the connection to the pool on .close()."""

    __slots__ = ("_conn", "_pool", "_closed")

    def __init__(self, conn, pool_):
        self._conn = conn
        self._pool = pool_
        self._closed = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            # roll back anything uncommitted so the next borrower gets a clean slate
            if self._conn.closed == 0 and self._conn.status != psycopg2.extensions.STATUS_READY:
                self._conn.rollback()
        except Exception:
            pass
        try:
            self._pool.putconn(self._conn, close=(self._conn.closed != 0))
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass

    def __enter__(self):
        return self._conn.__enter__()

    def __exit__(self, *a):
        return self._conn.__exit__(*a)


def get_connection():
    p = _get_pool()
    conn = p.getconn()
    # If a pooled socket died (server restart, idle timeout), swap in a fresh one.
    try:
        if conn.closed != 0:
            p.putconn(conn, close=True)
            conn = p.getconn()
        else:
            with conn.cursor() as c:
                c.execute("SELECT 1")
            conn.rollback()
    except Exception:
        try:
            p.putconn(conn, close=True)
        except Exception:
            pass
        conn = p.getconn()
    return PooledConnection(conn, p)


def close_pool():
    global _POOL
    if _POOL is not None:
        try:
            _POOL.closeall()
        finally:
            _POOL = None
