from collections.abc import Iterator

from psycopg import Connection
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.core.config import get_settings

_pool: ConnectionPool | None = None


def _conninfo() -> str:
    s = get_settings()
    # make_conninfo quotes each value, so special characters in the password are safe.
    return make_conninfo(
        host=s.database_host,
        port=s.database_port,
        dbname=s.database_name,
        user=s.database_user,
        password=s.database_password,
        sslmode=s.database_sslmode,
        connect_timeout=15,
    )


def open_pool() -> None:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            _conninfo(),
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row},
            open=True,
        )


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_connection() -> Iterator[Connection]:
    """FastAPI dependency: one pooled connection per request, committed on success."""
    if _pool is None:
        open_pool()
    assert _pool is not None
    with _pool.connection() as conn:
        yield conn
