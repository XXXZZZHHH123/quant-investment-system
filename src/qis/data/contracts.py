"""Shared L02 data contracts: immutable Pydantic v2 records and PIT snapshot protocols."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel, ConfigDict


class IssuerRecord(BaseModel):
    """Immutable issuer dimension record (`dim_issuer`)."""

    model_config = ConfigDict(frozen=True)

    issuer_id: str
    cik: str | None = None
    legal_name: str
    country_inc: str | None = None
    sic_code: str | None = None
    effective_from: date
    effective_to: date | None = None
    available_at: AwareDatetime
    source_id: str
    revision_id: int = 1


class SecurityRecord(BaseModel):
    """Immutable security dimension record (`dim_security`)."""

    model_config = ConfigDict(frozen=True)

    security_id: str
    issuer_id: str
    share_class: str | None = None
    security_type: str
    currency: str = "USD"
    is_common_stock: bool
    effective_from: date
    effective_to: date | None = None
    available_at: AwareDatetime
    source_id: str
    revision_id: int = 1


class ListingRecord(BaseModel):
    """Immutable listing dimension record (`dim_listing`)."""

    model_config = ConfigDict(frozen=True)

    listing_id: str
    security_id: str
    exchange_mic: str
    symbol: str
    is_primary_listing: bool
    trading_status: str
    effective_from: date
    effective_to: date | None = None
    available_at: AwareDatetime
    source_id: str
    revision_id: int = 1


class DailyBarRaw(BaseModel):
    """Immutable unadjusted daily bar record (`fact_daily_bar_raw`)."""

    model_config = ConfigDict(frozen=True)

    security_id: str
    trade_date: date
    source_id: str
    price_basis: str = "unadjusted"
    open_raw: Decimal | None = None
    high_raw: Decimal | None = None
    low_raw: Decimal | None = None
    close_raw: Decimal | None = None
    volume_raw: int | None = None
    volume_scope: str | None = None
    open_condition_flag: str | None = None
    close_condition_flag: str | None = None
    available_at: AwareDatetime
    ingested_at: AwareDatetime


class FundamentalPitRecord(BaseModel):
    """Immutable Point-in-Time fundamental record (`fact_fundamental_pit`)."""

    model_config = ConfigDict(frozen=True)

    issuer_id: str
    security_id: str | None = None
    metric_name: str
    period_start: date
    period_end: date
    accession_no: str
    value_numeric: Decimal | None = None
    unit: str
    currency: str | None = None
    fiscal_year: int | None = None
    fiscal_period: str | None = None
    filing_type: str
    filing_date: date | None = None
    accepted_at: AwareDatetime | None = None
    available_at: AwareDatetime
    ingested_at: AwareDatetime
    revision_id: int = 1


class CorporateActionRecord(BaseModel):
    """Immutable corporate action record (`fact_corporate_action`)."""

    model_config = ConfigDict(frozen=True)

    action_id: str
    revision_id: int = 1
    security_id: str
    action_type: str
    declared_at: AwareDatetime | None = None
    ex_date: date | None = None
    record_date: date | None = None
    effective_date: date | None = None
    pay_date: date | None = None
    cash_amount: Decimal | None = None
    ratio: Decimal | None = None
    successor_security_id: str | None = None
    zero_commission: bool = False
    available_at: AwareDatetime
    source_id: str


@runtime_checkable
class MarketCalendarProtocol(Protocol):
    """Structural protocol decoupling L02/L06 from L01 (`src/qis/calendar/`) implementation."""

    def is_trading_day(self, trade_date: date, market: str = "US") -> bool:
        """Return True if `trade_date` is a market trading day."""
        ...

    def is_settlement_day(self, check_date: date, market: str = "US") -> bool:
        """Return True if `check_date` is a securities settlement day."""
        ...

    def is_early_close(self, trade_date: date, market: str = "US") -> bool:
        """Return True if `trade_date` has an early market close."""
        ...

    def market_close_et(self, trade_date: date, market: str = "US") -> datetime:
        """Return the timezone-aware America/New_York close timestamp for `trade_date`."""
        ...

    def next_trading_day(self, trade_date: date, market: str = "US") -> date:
        """Return the next trading day strictly after `trade_date`."""
        ...

    def settlement_date(self, trade_date: date, t_plus: int = 1, market: str = "US") -> date:
        """Return the settlement date `t_plus` settlement days after `trade_date`."""
        ...


@runtime_checkable
class DataSnapshot(Protocol):
    """Point-in-Time (PIT) data snapshot protocol pinned to `as_of_et`."""

    @property
    def as_of_et(self) -> datetime:
        """Frozen PIT evaluation timestamp in America/New_York."""
        ...

    @property
    def sealed_at_et(self) -> datetime | None:
        """Optional snapshot seal timestamp in America/New_York."""
        ...

    def get_active_listings(self, as_of_et: datetime) -> Sequence[ListingRecord]:
        """Return active listings known at or before `as_of_et`."""
        ...

    def get_daily_bars(
        self,
        security_ids: Sequence[str],
        start_date: date,
        end_date: date,
        as_of_et: datetime,
    ) -> Sequence[DailyBarRaw]:
        """Return unadjusted daily bars for `security_ids` in the date range <= `as_of_et`."""
        ...

    def get_fundamentals_pit(
        self,
        issuer_ids: Sequence[str],
        metric_names: Sequence[str],
        as_of_et: datetime,
    ) -> Sequence[FundamentalPitRecord]:
        """Return PIT fundamental records with `available_at <= as_of_et`."""
        ...

    def get_corporate_actions(
        self,
        security_ids: Sequence[str],
        start_date: date,
        end_date: date,
        as_of_et: datetime,
    ) -> Sequence[CorporateActionRecord]:
        """Return corporate actions known at or before `as_of_et` within the date window."""
        ...
