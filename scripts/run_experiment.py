"""Cross-platform CLI entrypoint to run an end-to-end QIS S01 strategy experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from datetime import date, datetime, time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from qis.backtest import BacktestConfig, ExperimentReport, run_s01_experiment
from qis.backtest.comparison import FilterComparisonReport, run_s01_filter_comparison
from qis.calendar import NY_TZ, USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.adapters.golden_fixture import GOLDEN_INPUT_FILES, load_golden_fixture_into_store
from qis.data.store import ALL_TABLES
from qis.strategies.s01_value.filters import S01FilterConfig

DEFAULT_GOLDEN_DIR = Path("tests/fixtures/golden_2024_10_11")
EVIDENCE_SCHEMA = "qis.experiment-evidence.v1"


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
        "--compare-filters",
        type=Path,
        help="Run quality and technical filter comparisons using the given YAML config.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write deterministic UTF-8 JSON experiment summary.",
    )
    evidence = parser.add_mutually_exclusive_group()
    evidence.add_argument("--evidence-json", type=Path, help="Write a hashed experiment record.")
    evidence.add_argument(
        "--verify-evidence",
        type=Path,
        help="Check a saved experiment record and reproduce its report without changing it.",
    )
    args = parser.parse_args(argv)
    if (
        args.evidence_json is not None or args.verify_evidence is not None
    ) and args.output_json is None:
        parser.error("--evidence-json and --verify-evidence require --output-json")
    return args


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
        return DuckDBPitStore(data_path, read_only=True)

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


def _print_comparison(report: FilterComparisonReport) -> None:
    print(
        f"[filter_comparison] config={report.filter_config.config_version} "
        f"window={report.start_date}..{report.end_date} rebalances={len(report.rebalances)}"
    )
    for gate in ("quality", "technical"):
        decisions = [
            candidate.quality if gate == "quality" else candidate.technical
            for rebalance in report.rebalances
            for candidate in rebalance.candidates
        ]
        passed = sum(decision.status == "passed" for decision in decisions)
        failed = sum(decision.status == "failed" for decision in decisions)
        print(
            f"  {gate}: passed={passed} failed={failed} "
            f"unavailable={len(decisions) - passed - failed}"
        )
    print("  variant                 | cost_bps | final_nav  | return   | drawdown | turnover")
    for name, costs in report.variants.items():
        for bps, metrics in costs.items():
            print(
                f"  {name:23} | {bps:>8} | {metrics.final_nav:10.8f} | "
                f"{metrics.total_return:>8.2%} | {metrics.max_drawdown:>8.2%} | "
                f"{metrics.gross_turnover:>8.2%}"
            )


def _run_experiment(args: argparse.Namespace) -> dict[str, Any]:
    config = BacktestConfig.from_yaml(args.config)
    calendar = USMarketCalendar()

    with _load_store(args.source, args.data_path, calendar) as store:
        snapshot_as_of = datetime.combine(args.end_date, time(23, 59, 59), tzinfo=NY_TZ)
        snapshot = store.snapshot(as_of_et=snapshot_as_of)
        if args.compare_filters is not None:
            comparison = run_s01_filter_comparison(
                snapshot=snapshot,
                calendar=calendar,
                config=config,
                filters=S01FilterConfig.from_yaml(args.compare_filters),
                start_date=args.start_date,
                end_date=args.end_date,
            )
            _print_comparison(comparison)
            payload = comparison.model_dump(mode="json")
        else:
            report = run_s01_experiment(
                snapshot=snapshot,
                calendar=calendar,
                config=config,
                start_date=args.start_date,
                end_date=args.end_date,
            )
            _print_summary(report)
            payload = _build_summary_payload(report)

    return payload


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _file_hash(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"Expected an existing file: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _source_files(args: argparse.Namespace) -> tuple[dict[str, Path], tuple[Path, ...]]:
    data_path: Path | None = args.data_path
    if args.source == "golden":
        fixture = data_path if data_path is not None else DEFAULT_GOLDEN_DIR
        return {name: fixture / name for name in GOLDEN_INPUT_FILES}, ()
    if data_path is None:
        raise ValueError(f"--data-path is required when --source is {args.source!r}")
    if args.source == "parquet":
        names = (f"{table}.parquet" for table in ALL_TABLES)
        return {name: data_path / name for name in names}, ()
    database = data_path.resolve()
    wal_paths = tuple(path.with_name(path.name + ".wal") for path in (data_path, database))
    return {"database": database}, wal_paths


def _check_paths(report: Path, evidence: Path, inputs: Sequence[Path]) -> None:
    for output, others in ((report, (evidence, *inputs)), (evidence, inputs)):
        if output.exists() and not output.is_file():
            raise ValueError(f"Expected a regular file: {output}")
        resolved = output.resolve()
        for other in others:
            other_resolved = other.resolve()
            if (
                resolved.is_relative_to(other_resolved)
                or other_resolved.is_relative_to(resolved)
                or (output.exists() and other.exists() and output.samefile(other))
            ):
                raise ValueError(f"Report, evidence and inputs must use distinct files: {output}")


def _input_evidence(
    args: argparse.Namespace, sources: dict[str, Path], wal_paths: Sequence[Path]
) -> dict[str, Any]:
    if any(wal.exists() or wal.is_symlink() for wal in wal_paths):
        raise ValueError(
            "DuckDB has a WAL. Checkpoint it or export a frozen Parquet snapshot first."
        )
    return {
        "schema": EVIDENCE_SCHEMA,
        "source": args.source,
        "start_date": args.start_date.isoformat(),
        "end_date": args.end_date.isoformat(),
        "config_sha256": _file_hash(args.config),
        "filter_config_sha256": (
            _file_hash(args.compare_filters) if args.compare_filters is not None else None
        ),
        "source_sha256": {name: _file_hash(path) for name, path in sources.items()},
    }


def _write_evidence_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            stream.write(data)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _run_with_evidence(args: argparse.Namespace, evidence_path: Path) -> None:
    report_path: Path = args.output_json
    sources, wal_paths = _source_files(args)
    protected_inputs = [args.config, *sources.values(), *wal_paths]
    if args.compare_filters is not None:
        protected_inputs.append(args.compare_filters)
    if args.source == "duckdb":
        protected_inputs.append(args.data_path)
        args.data_path = sources["database"]
    _check_paths(report_path, evidence_path, protected_inputs)
    inputs = _input_evidence(args, sources, wal_paths)
    existing_report_hash: str | None = None
    if args.verify_evidence is not None:
        existing_report_hash = _file_hash(report_path)
        saved_evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        if saved_evidence != {**inputs, "report_sha256": existing_report_hash}:
            raise ValueError("Saved evidence does not match the supplied inputs or report.")

    report = _json_bytes(_run_experiment(args))
    if _input_evidence(args, sources, wal_paths) != inputs:
        raise ValueError("Experiment inputs changed during the run.")

    report_hash = hashlib.sha256(report).hexdigest()
    if existing_report_hash is not None:
        if report_hash != existing_report_hash or _file_hash(report_path) != existing_report_hash:
            raise ValueError("Recomputed report does not match the saved report.")
        print("[run_experiment] evidence verified")
    else:
        _check_paths(report_path, evidence_path, protected_inputs)
        # The receipt is published only after the complete report is in place.
        _write_evidence_file(report_path, report)
        _write_evidence_file(evidence_path, _json_bytes({**inputs, "report_sha256": report_hash}))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    args = parse_args(argv)
    evidence_path = args.verify_evidence if args.verify_evidence is not None else args.evidence_json
    if evidence_path is not None:
        try:
            _run_with_evidence(args, evidence_path)
        except (OSError, ValueError) as error:
            print(f"[run_experiment] {error}", file=sys.stderr)
            return 1
    else:
        payload = _run_experiment(args)
        if args.output_json is not None:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_bytes(_json_bytes(payload))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
