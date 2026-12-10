"""Point-in-time stock filters for the S01 value comparison."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from qis.calendar import USMarketCalendar
from qis.data.contracts import DailyBarRaw, DataSnapshot, FundamentalPitRecord
from qis.factors.s01_ep import METRIC_NET_INCOME, _select_latest_pit
from qis.strategies.s01_value.contracts import TargetPosition

OPERATING_CASH_FLOW_TTM = "operating_cash_flow_ttm"
ZERO = Decimal(0)
GateStatus = Literal["passed", "failed", "missing_data", "unratable"]


class S01FilterConfig(BaseModel):
    """Versioned thresholds and lookback for the two independent gates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config_version: str
    min_operating_cash_flow_usd: Decimal
    technical_lookback_trading_days: int = Field(ge=2)
    min_close_to_sma: Decimal = Field(gt=0)

    @classmethod
    def from_yaml(cls, path: Path) -> S01FilterConfig:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class FilterDecision(BaseModel):
    """Auditable outcome for one candidate and gate."""

    model_config = ConfigDict(frozen=True)

    status: GateStatus
    reason: str
    value: Decimal | None = None


def evaluate_quality(
    snapshot: DataSnapshot,
    candidates: Sequence[TargetPosition],
    cutoff: datetime,
    config: S01FilterConfig,
    max_report_staleness_days: int,
) -> dict[str, FilterDecision]:
    """Require same-period issuer-level TTM cash flow and earnings in USD."""
    records = snapshot.get_fundamentals_pit(
        issuer_ids=tuple(target.issuer_id for target in candidates),
        metric_names=(METRIC_NET_INCOME, OPERATING_CASH_FLOW_TTM),
        as_of_et=cutoff,
    )
    by_metric: dict[tuple[str, str], list[FundamentalPitRecord]] = defaultdict(list)
    for record in records:
        if record.available_at <= cutoff and record.period_end <= cutoff.date():
            by_metric[record.issuer_id, record.metric_name].append(record)

    decisions: dict[str, FilterDecision] = {}
    for target in candidates:
        earnings = _select_latest_pit(by_metric[target.issuer_id, METRIC_NET_INCOME])
        cash_flow = _select_latest_pit(
            [
                record
                for record in by_metric[target.issuer_id, OPERATING_CASH_FLOW_TTM]
                if earnings is not None
                and record.security_id is None
                and record.period_start == earnings.period_start
                and record.period_end == earnings.period_end
            ]
        )
        if cash_flow is None or cash_flow.value_numeric is None:
            decision = FilterDecision(status="missing_data", reason="missing_same_period_cash_flow")
        elif cash_flow.unit != "USD" or cash_flow.currency != "USD":
            decision = FilterDecision(status="unratable", reason="cash_flow_not_in_usd")
        elif (cutoff.date() - cash_flow.period_end).days > max_report_staleness_days:
            decision = FilterDecision(status="unratable", reason="stale_cash_flow")
        elif cash_flow.value_numeric <= config.min_operating_cash_flow_usd:
            decision = FilterDecision(
                status="failed",
                reason="cash_flow_at_or_below_threshold",
                value=cash_flow.value_numeric,
            )
        else:
            decision = FilterDecision(
                status="passed", reason="cash_flow_above_threshold", value=cash_flow.value_numeric
            )
        decisions[target.security_id] = decision
    return decisions


def evaluate_technical(
    snapshot: DataSnapshot,
    calendar: USMarketCalendar,
    candidates: Sequence[TargetPosition],
    cutoff: datetime,
    config: S01FilterConfig,
    *,
    price_cutoff: datetime | None = None,
) -> dict[str, FilterDecision]:
    """Compare the last close with a split-normalized, contiguous close average."""
    if not candidates:
        return {}

    bar_as_of = cutoff if price_cutoff is None else price_cutoff
    if bar_as_of.date() != cutoff.date():
        raise ValueError("Price and signal cutoffs must be in the same session.")
    days = [cutoff.date()]
    for _ in range(config.technical_lookback_trading_days - 1):
        days.append(calendar.previous_trading_day(days[-1]))
    days.reverse()
    trading_days = set(days)
    securities = tuple(target.security_id for target in candidates)
    bars: dict[str, dict[date, DailyBarRaw]] = defaultdict(dict)
    for bar in snapshot.get_daily_bars(securities, days[0], days[-1], bar_as_of):
        if bar.trade_date not in trading_days or bar.available_at > bar_as_of:
            continue
        prev = bars[bar.security_id].get(bar.trade_date)
        if prev is None or (bar.available_at, bar.source_id) > (prev.available_at, prev.source_id):
            bars[bar.security_id][bar.trade_date] = bar

    splits: dict[str, list[tuple[date, Decimal]]] = defaultdict(list)
    invalid_splits: set[str] = set()
    for action in snapshot.get_corporate_actions(securities, days[0], days[-1], cutoff):
        effective = action.effective_date
        if (
            action.action_type != "stock_split"
            or action.available_at > cutoff
            or effective is None
            or not days[0] < effective <= days[-1]
        ):
            continue
        if action.ratio is None or action.ratio <= ZERO:
            invalid_splits.add(action.security_id)
        else:
            splits[action.security_id].append((effective, action.ratio))

    decisions: dict[str, FilterDecision] = {}
    for security in securities:
        if security in invalid_splits:
            decisions[security] = FilterDecision(status="unratable", reason="invalid_split_ratio")
            continue
        closes: list[Decimal] = []
        for day in days:
            daily_bar = bars[security].get(day)
            if daily_bar is None or daily_bar.close_raw is None or daily_bar.close_raw <= ZERO:
                break
            price = daily_bar.close_raw
            for effective, ratio in sorted(splits[security]):
                if day < effective:
                    price /= ratio
            closes.append(price)
        if len(closes) != len(days):
            decisions[security] = FilterDecision(
                status="missing_data", reason="incomplete_trading_day_window"
            )
            continue
        sma = sum(closes, ZERO) / len(days)
        value = closes[-1] / sma
        passed = value >= config.min_close_to_sma
        decisions[security] = FilterDecision(
            status="passed" if passed else "failed",
            reason="close_to_sma_at_or_above_threshold"
            if passed
            else "close_to_sma_below_threshold",
            value=value,
        )
    return decisions
