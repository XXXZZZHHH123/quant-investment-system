"""Cross-platform CLI entrypoint to run an end-to-end QIS S01 strategy experiment."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from qis.backtest import BacktestConfig, ExperimentReport, run_s01_experiment
from qis.calendar import NY_TZ, USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.adapters.golden_fixture import load_golden_fixture_into_store

DEFAULT_GOLDEN_DIR = Path("tests/fixtures/golden_2024_10_11")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for `run_experiment.py`."""
    parser = argparse.ArgumentParser(description="Run a QIS S01 backtest experiment.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/s01_v01_baseline.yaml"),
        help="Path to strategy experiment YAML configuration.",
    )
    parser.add_argument(
        "--source",
        choices=("golden", "parquet", "duckdb"),
        default="golden",
        help="Input data source type.",
    )
    parser.add_argument(
        "--data-path",
        type=Path,
        default=None,
        help="Path to golden fixture dir, Parquet snapshot dir, or DuckDB file.",
    )
    parser.add_argument(
        "--start-date",
        type=date.fromisoformat,
        default=date(2024, 11, 1),
        help="Backtest start date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--end-date",
        type=date.fromisoformat,
        default=date(2024, 11, 29),
        help="Backtest end date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write deterministic UTF-8 JSON experiment summary.",
    )
    return parser.parse_args(argv)


def _load_store(
    source: str,
    data_path: Path | None,
    calendar: USMarketCalendar,
) -> DuckDBPitStore:
    """Instantiate and populate a `DuckDBPitStore` from the requested source."""
    if source == "golden":
        resolved_dir = data_path if data_path is not None else DEFAULT_GOLDEN_DIR
        store = DuckDBPitStore(":memory:")
        load_golden_fixture_into_store(store, resolved_dir, calendar=calendar)
        return store

    if data_path is None:
        raise ValueError(f"--data-path is required when --source is {source!r}")

    if source == "parquet":
        store = DuckDBPitStore(":memory:")
        store.import_parquet(data_path)
        return store

    if source == "duckdb":
        return DuckDBPitStore(data_path)

    raise ValueError(f"Unsupported --source: {source!r}")


def _build_summary_payload(report: ExperimentReport) -> dict[str, Any]:
    """Convert `ExperimentReport` into a deterministic JSON-serializable summary."""
    return {
        "config_version": report.config_version,
        "strategy_version": report.strategy_version,
        "start_date": report.start_date.isoformat(),
        "end_date": report.end_date.isoformat(),
        "rebalance_execution_dates": [d.isoformat() for d in report.rebalance_execution_dates],
        "nav_by_cost_bps": {
            bps: str(res.final_nav) for bps, res in report.results_by_cost_bps.items()
        },
        "max_reconciliation_diff": str(report.max_reconciliation_diff),
        "fills_count_by_cost_bps": {
            bps: len(res.fills) for bps, res in report.results_by_cost_bps.items()
        },
        "receivables_count_by_cost_bps": {
            bps: len(res.receivables) for bps, res in report.results_by_cost_bps.items()
        },
    }


def _print_summary(report: ExperimentReport) -> None:
    """Print a concise human-readable experiment summary table."""
    print(
        f"[run_experiment] config={report.config_version} "
        f"strategy={report.strategy_version} "
        f"window={report.start_date.isoformat()}..{report.end_date.isoformat()} "
        f"rebalances={len(report.rebalance_execution_dates)} "
        f"elapsed={report.elapsed_seconds:.3f}s"
    )
    print(
        f"  initial_universe_passed={report.initial_universe_passed} "
        f"factor_valid={report.initial_factor_valid} "
        f"factor_missing={report.initial_factor_missing} "
        f"factor_unratable={report.initial_factor_unratable} "
        f"max_recon_diff={report.max_reconciliation_diff}"
    )
    print("  cost_bps | final_nav | fills | receivables | max_recon_diff")
    for bps, res in report.results_by_cost_bps.items():
        print(
            f"  {bps:>8} | {res.final_nav} | {len(res.fills):>5} | "
            f"{len(res.receivables):>11} | {res.max_reconciliation_diff}"
        )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    args = parse_args(argv)
    config = BacktestConfig.from_yaml(args.config)
    calendar = USMarketCalendar()

    with _load_store(args.source, args.data_path, calendar) as store:
        snapshot_as_of = datetime.combine(args.end_date, time(23, 59, 59), tzinfo=NY_TZ)
        snapshot = store.snapshot(as_of_et=snapshot_as_of)
        report = run_s01_experiment(
            snapshot=snapshot,
            calendar=calendar,
            config=config,
            start_date=args.start_date,
            end_date=args.end_date,
        )

    _print_summary(report)

    if args.output_json is not None:
        payload = _build_summary_payload(report)
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
