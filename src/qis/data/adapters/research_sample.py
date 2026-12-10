"""Build the restricted SEC/CTA research snapshot and its coverage report."""

from __future__ import annotations

import csv
import gzip
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from qis.calendar import USMarketCalendar
from qis.data.adapters.cta_research import parse_cta_research_bars
from qis.data.adapters.sec_research import normalize_sec_fundamentals
from qis.data.collector.research_sources import (
    ResearchSampleConfig,
    SourceArtifact,
    artifact_paths,
    read_artifact,
    read_cta_artifact,
)
from qis.data.contracts import (
    DailyBarRaw,
    FundamentalPitRecord,
    IssuerRecord,
    ListingRecord,
    SecurityRecord,
)
from qis.data.store import DuckDBPitStore
from qis.factors.s01_ep import METRIC_NET_INCOME, METRIC_SHARES_OUTSTANDING
from qis.strategies.s01_value.filters import OPERATING_CASH_FLOW_TTM


@dataclass(frozen=True)
class CoverageRow:
    kind: str
    key: str
    symbol: str
    field: str
    status: str
    value: str = ""
    available_at: str = ""
    ingested_at: str = ""
    sha256: str = ""
    detail: str = ""


def write_coverage(path: Path, records: Sequence[CoverageRow]) -> None:
    """Atomically replace the human-readable coverage sheet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / "coverage.csv"
        with staged.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(
                output, fieldnames=[field.name for field in fields(CoverageRow)]
            )
            writer.writeheader()
            writer.writerows(asdict(record) for record in records)
        staged.replace(path)


def _artifact_row(
    source: str, key: str, artifact: SourceArtifact | None, symbol: str = ""
) -> CoverageRow:
    return CoverageRow(
        kind="source",
        key=key,
        symbol=symbol,
        field=source,
        status="not_downloaded" if artifact is None else artifact.status,
        value="" if artifact is None or artifact.byte_count is None else str(artifact.byte_count),
        ingested_at="" if artifact is None else artifact.ingested_at.isoformat(),
        sha256="" if artifact is None else artifact.sha256 or "",
        detail=(
            ""
            if artifact is None
            else artifact.detail
            or (f"HTTP {artifact.http_status}" if artifact.http_status is not None else "")
        ),
    )


def import_research_sample(
    store: DuckDBPitStore,
    calendar: USMarketCalendar,
    config: ResearchSampleConfig,
    root: Path,
) -> tuple[CoverageRow, ...]:
    """Read cached artifacts, import complete observations, and expose every gap."""
    days = calendar.trading_days_between(config.start_date, config.end_date)
    if not days:
        raise ValueError("The research window contains no trading days.")

    rows: list[CoverageRow] = []
    fundamentals: list[FundamentalPitRecord] = []
    price_bars: list[DailyBarRaw] = []
    for security in config.securities:
        artifacts = [
            read_artifact(root, source, security.cik) for source in ("sec_facts", "sec_submissions")
        ]
        for source, artifact in zip(("sec_facts", "sec_submissions"), artifacts, strict=True):
            rows.append(_artifact_row(source, security.cik, artifact, security.symbol))

        data: tuple[FundamentalPitRecord, ...] = ()
        if all(item is not None and item.status == "ok" for item in artifacts):
            facts_meta, submissions_meta = artifacts
            assert facts_meta is not None and submissions_meta is not None
            try:
                decoded = [
                    json.loads(
                        gzip.decompress(
                            artifact_paths(root, item.source, item.key)[0].read_bytes()
                        ),
                        parse_float=Decimal,
                    )
                    for item in (facts_meta, submissions_meta)
                ]
                data = normalize_sec_fundamentals(
                    decoded[0],
                    decoded[1],
                    security,
                    calendar,
                    ingested_at=max(facts_meta.ingested_at, submissions_meta.ingested_at),
                    end_date=days[-1],
                )
            except (ValueError, KeyError, TypeError, OSError, EOFError, ArithmeticError) as error:
                rows.append(
                    CoverageRow(
                        "error",
                        security.cik,
                        security.symbol,
                        "sec",
                        "parse_error",
                        detail=type(error).__name__,
                    )
                )
        fundamentals.extend(data)

        # Report what the last historical month-end signal can actually see.
        end = days[-1]
        latest_month_end = calendar.month_end_trading_day(end.year, end.month)
        if latest_month_end > end:
            latest_month_end = calendar.previous_trading_day(end.replace(day=1))
        signal_date = max(latest_month_end, days[0])
        signal = calendar.market_close_et(signal_date)
        for field in (METRIC_NET_INCOME, METRIC_SHARES_OUTSTANDING, OPERATING_CASH_FLOW_TTM):
            eligible = [
                record
                for record in data
                if record.metric_name == field and record.available_at <= signal
            ]
            record = max(
                eligible,
                default=None,
                key=lambda item: (item.period_end, item.available_at, item.accession_no),
            )
            rows.append(
                CoverageRow(
                    "fundamental",
                    signal_date.isoformat(),
                    security.symbol,
                    field,
                    "ok" if record is not None else "missing_data",
                    value=str(record.value_numeric) if record is not None else "",
                    available_at=record.available_at.isoformat() if record is not None else "",
                    detail=f"{record.period_end} {record.accession_no}" if record else "",
                )
            )

    first_observed: dict[str, datetime] = {}
    for day in days:
        key = day.isoformat()
        artifact = read_cta_artifact(root, config, day)
        rows.append(_artifact_row(artifact.source if artifact else "cta", key, artifact))
        bars: tuple[DailyBarRaw, ...] = ()
        if artifact is not None and artifact.status == "ok":
            payload = artifact_paths(root, artifact.source, artifact.key)[0]
            try:
                with gzip.open(payload, "rt", encoding="utf-8", newline="") as stream:
                    bars = parse_cta_research_bars(
                        stream,
                        config.securities,
                        artifact,
                        day,
                        config.market_bar_seal_et,
                        calendar,
                    )
            except (ValueError, OSError, EOFError, csv.Error) as error:
                rows.append(CoverageRow("error", key, "", "cta", "parse_error", detail=str(error)))
        price_bars.extend(bars)
        bars_by_security = {bar.security_id: bar for bar in bars}
        for security in config.securities:
            bar = bars_by_security.get(security.security_id)
            if bar is not None:
                first_observed.setdefault(security.security_id, bar.available_at)
            rows.append(
                CoverageRow(
                    "bar",
                    key,
                    security.symbol,
                    "primary_open_close",
                    "ok"
                    if bar and bar.open_raw is not None and bar.close_raw is not None
                    else "missing_data",
                    value=f"{bar.open_raw}|{bar.close_raw}" if bar is not None else "",
                    available_at=bar.available_at.isoformat() if bar is not None else "",
                    ingested_at=bar.ingested_at.isoformat() if bar is not None else "",
                    detail=bar.source_id if bar else "no_primary_summary_before_seal",
                )
            )

    issuers: list[IssuerRecord] = []
    securities: list[SecurityRecord] = []
    listings: list[ListingRecord] = []
    for member in config.securities:
        observed = first_observed.get(member.security_id)
        if observed is None:
            continue
        common = {
            "effective_from": config.start_date,
            "effective_to": config.end_date,
            "available_at": observed,
            "source_id": config.config_version,
        }
        issuers.append(
            IssuerRecord.model_validate(
                common
                | {
                    "issuer_id": member.issuer_id,
                    "cik": member.cik,
                    "legal_name": member.legal_name,
                    "country_inc": "US",
                }
            )
        )
        securities.append(
            SecurityRecord.model_validate(
                common
                | {
                    "security_id": member.security_id,
                    "issuer_id": member.issuer_id,
                    "security_type": "common_stock",
                    "is_common_stock": True,
                }
            )
        )
        listings.append(
            ListingRecord.model_validate(
                common
                | {
                    "listing_id": member.listing_id,
                    "security_id": member.security_id,
                    "exchange_mic": member.exchange_mic,
                    "symbol": member.symbol,
                    "trading_status": "active",
                    "is_primary_listing": True,
                }
            )
        )

    # A single write transaction avoids autocommitting every historical row.
    with store.write_transaction():
        allowed_ids = {member.listing_id for member in config.securities}
        existing_listings = store.conn.execute(
            "SELECT DISTINCT listing_id, source_id FROM dim_listing"
        ).fetchall()
        if any(
            listing_id not in allowed_ids or source_id != config.config_version
            for listing_id, source_id in existing_listings
        ):
            raise ValueError("Use a separate DuckDB file for a different research sample.")
        store.upsert_issuers(issuers)
        store.upsert_securities(securities)
        store.upsert_listings(listings)
        store.populate_calendar(calendar, config.start_date, config.end_date)
        store.upsert_fundamentals_pit(fundamentals)
        store.upsert_daily_bars(price_bars)
        store.upsert_corporate_actions(config.corporate_actions)
    return tuple(rows)
