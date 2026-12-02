"""End-to-end 80-issuer / 3-month stress test, Parquet bit-for-bit replay, and CLI tests."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from qis.backtest import BacktestConfig, ExperimentReport, run_s01_experiment
from qis.calendar import USMarketCalendar, populate_calendar_table
from qis.data import DuckDBPitStore
from qis.data.contracts import (
    CorporateActionRecord,
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)

NY_TZ = ZoneInfo("America/New_York")
REPO_ROOT = Path(__file__).resolve().parent.parent
V01_CONFIG_PATH = REPO_ROOT / "configs" / "s01_v01_baseline.yaml"
V00_CONFIG_PATH = REPO_ROOT / "configs" / "s01_v00_benchmark.yaml"
GOLDEN_DIR = REPO_ROOT / "tests" / "fixtures" / "golden_2024_10_11"
Q8 = Decimal("0.00000001")
RECON_TOL = Decimal("1e-8")


def _trading_days(calendar: USMarketCalendar, start_d: date, end_d: date) -> list[date]:
    days: list[date] = []
    cur = start_d
    while cur <= end_d:
        if calendar.is_trading_day(cur):
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_80_issuer_stress_store(calendar: USMarketCalendar) -> DuckDBPitStore:
    """Create an in-memory DuckDBPitStore with 80 issuers, 88 securities, 95 listings."""
    store = DuckDBPitStore(":memory:")
    start_window = date(2024, 8, 30)
    end_window = date(2024, 11, 29)
    populate_calendar_table(store.conn, calendar, date(2024, 8, 1), date(2024, 12, 15))

    default_avail = datetime(2024, 8, 15, 16, 0, 0, tzinfo=NY_TZ)
    ingested_at = datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)
    source_id = "synthetic_stress"

    issuers: list[IssuerRecord] = []
    securities: list[SecurityRecord] = []
    listings: list[ListingRecord] = []
    fundamentals: list[FundamentalPitRecord] = []
    actions: list[CorporateActionRecord] = []
    bars: list[DailyBarRaw] = []

    # Track per-security bar generation parameters.
    # (sec_id, base_price, end_active_date_or_None)
    bar_specs: list[tuple[str, Decimal, date | None]] = []

    for idx in range(1, 81):
        iss_id = f"ISS_{idx:03d}"
        issuers.append(
            IssuerRecord(
                issuer_id=iss_id,
                cik=f"{1000000 + idx:010d}",
                legal_name=f"Synthetic Corp {idx:03d}",
                country_inc="US",
                sic_code="3571",
                effective_from=date(2000, 1, 1),
                effective_to=None,
                available_at=default_avail,
                source_id=source_id,
            )
        )

        if idx <= 5:
            # Dual-class issuers: Class A (primary) + Class B (secondary common).
            sec_a = f"SEC_{idx:03d}_A"
            sec_b = f"SEC_{idx:03d}_B"
            securities.extend(
                [
                    SecurityRecord(
                        security_id=sec_a,
                        issuer_id=iss_id,
                        share_class="A",
                        security_type="common_stock",
                        is_common_stock=True,
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    ),
                    SecurityRecord(
                        security_id=sec_b,
                        issuer_id=iss_id,
                        share_class="B",
                        security_type="common_stock",
                        is_common_stock=True,
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    ),
                ]
            )
            listings.extend(
                [
                    ListingRecord(
                        listing_id=f"LST_{idx:03d}_A",
                        security_id=sec_a,
                        exchange_mic="XNAS",
                        symbol=f"SYM{idx:03d}A",
                        is_primary_listing=True,
                        trading_status="active",
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    ),
                    ListingRecord(
                        listing_id=f"LST_{idx:03d}_B",
                        security_id=sec_b,
                        exchange_mic="XNYS",
                        symbol=f"SYM{idx:03d}B",
                        is_primary_listing=False,
                        trading_status="active",
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    ),
                ]
            )
            bar_specs.append((sec_a, Decimal("40") + Decimal(idx), None))
            bar_specs.append((sec_b, Decimal("38") + Decimal(idx), None))
        else:
            sec_id = f"SEC_{idx:03d}"
            delist_date: date | None = None
            if idx == 23:
                delist_date = date(2024, 9, 19)
            elif idx == 25:
                delist_date = date(2024, 10, 21)

            securities.append(
                SecurityRecord(
                    security_id=sec_id,
                    issuer_id=iss_id,
                    share_class="A",
                    security_type="common_stock",
                    is_common_stock=True,
                    effective_from=date(2000, 1, 1),
                    effective_to=delist_date,
                    available_at=default_avail,
                    source_id=source_id,
                )
            )
            listings.append(
                ListingRecord(
                    listing_id=f"LST_{idx:03d}_1",
                    security_id=sec_id,
                    exchange_mic="XNAS",
                    symbol=f"SYM{idx:03d}",
                    is_primary_listing=True,
                    trading_status="active",
                    effective_from=date(2000, 1, 1),
                    effective_to=delist_date,
                    available_at=default_avail,
                    source_id=source_id,
                )
            )
            bar_specs.append((sec_id, Decimal("50") + Decimal(idx), delist_date))

            if 6 <= idx <= 8:
                # Non-common-stock preferred security (excluded by universe builder).
                pref_id = f"SEC_{idx:03d}_PREF"
                securities.append(
                    SecurityRecord(
                        security_id=pref_id,
                        issuer_id=iss_id,
                        share_class="P",
                        security_type="preferred",
                        is_common_stock=False,
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    )
                )
                listings.append(
                    ListingRecord(
                        listing_id=f"LST_{idx:03d}_PREF",
                        security_id=pref_id,
                        exchange_mic="XNYS",
                        symbol=f"SYM{idx:03d}P",
                        is_primary_listing=False,
                        trading_status="active",
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    )
                )
                bar_specs.append((pref_id, Decimal("25"), None))

            if 9 <= idx <= 15:
                # Secondary listing on ARCX (deduplicated at security_id tier).
                listings.append(
                    ListingRecord(
                        listing_id=f"LST_{idx:03d}_2",
                        security_id=sec_id,
                        exchange_mic="ARCX",
                        symbol=f"SYM{idx:03d}",
                        is_primary_listing=False,
                        trading_status="active",
                        effective_from=date(2000, 1, 1),
                        available_at=default_avail,
                        source_id=source_id,
                    )
                )

        # Fundamentals:
        # - ISS_016..018: missing_data (no pre-cutoff fundamentals)
        # - ISS_019: unratable (zero shares)
        # - ISS_020: unratable (negative shares)
        # - ISS_001..005 and ISS_021..040: high E/P so they rank in Top-30 for V01.
        # - ISS_041..080: lower E/P.
        if idx in (16, 17, 18):
            pass
        else:
            if idx == 19:
                shares_val = Decimal("0")
            elif idx == 20:
                shares_val = Decimal("-1000000")
            else:
                shares_val = Decimal("100000000")

            if idx <= 5 or 21 <= idx <= 40:
                ni_val = Decimal("900000000") - Decimal(idx * 5000000)
            else:
                ni_val = Decimal("200000000") - Decimal(idx * 1000000)

            fundamentals.extend(
                [
                    FundamentalPitRecord(
                        issuer_id=iss_id,
                        metric_name="net_income_available_to_common_ttm",
                        period_start=date(2023, 7, 1),
                        period_end=date(2024, 6, 30),
                        accession_no=f"ACC-{idx:03d}-NI",
                        value_numeric=ni_val,
                        unit="USD",
                        currency="USD",
                        fiscal_year=2024,
                        fiscal_period="Q2",
                        filing_type="10-Q",
                        filing_date=date(2024, 8, 10),
                        accepted_at=default_avail,
                        available_at=default_avail,
                        ingested_at=ingested_at,
                    ),
                    FundamentalPitRecord(
                        issuer_id=iss_id,
                        metric_name="shares_outstanding",
                        period_start=date(2024, 6, 30),
                        period_end=date(2024, 6, 30),
                        accession_no=f"ACC-{idx:03d}-SH",
                        value_numeric=shares_val,
                        unit="shares",
                        fiscal_year=2024,
                        fiscal_period="Q2",
                        filing_type="10-Q",
                        filing_date=date(2024, 8, 10),
                        accepted_at=default_avail,
                        available_at=default_avail,
                        ingested_at=ingested_at,
                    ),
                ]
            )

    # Post-cutoff lookahead traps at every month-end (16:05 ET > 16:00 ET cutoff).
    for trap_date, tag in (
        (date(2024, 8, 30), "AUG"),
        (date(2024, 9, 30), "SEP"),
        (date(2024, 10, 31), "OCT"),
    ):
        trap_avail = datetime.combine(trap_date, time(16, 5, 0), tzinfo=NY_TZ)
        fundamentals.extend(
            [
                FundamentalPitRecord(
                    issuer_id="ISS_016",
                    metric_name="net_income_available_to_common_ttm",
                    period_start=date(2023, 10, 1),
                    period_end=trap_date,
                    accession_no=f"TRAP-016-{tag}-NI",
                    value_numeric=Decimal("999000000000"),
                    unit="USD",
                    currency="USD",
                    filing_type="8-K",
                    filing_date=trap_date,
                    accepted_at=trap_avail,
                    available_at=trap_avail,
                    ingested_at=ingested_at,
                ),
                FundamentalPitRecord(
                    issuer_id="ISS_016",
                    metric_name="shares_outstanding",
                    period_start=trap_date,
                    period_end=trap_date,
                    accession_no=f"TRAP-016-{tag}-SH",
                    value_numeric=Decimal("100000000"),
                    unit="shares",
                    filing_type="8-K",
                    filing_date=trap_date,
                    accepted_at=trap_avail,
                    available_at=trap_avail,
                    ingested_at=ingested_at,
                ),
                FundamentalPitRecord(
                    issuer_id="ISS_079",
                    metric_name="net_income_available_to_common_ttm",
                    period_start=date(2023, 10, 1),
                    period_end=trap_date,
                    accession_no=f"TRAP-079-{tag}-NI",
                    value_numeric=Decimal("999000000000"),
                    unit="USD",
                    currency="USD",
                    filing_type="8-K",
                    filing_date=trap_date,
                    accepted_at=trap_avail,
                    available_at=trap_avail,
                    ingested_at=ingested_at,
                ),
            ]
        )

    # Corporate actions:
    # 1. Stock splits: SEC_021 (2:1 on 2024-09-16), SEC_022 (3:1 on 2024-10-15)
    actions.extend(
        [
            CorporateActionRecord(
                action_id="SPLIT_021_20240916",
                security_id="SEC_021",
                action_type="stock_split",
                effective_date=date(2024, 9, 16),
                ratio=Decimal("2"),
                available_at=datetime(2024, 9, 10, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            CorporateActionRecord(
                action_id="SPLIT_022_20241015",
                security_id="SEC_022",
                action_type="stock_split",
                effective_date=date(2024, 10, 15),
                ratio=Decimal("3"),
                available_at=datetime(2024, 10, 8, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            # 2. Mandatory zero-commission stock-for-stock mergers:
            CorporateActionRecord(
                action_id="MERGER_023_024",
                security_id="SEC_023",
                action_type="mandatory_stock_for_stock",
                effective_date=date(2024, 9, 20),
                ratio=Decimal("0.5"),
                successor_security_id="SEC_024",
                zero_commission=True,
                available_at=datetime(2024, 9, 18, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            CorporateActionRecord(
                action_id="MERGER_025_026",
                security_id="SEC_025",
                action_type="mandatory_stock_for_stock",
                effective_date=date(2024, 10, 22),
                ratio=Decimal("1.25"),
                cash_amount=Decimal("2.50"),
                successor_security_id="SEC_026",
                zero_commission=True,
                available_at=datetime(2024, 10, 18, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            # 3. Cash dividends (mid-month, crossing month-end rebalance, and Veterans Day):
            CorporateActionRecord(
                action_id="DIV_001A_SEP",
                security_id="SEC_001_A",
                action_type="cash_dividend",
                ex_date=date(2024, 9, 12),
                record_date=date(2024, 9, 12),
                pay_date=date(2024, 9, 19),
                cash_amount=Decimal("0.35"),
                available_at=datetime(2024, 9, 5, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            CorporateActionRecord(
                action_id="DIV_024_OCT_CROSS",
                security_id="SEC_024",
                action_type="cash_dividend",
                ex_date=date(2024, 10, 30),
                record_date=date(2024, 10, 30),
                pay_date=date(2024, 11, 6),
                cash_amount=Decimal("0.45"),
                available_at=datetime(2024, 10, 22, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
            CorporateActionRecord(
                action_id="DIV_026_VETERANS",
                security_id="SEC_026",
                action_type="cash_dividend",
                ex_date=date(2024, 11, 8),
                record_date=date(2024, 11, 8),
                pay_date=date(2024, 11, 12),
                cash_amount=Decimal("0.40"),
                available_at=datetime(2024, 11, 1, 16, 0, tzinfo=NY_TZ),
                source_id=source_id,
            ),
        ]
    )

    # Daily unadjusted bars over all trading days in [2024-08-30, 2024-11-29].
    trading_days = _trading_days(calendar, start_window, end_window)
    for sec_id, base_px, delist_date in bar_specs:
        for day_idx, td in enumerate(trading_days):
            if delist_date is not None and td > delist_date:
                continue

            # Deterministic gentle price drift.
            drift = Decimal("1") + Decimal(day_idx) * Decimal("0.0015")
            px = (base_px * drift).quantize(Decimal("0.01"))

            # Unadjusted price adjustment after splits.
            if sec_id == "SEC_021" and td >= date(2024, 9, 16):
                px = (px / Decimal("2")).quantize(Decimal("0.01"))
            elif sec_id == "SEC_022" and td >= date(2024, 10, 15):
                px = (px / Decimal("3")).quantize(Decimal("0.01"))

            open_flag: str | None = None
            if (sec_id == "SEC_027" and td == date(2024, 10, 1)) or (
                sec_id == "SEC_028" and td == date(2024, 11, 1)
            ):
                open_flag = "HALT"

            avail_at = calendar.market_close_et(td)
            bars.append(
                DailyBarRaw(
                    security_id=sec_id,
                    trade_date=td,
                    source_id=source_id,
                    open_raw=px,
                    high_raw=px + Decimal("0.50"),
                    low_raw=px - Decimal("0.50"),
                    close_raw=px + Decimal("0.10"),
                    volume_raw=1000000,
                    open_condition_flag=open_flag,
                    available_at=avail_at,
                    ingested_at=ingested_at,
                )
            )

    store.upsert_issuers(issuers)
    store.upsert_securities(securities)
    store.upsert_listings(listings)
    store.upsert_fundamentals_pit(fundamentals)
    store.upsert_corporate_actions(actions)
    store.upsert_daily_bars(bars)
    return store


def test_80_stock_3_month_v01_and_v00_e2e_stress() -> None:
    """80-issuer / 88-security / 95-listing 3-month E2E stress test for V01 and V00."""
    calendar = USMarketCalendar()
    v01_cfg = BacktestConfig.from_yaml(V01_CONFIG_PATH)
    v00_cfg = BacktestConfig.from_yaml(V00_CONFIG_PATH)

    with _build_80_issuer_stress_store(calendar) as store:
        snapshot = store.snapshot(as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ))

        for cfg in (v01_cfg, v00_cfg):
            report: ExperimentReport = run_s01_experiment(
                snapshot=snapshot,
                calendar=calendar,
                config=cfg,
                start_date=date(2024, 9, 3),
                end_date=date(2024, 11, 29),
            )
            assert report.rebalance_execution_dates == (
                date(2024, 9, 3),
                date(2024, 10, 1),
                date(2024, 11, 1),
            )
            assert report.initial_universe_passed == 80
            assert report.initial_factor_missing == 3
            assert report.initial_factor_unratable == 2
            assert report.initial_factor_valid == 75
            assert report.max_reconciliation_diff <= RECON_TOL
            assert report.elapsed_seconds < 15.0

            nav_0 = report.results_by_cost_bps["0"].final_nav
            nav_10 = report.results_by_cost_bps["10"].final_nav
            nav_25 = report.results_by_cost_bps["25"].final_nav
            nav_50 = report.results_by_cost_bps["50"].final_nav
            assert nav_0 >= nav_10 >= nav_25 >= nav_50

            for res in report.results_by_cost_bps.values():
                assert res.max_reconciliation_diff <= RECON_TOL
                for snap in res.daily_snapshots:
                    assert abs(snap.reconciliation_diff) <= RECON_TOL
                    # Unpaid dividend receivables must never be spent (28-digit Decimal rounding).
                    assert snap.cash_available >= -RECON_TOL

                merger_fills = [f for f in res.fills if f.side in ("merger_in", "merger_out")]
                assert len(merger_fills) == 4
                assert all(f.zero_commission and f.commission == Decimal("0") for f in merger_fills)
                assert len(res.receivables) >= 3


def test_80_stock_parquet_snapshot_bit_for_bit_replay(tmp_path: Path) -> None:
    """Parquet export + import into a fresh store replays bit-for-bit identically."""
    calendar = USMarketCalendar()
    v01_cfg = BacktestConfig.from_yaml(V01_CONFIG_PATH)
    snap_dir = tmp_path / "parquet_snap"

    with _build_80_issuer_stress_store(calendar) as orig_store:
        orig_store.export_parquet(snap_dir)
        orig_snapshot = orig_store.snapshot(as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ))
        orig_report = run_s01_experiment(
            snapshot=orig_snapshot,
            calendar=calendar,
            config=v01_cfg,
            start_date=date(2024, 9, 3),
            end_date=date(2024, 11, 29),
        )

    with DuckDBPitStore(":memory:") as replay_store:
        replay_store.import_parquet(snap_dir)
        replay_snapshot = replay_store.snapshot(
            as_of_et=datetime(2024, 11, 30, 9, 0, 0, tzinfo=NY_TZ)
        )
        replay_report = run_s01_experiment(
            snapshot=replay_snapshot,
            calendar=calendar,
            config=v01_cfg,
            start_date=date(2024, 9, 3),
            end_date=date(2024, 11, 29),
        )

    assert orig_report.rebalance_execution_dates == replay_report.rebalance_execution_dates
    assert set(orig_report.results_by_cost_bps.keys()) == set(
        replay_report.results_by_cost_bps.keys()
    )
    for tier in orig_report.results_by_cost_bps:
        r1 = orig_report.results_by_cost_bps[tier]
        r2 = replay_report.results_by_cost_bps[tier]
        assert r1.final_nav == r2.final_nav
        assert r1.daily_snapshots == r2.daily_snapshots
        assert r1.fills == r2.fills
        assert r1.receivables == r2.receivables


def test_run_experiment_cli_golden_and_parquet(tmp_path: Path) -> None:
    """CLI `scripts/run_experiment.py` works on `--source golden` and `--source parquet`."""
    script_path = REPO_ROOT / "scripts" / "run_experiment.py"
    golden_json = tmp_path / "golden_summary.json"
    proc_golden = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--config",
            str(V01_CONFIG_PATH),
            "--source",
            "golden",
            "--data-path",
            str(GOLDEN_DIR),
            "--start-date",
            "2024-11-01",
            "--end-date",
            "2024-11-29",
            "--output-json",
            str(golden_json),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_golden.returncode == 0, proc_golden.stderr
    golden_payload = json.loads(golden_json.read_text(encoding="utf-8"))
    assert Decimal(golden_payload["nav_by_cost_bps"]["10"]).quantize(Q8) == Decimal("1.00230860")
    assert Decimal(golden_payload["max_reconciliation_diff"]).quantize(Q8) == Decimal("0")

    # Export 80-stock store to Parquet and invoke CLI with --source parquet.
    calendar = USMarketCalendar()
    parquet_dir = tmp_path / "stress_parquet"
    parquet_json = tmp_path / "parquet_summary.json"
    with _build_80_issuer_stress_store(calendar) as store:
        store.export_parquet(parquet_dir)

    proc_pq = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--config",
            str(V01_CONFIG_PATH),
            "--source",
            "parquet",
            "--data-path",
            str(parquet_dir),
            "--start-date",
            "2024-09-03",
            "--end-date",
            "2024-11-29",
            "--output-json",
            str(parquet_json),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_pq.returncode == 0, proc_pq.stderr
    pq_payload = json.loads(parquet_json.read_text(encoding="utf-8"))
    assert pq_payload["rebalance_execution_dates"] == ["2024-09-03", "2024-10-01", "2024-11-01"]
    assert Decimal(pq_payload["max_reconciliation_diff"]) <= RECON_TOL
