"""L06 backtest contracts: ledger records, YAML config schema, and engine protocol."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from qis.data.contracts import DataSnapshot, MarketCalendarProtocol
from qis.strategies.s01_value.contracts import TargetPosition

FillSide = Literal["buy", "sell", "merger_in", "merger_out"]


class StrategyConfig(BaseModel):
    """Strategy section of `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    name: str
    version: str
    description: str
    top_n: int


class MarketConfig(BaseModel):
    """Market section of `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    region: str
    timezone: str
    settlement: str
    bar_seal_et: time | None = None

    @field_validator("bar_seal_et")
    @classmethod
    def _validate_bar_seal(cls, value: time | None) -> time | None:
        if value is not None and value.tzinfo is not None:
            raise ValueError("bar_seal_et must be a local market wall time.")
        return value

    def price_cutoff(self, session_close: datetime) -> datetime:
        """Allow same-session market data through the configured evening seal."""
        if self.bar_seal_et is None:
            return session_close
        return max(
            session_close,
            datetime.combine(session_close.date(), self.bar_seal_et, tzinfo=session_close.tzinfo),
        )


class UniverseConfig(BaseModel):
    """Universe section of `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    dedup_tiers: tuple[str, ...]
    min_market_cap_usd: Decimal
    min_adv20_usd: Decimal
    missing_data_policy: str


class FactorsConfig(BaseModel):
    """Factors section of `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    pit_strict: bool
    max_report_staleness_days: int


class BacktestExecutionConfig(BaseModel):
    """Backtest execution section of `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    initial_cash: Decimal
    cost_bps: Decimal
    sensitivity_bps: tuple[Decimal, ...]
    slippage_bps: Decimal
    allow_fractional_shares: bool
    unadjusted_ledger: bool


class BacktestConfig(BaseModel):
    """Frozen experiment configuration parsed from `configs/s01_*.yaml`."""

    model_config = ConfigDict(frozen=True)

    config_version: str
    strategy: StrategyConfig
    market: MarketConfig
    universe: UniverseConfig
    factors: FactorsConfig
    backtest: BacktestExecutionConfig

    @classmethod
    def from_yaml(cls, path: Path) -> BacktestConfig:
        """Load and validate a `BacktestConfig` from a UTF-8 YAML file."""
        raw_text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)
        return cls.model_validate(data)


class FillRecord(BaseModel):
    """Immutable trade or mandatory corporate-action fill record."""

    model_config = ConfigDict(frozen=True)

    trade_date: date
    executed_at: AwareDatetime
    security_id: str
    side: FillSide
    quantity: Decimal
    price_raw: Decimal
    notional: Decimal
    commission: Decimal
    zero_commission: bool = False
    source_action_id: str | None = None


class DividendReceivable(BaseModel):
    """Immutable cash dividend receivable accrued on ex-date until pay-date."""

    model_config = ConfigDict(frozen=True)

    action_id: str
    security_id: str
    ex_date: date
    record_date: date
    pay_date: date
    shares_entitled: Decimal
    amount_per_share: Decimal
    total_amount: Decimal
    currency: str = "USD"
    is_settled: bool = False


class DailyLedgerSnapshot(BaseModel):
    """Immutable end-of-day unadjusted-price ledger balance sheet snapshot."""

    model_config = ConfigDict(frozen=True)

    trade_date: date
    cash_available: Decimal
    dividend_receivable: Decimal
    holdings_market_value: Decimal
    nav: Decimal
    cumulative_pnl_by_security: dict[str, Decimal]
    reconciliation_diff: Decimal
    positions_market_value_by_security: dict[str, Decimal] = Field(default_factory=dict)
    holdings_qty_by_security: dict[str, Decimal] = Field(default_factory=dict)


class BacktestResult(BaseModel):
    """Immutable complete output of a ledger backtest run."""

    model_config = ConfigDict(frozen=True)

    config_version: str
    cost_bps: Decimal
    daily_snapshots: tuple[DailyLedgerSnapshot, ...]
    fills: tuple[FillRecord, ...]
    receivables: tuple[DividendReceivable, ...]
    final_nav: Decimal
    max_reconciliation_diff: Decimal


@runtime_checkable
class LedgerBacktestEngine(Protocol):
    """Protocol for unadjusted-price ledger backtest execution."""

    def run(
        self,
        snapshot: DataSnapshot,
        calendar: MarketCalendarProtocol,
        targets: Sequence[TargetPosition],
        config: BacktestConfig,
        start_date: date,
        end_date: date,
        cost_bps: Decimal | None = None,
    ) -> BacktestResult:
        """Execute an unadjusted-price backtest over `[start_date, end_date]`."""
        ...
