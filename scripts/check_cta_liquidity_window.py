"""Audit participant liquidity inputs across a fixed historical CTA window."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import date, time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zlib import error as ZlibError

import yaml
from pydantic import BaseModel, Field

from qis.calendar import USMarketCalendar
from qis.data.adapters.cta_research import CTAResearchObservation, read_cta_research_observations
from qis.data.collector.research_sources import (
    ResearchSecurity,
    SourceArtifact,
    artifact_paths,
    read_artifact,
)


class WindowConfig(BaseModel):
    config_version: str
    end_date: date
    window_sessions: int = Field(gt=0)
    bar_seal_et: time
    securities: tuple[ResearchSecurity, ...] = Field(min_length=1)


def _class_row(
    security: ResearchSecurity,
    archive_status: str,
    observation: CTAResearchObservation | None,
) -> tuple[dict[str, object], Decimal | None]:
    proxy = None
    bar = observation.bar if observation else None
    if archive_status != "ok":
        status = archive_status
    elif observation is None or bar is None:
        status = "no_participant_summary"
    elif not observation.previous_close_field_present:
        status = "close_provenance_missing"
    elif observation.previous_close_date is not None:
        status = "carried_previous_close"
    elif bar.close_raw is None or bar.volume_raw is None:
        status = "missing_daily_price_or_volume"
    else:
        status = "ok"
        proxy = bar.close_raw * bar.volume_raw

    return {
        "symbol": security.symbol,
        "status": status,
        "same_session_last": (
            bar.close_raw if bar and status != "close_provenance_missing" else None
        ),
        "reported_last": observation.reported_last if observation else None,
        "previous_close_date": observation.previous_close_date if observation else None,
        "participant_volume": bar.volume_raw if bar else None,
        "message_at_et": bar.available_at if bar else None,
        "participant_value_proxy_usd": proxy,
    }, proxy


def _read_full_archive(
    payload: Path,
    artifact: SourceArtifact,
    config: WindowConfig,
    day: date,
    calendar: USMarketCalendar,
) -> tuple[str, tuple[CTAResearchObservation, ...]]:
    digest = sha256()
    try:
        with gzip.open(payload, "rb") as stream:

            def checked_lines() -> Iterator[str]:
                for line in stream:
                    digest.update(line)
                    yield line.decode("utf-8")

            observations = read_cta_research_observations(
                checked_lines(), config.securities, artifact, day, config.bar_seal_et, calendar
            )
    except (OSError, ValueError, EOFError, csv.Error, ZlibError):
        return "archive_unreadable", ()
    if artifact.sha256 != digest.hexdigest():
        return "archive_hash_mismatch", ()
    return "ok", observations


def _audit(config: WindowConfig, cache_dirs: Sequence[Path]) -> dict[str, object]:
    symbols = [security.symbol for security in config.securities]
    if len(set(symbols)) != len(symbols):
        raise ValueError("Configured symbols must be unique.")
    calendar = USMarketCalendar()
    if config.bar_seal_et.tzinfo is not None or not calendar.is_trading_day(config.end_date):
        raise ValueError("The window requires a New York wall-time seal and NYSE trading end date.")
    dates = [config.end_date]
    for _ in range(config.window_sessions - 1):
        dates.append(calendar.previous_trading_day(dates[-1]))
    if any(config.bar_seal_et < calendar.market_close_et(day).time() for day in dates):
        raise ValueError("The seal must be at or after the close on each session in the window.")

    status_counts = {symbol: Counter[str]() for symbol in symbols}
    values: dict[str, list[Decimal]] = {symbol: [] for symbol in symbols}
    archive_counts: Counter[str] = Counter()
    sessions = []
    for day in reversed(dates):
        artifact = None
        observations: tuple[CTAResearchObservation, ...] = ()
        status = "missing_full_archive"
        for root in cache_dirs:
            artifact = read_artifact(root, "cta", day.isoformat())
            if artifact is None or artifact.status != "ok":
                continue
            payload, _ = artifact_paths(root, artifact.source, artifact.key)
            status, observations = _read_full_archive(payload, artifact, config, day, calendar)
            break

        verified = artifact if status == "ok" else None
        archive_counts[status] += 1
        by_security = {observation.bar.security_id: observation for observation in observations}
        class_rows = []
        for security in config.securities:
            row, proxy = _class_row(security, status, by_security.get(security.security_id))
            class_rows.append(row)
            status_counts[security.symbol][str(row["status"])] += 1
            if proxy is not None:
                values[security.symbol].append(proxy)
        sessions.append(
            {
                "trade_date": day.isoformat(),
                "archive_status": status,
                "archive_sha256": verified.sha256 if verified else None,
                "archive_last_modified": verified.last_modified if verified else None,
                "archive_ingested_at": verified.ingested_at if verified else None,
                "classes": class_rows,
            }
        )

    return {
        "config_version": config.config_version,
        "window_sessions": config.window_sessions,
        "bar_seal_et": config.bar_seal_et.isoformat(),
        "scope": "historical_cta_primary_venue_participant_message_proxy",
        "formal_regular_session_turnover_verified": False,
        "archive_status_counts": dict(sorted(archive_counts.items())),
        "symbols": [
            {
                "symbol": symbol,
                "complete_sessions": len(values[symbol]),
                "average_participant_value_proxy_usd": (
                    sum(values[symbol], Decimal(0)) / len(values[symbol])
                    if len(values[symbol]) == config.window_sessions
                    else None
                ),
                "status_counts": dict(sorted(status_counts[symbol].items())),
            }
            for symbol in symbols
        ],
        "sessions": sessions,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, action="append", required=True)
    parser.add_argument("--output-json", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = args.output_json.resolve()
        if output == args.config.resolve() or any(
            output.is_relative_to((root / "cta").resolve()) for root in args.cache_dir
        ):
            raise ValueError("The report path must be outside its config and raw CTA archives.")
        config = WindowConfig.model_validate(
            yaml.safe_load(args.config.read_text(encoding="utf-8"))
        )
        report = _audit(config, args.cache_dir)
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(report, default=str, indent=2) + "\n", encoding="utf-8"
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
