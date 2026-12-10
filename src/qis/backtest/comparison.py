"""Compare independent S01 quality and technical filters on the same candidates."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from qis.backtest.contracts import BacktestConfig, BacktestResult
from qis.backtest.engine import UnadjustedLedgerEngine
from qis.backtest.runner import _compute_rebalance_execution_dates, _format_bps_key
from qis.calendar import USMarketCalendar
from qis.data.contracts import DataSnapshot
from qis.factors import S01EpFactorEngine
from qis.strategies.s01_value import S01TargetGenerator
from qis.strategies.s01_value.contracts import TargetPosition
from qis.strategies.s01_value.filters import (
    FilterDecision,
    S01FilterConfig,
    evaluate_quality,
    evaluate_technical,
)
from qis.universe import ThreeTierUniverseBuilder

ZERO = Decimal(0)
ONE = Decimal(1)

# (name, require quality, require technical)
_VARIANTS = (
    ("value", False, False),
    ("value_quality", True, False),
    ("value_technical", False, True),
    ("value_quality_technical", True, True),
)


class CandidateAudit(BaseModel):
    model_config = ConfigDict(frozen=True)

    issuer_id: str
    security_id: str
    ep: Decimal
    quality: FilterDecision
    technical: FilterDecision


class RebalanceAudit(BaseModel):
    model_config = ConfigDict(frozen=True)

    signal_cutoff: datetime
    price_cutoff: datetime
    execution_date: date
    excluded_before_ranking: dict[str, str]
    candidates: tuple[CandidateAudit, ...]
    selected_by_variant: dict[str, tuple[str, ...]]


class ComparisonMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    final_nav: Decimal
    total_return: Decimal
    max_drawdown: Decimal
    gross_turnover: Decimal
    trade_fills: int
    max_reconciliation_diff: Decimal


class FilterComparisonReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    base_config_version: str
    filter_config: S01FilterConfig
    start_date: date
    end_date: date
    rebalances: tuple[RebalanceAudit, ...]
    variants: dict[str, dict[str, ComparisonMetrics]]


def _metrics(result: BacktestResult, initial_nav: Decimal) -> ComparisonMetrics:
    """Measure close-to-close drawdown and cumulative gross turnover.

    Turnover sums buy and sell notionals divided by pre-trade prior close NAV,
    or starting cash on the first session. Mandatory conversions are excluded.
    """
    previous_nav: dict[date, Decimal] = {}
    peak = nav = initial_nav
    max_drawdown = ZERO
    for day in result.daily_snapshots:
        previous_nav[day.trade_date] = nav
        nav = day.nav
        peak = max(peak, nav)
        max_drawdown = max(max_drawdown, (peak - nav) / peak)

    trades = [fill for fill in result.fills if fill.side in ("buy", "sell")]
    turnover = sum(
        (fill.notional / previous_nav[fill.trade_date] for fill in trades),
        ZERO,
    )
    return ComparisonMetrics(
        final_nav=result.final_nav,
        total_return=result.final_nav / initial_nav - ONE,
        max_drawdown=max_drawdown,
        gross_turnover=turnover,
        trade_fills=len(trades),
        max_reconciliation_diff=result.max_reconciliation_diff,
    )


def _size_targets(
    candidates_by_date: dict[date, tuple[TargetPosition, ...]],
) -> Callable[[date, Decimal], tuple[TargetPosition, ...]]:
    def size(execution_date: date, sizing_nav: Decimal) -> tuple[TargetPosition, ...]:
        return tuple(
            candidate.model_copy(
                update={
                    "frozen_target_qty": (
                        sizing_nav * candidate.target_weight / candidate.ref_close_raw
                    )
                }
            )
            for candidate in candidates_by_date[execution_date]
        )

    return size


def run_s01_filter_comparison(
    snapshot: DataSnapshot,
    calendar: USMarketCalendar,
    config: BacktestConfig,
    filters: S01FilterConfig,
    start_date: date,
    end_date: date,
) -> FilterComparisonReport:
    """Run four long-only variants across the same dates, costs and data snapshot.

    Rank positive E/P once. When a gate rejects a top-N candidate, that
    variant leaves its slot in cash without promoting a lower-ranked stock.
    """
    if config.strategy.version != "v01_baseline":
        raise ValueError("Filter comparison requires the S01 v01_baseline config.")
    if config.backtest.initial_cash <= ZERO:
        raise ValueError("Filter comparison requires positive initial cash.")
    rebalance_dates = _compute_rebalance_execution_dates(calendar, start_date, end_date)
    universe_builder = ThreeTierUniverseBuilder()
    factor_engine = S01EpFactorEngine()
    target_generator = S01TargetGenerator()
    target_books: dict[str, dict[date, tuple[TargetPosition, ...]]] = {
        name: {} for name, _, _ in _VARIANTS
    }
    audits: list[RebalanceAudit] = []

    for execution_date in rebalance_dates:
        cutoff = calendar.market_close_et(calendar.previous_trading_day(execution_date))
        universe = universe_builder.build_universe(snapshot, cutoff)
        price_cutoff = config.market.price_cutoff(cutoff)
        scores = factor_engine.compute_s01_ep(
            snapshot, universe, cutoff, as_of_price_et=price_cutoff
        )
        ep_by_security: dict[str, Decimal] = {}
        excluded: dict[str, str] = {}
        for score in scores:
            if score.status != "valid" or score.value is None:
                excluded[score.security_id] = score.reason or score.status
            elif score.value <= ZERO:
                excluded[score.security_id] = "non_positive_ep"
            else:
                ep_by_security[score.security_id] = score.value

        candidates = target_generator.generate_targets(
            snapshot,
            universe,
            tuple(score for score in scores if score.security_id in ep_by_security),
            cutoff,
            ONE,
            config.strategy.top_n,
            as_of_price_et=price_cutoff,
        )
        quality = evaluate_quality(
            snapshot, candidates, cutoff, filters, config.factors.max_report_staleness_days
        )
        technical = evaluate_technical(
            snapshot, calendar, candidates, cutoff, filters, price_cutoff=price_cutoff
        )
        selected: dict[str, tuple[str, ...]] = {}
        for name, require_quality, require_technical in _VARIANTS:
            targets = tuple(
                candidate
                for candidate in candidates
                if (not require_quality or quality[candidate.security_id].status == "passed")
                and (not require_technical or technical[candidate.security_id].status == "passed")
            )
            target_books[name][execution_date] = targets
            selected[name] = tuple(target.security_id for target in targets)

        audits.append(
            RebalanceAudit(
                signal_cutoff=cutoff,
                price_cutoff=price_cutoff,
                execution_date=execution_date,
                excluded_before_ranking=excluded,
                candidates=tuple(
                    CandidateAudit(
                        issuer_id=candidate.issuer_id,
                        security_id=candidate.security_id,
                        ep=ep_by_security[candidate.security_id],
                        quality=quality[candidate.security_id],
                        technical=technical[candidate.security_id],
                    )
                    for candidate in candidates
                ),
                selected_by_variant=selected,
            )
        )

    engine = UnadjustedLedgerEngine()
    variants: dict[str, dict[str, ComparisonMetrics]] = {}
    for name, candidates_by_date in target_books.items():
        target_fn = _size_targets(candidates_by_date)
        variants[name] = {}
        for bps in config.backtest.sensitivity_bps:
            result = engine.run_multi_period(
                snapshot=snapshot,
                calendar=calendar,
                target_fn=target_fn,
                rebalance_execution_dates=rebalance_dates,
                config=config,
                start_date=start_date,
                end_date=end_date,
                cost_bps=bps,
            )
            variants[name][_format_bps_key(bps)] = _metrics(result, config.backtest.initial_cash)

    return FilterComparisonReport(
        base_config_version=config.config_version,
        filter_config=filters,
        start_date=start_date,
        end_date=end_date,
        rebalances=tuple(audits),
        variants=variants,
    )
