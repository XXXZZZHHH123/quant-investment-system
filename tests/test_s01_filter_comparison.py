"""Offline end-to-end coverage of the four S01 variants and their PIT audits."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from qis.calendar import USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.adapters.golden_fixture import load_golden_fixture_into_store
from qis.data.contracts import CorporateActionRecord, DailyBarRaw
from qis.factors.s01_ep import METRIC_NET_INCOME
from qis.strategies.s01_value.filters import OPERATING_CASH_FLOW_TTM

ROOT = Path(__file__).resolve().parents[1]
AAPL = "SEC_AAPL_COM"
MRO = "SEC_MRO_COM"


def _build_comparison_fixture(db_path: Path) -> None:
    """Add synthetic signals to the golden ledger fixture for this test only."""
    calendar = USMarketCalendar()
    cutoff_date = date(2024, 10, 31)
    cutoff = calendar.market_close_et(cutoff_date)
    split_date = date(2024, 10, 25)
    with DuckDBPitStore(db_path) as store:
        load_golden_fixture_into_store(
            store, ROOT / "tests" / "fixtures" / "golden_2024_10_11", calendar
        )
        snapshot = store.snapshot(as_of_et=cutoff)
        earnings = snapshot.get_fundamentals_pit(
            ("ISSUER_AAPL", "ISSUER_MRO"), (METRIC_NET_INCOME,), cutoff
        )
        for record in earnings:
            cash_flow = record.model_copy(
                update={
                    "metric_name": OPERATING_CASH_FLOW_TTM,
                    "value_numeric": Decimal(-100 if record.security_id == AAPL else 100),
                    "security_id": None,
                }
            )
            store.upsert_fundamentals_pit([cash_flow])
            if record.security_id == AAPL:
                late = cutoff + timedelta(minutes=1)
                store.upsert_fundamentals_pit(
                    [
                        cash_flow.model_copy(
                            update={
                                "accession_no": "late_cash_flow_revision",
                                "value_numeric": Decimal(100),
                                "available_at": late,
                                "ingested_at": late,
                                "revision_id": 2,
                            }
                        )
                    ]
                )

        history_date = cutoff_date
        bars: list[DailyBarRaw] = []
        for _ in range(19):
            history_date = calendar.previous_trading_day(history_date)
            available = calendar.market_close_et(history_date)
            for security, price in (
                (AAPL, 400 if history_date < split_date else 200),
                (MRO, 32),
            ):
                bars.append(
                    DailyBarRaw(
                        security_id=security,
                        trade_date=history_date,
                        source_id="synthetic_comparison",
                        close_raw=Decimal(price),
                        available_at=available,
                        ingested_at=available,
                    )
                )
        bars.append(
            DailyBarRaw(
                security_id=MRO,
                trade_date=cutoff_date,
                source_id="late_close_revision",
                close_raw=Decimal(900),
                available_at=cutoff + timedelta(minutes=1),
                ingested_at=cutoff + timedelta(minutes=1),
            )
        )
        store.upsert_daily_bars(bars)
        store.upsert_corporate_actions(
            [
                CorporateActionRecord(
                    action_id="synthetic_aapl_split",
                    security_id=AAPL,
                    action_type="stock_split",
                    effective_date=split_date,
                    ratio=Decimal(2),
                    available_at=calendar.market_open_et(split_date),
                    source_id="synthetic_comparison",
                )
            ]
        )


def test_compare_filters_cli_is_pit_and_audits_independent_vetoes(tmp_path: Path) -> None:
    db_path = tmp_path / "comparison.duckdb"
    report_path = tmp_path / "comparison.json"
    _build_comparison_fixture(db_path)

    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "run_experiment.py"),
            "--source",
            "duckdb",
            "--data-path",
            str(db_path),
            "--compare-filters",
            str(ROOT / "configs" / "s01_filter_comparison.yaml"),
            "--output-json",
            str(report_path),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "quality: passed=1 failed=1 unavailable=0" in completed.stdout
    assert "technical: passed=1 failed=1 unavailable=0" in completed.stdout
    report = json.loads(report_path.read_text(encoding="utf-8"))
    (rebalance,) = report["rebalances"]
    assert rebalance["signal_cutoff"] == "2024-10-31T16:00:00-04:00"
    assert rebalance["execution_date"] == "2024-11-01"
    assert rebalance["selected_by_variant"] == {
        "value": [MRO, AAPL],
        "value_quality": [MRO],
        "value_technical": [AAPL],
        "value_quality_technical": [],
    }

    candidates = {candidate["security_id"]: candidate for candidate in rebalance["candidates"]}
    assert Decimal(candidates[AAPL]["quality"]["value"]) == -100
    assert Decimal(candidates[AAPL]["technical"]["value"]) > 1
    assert Decimal(candidates[MRO]["technical"]["value"]) < 1

    at_10_bps = {name: tiers["10"] for name, tiers in report["variants"].items()}
    baseline_nav = Decimal(at_10_bps["value"]["final_nav"])
    assert baseline_nav.quantize(Decimal("0.00000001")) == Decimal("1.00230860")
    assert at_10_bps["value"]["trade_fills"] == 2
    assert at_10_bps["value_quality"]["trade_fills"] == 1
    assert at_10_bps["value_technical"]["trade_fills"] == 1
    assert at_10_bps["value_quality_technical"]["trade_fills"] == 0
    assert Decimal(at_10_bps["value_quality_technical"]["final_nav"]) == 1


def test_experiment_evidence_verifies_the_recomputed_report(tmp_path: Path) -> None:
    db_path = tmp_path / "comparison.duckdb"
    _build_comparison_fixture(db_path)
    output_path = tmp_path / "comparison.json"
    evidence_path = tmp_path / "evidence.json"
    command = [
        sys.executable,
        str(ROOT / "scripts" / "run_experiment.py"),
        "--source",
        "duckdb",
        "--data-path",
        str(db_path),
        "--compare-filters",
        str(ROOT / "configs" / "s01_filter_comparison.yaml"),
        "--output-json",
        str(output_path),
    ]

    subprocess.run([*command, "--evidence-json", str(evidence_path)], cwd=ROOT, check=True)
    saved_report = output_path.read_bytes()
    saved_evidence = evidence_path.read_bytes()
    evidence = json.loads(saved_evidence)
    assert evidence["source_sha256"] == {
        "database": hashlib.sha256(db_path.read_bytes()).hexdigest()
    }
    assert evidence["report_sha256"] == hashlib.sha256(saved_report).hexdigest()
    assert str(tmp_path) not in saved_evidence.decode("utf-8")

    verify = [*command, "--verify-evidence", str(evidence_path)]
    subprocess.run(verify, cwd=ROOT, check=True)
    assert output_path.read_bytes() == saved_report
    assert evidence_path.read_bytes() == saved_evidence

    # A saved report can match its receipt and still disagree with the actual run.
    altered_payload = json.loads(saved_report)
    altered_payload["variants"]["value"]["10"]["final_nav"] = "9"
    altered_report = json.dumps(altered_payload).encode("utf-8")
    evidence["report_sha256"] = hashlib.sha256(altered_report).hexdigest()
    output_path.write_bytes(altered_report)
    altered_evidence = json.dumps(evidence).encode("utf-8")
    evidence_path.write_bytes(altered_evidence)
    completed = subprocess.run(verify, cwd=ROOT, capture_output=True, text=True, check=False)
    assert completed.returncode != 0
    assert "Recomputed report does not match" in completed.stderr
    assert output_path.read_bytes() == altered_report
    assert evidence_path.read_bytes() == altered_evidence
