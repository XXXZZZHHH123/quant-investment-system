"""Cross-platform CLI entrypoint for QIS daily free-tier forward data collection."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from qis.calendar import REGULAR_OPEN_TIME, USMarketCalendar
from qis.data.collector import (
    CollectorSettings,
    DailyCollector,
    load_collector_config,
    load_dotenv_file,
)

SCHEDULED_FORWARD_WINDOW_MISSED = 75


class ForwardWindowMissed(ValueError):
    """A forward collection started outside the configured New York window."""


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
        help="Target date in YYYY-MM-DD. See --phase for the date default.",
    )
    parser.add_argument(
        "--phase",
        choices=("manual", "forward", "late"),
        default="manual",
        help=(
            "Manual uses today's New York date without a window check. Forward runs in today's "
            "configured window. Late fetches only dated sources after the target cutoff and "
            "uses the prior calendar date before regular market open."
        ),
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=None,
        help="Optional comma-separated subset of source_id values to collect.",
    )
    parser.add_argument(
        "--scheduled-forward",
        action="store_true",
        help="Return exit code 75 if a scheduled forward run starts outside the window.",
    )
    parser.add_argument(
        "--scheduled-late-utc",
        type=time.fromisoformat,
        help="UTC time of the weekday late trigger. Target the latest elapsed slot.",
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
    args = parser.parse_args(argv)
    if args.scheduled_forward and args.phase != "forward":
        parser.error("--scheduled-forward requires --phase forward")
    if args.scheduled_late_utc is not None and (
        args.phase != "late" or args.trade_date is not None
    ):
        parser.error("--scheduled-late-utc requires --phase late without --trade-date")
    return args


def _build_env(env_file: Path) -> dict[str, str]:
    merged = load_dotenv_file(env_file)
    merged.update(os.environ)
    return merged


def _scheduled_late_trade_date(now_et: datetime, scheduled_time_utc: time) -> date:
    """Target the most recent elapsed late slot on a New York weekday."""
    now_utc = now_et.astimezone(UTC)
    slot = datetime.combine(now_utc.date(), scheduled_time_utc, tzinfo=UTC)
    if slot > now_utc:
        slot -= timedelta(days=1)
    trade_date = slot.astimezone(now_et.tzinfo).date()
    # Delayed weekend invocations can still collect Friday's dated files.
    return trade_date - timedelta(days=max(trade_date.weekday() - 4, 0))


def _resolve_collection_date(
    phase: str, trade_date: date | None, now_et: datetime, settings: CollectorSettings
) -> tuple[date, bool]:
    """Resolve the requested date and whether to collect on that date."""
    today = now_et.date()
    local_time = now_et.time()
    if trade_date is None and phase == "late" and local_time < REGULAR_OPEN_TIME:
        # A manual late run before the open defaults to the previous date.
        trade_date = today - timedelta(days=1)
    target = today if trade_date is None else trade_date
    if phase == "manual":
        return target, True
    if phase == "forward" and target != today:
        raise ValueError(f"Forward collection must target today's New York date ({today}).")
    if not USMarketCalendar().is_trading_day(target, market=settings.region):
        return target, False
    if phase == "forward":
        if not settings.window_start_et <= local_time <= settings.window_end_et:
            raise ForwardWindowMissed(
                f"Forward window missed for {target}. Current time is {now_et.isoformat()}. "
                f"Window: {settings.window_start_et} to {settings.window_end_et} ET."
            )
    elif now_et <= datetime.combine(target, settings.cutoff_time_et, tzinfo=now_et.tzinfo):
        raise ValueError(
            f"Late collection requires the cutoff to have passed for {target}. "
            "Pass --trade-date to recover a specific earlier session."
        )
    return target, True


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_collector_config(args.config)
    base_dir: Path = args.base_dir.resolve()
    selected: set[str] | None = None
    if args.sources:
        selected = {item.strip() for item in args.sources.split(",") if item.strip()}

    now_et = datetime.now(config.collector.zone_info())
    trade_date = args.trade_date
    if args.scheduled_late_utc is not None:
        trade_date = _scheduled_late_trade_date(now_et, args.scheduled_late_utc)
    try:
        effective_date, is_collection_day = _resolve_collection_date(
            args.phase, trade_date, now_et, config.collector
        )
    except ForwardWindowMissed as error:
        print(f"[collect_daily] phase={args.phase} {error}", file=sys.stderr)
        return SCHEDULED_FORWARD_WINDOW_MISSED if args.scheduled_forward else 1
    except ValueError as error:
        print(f"[collect_daily] phase={args.phase} {error}", file=sys.stderr)
        return 1

    if not is_collection_day:
        print(
            f"[collect_daily] phase={args.phase} trade_date={effective_date.isoformat()} "
            "status=skipped_non_trading_day"
        )
        return 0

    if args.phase == "late":
        late_sources = {key: src for key, src in config.sources.items() if src.late_backfill}
        config = config.model_copy(update={"sources": late_sources})
    sources = config.enabled_sources(selected=selected)
    if args.phase != "manual" and not sources:
        print(f"[collect_daily] phase={args.phase} No eligible sources selected.", file=sys.stderr)
        return 1

    if args.dry_run:
        print(
            f"[collect_daily] dry-run | config={config.config_version} "
            f"| phase={args.phase} | trade_date={effective_date.isoformat()}"
        )
        for source in sources:
            url = source.render_url(effective_date)
            raw_path = config.collector.storage.raw_source_dir(
                base_dir, source.source_id, effective_date
            ) / source.render_filename(effective_date)
            print(f"  - {source.source_id}: {url} -> {raw_path}")
        print(f"  manifest: {config.collector.storage.manifest_path(base_dir)}")
        return 0

    collector = DailyCollector(config=config, base_dir=base_dir, env=_build_env(args.env_file))
    summary = collector.run(
        trade_date=effective_date,
        selected_sources=selected,
        force=args.force,
    )

    print(
        f"[collect_daily] phase={args.phase} run_id={summary.run_id} "
        f"trade_date={summary.trade_date.isoformat()} "
        f"started_at_et={now_et.isoformat()} "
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
