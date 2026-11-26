"""Thread-safe SQLite access layer (ARCHITECTURE.md §2.4 — DatabaseManager).

A single shared ``sqlite3`` connection is guarded by a re-entrant lock so that
FastAPI's thread pool can serve many concurrent requests (NFR-05: 50 concurrent
check-ins / votes) without ``database is locked`` errors.  Using one connection
also lets the automated test-suite run against an isolated ``:memory:``
database, as required by TESTING_STRATEGY.md §2.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Sequence

from database.schema import SCHEMA_STATEMENTS

Params = Sequence[Any]


class DatabaseManager:
    """Initializes the schema and executes parameterized SQL safely."""

    def __init__(self, db_path: str = "classroom_assistant.db") -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            db_path,
            check_same_thread=False,  # shared across FastAPI worker threads (guarded by _lock)
            timeout=30,
            isolation_level=None,  # autocommit; explicit BEGIN for multi-statement transactions
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA foreign_keys = ON")
            if db_path != ":memory:":
                self._connection.execute("PRAGMA journal_mode = WAL")

    # ------------------------------------------------------------------ schema
    def init_db(self) -> None:
        """Create all 7 tables if they do not exist yet."""
        with self._lock:
            for statement in SCHEMA_STATEMENTS:
                self._connection.execute(statement)

    # ----------------------------------------------------------------- queries
    def execute_query(self, query: str, params: Params = ()) -> list[dict[str, Any]]:
        """Run a read-only query and return the rows as plain dictionaries."""
        with self._lock:
            cursor = self._connection.execute(query, tuple(params))
            return [dict(row) for row in cursor.fetchall()]

    def execute_write(self, query: str, params: Params = ()) -> int:
        """Run a single INSERT/UPDATE/DELETE.

        Returns the new row id for INSERT statements, otherwise the number of
        affected rows.  ``sqlite3.IntegrityError`` (e.g. UNIQUE violations) is
        propagated so services can translate it into domain errors.
        """
        with self._lock:
            cursor = self._connection.execute(query, tuple(params))
            if query.lstrip().upper().startswith("INSERT"):
                return int(cursor.lastrowid)
            return int(cursor.rowcount)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Context manager for an atomic unit of work whose later statements
        depend on earlier results (e.g. a poll's id for its options).
        Commits on success, rolls back on any exception."""
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise

    def execute_transaction(self, statements: Iterable[tuple[str, Params]]) -> list[int]:
        """Run several write statements atomically (all-or-nothing).

        Used where a domain rule spans multiple rows, e.g. recording a poll
        vote and incrementing the option counter together.  Returns, per
        statement, the inserted row id (INSERT) or affected row count.
        """
        results: list[int] = []
        with self.transaction() as connection:
            for query, params in statements:
                cursor = connection.execute(query, tuple(params))
                if query.lstrip().upper().startswith("INSERT"):
                    results.append(int(cursor.lastrowid))
                else:
                    results.append(int(cursor.rowcount))
        return results

    def close(self) -> None:
        with self._lock:
            self._connection.close()
