"""L02 DuckDB + Parquet physical storage and snapshot factory."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

import duckdb

from qis.calendar import USMarketCalendar, populate_calendar_table
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.schema import FUNDAMENTAL_PIT_COLUMNS, FUNDAMENTAL_SCOPE_SQL, apply_schema
from qis.data.snapshot import DuckDBDataSnapshot

ALL_TABLES: tuple[str, ...] = (
    "dim_issuer",
    "dim_security",
    "dim_listing",
    "calendar_market_settlement",
    "fact_daily_bar_raw",
    "fact_fundamental_pit",
    "fact_corporate_action",
)

_TABLE_ORDER_BY: dict[str, str] = {
    "dim_issuer": "issuer_id ASC, effective_from ASC, revision_id ASC",
    "dim_security": "security_id ASC, effective_from ASC, revision_id ASC",
    "dim_listing": "listing_id ASC, effective_from ASC, revision_id ASC",
    "calendar_market_settlement": "market ASC, trade_date ASC",
    "fact_daily_bar_raw": "security_id ASC, trade_date ASC, source_id ASC, price_basis ASC",
    "fact_fundamental_pit": (
        "issuer_id ASC, metric_name ASC, period_start ASC, period_end ASC, accession_no ASC, "
        "security_id ASC NULLS FIRST"
    ),
    "fact_corporate_action": "action_id ASC, revision_id ASC",
}


class DuckDBPitStore:
    """Persistent or in-memory L02 DuckDB + Parquet Point-in-Time data store."""

    def __init__(self, db_path: Path | str = ":memory:", *, read_only: bool = False) -> None:
        if str(db_path) != ":memory:":
            resolved = Path(db_path)
            if not read_only:
                resolved.parent.mkdir(parents=True, exist_ok=True)
            target = str(resolved)
        else:
            target = ":memory:"
        if read_only and target == ":memory:":
            raise ValueError("Read-only mode requires an existing DuckDB file.")
        self._conn = duckdb.connect(target, read_only=read_only)
        if not read_only:
            try:
                apply_schema(self._conn)
            except BaseException:
                self._conn.close()
                raise

    def __enter__(self) -> DuckDBPitStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying DuckDB connection."""
        self._conn.close()

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        """Return the underlying DuckDB connection."""
        return self._conn

    @contextmanager
    def write_transaction(self) -> Iterator[None]:
        """Commit a batch together, rolling back all of it on failure."""
        self._conn.execute("BEGIN TRANSACTION")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def _executemany_upsert(self, sql: str, rows: list[tuple[Any, ...]]) -> int:
        if not rows:
            return 0
        self._conn.executemany(sql, rows)
        return len(rows)

    def upsert_issuers(self, records: Sequence[IssuerRecord]) -> int:
        """Idempotently upsert issuer dimension records."""
        rows = [
            (
                rec.issuer_id,
                rec.cik,
                rec.legal_name,
                rec.country_inc,
                rec.sic_code,
                rec.effective_from,
                rec.effective_to,
                rec.available_at,
                rec.source_id,
                rec.revision_id,
            )
            for rec in records
        ]
        return self._executemany_upsert(
            """
            INSERT OR REPLACE INTO dim_issuer (
                issuer_id,
                cik,
                legal_name,
                country_inc,
                sic_code,
                effective_from,
                effective_to,
                available_at,
                source_id,
                revision_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def upsert_securities(self, records: Sequence[SecurityRecord]) -> int:
        """Idempotently upsert security dimension records."""
        rows = [
            (
                rec.security_id,
                rec.issuer_id,
                rec.share_class,
                rec.security_type,
                rec.currency,
                rec.is_common_stock,
                rec.effective_from,
                rec.effective_to,
                rec.available_at,
                rec.source_id,
                rec.revision_id,
            )
            for rec in records
        ]
        return self._executemany_upsert(
            """
            INSERT OR REPLACE INTO dim_security (
                security_id,
                issuer_id,
                share_class,
                security_type,
                currency,
                is_common_stock,
                effective_from,
                effective_to,
                available_at,
                source_id,
                revision_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def upsert_listings(self, records: Sequence[ListingRecord]) -> int:
        """Idempotently upsert listing dimension records."""
        rows = [
            (
                rec.listing_id,
                rec.security_id,
                rec.exchange_mic,
                rec.symbol,
                rec.is_primary_listing,
                rec.trading_status,
                rec.effective_from,
                rec.effective_to,
                rec.available_at,
                rec.source_id,
                rec.revision_id,
            )
            for rec in records
        ]
        return self._executemany_upsert(
            """
            INSERT OR REPLACE INTO dim_listing (
                listing_id,
                security_id,
                exchange_mic,
                symbol,
                is_primary_listing,
                trading_status,
                effective_from,
                effective_to,
                available_at,
                source_id,
                revision_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def upsert_daily_bars(self, records: Sequence[DailyBarRaw]) -> int:
        """Idempotently upsert raw daily bar records."""
        rows = [
            (
                rec.security_id,
                rec.trade_date,
                rec.source_id,
                rec.price_basis,
                rec.open_raw,
                rec.high_raw,
                rec.low_raw,
                rec.close_raw,
                rec.volume_raw,
                rec.volume_scope,
                rec.open_condition_flag,
                rec.close_condition_flag,
                rec.available_at,
                rec.ingested_at,
            )
            for rec in records
        ]
        return self._executemany_upsert(
            """
            INSERT OR REPLACE INTO fact_daily_bar_raw (
                security_id,
                trade_date,
                source_id,
                price_basis,
                open_raw,
                high_raw,
                low_raw,
                close_raw,
                volume_raw,
                volume_scope,
                open_condition_flag,
                close_condition_flag,
                available_at,
                ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def upsert_fundamentals_pit(self, records: Sequence[FundamentalPitRecord]) -> int:
        """Idempotently upsert Point-in-Time fundamental records."""
        rows = [
            (
                rec.issuer_id,
                rec.security_id,
                rec.metric_name,
                rec.period_start,
                rec.period_end,
                rec.accession_no,
                rec.value_numeric,
                rec.unit,
                rec.currency,
                rec.fiscal_year,
                rec.fiscal_period,
                rec.filing_type,
                rec.filing_date,
                rec.accepted_at,
                rec.available_at,
                rec.ingested_at,
                rec.revision_id,
                f"security:{rec.security_id}" if rec.security_id is not None else "issuer",
            )
            for rec in records
        ]
        return self._executemany_upsert(
            f"""
            INSERT OR REPLACE INTO fact_fundamental_pit
                ({FUNDAMENTAL_PIT_COLUMNS}, security_scope_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def upsert_corporate_actions(self, records: Sequence[CorporateActionRecord]) -> int:
        """Idempotently upsert corporate action records."""
        rows = [
            (
                rec.action_id,
                rec.revision_id,
                rec.security_id,
                rec.action_type,
                rec.declared_at,
                rec.ex_date,
                rec.record_date,
                rec.effective_date,
                rec.pay_date,
                rec.cash_amount,
                rec.ratio,
                rec.successor_security_id,
                rec.zero_commission,
                rec.available_at,
                rec.source_id,
            )
            for rec in records
        ]
        return self._executemany_upsert(
            """
            INSERT OR REPLACE INTO fact_corporate_action (
                action_id,
                revision_id,
                security_id,
                action_type,
                declared_at,
                ex_date,
                record_date,
                effective_date,
                pay_date,
                cash_amount,
                ratio,
                successor_security_id,
                zero_commission,
                available_at,
                source_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    def populate_calendar(
        self,
        calendar: USMarketCalendar,
        start_date: date,
        end_date: date,
        market: str = "US",
    ) -> int:
        """Populate `calendar_market_settlement` using the L01 calendar implementation."""
        return populate_calendar_table(
            self._conn,
            calendar,
            start_date,
            end_date,
            market=market,
        )

    def export_parquet(self, snapshot_dir: Path) -> dict[str, Path]:
        """Export all 7 L02 tables deterministically to Parquet files in `snapshot_dir`."""
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        exported: dict[str, Path] = {}
        for table_name in ALL_TABLES:
            parquet_path = snapshot_dir / f"{table_name}.parquet"
            escaped_path = parquet_path.resolve().as_posix().replace("'", "''")
            order_by = _TABLE_ORDER_BY[table_name]
            columns = FUNDAMENTAL_PIT_COLUMNS if table_name == "fact_fundamental_pit" else "*"
            self._conn.execute(
                f"COPY (SELECT {columns} FROM {table_name} ORDER BY {order_by}) "
                f"TO '{escaped_path}' (FORMAT PARQUET)"
            )
            exported[table_name] = parquet_path
        return exported

    def import_parquet(self, snapshot_dir: Path) -> dict[str, int]:
        """Idempotently load Parquet snapshots for existing table files in `snapshot_dir`."""
        imported: dict[str, int] = {}
        for table_name in ALL_TABLES:
            parquet_path = snapshot_dir / f"{table_name}.parquet"
            if not parquet_path.exists():
                continue
            path_str = parquet_path.resolve().as_posix()
            if table_name == "fact_fundamental_pit":
                self._conn.execute(
                    f"""
                    INSERT OR REPLACE INTO fact_fundamental_pit
                        ({FUNDAMENTAL_PIT_COLUMNS}, security_scope_key)
                    SELECT {FUNDAMENTAL_PIT_COLUMNS}, {FUNDAMENTAL_SCOPE_SQL}
                    FROM read_parquet(?)
                    """,
                    [path_str],
                )
            else:
                self._conn.execute(
                    f"INSERT OR REPLACE INTO {table_name} SELECT * FROM read_parquet(?)",
                    [path_str],
                )
            row = self._conn.execute(
                "SELECT COUNT(*) FROM read_parquet(?)",
                [path_str],
            ).fetchone()
            imported[table_name] = int(row[0]) if row is not None else 0
        return imported

    def snapshot(
        self,
        as_of_et: datetime,
        sealed_at_et: datetime | None = None,
    ) -> DuckDBDataSnapshot:
        """Create a strict PIT `DuckDBDataSnapshot` bound to this store's connection."""
        return DuckDBDataSnapshot(self._conn, as_of_et=as_of_et, sealed_at_et=sealed_at_et)
