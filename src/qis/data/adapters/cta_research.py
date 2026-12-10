"""Read historical NYSE participant summaries using their transmitted New York times."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime

from qis.calendar import NY_TZ, USMarketCalendar
from qis.data.collector.parsers import cta_last_is_carried
from qis.data.collector.research_sources import ResearchSecurity, SourceArtifact
from qis.data.contracts import DailyBarRaw

_COLUMNS = (
    "Msg Cat/Type",
    "Symbol",
    "partiId",
    "TransTime",
    "SeqNum",
    "openPrice",
    "highPrice",
    "lowPrice",
    "lastClosePrice",
    "totalVolume",
)


def _price(value: str) -> Decimal | None:
    try:
        price = Decimal(value.strip())
        return price if price.is_finite() and price > 0 else None
    except InvalidOperation:
        return None


def _volume(value: str) -> int | None:
    try:
        volume = int(value)
        return volume if volume >= 0 else None
    except ValueError:
        return None


@dataclass(frozen=True)
class CTAResearchObservation:
    bar: DailyBarRaw
    reported_last: Decimal | None
    previous_close_date: str | None
    previous_close_field_present: bool


def read_cta_research_observations(
    lines: Iterable[str],
    securities: Sequence[ResearchSecurity],
    artifact: SourceArtifact,
    trade_date: date,
    seal_et: time,
    calendar: USMarketCalendar,
) -> tuple[CTAResearchObservation, ...]:
    """Select each primary-venue summary by message time and retain its close provenance."""
    reader = csv.reader(lines)
    banner = next(reader, [])
    if len(banner) != 1:
        raise ValueError("Historical CTA file is missing its dated banner.")
    parts = banner[0].split()
    if len(parts) < 6:
        raise ValueError("Historical CTA banner has an unexpected format.")
    reported_day = parsedate_to_datetime(
        f"{parts[2]} {parts[1]} {parts[5]} {parts[3]} {parts[4]}"
    ).date()
    if reported_day != trade_date:
        raise ValueError(f"CTA file is dated {reported_day}, expected {trade_date}.")
    header = next(reader, [])
    if not set(_COLUMNS).issubset(header):
        raise ValueError("Historical CTA participant summary columns are missing.")
    kind, symbol, venue, tx, seq, op, high, low, close, vol = (
        header.index(name) for name in _COLUMNS
    )
    previous_close_date_col = (
        header.index("prevClosePriceDate") if "prevClosePriceDate" in header else None
    )
    last_column = max(header.index(name) for name in _COLUMNS)
    members = {(security.symbol, security.cta_participant): security for security in securities}
    close_et = calendar.market_close_et(trade_date)
    seal = datetime.combine(trade_date, seal_et, tzinfo=NY_TZ)
    if seal < close_et:
        raise ValueError("CTA seal must be at or after the scheduled session close.")
    selected: dict[str, tuple[tuple[datetime, int], CTAResearchObservation]] = {}
    for row in reader:
        if len(row) <= last_column or row[kind] != "ParticipantEODSummary":
            continue
        security = members.get((row[symbol], row[venue]))
        if security is None:
            continue
        try:
            transmitted = datetime.combine(
                trade_date, time.fromisoformat(row[tx].strip().strip("_.")), tzinfo=NY_TZ
            )
            sequence = int(row[seq].strip().lstrip("_"))
        except ValueError:
            continue
        if not close_et <= transmitted <= seal:
            continue
        key = (transmitted, sequence)
        previous = selected.get(security.security_id)
        if previous is not None and previous[0] >= key:
            continue
        reported_last = _price(row[close])
        marker = None
        field_present = previous_close_date_col is not None and len(row) > previous_close_date_col
        if previous_close_date_col is not None and field_present:
            marker = row[previous_close_date_col].strip()
        carried = cta_last_is_carried(marker)
        # A carried Last is from a previous session. Keep this version and its volume.
        close_raw = (
            reported_last
            if not carried and (previous_close_date_col is None or field_present)
            else None
        )
        selected[security.security_id] = (
            key,
            CTAResearchObservation(
                bar=DailyBarRaw(
                    security_id=security.security_id,
                    trade_date=trade_date,
                    source_id=f"cta_research_{security.cta_participant}_{sequence}",
                    open_raw=_price(row[op]),
                    high_raw=_price(row[high]),
                    low_raw=_price(row[low]),
                    close_raw=close_raw,
                    volume_raw=_volume(row[vol]),
                    volume_scope="participant",
                    available_at=transmitted,
                    ingested_at=artifact.ingested_at,
                ),
                reported_last=reported_last,
                previous_close_date=marker.lstrip("_") if marker and carried else None,
                previous_close_field_present=field_present,
            ),
        )
    return tuple(selected[security_id][1] for security_id in sorted(selected))


def parse_cta_research_bars(
    lines: Iterable[str],
    securities: Sequence[ResearchSecurity],
    artifact: SourceArtifact,
    trade_date: date,
    seal_et: time,
    calendar: USMarketCalendar,
) -> tuple[DailyBarRaw, ...]:
    """Select the last primary-venue bar by the historical message-time seal."""
    return tuple(
        observation.bar
        for observation in read_cta_research_observations(
            lines, securities, artifact, trade_date, seal_et, calendar
        )
    )
