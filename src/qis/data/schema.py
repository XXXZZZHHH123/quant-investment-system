"""DuckDB schema loader and idempotent DDL helper for L02."""

from __future__ import annotations

from pathlib import Path

import duckdb

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
FUNDAMENTAL_PIT_COLUMNS = (
    "issuer_id, security_id, metric_name, period_start, period_end, accession_no, "
    "value_numeric, unit, currency, fiscal_year, fiscal_period, filing_type, filing_date, "
    "accepted_at, available_at, ingested_at, revision_id"
)
FUNDAMENTAL_SCOPE_SQL = "COALESCE('security:' || security_id, 'issuer')"


def apply_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Apply L02 DDL and migrate the legacy fundamental key on write opens."""
    ddl = SCHEMA_PATH.read_text(encoding="utf-8")
    columns = conn.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_catalog = current_database() AND table_schema = current_schema()
          AND table_name = 'fact_fundamental_pit'
        """
    ).fetchall()
    if not columns or ("security_scope_key",) in columns:
        conn.execute(ddl)
        return

    conn.begin()
    try:
        conn.execute("ALTER TABLE fact_fundamental_pit RENAME TO fact_fundamental_pit_legacy")
        conn.execute(ddl)
        conn.execute(
            f"""
            INSERT INTO fact_fundamental_pit ({FUNDAMENTAL_PIT_COLUMNS}, security_scope_key)
            SELECT {FUNDAMENTAL_PIT_COLUMNS}, {FUNDAMENTAL_SCOPE_SQL}
            FROM fact_fundamental_pit_legacy
            """
        )
        conn.execute("DROP TABLE fact_fundamental_pit_legacy")
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()
