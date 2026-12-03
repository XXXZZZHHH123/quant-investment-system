"""End-to-end S01 strategy experiment runner across cost sensitivity tiers."""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from qis.backtest.contracts import BacktestConfig, BacktestResult
from qis.backtest.engine import UnadjustedLedgerEngine
from qis.calendar import USMarketCalendar
from qis.data.contracts import DataSnapshot
from qis.factors import S01EpFactorEngine
from qis.factors.contracts import FactorScoreRecord
from qis.strategies.s01_value import S01TargetGenerator, TargetMode
from qis.strategies.s01_value.contracts import TargetPosition
from qis.universe import ThreeTierUniverseBuilder
from qis.universe.contracts import UniverseAuditRecord

ZERO = Decimal("0")

_STRATEGY_VERSION_TO_MODE: dict[str, TargetMode] = {
    "v00_benchmark": "v00_equal_weight",
    "v01_baseline": "v01_ep",
}


class ExperimentReport(BaseModel):
    """Frozen summary report for a multi-period S01 experiment across cost tiers."""

    model_config = ConfigDict(frozen=True)

    config_version: str
    strategy_version: str
    start_date: date
    end_date: date
    rebalance_execution_dates: tuple[date, ...]
    initial_universe_passed: int
    initial_factor_valid: int
    initial_factor_missing: int
    initial_factor_unratable: int
    results_by_cost_bps: dict[str, BacktestResult]
    max_reconciliation_diff: Decimal
    elapsed_seconds: float


def _format_bps_key(bps: Decimal) -> str:
    """Format a cost-tier Decimal into a clean canonical key (e.g. '0', '10', '12.5')."""
    if bps == bps.to_integral_value():
        return str(int(bps))
    return format(bps.normalize(), "f")


def _compute_rebalance_execution_dates(
    calendar: USMarketCalendar,
    start_date: date,
    end_date: date,
) -> tuple[date, ...]:
    """Compute initial and monthly rebalance execution dates in `[start_date, end_date]`."""
    if start_date > end_date:
        raise ValueError(
            f"start_date {start_date.isoformat()} must be <= end_date {end_date.isoformat()}"
        )
    d0 = (
        start_date if calendar.is_trading_day(start_date) else calendar.next_trading_day(start_date)
    )
    if d0 > end_date:
        raise ValueError(
            f"No trading days found in [{start_date.isoformat()}, {end_date.isoformat()}]"
        )

    dates: list[date] = [d0]
    year, month = d0.year, d0.month
    while True:
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
        if (year, month) > (end_date.year, end_date.month):
            break
        prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
        month_exec = calendar.next_trading_day(
            calendar.month_end_trading_day(prev_year, prev_month)
        )
        if d0 < month_exec <= end_date:
            dates.append(month_exec)
    return tuple(dates)


def run_s01_experiment(
    snapshot: DataSnapshot,
    calendar: USMarketCalendar,
    config: BacktestConfig,
    start_date: date,
    end_date: date,
    *,
    cost_tiers: Sequence[Decimal] | None = None,
) -> ExperimentReport:
    """Run an end-to-end PIT S01 experiment across cost sensitivity tiers."""
    t0 = time.perf_counter()

    target_mode = _STRATEGY_VERSION_TO_MODE.get(config.strategy.version)
    if target_mode is None:
        raise ValueError(f"Unsupported strategy version: {config.strategy.version!r}")

    rebalance_dates = _compute_rebalance_execution_dates(calendar, start_date, end_date)

    universe_builder = ThreeTierUniverseBuilder()
    factor_engine = S01EpFactorEngine()
    target_gen = S01TargetGenerator(mode=target_mode)
    ledger_engine = UnadjustedLedgerEngine()

    # Precompute strictly PIT universe & factor scores at each signal cutoff (T close -> T+1 open).
    pit_signals: dict[
        date,
        tuple[datetime, tuple[UniverseAuditRecord, ...], tuple[FactorScoreRecord, ...]],
    ] = {}
    for exec_date in rebalance_dates:
        signal_date = calendar.previous_trading_day(exec_date)
        cutoff = calendar.market_close_et(signal_date)
        universe = universe_builder.build_universe(snapshot, cutoff)
        scores = factor_engine.compute_s01_ep(
            snapshot, universe, cutoff, as_of_price_et=config.market.price_cutoff(cutoff)
        )
        pit_signals[exec_date] = (cutoff, universe, scores)

    _, initial_universe, initial_scores = pit_signals[rebalance_dates[0]]
    initial_universe_passed = sum(1 for u in initial_universe if u.status == "passed")
    initial_factor_valid = sum(1 for s in initial_scores if s.status == "valid")
    initial_factor_missing = sum(1 for s in initial_scores if s.status == "missing_data")
    initial_factor_unratable = sum(1 for s in initial_scores if s.status == "unratable")

    def _target_fn(exec_date: date, sizing_nav: Decimal) -> tuple[TargetPosition, ...]:
        cutoff, universe, scores = pit_signals[exec_date]
        return target_gen.generate_targets(
            snapshot=snapshot,
            universe=universe,
            factor_scores=scores,
            as_of_et=cutoff,
            nav=sizing_nav,
            top_n=config.strategy.top_n,
            as_of_price_et=config.market.price_cutoff(cutoff),
        )

    effective_tiers = (
        tuple(cost_tiers) if cost_tiers is not None else config.backtest.sensitivity_bps
    )
    results_by_cost_bps: dict[str, BacktestResult] = {}
    max_recon = ZERO

    for bps in effective_tiers:
        key = _format_bps_key(bps)
        res = ledger_engine.run_multi_period(
            snapshot=snapshot,
            calendar=calendar,
            target_fn=_target_fn,
            rebalance_execution_dates=rebalance_dates,
            config=config,
            start_date=start_date,
            end_date=end_date,
            cost_bps=bps,
        )
        results_by_cost_bps[key] = res
        max_recon = max(max_recon, res.max_reconciliation_diff)

    elapsed_seconds = time.perf_counter() - t0
    return ExperimentReport(
        config_version=config.config_version,
        strategy_version=config.strategy.version,
        start_date=start_date,
        end_date=end_date,
        rebalance_execution_dates=rebalance_dates,
        initial_universe_passed=initial_universe_passed,
        initial_factor_valid=initial_factor_valid,
        initial_factor_missing=initial_factor_missing,
        initial_factor_unratable=initial_factor_unratable,
        results_by_cost_bps=results_by_cost_bps,
        max_reconciliation_diff=max_recon,
        elapsed_seconds=elapsed_seconds,
    )
