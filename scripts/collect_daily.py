"""Cross-platform CLI entrypoint for QIS daily free-tier forward data collection."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from qis.data.collector import DailyCollector, load_collector_config, load_dotenv_file


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run QIS daily free-tier US market forward data collection (§6.14)."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/collector_us_free.yaml"),
        help="Path to collector YAML configuration.",
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path("."),
        help="Workspace base directory for resolving storage paths.",
    )
    parser.add_argument(
        "--trade-date",
        type=date.fromisoformat,
        default=None,
        help="Target trade date in YYYY-MM-DD (defaults to today in America/New_York).",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=None,
        help="Optional comma-separated subset of source_id values to collect.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch and overwrite existing raw files for the trade date.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved URLs and output paths without making network calls.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="Optional .env file loaded for missing environment variables.",
    )
    return parser.parse_args(argv)


def _build_env(env_file: Path) -> dict[str, str]:
    merged = load_dotenv_file(env_file)
    merged.update(os.environ)
    return merged


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_collector_config(args.config)
    base_dir: Path = args.base_dir.resolve()
    selected: set[str] | None = None
    if args.sources:
        selected = {item.strip() for item in args.sources.split(",") if item.strip()}

    env = _build_env(args.env_file)
    collector = DailyCollector(config=config, base_dir=base_dir, env=env)
    effective_date = collector.default_trade_date() if args.trade_date is None else args.trade_date

    if args.dry_run:
        print(
            f"[collect_daily] dry-run | config={config.config_version} "
            f"| trade_date={effective_date.isoformat()}"
        )
        for source in config.enabled_sources(selected=selected):
            url = source.render_url(effective_date)
            raw_path = (
                config.collector.storage.raw_source_dir(base_dir, source.source_id, effective_date)
                / source.render_filename(effective_date)
            )
            print(f"  - {source.source_id}: {url} -> {raw_path}")
        print(f"  manifest: {config.collector.storage.manifest_path(base_dir)}")
        return 0

    summary = collector.run(
        trade_date=effective_date,
        selected_sources=selected,
        force=args.force,
    )

    print(
        f"[collect_daily] run_id={summary.run_id} "
        f"trade_date={summary.trade_date.isoformat()} "
        f"manifest={summary.manifest_path}"
    )
    for rec in summary.records:
        rows_display = "null" if rec.row_count is None else str(rec.row_count)
        http_display = "null" if rec.http_status is None else str(rec.http_status)
        print(
            f"  - {rec.source_id:<28} status={rec.validation_status.value:<22} "
            f"http={http_display:<4} bytes={rec.byte_size:<10} "
            f"rows={rows_display:<8} sha256={rec.sha256[:12]}"
        )
        if rec.notes:
            print(f"      notes: {rec.notes}")

    return 1 if summary.has_hard_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
