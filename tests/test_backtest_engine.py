"""Unit tests for L03 universe/factors, S01 targets, and L06 unadjusted ledger engine."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from qis.backtest import BacktestConfig, UnadjustedLedgerEngine
from qis.calendar import USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.factors import S01EpFactorEngine
from qis.factors.contracts import FactorScoreRecord
from qis.strategies.s01_value import S01TargetGenerator
from qis.strategies.s01_value.contracts import TargetPosition
from qis.universe import ThreeTierUniverseBuilder

NY_TZ = ZoneInfo("America/New_York")
CONFIG_PATH = Path(__file__).resolve().parent.parent / "configs" / "s01_v01_baseline.yaml"
Q8 = Decimal("0.00000001")


def _ts(y: int, m: int, d: int, hh: int = 16, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, 0, tzinfo=NY_TZ)


def _setup_base_store() -> DuckDBPitStore:
    store = DuckDBPitStore(":memory:")
    avail = _ts(2024, 1, 1, 9, 0)
    store.upsert_issuers(
        [
            IssuerRecord(
                issuer_id="ISS_DUAL",
                legal_name="Dual Class Corp",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            IssuerRecord(
                issuer_id="ISS_ETF",
                legal_name="Index ETF",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            IssuerRecord(
                issuer_id="ISS_ZERO",
                legal_name="Zero Shares Corp",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            IssuerRecord(
                issuer_id="ISS_MISS",
                legal_name="Missing Fundamentals Corp",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
        ]
    )
    store.upsert_securities(
        [
            SecurityRecord(
                security_id="SEC_DUAL_A",
                issuer_id="ISS_DUAL",
                share_class="A",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            SecurityRecord(
                security_id="SEC_DUAL_B",
                issuer_id="ISS_DUAL",
                share_class="B",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            SecurityRecord(
                security_id="SEC_ETF",
                issuer_id="ISS_ETF",
                security_type="etf",
                is_common_stock=False,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            SecurityRecord(
                security_id="SEC_ZERO",
                issuer_id="ISS_ZERO",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            SecurityRecord(
                security_id="SEC_MISS",
                issuer_id="ISS_MISS",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
        ]
    )
    store.upsert_listings(
        [
            # Two listings for SEC_DUAL_A: primary XNYS and secondary ARCX
            ListingRecord(
                listing_id="LST_DUAL_A_PRIM",
                security_id="SEC_DUAL_A",
                exchange_mic="XNYS",
                symbol="DUALA",
                is_primary_listing=True,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            ListingRecord(
                listing_id="LST_DUAL_A_SEC",
                security_id="SEC_DUAL_A",
                exchange_mic="ARCX",
                symbol="DUALA",
                is_primary_listing=False,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            # Second share class for ISS_DUAL (non-primary vs SEC_DUAL_A)
            ListingRecord(
                listing_id="LST_DUAL_B",
                security_id="SEC_DUAL_B",
                exchange_mic="XNYS",
                symbol="DUALB",
                is_primary_listing=False,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            ListingRecord(
                listing_id="LST_ETF",
                security_id="SEC_ETF",
                exchange_mic="ARCX",
                symbol="IETF",
                is_primary_listing=True,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            ListingRecord(
                listing_id="LST_ZERO",
                security_id="SEC_ZERO",
                exchange_mic="XNAS",
                symbol="ZERO",
                is_primary_listing=True,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            ListingRecord(
                listing_id="LST_MISS",
                security_id="SEC_MISS",
                exchange_mic="XNAS",
                symbol="MISS",
                is_primary_listing=True,
                trading_status="active",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
        ]
    )
    return store


def test_universe_three_tier_dedup_and_non_common_stock_exclusion() -> None:
    """Universe builder excludes non-common stock, non-primary listings, and dual-class dups."""
    store = _setup_base_store()
    cutoff = _ts(2024, 10, 31, 16, 0)
    snapshot = store.snapshot(cutoff)

    records = ThreeTierUniverseBuilder().build_universe(snapshot, cutoff)
    by_listing = {r.listing_id: r for r in records}

    assert by_listing["LST_ETF"].status == "excluded"
    assert by_listing["LST_ETF"].step_stopped == "security_type"
    assert by_listing["LST_ETF"].primary_reason == "non_common_stock"

    assert by_listing["LST_DUAL_A_SEC"].status == "excluded"
    assert by_listing["LST_DUAL_A_SEC"].step_stopped == "listing_dedup"
    assert by_listing["LST_DUAL_A_SEC"].primary_reason == "non_primary_listing"

    assert by_listing["LST_DUAL_B"].status == "excluded"
    assert by_listing["LST_DUAL_B"].step_stopped == "issuer_dedup"
    assert by_listing["LST_DUAL_B"].primary_reason == "duplicate_issuer_share_class"

    passed_secs = {r.security_id for r in records if r.status == "passed"}
    assert passed_secs == {"SEC_DUAL_A", "SEC_ZERO", "SEC_MISS"}


def test_factor_missing_data_unratable_and_v00_vs_v01_targets() -> None:
    """Factor engine reports honest missing_data/unratable; V00 vs V01 target gen diverges."""
    store = _setup_base_store()
    avail = _ts(2024, 10, 15, 16, 0)
    cutoff = _ts(2024, 10, 31, 16, 0)

    store.upsert_daily_bars(
        [
            DailyBarRaw(
                security_id="SEC_DUAL_A",
                trade_date=date(2024, 10, 31),
                source_id="test",
                close_raw=Decimal("100"),
                available_at=cutoff,
                ingested_at=cutoff,
            ),
            DailyBarRaw(
                security_id="SEC_ZERO",
                trade_date=date(2024, 10, 31),
                source_id="test",
                close_raw=Decimal("50"),
                available_at=cutoff,
                ingested_at=cutoff,
            ),
            DailyBarRaw(
                security_id="SEC_MISS",
                trade_date=date(2024, 10, 31),
                source_id="test",
                close_raw=Decimal("25"),
                available_at=cutoff,
                ingested_at=cutoff,
            ),
        ]
    )
    store.upsert_fundamentals_pit(
        [
            FundamentalPitRecord(
                issuer_id="ISS_DUAL",
                metric_name="net_income_available_to_common_ttm",
                period_start=date(2023, 10, 1),
                period_end=date(2024, 9, 30),
                accession_no="ACC-DUAL-NI",
                value_numeric=Decimal("500"),
                unit="USD",
                filing_type="10-Q",
                available_at=avail,
                ingested_at=avail,
            ),
            FundamentalPitRecord(
                issuer_id="ISS_DUAL",
                metric_name="shares_outstanding",
                period_start=date(2023, 10, 1),
                period_end=date(2024, 9, 30),
                accession_no="ACC-DUAL-SH",
                value_numeric=Decimal("100"),
                unit="shares",
                filing_type="10-Q",
                available_at=avail,
                ingested_at=avail,
            ),
            FundamentalPitRecord(
                issuer_id="ISS_ZERO",
                metric_name="net_income_available_to_common_ttm",
                period_start=date(2023, 10, 1),
                period_end=date(2024, 9, 30),
                accession_no="ACC-ZERO-NI",
                value_numeric=Decimal("100"),
                unit="USD",
                filing_type="10-Q",
                available_at=avail,
                ingested_at=avail,
            ),
            FundamentalPitRecord(
                issuer_id="ISS_ZERO",
                metric_name="shares_outstanding",
                period_start=date(2023, 10, 1),
                period_end=date(2024, 9, 30),
                accession_no="ACC-ZERO-SH",
                value_numeric=Decimal("0"),
                unit="shares",
                filing_type="10-Q",
                available_at=avail,
                ingested_at=avail,
            ),
        ]
    )

    snapshot = store.snapshot(cutoff)
    universe = ThreeTierUniverseBuilder().build_universe(snapshot, cutoff)
    scores = S01EpFactorEngine().compute_s01_ep(snapshot, universe, cutoff)
    by_sec = {s.security_id: s for s in scores}

    assert by_sec["SEC_DUAL_A"].status == "valid"
    assert by_sec["SEC_DUAL_A"].value == Decimal("0.05")
    assert by_sec["SEC_ZERO"].status == "unratable"
    assert by_sec["SEC_ZERO"].reason == "non_positive_market_cap"
    assert by_sec["SEC_MISS"].status == "missing_data"
    assert by_sec["SEC_MISS"].missing_fields == (
        "net_income_available_to_common_ttm",
        "shares_outstanding",
    )

    v01_targets = S01TargetGenerator(mode="v01_ep").generate_targets(
        snapshot, universe, scores, cutoff, Decimal("1000"), top_n=10
    )
    assert [t.security_id for t in v01_targets] == ["SEC_DUAL_A"]

    v00_targets = S01TargetGenerator(mode="v00_equal_weight").generate_targets(
        snapshot, universe, scores, cutoff, Decimal("1000"), top_n=10
    )
    assert [t.security_id for t in v00_targets] == ["SEC_DUAL_A", "SEC_MISS", "SEC_ZERO"]
    assert all(t.target_weight == Decimal("0.1") for t in v00_targets)


def test_v01_ranks_positive_ep_by_issuer_when_scores_tie() -> None:
    cutoff = _ts(2024, 10, 31)
    scores = tuple(
        FactorScoreRecord(
            as_of_et=cutoff,
            issuer_id=issuer_id,
            security_id=security_id,
            factor_name="s01_ep",
            value=Decimal(ep),
            status="valid",
        )
        for issuer_id, security_id, ep in (
            ("ISS_B", "SEC_A", "0.1"),
            ("ISS_A", "SEC_B", "0.1"),
            ("ISS_ZERO", "SEC_ZERO", "0"),
            ("ISS_LOSS", "SEC_LOSS", "-0.1"),
        )
    )
    with DuckDBPitStore(":memory:") as store:
        store.upsert_daily_bars(
            [
                DailyBarRaw(
                    security_id=score.security_id,
                    trade_date=cutoff.date(),
                    source_id="test",
                    close_raw=Decimal("100"),
                    available_at=cutoff,
                    ingested_at=cutoff,
                )
                for score in scores
            ]
        )
        snapshot = store.snapshot(cutoff)
        generator = S01TargetGenerator()
        first = generator.generate_targets(snapshot, (), scores, cutoff, Decimal("1000"), top_n=1)
        all_targets = generator.generate_targets(
            snapshot, (), scores, cutoff, Decimal("1000"), top_n=4
        )

    assert [target.security_id for target in first] == ["SEC_B"]
    assert [target.security_id for target in all_targets] == ["SEC_B", "SEC_A"]
    assert all(target.target_weight == Decimal("0.25") for target in all_targets)


def test_cash_scaling_halted_buy_stock_split_and_deterministic_replay() -> None:
    """Engine scales buys to cash_available, skips halted buys, applies splits, and replays."""
    store = DuckDBPitStore(":memory:")
    avail = _ts(2024, 1, 1, 9, 0)
    store.upsert_issuers(
        [
            IssuerRecord(
                issuer_id="ISS_A",
                legal_name="Alpha Corp",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            IssuerRecord(
                issuer_id="ISS_B",
                legal_name="Beta Halt Corp",
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
        ]
    )
    store.upsert_securities(
        [
            SecurityRecord(
                security_id="SEC_A",
                issuer_id="ISS_A",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
            SecurityRecord(
                security_id="SEC_B",
                issuer_id="ISS_B",
                security_type="common_stock",
                is_common_stock=True,
                effective_from=date(2020, 1, 1),
                available_at=avail,
                source_id="test",
            ),
        ]
    )
    # Day 1: 2024-11-01 (Friday), Day 2: 2024-11-04 (Monday, 2-for-1 split on SEC_A)
    bars = [
        DailyBarRaw(
            security_id="SEC_A",
            trade_date=date(2024, 11, 1),
            source_id="test",
            open_raw=Decimal("100"),
            close_raw=Decimal("100"),
            available_at=_ts(2024, 11, 1, 16, 0),
            ingested_at=_ts(2024, 11, 1, 16, 0),
        ),
        DailyBarRaw(
            security_id="SEC_B",
            trade_date=date(2024, 11, 1),
            source_id="test",
            open_raw=Decimal("50"),
            close_raw=Decimal("50"),
            open_condition_flag="HALT",
            available_at=_ts(2024, 11, 1, 16, 0),
            ingested_at=_ts(2024, 11, 1, 16, 0),
        ),
        DailyBarRaw(
            security_id="SEC_A",
            trade_date=date(2024, 11, 4),
            source_id="test",
            open_raw=Decimal("50"),
            close_raw=Decimal("55"),
            available_at=_ts(2024, 11, 4, 16, 0),
            ingested_at=_ts(2024, 11, 4, 16, 0),
        ),
    ]
    store.upsert_daily_bars(bars)
    store.upsert_corporate_actions(
        [
            CorporateActionRecord(
                action_id="SPLIT_A_20241104",
                security_id="SEC_A",
                action_type="stock_split",
                effective_date=date(2024, 11, 4),
                ratio=Decimal("2"),
                available_at=_ts(2024, 11, 1, 16, 0),
                source_id="test",
            )
        ]
    )

    config = BacktestConfig.from_yaml(CONFIG_PATH)
    calendar = USMarketCalendar()
    snapshot = store.snapshot(_ts(2024, 11, 5, 9, 0))
    cutoff = _ts(2024, 10, 31, 16, 0)

    # Deliberately request > 1.0 cash to trigger proportional scaling on SEC_A,
    # while SEC_B is halted at open and must be skipped.
    targets = [
        TargetPosition(
            issuer_id="ISS_A",
            security_id="SEC_A",
            target_weight=Decimal("2"),
            frozen_target_qty=Decimal("0.02"),
            ref_close_raw=Decimal("100"),
            as_of_et=cutoff,
        ),
        TargetPosition(
            issuer_id="ISS_B",
            security_id="SEC_B",
            target_weight=Decimal("1"),
            frozen_target_qty=Decimal("0.02"),
            ref_close_raw=Decimal("50"),
            as_of_et=cutoff,
        ),
    ]

    engine = UnadjustedLedgerEngine()
    res1 = engine.run(
        snapshot=snapshot,
        calendar=calendar,
        targets=targets,
        config=config,
        start_date=date(2024, 11, 1),
        end_date=date(2024, 11, 4),
    )
    res2 = engine.run(
        snapshot=snapshot,
        calendar=calendar,
        targets=targets,
        config=config,
        start_date=date(2024, 11, 1),
        end_date=date(2024, 11, 4),
    )

    # Halted SEC_B was not bought; SEC_A was scaled to fit initial_cash = 1.0 (with 10 bps fee).
    assert len(res1.fills) == 1
    assert res1.fills[0].security_id == "SEC_A"
    assert res1.daily_snapshots[0].cash_available.quantize(Q8) == Decimal("0")

    # After 2-for-1 split on 2024-11-04 and close at 55 (vs split-adjusted 50):
    # shares doubled, NAV grew by 10% on invested notional, reconciliation_diff == 0.
    assert res1.daily_snapshots[-1].holdings_qty_by_security["SEC_A"] == (
        res1.fills[0].quantity * Decimal("2")
    )
    assert res1.max_reconciliation_diff.quantize(Q8) == Decimal("0")

    # Bit-for-bit determinism across independent runs.
    assert res1 == res2


def test_naive_datetime_rejected_across_pipeline() -> None:
    """Naive datetimes must raise ValueError across universe, factor, and target engines."""
    store = _setup_base_store()
    snapshot = store.snapshot(_ts(2024, 10, 31, 16, 0))
    naive = datetime(2024, 10, 31, 16, 0)

    with pytest.raises(ValueError, match="timezone-aware"):
        ThreeTierUniverseBuilder().build_universe(snapshot, naive)
    with pytest.raises(ValueError, match="timezone-aware"):
        S01EpFactorEngine().compute_s01_ep(snapshot, (), naive)
    with pytest.raises(ValueError, match="timezone-aware"):
        S01TargetGenerator().generate_targets(snapshot, (), (), naive, Decimal("1.0"))
