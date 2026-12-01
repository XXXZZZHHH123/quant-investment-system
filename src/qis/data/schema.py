"""DuckDB schema loader and idempotent DDL helper for L02."""

from __future__ import annotations

from pathlib import Path

import duckdb

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def apply_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Apply the L02 7-table DuckDB DDL idempotently to an open connection."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.execute(ddl)
