"""Strict Point-in-Time (PIT) DuckDB query snapshot implementing `DataSnapshot`."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import duckdb

from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)

NY_TZ = ZoneInfo("America/New_York")


def _ensure_ny_aware(dt: datetime, field_name: str) -> datetime:
    """Validate that `dt` is timezone-aware and convert it to `America/New_York`."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware, got naive datetime: {dt!r}")
    return dt.astimezone(NY_TZ)


def _to_ny_required(value: object, field_name: str) -> datetime:
    """Validate a required DB timestamp value and normalize to `America/New_York`."""
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime, got {type(value).__name__}")
    return _ensure_ny_aware(value, field_name)


def _to_ny_optional(value: object, field_name: str) -> datetime | None:
    """Normalize an optional DB timestamp value to `America/New_York`."""
    if value is None:
        return None
    return _to_ny_required(value, field_name)


def _to_decimal_optional(value: object, field_name: str) -> Decimal | None:
    """Ensure a numeric DB column is preserved as exact `Decimal` without float loss."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, str)):
        return Decimal(value)
    raise TypeError(f"{field_name} expected Decimal | None, got {type(value).__name__}")


def _dedup_ids(values: Sequence[str]) -> tuple[str, ...]:
    """Deduplicate string identifiers while preserving caller order."""
    return tuple(dict.fromkeys(values))


def _in_placeholders(count: int) -> str:
    """Return a SQL IN-list placeholder string like '?, ?, ?'."""
    return ", ".join("?" for _ in range(count))


class DuckDBDataSnapshot:
    """Immutable-cutoff Point-in-Time (PIT) query view over an L02 DuckDB connection."""

    def __init__(
        self,
        conn: duckdb.DuckDBPyConnection,
        as_of_et: datetime,
        sealed_at_et: datetime | None = None,
    ) -> None:
        self._conn = conn
        self._as_of_et = _ensure_ny_aware(as_of_et, "as_of_et")
        self._sealed_at_et = (
            _ensure_ny_aware(sealed_at_et, "sealed_at_et") if sealed_at_et is not None else None
        )

    @property
    def as_of_et(self) -> datetime:
        """Frozen PIT evaluation timestamp in America/New_York."""
        return self._as_of_et

    @property
    def sealed_at_et(self) -> datetime | None:
        """Optional snapshot seal timestamp in America/New_York."""
        return self._sealed_at_et

    def _effective_cutoff(self, query_as_of_et: datetime) -> datetime:
        """Clamp `query_as_of_et` against snapshot `as_of_et` and `sealed_at_et`."""
        query_ny = _ensure_ny_aware(query_as_of_et, "as_of_et")
        cutoff = min(query_ny, self._as_of_et)
        if self._sealed_at_et is not None:
            cutoff = min(cutoff, self._sealed_at_et)
        return cutoff

    def get_active_listings(self, as_of_et: datetime) -> tuple[ListingRecord, ...]:
        """Return active listings known at or before the effective PIT cutoff."""
        cutoff = self._effective_cutoff(as_of_et)
        as_of_date = cutoff.date()
        rows = self._conn.execute(
            """
            WITH ranked AS (
                SELECT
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
                    revision_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY listing_id
                        ORDER BY effective_from DESC, revision_id DESC, available_at DESC
                    ) AS rn
                FROM dim_listing
                WHERE available_at <= ?
                  AND effective_from <= ?
            )
            SELECT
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
            FROM ranked
            WHERE rn = 1
              AND (effective_to IS NULL OR effective_to >= ?)
              AND trading_status = 'active'
            ORDER BY listing_id ASC
            """,
            [cutoff, as_of_date, as_of_date],
        ).fetchall()
        return tuple(
            ListingRecord(
                listing_id=row[0],
                security_id=row[1],
                exchange_mic=row[2],
                symbol=row[3],
                is_primary_listing=bool(row[4]),
                trading_status=row[5],
                effective_from=row[6],
                effective_to=row[7],
                available_at=_to_ny_required(row[8], "available_at"),
                source_id=row[9],
                revision_id=int(row[10]),
            )
            for row in rows
        )

    def get_issuers(
        self,
        issuer_ids: Sequence[str],
        as_of_et: datetime,
    ) -> tuple[IssuerRecord, ...]:
        """Return latest PIT issuer records for `issuer_ids` as of `as_of_et`."""
        cutoff = self._effective_cutoff(as_of_et)
        as_of_date = cutoff.date()
        unique_ids = _dedup_ids(issuer_ids)
        if not unique_ids:
            return ()
        placeholders = _in_placeholders(len(unique_ids))
        rows = self._conn.execute(
            f"""
            WITH ranked AS (
                SELECT
                    issuer_id,
                    cik,
                    legal_name,
                    country_inc,
                    sic_code,
                    effective_from,
                    effective_to,
                    available_at,
                    source_id,
                    revision_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY issuer_id
                        ORDER BY effective_from DESC, revision_id DESC, available_at DESC
                    ) AS rn
                FROM dim_issuer
                WHERE available_at <= ?
                  AND effective_from <= ?
                  AND issuer_id IN ({placeholders})
            )
            SELECT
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
            FROM ranked
            WHERE rn = 1
              AND (effective_to IS NULL OR effective_to >= ?)
            ORDER BY issuer_id ASC
            """,
            [cutoff, as_of_date, *unique_ids, as_of_date],
        ).fetchall()
        return tuple(
            IssuerRecord(
                issuer_id=row[0],
                cik=row[1],
                legal_name=row[2],
                country_inc=row[3],
                sic_code=row[4],
                effective_from=row[5],
                effective_to=row[6],
                available_at=_to_ny_required(row[7], "available_at"),
                source_id=row[8],
                revision_id=int(row[9]),
            )
            for row in rows
        )

    def get_securities(
        self,
        security_ids: Sequence[str],
        as_of_et: datetime,
    ) -> tuple[SecurityRecord, ...]:
        """Return latest PIT security records for `security_ids` as of `as_of_et`."""
        cutoff = self._effective_cutoff(as_of_et)
        as_of_date = cutoff.date()
        unique_ids = _dedup_ids(security_ids)
        if not unique_ids:
            return ()
        placeholders = _in_placeholders(len(unique_ids))
        rows = self._conn.execute(
            f"""
            WITH ranked AS (
                SELECT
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
                    revision_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY security_id
                        ORDER BY effective_from DESC, revision_id DESC, available_at DESC
                    ) AS rn
                FROM dim_security
                WHERE available_at <= ?
                  AND effective_from <= ?
                  AND security_id IN ({placeholders})
            )
            SELECT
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
            FROM ranked
            WHERE rn = 1
              AND (effective_to IS NULL OR effective_to >= ?)
            ORDER BY security_id ASC
            """,
            [cutoff, as_of_date, *unique_ids, as_of_date],
        ).fetchall()
        return tuple(
            SecurityRecord(
                security_id=row[0],
                issuer_id=row[1],
                share_class=row[2],
                security_type=row[3],
                currency=row[4],
                is_common_stock=bool(row[5]),
                effective_from=row[6],
                effective_to=row[7],
                available_at=_to_ny_required(row[8], "available_at"),
                source_id=row[9],
                revision_id=int(row[10]),
            )
            for row in rows
        )

    def get_daily_bars(
        self,
        security_ids: Sequence[str],
        start_date: date,
        end_date: date,
        as_of_et: datetime,
    ) -> tuple[DailyBarRaw, ...]:
        """Return unadjusted daily bars in `[start_date, end_date]` known <= cutoff."""
        cutoff = self._effective_cutoff(as_of_et)
        unique_ids = _dedup_ids(security_ids)
        if not unique_ids or start_date > end_date:
            return ()
        placeholders = _in_placeholders(len(unique_ids))
        rows = self._conn.execute(
            f"""
            SELECT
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
            FROM fact_daily_bar_raw
            WHERE available_at <= ?
              AND price_basis = 'unadjusted'
              AND trade_date BETWEEN ? AND ?
              AND security_id IN ({placeholders})
            ORDER BY security_id ASC, trade_date ASC, source_id ASC
            """,
            [cutoff, start_date, end_date, *unique_ids],
        ).fetchall()
        return tuple(
            DailyBarRaw(
                security_id=row[0],
                trade_date=row[1],
                source_id=row[2],
                price_basis=row[3],
                open_raw=_to_decimal_optional(row[4], "open_raw"),
                high_raw=_to_decimal_optional(row[5], "high_raw"),
                low_raw=_to_decimal_optional(row[6], "low_raw"),
                close_raw=_to_decimal_optional(row[7], "close_raw"),
                volume_raw=int(row[8]) if row[8] is not None else None,
                volume_scope=row[9],
                open_condition_flag=row[10],
                close_condition_flag=row[11],
                available_at=_to_ny_required(row[12], "available_at"),
                ingested_at=_to_ny_required(row[13], "ingested_at"),
            )
            for row in rows
        )

    def get_fundamentals_pit(
        self,
        issuer_ids: Sequence[str],
        metric_names: Sequence[str],
        as_of_et: datetime,
    ) -> tuple[FundamentalPitRecord, ...]:
        """Return PIT fundamental records with `available_at <= effective_cutoff`."""
        cutoff = self._effective_cutoff(as_of_et)
        unique_issuers = _dedup_ids(issuer_ids)
        unique_metrics = _dedup_ids(metric_names)
        if not unique_issuers or not unique_metrics:
            return ()
        issuer_placeholders = _in_placeholders(len(unique_issuers))
        metric_placeholders = _in_placeholders(len(unique_metrics))
        rows = self._conn.execute(
            f"""
            SELECT
                issuer_id,
                security_id,
                metric_name,
                period_start,
                period_end,
                accession_no,
                value_numeric,
                unit,
                currency,
                fiscal_year,
                fiscal_period,
                filing_type,
                filing_date,
                accepted_at,
                available_at,
                ingested_at,
                revision_id
            FROM fact_fundamental_pit
            WHERE available_at <= ?
              AND issuer_id IN ({issuer_placeholders})
              AND metric_name IN ({metric_placeholders})
            ORDER BY
                issuer_id ASC,
                metric_name ASC,
                period_end ASC,
                available_at ASC,
                accession_no ASC,
                period_start ASC,
                security_id ASC NULLS FIRST
            """,
            [cutoff, *unique_issuers, *unique_metrics],
        ).fetchall()
        return tuple(
            FundamentalPitRecord(
                issuer_id=row[0],
                security_id=row[1],
                metric_name=row[2],
                period_start=row[3],
                period_end=row[4],
                accession_no=row[5],
                value_numeric=_to_decimal_optional(row[6], "value_numeric"),
                unit=row[7],
                currency=row[8],
                fiscal_year=int(row[9]) if row[9] is not None else None,
                fiscal_period=row[10],
                filing_type=row[11],
                filing_date=row[12],
                accepted_at=_to_ny_optional(row[13], "accepted_at"),
                available_at=_to_ny_required(row[14], "available_at"),
                ingested_at=_to_ny_required(row[15], "ingested_at"),
                revision_id=int(row[16]),
            )
            for row in rows
        )

    def get_corporate_actions(
        self,
        security_ids: Sequence[str],
        start_date: date,
        end_date: date,
        as_of_et: datetime,
    ) -> tuple[CorporateActionRecord, ...]:
        """Return latest-revision corporate actions <= cutoff in `[start_date, end_date]`."""
        cutoff = self._effective_cutoff(as_of_et)
        unique_ids = _dedup_ids(security_ids)
        if not unique_ids or start_date > end_date:
            return ()
        placeholders = _in_placeholders(len(unique_ids))
        rows = self._conn.execute(
            f"""
            WITH ranked AS (
                SELECT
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
                    source_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY action_id
                        ORDER BY revision_id DESC, available_at DESC
                    ) AS rn
                FROM fact_corporate_action
                WHERE available_at <= ?
            )
            SELECT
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
            FROM ranked
            WHERE rn = 1
              AND security_id IN ({placeholders})
              AND (
                  ex_date BETWEEN ? AND ?
                  OR effective_date BETWEEN ? AND ?
                  OR pay_date BETWEEN ? AND ?
                  OR record_date BETWEEN ? AND ?
              )
            ORDER BY COALESCE(effective_date, ex_date, pay_date, record_date) ASC, action_id ASC
            """,
            [
                cutoff,
                *unique_ids,
                start_date,
                end_date,
                start_date,
                end_date,
                start_date,
                end_date,
                start_date,
                end_date,
            ],
        ).fetchall()
        return tuple(
            CorporateActionRecord(
                action_id=row[0],
                revision_id=int(row[1]),
                security_id=row[2],
                action_type=row[3],
                declared_at=_to_ny_optional(row[4], "declared_at"),
                ex_date=row[5],
                record_date=row[6],
                effective_date=row[7],
                pay_date=row[8],
                cash_amount=_to_decimal_optional(row[9], "cash_amount"),
                ratio=_to_decimal_optional(row[10], "ratio"),
                successor_security_id=row[11],
                zero_commission=bool(row[12]),
                available_at=_to_ny_required(row[13], "available_at"),
                source_id=row[14],
            )
            for row in rows
        )
