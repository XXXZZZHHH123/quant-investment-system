"""Cross-platform CLI entrypoint to ingest US free-tier raw artifacts into L02 DuckDB."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from qis.calendar import USMarketCalendar
from qis.data import DuckDBPitStore
from qis.data.adapters.us_free_raw import CTA_SOURCE_ID, ingest_free_raw_day


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments for `ingest_raw_to_l02.py`."""
    parser = argparse.ArgumentParser(
        description="Ingest US free-tier raw collector files into L02 DuckDB.",
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path("."),
        help="Workspace base directory containing data/raw and data/curated.",
    )
    parser.add_argument(
        "--trade-date",
        type=date.fromisoformat,
        required=True,
        help="Target trade date in YYYY-MM-DD format.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=Path("data/db/qis.duckdb"),
        help="Target DuckDB file path (relative paths resolve against --base-dir).",
    )
    parser.add_argument(
        "--export-parquet-dir",
        type=Path,
        default=None,
        help="Optional directory to export deterministic L02 Parquet snapshots.",
    )
    parser.add_argument(
        "--historical",
        action="store_true",
        help="Import manual historical files without forward-collection manifest evidence.",
    )
    return parser.parse_args(argv)


def _resolve_under_base(base_dir: Path, target: Path) -> Path:
    return target if target.is_absolute() else base_dir / target


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    args = parse_args(argv)
    base_dir: Path = args.base_dir.resolve()
    raw_root = base_dir / "data" / "raw"
    manifest_path = base_dir / "data" / "curated" / "ingest_manifest.parquet"
    db_path = _resolve_under_base(base_dir, args.db_path)
    if not args.historical and not manifest_path.is_file():
        print(
            "[ingest_raw_to_l02] Forward import requires ingest_manifest.parquet. "
            "Use --historical for manual historical files.",
            file=sys.stderr,
        )
        return 1

    calendar = USMarketCalendar()
    with DuckDBPitStore(db_path) as store:
        try:
            summary = ingest_free_raw_day(
                store=store,
                raw_root=raw_root,
                trade_date=args.trade_date,
                calendar=calendar,
                manifest_path=None if args.historical else manifest_path,
            )
        except ValueError as error:
            print(f"[ingest_raw_to_l02] {error}", file=sys.stderr)
            return 1
        if args.export_parquet_dir is not None:
            export_dir = _resolve_under_base(base_dir, args.export_parquet_dir)
            store.export_parquet(export_dir)

    sources_str = ",".join(summary.sources_loaded) if summary.sources_loaded else "none"
    mode = "historical" if args.historical else "forward"
    cta_summary = ""
    if CTA_SOURCE_ID in summary.sources_loaded:
        cta_summary = f" cta_unmatched_symbols={summary.cta_unmatched_symbols}"
        if not summary.daily_bars_upserted:
            cta_summary += " cta_mapping=no_mapped_bars"
    print(
        f"[ingest_raw_to_l02] mode={mode} trade_date={summary.trade_date.isoformat()} "
        f"issuers={summary.issuers_upserted} securities={summary.securities_upserted} "
        f"listings={summary.listings_upserted} bars={summary.daily_bars_upserted} "
        f"cal_days={summary.calendar_days_upserted} "
        f"skipped_test={summary.skipped_test_issues} sources={sources_str}{cta_summary}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
