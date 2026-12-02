"""End-to-end §6.12 golden regression acceptance test contract (T4-04 / T4-04b).

These 5 acceptance tests bind the §6.12 verification gate to the frozen L02/L03/L06
contract models and Protocols (`DataSnapshot`, `MarketCalendarProtocol`, `FactorEngine`,
`TargetGenerator`, `LedgerBacktestEngine`).
They remain xfail until T4-03 and T4-06 implementations are merged.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from qis.backtest import UnadjustedLedgerEngine
from qis.backtest.contracts import (
    BacktestConfig,
    BacktestResult,
    DailyLedgerSnapshot,
    DividendReceivable,
    FillRecord,
    LedgerBacktestEngine,
)
from qis.calendar import USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.adapters.golden_fixture import load_golden_fixture_into_store
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    DataSnapshot,
    FundamentalPitRecord,
    MarketCalendarProtocol,
)
from qis.factors import S01EpFactorEngine
from qis.factors.contracts import FactorEngine, FactorScoreRecord
from qis.strategies.s01_value import S01TargetGenerator
from qis.strategies.s01_value.contracts import TargetGenerator, TargetPosition
from qis.universe import ThreeTierUniverseBuilder
from qis.universe.contracts import UniverseAuditRecord, UniverseBuilder

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "golden_2024_10_11"
CONFIG_PATH = Path(__file__).resolve().parent.parent / "configs" / "s01_v01_baseline.yaml"
NY_TZ = ZoneInfo("America/New_York")
Q8 = Decimal("0.00000001")


def _load_fixture(name: str) -> dict[str, Any]:
    with (FIXTURE_DIR / name).open("r", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


def _require_l02_snapshot() -> DataSnapshot:
    store = DuckDBPitStore(":memory:")
    load_golden_fixture_into_store(store, FIXTURE_DIR)
    return store.snapshot(as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ))


def _require_l01_calendar() -> MarketCalendarProtocol:
    return USMarketCalendar()


def _require_l03_universe_builder() -> UniverseBuilder:
    return ThreeTierUniverseBuilder()


def _require_l03_factor_engine() -> FactorEngine:
    return S01EpFactorEngine()


def _require_target_generator() -> TargetGenerator:
    return S01TargetGenerator(mode="v01_ep")


def _require_l06_backtest_engine() -> LedgerBacktestEngine:
    return UnadjustedLedgerEngine()


def _build_golden_targets(
    snapshot: DataSnapshot,
    cutoff: datetime,
    config: BacktestConfig,
) -> list[TargetPosition]:
    universe_builder = _require_l03_universe_builder()
    factor_engine = _require_l03_factor_engine()
    target_gen = _require_target_generator()
    universe = universe_builder.build_universe(snapshot, cutoff)
    scores = factor_engine.compute_s01_ep(snapshot, universe, cutoff)
    return list(
        target_gen.generate_targets(
            snapshot=snapshot,
            universe=universe,
            factor_scores=scores,
            as_of_et=cutoff,
            nav=config.backtest.initial_cash,
            top_n=config.strategy.top_n,
        )
    )


def test_pit_cutoff_excludes_lookahead_traps() -> None:
    """PIT query at 2024-10-31 16:00 EDT must exclude post-cutoff 8-K/10-K/10-Q records."""
    pit_fixture = _load_fixture("fundamentals_pit.json")
    expected = _load_fixture("expected_outputs.json")
    cutoff = datetime.fromisoformat(pit_fixture["signal_cutoff_at"]).astimezone(NY_TZ)

    snapshot: DataSnapshot = _require_l02_snapshot()
    universe_builder: UniverseBuilder = _require_l03_universe_builder()
    factor_engine: FactorEngine = _require_l03_factor_engine()

    pit_records: list[FundamentalPitRecord] = list(
        snapshot.get_fundamentals_pit(
            issuer_ids=["ISSUER_AAPL", "ISSUER_MRO"],
            metric_names=["net_income_available_to_common_ttm", "shares_outstanding"],
            as_of_et=cutoff,
        )
    )
    assert all(rec.available_at <= cutoff for rec in pit_records)

    universe: list[UniverseAuditRecord] = list(universe_builder.build_universe(snapshot, cutoff))
    scores: list[FactorScoreRecord] = list(factor_engine.compute_s01_ep(snapshot, universe, cutoff))
    by_sec = {s.security_id: s for s in scores}
    assert by_sec["SEC_AAPL_COM"].status == "valid"
    assert by_sec["SEC_AAPL_COM"].value is not None
    assert float(by_sec["SEC_AAPL_COM"].value.quantize(Q8)) == (
        expected["ep_proxies"]["AAPL"]["ep_ratio_approx"]
    )


def test_t1_non_settlement_day_ex_dividend() -> None:
    """AAPL 2024-11-08 ex-div & 2024-11-11 Veterans Day non-settlement record date handling."""
    _ = _load_fixture("corporate_actions.json")
    calendar: MarketCalendarProtocol = _require_l01_calendar()
    snapshot: DataSnapshot = _require_l02_snapshot()

    assert calendar.is_trading_day(date(2024, 11, 11)) is True
    assert calendar.is_settlement_day(date(2024, 11, 11)) is False
    assert calendar.settlement_date(date(2024, 11, 8), t_plus=1) == date(2024, 11, 12)

    actions: list[CorporateActionRecord] = list(
        snapshot.get_corporate_actions(
            security_ids=["SEC_AAPL_COM"],
            start_date=date(2024, 11, 1),
            end_date=date(2024, 11, 29),
            as_of_et=datetime(2024, 11, 29, 13, 0, 0, tzinfo=NY_TZ),
        )
    )
    assert any(a.action_id == "DIV_AAPL_20241108" for a in actions)


def test_merger_exchange_prevents_double_counting() -> None:
    """MRO->COP 2024-11-22 zero-commission merger must not double-count COP 2024-11-08 dividend."""
    _ = _load_fixture("corporate_actions.json")
    config = BacktestConfig.from_yaml(CONFIG_PATH)
    snapshot: DataSnapshot = _require_l02_snapshot()
    calendar: MarketCalendarProtocol = _require_l01_calendar()
    engine: LedgerBacktestEngine = _require_l06_backtest_engine()

    cutoff = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    bars: list[DailyBarRaw] = list(
        snapshot.get_daily_bars(
            security_ids=["SEC_MRO_COM", "SEC_COP_COM"],
            start_date=date(2024, 11, 21),
            end_date=date(2024, 11, 22),
            as_of_et=datetime(2024, 11, 22, 16, 0, 0, tzinfo=NY_TZ),
        )
    )
    assert len(bars) >= 2

    targets = _build_golden_targets(snapshot, cutoff, config)
    result: BacktestResult = engine.run(
        snapshot=snapshot,
        calendar=calendar,
        targets=targets,
        config=config,
        start_date=date(2024, 11, 1),
        end_date=date(2024, 11, 29),
    )
    merger_fills: list[FillRecord] = [
        f for f in result.fills if f.side in ("merger_in", "merger_out")
    ]
    assert len(merger_fills) == 2
    assert all(f.zero_commission and f.commission == Decimal("0") for f in merger_fills)
    assert not any(r.action_id == "DIV_COP_20241108" for r in result.receivables)


def test_cash_and_dividend_receivable_isolation() -> None:
    """MRO 0.11 dividend receivable (pay 2024-12-10) must be excluded from 2024-12-02 buy cash."""
    expected = _load_fixture("expected_outputs.json")
    config = BacktestConfig.from_yaml(CONFIG_PATH)
    snapshot: DataSnapshot = _require_l02_snapshot()
    calendar: MarketCalendarProtocol = _require_l01_calendar()
    engine: LedgerBacktestEngine = _require_l06_backtest_engine()

    cutoff = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    targets = _build_golden_targets(snapshot, cutoff, config)
    result: BacktestResult = engine.run(
        snapshot=snapshot,
        calendar=calendar,
        targets=targets,
        config=config,
        start_date=date(2024, 11, 1),
        end_date=date(2024, 11, 29),
    )
    last_snap: DailyLedgerSnapshot = result.daily_snapshots[-1]
    b10 = expected["ending_10bps_breakdown"]
    assert last_snap.cash_available.quantize(Q8) == Decimal(b10["available_cash"])
    assert last_snap.dividend_receivable.quantize(Q8) == Decimal(b10["dividend_receivable"])

    unsettled: list[DividendReceivable] = [r for r in result.receivables if not r.is_settled]
    assert len(unsettled) == 1
    assert unsettled[0].pay_date == date(2024, 12, 10)


def test_golden_nav_reconciliation_all_cost_tiers() -> None:
    """End-to-end backtest must match 0/10/25/50 bps NAVs with exact zero balance-sheet diff."""
    expected = _load_fixture("expected_outputs.json")
    config = BacktestConfig.from_yaml(CONFIG_PATH)
    snapshot: DataSnapshot = _require_l02_snapshot()
    calendar: MarketCalendarProtocol = _require_l01_calendar()
    engine: LedgerBacktestEngine = _require_l06_backtest_engine()

    cutoff = datetime(2024, 10, 31, 16, 0, 0, tzinfo=NY_TZ)
    targets = _build_golden_targets(snapshot, cutoff, config)
    for bps_str, expected_nav_str in expected["nav_by_cost_bps"].items():
        result: BacktestResult = engine.run(
            snapshot=snapshot,
            calendar=calendar,
            targets=targets,
            config=config,
            start_date=date(2024, 11, 1),
            end_date=date(2024, 11, 29),
            cost_bps=Decimal(bps_str),
        )
        assert result.final_nav.quantize(Q8) == Decimal(expected_nav_str)
        assert result.max_reconciliation_diff.quantize(Q8) == Decimal("0")
