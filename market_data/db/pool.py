from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from schemas import PostgresConfig


def build_conninfo(cfg: PostgresConfig) -> str:
    return make_conninfo(
        host=cfg.host,
        port=cfg.port,
        dbname=cfg.database,
        user=cfg.username,
        password=cfg.password,
    )


class DatabasePool:
    def __init__(self, config: PostgresConfig) -> None:
        self._config = config
        self._conninfo = build_conninfo(config)
        self._pool: ConnectionPool[psycopg.Connection[dict[str, Any]]] | None = None
        self._lock = threading.Lock()

    def open(self) -> None:
        with self._lock:
            if self._pool is not None:
                return
            self._pool = ConnectionPool(
                conninfo=self._conninfo,
                min_size=self._config.pool_min,
                max_size=self._config.pool_max,
                kwargs={"row_factory": dict_row},
                open=True,
            )

    def close(self) -> None:
        with self._lock:
            if self._pool is not None:
                self._pool.close()
                self._pool = None

    def __enter__(self) -> DatabasePool:
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def pool(self) -> ConnectionPool[psycopg.Connection[dict[str, Any]]]:
        if self._pool is None:
            self.open()
        assert self._pool is not None
        return self._pool

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self.pool.connection() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self.pool.connection() as conn:
            with conn.transaction():
                yield conn
